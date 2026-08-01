"""Headless smoke test for the cloud backfill logic in main.py.

Backups that existed before cloud sync was enabled are not new backups,
so they never go through _queue_cloud_upload — the backfill path in
_on_cloud_result must queue them after a fresh cloud listing.

Run from the repo root:  QT_QPA_PLATFORM=offscreen .venv/bin/python test/test_main_cloud.py
Requires PySide6 (from requirements.txt). No network, no threads.

SAFETY: QSettings is always constructed with an explicit temp file path
(QSettings(str(path), QSettings.IniFormat)) — never the "ZomboidVault"
org/app name. The latter would resolve to ~/.config/ZomboidVault/... and
corrupt the user's real app settings. QSettings.setPath() is NOT a safe
escape hatch: it silently does nothing in this PySide6/Qt6 environment
(verified: fileName() still pointed at the real config).
"""
import json
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QSettings as QtSettings
from PySide6.QtWidgets import QApplication

from backup_manager import BackupManager
import main
from main import MainWindow, SettingsDialog

app = QApplication([])


def silence_dialogs():
    """Modal boxes would block forever headlessly — make them no-ops."""
    for name in ("information", "warning", "critical"):
        setattr(main.QMessageBox, name, staticmethod(lambda *a, **k: None))


silence_dialogs()


def isolated_settings(tmp: Path) -> QtSettings:
    """A QSettings object that can only ever touch files under tmp."""
    settings = QtSettings(str(tmp / "zomboidvault_test.ini"), QtSettings.IniFormat)
    return settings


def make_world_and_backup(base: Path, world: str) -> Path:
    """Create a world with one backup; returns the backup folder."""
    manager = BackupManager(base)
    world_dir = manager.saves_dir / "Sandbox" / world
    world_dir.mkdir(parents=True)
    (world_dir / "map.bin").write_bytes(b"map-data")
    zip_path = manager.create_backup(world_dir, f"backup {world}")
    return zip_path.parent


def test_backfill_queues_missing_only():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        settings = isolated_settings(tmp)
        settings.setValue("custom_zomboid_dir", str(tmp / "Zomboid"))
        for key, value in {
            "cloud_enabled": True,
            "cloud_endpoint": "https://s3.amazonaws.com",
            "cloud_bucket": "test-bucket",
            "cloud_region": "us-east-1",
            "cloud_access_key": "AKIA-test",
            "cloud_secret": "secret",
            "cloud_limit_gb": 1.0,
            "cloud_min_backups_per_world": 3,
        }.items():
            settings.setValue(key, value)
        settings.sync()
        assert "zomboidvault_test.ini" in settings.fileName(), settings.fileName()

        zomboid = tmp / "Zomboid"
        backup_in_cloud = make_world_and_backup(zomboid, "Muldraugh")
        backup_missing = make_world_and_backup(zomboid, "Rosewood")

        # Stub out worker startup: backfill must only *queue*, never start
        # a real network thread.
        MainWindow._start_cloud_worker = lambda self, op, payload: False

        window = MainWindow(settings=settings)
        # Fresh cloud listing: Muldraugh's backup is in the cloud,
        # Rosewood's is not (e.g. created before cloud sync was enabled).
        window._cloud_backups = [{"folder": backup_in_cloud.name}]
        window._cloud_list_loaded = True

        window._queue_missing_local_backups()

        queued = [str(p) for p in window._pending_uploads]
        assert queued == [str(backup_missing)], queued
        print("backfill queues the missing local backup only")

        # After the upload succeeds the cloud list contains it — a second
        # backfill pass must not re-queue anything.
        window._cloud_backups = [
            {"folder": backup_in_cloud.name},
            {"folder": backup_missing.name},
        ]
        window._queue_missing_local_backups()
        assert [str(p) for p in window._pending_uploads] == queued, window._pending_uploads
        print("backfill is idempotent after upload")


def test_backfill_skips_when_unconfigured():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        settings = isolated_settings(tmp)
        settings.setValue("custom_zomboid_dir", str(tmp / "Zomboid"))
        settings.sync()  # cloud stays disabled

        # _load_worlds pops a modal "No worlds found" QMessageBox when the
        # list is empty, which blocks forever in a headless run — so the
        # test needs at least one world, like test_backfill_queues_missing_only.
        make_world_and_backup(tmp / "Zomboid", "Muldraugh")

        MainWindow._start_cloud_worker = lambda self, op, payload: False
        window = MainWindow(settings=settings)
        window._queue_missing_local_backups()
        assert window._pending_uploads == []
        print("no backfill when cloud is disabled")


def test_cloud_limit_ui_uses_mb():
    """The cloud limit is edited in MB in the dialog, stored in GB."""
    dialog = SettingsDialog(
        current_path=Path("/home/user/Zomboid"),
        default_path=Path("/home/user/Zomboid"),
        using_custom=False,
        minimize_to_tray=False,
        backup_limit_gb=5.0,
        min_backups_per_world=3,
        autosave_interval=10,
        cloud_config={"cloud_limit_gb": 1.0, "cloud_min_backups_per_world": 3},
    )
    # default 1.0 GB shows as 1024 MB
    assert dialog.cloud_limit_spin.suffix() == " MB"
    assert dialog.cloud_limit_spin.value() == 1024.0, dialog.cloud_limit_spin.value()
    # round-trip: 512 MB -> 0.5 GB
    dialog.cloud_limit_spin.setValue(512.0)
    assert dialog.get_cloud_config()["cloud_limit_gb"] == 0.5
    print("cloud limit MB<->GB round-trip OK")


def test_stale_finished_does_not_clear_replacement():
    """A finished signal from a replaced cloud worker must not clear the
    live one.

    Regression for a startup crash on machines with no local saves: after
    saving Preferences, _last_cloud_refresh is reset, so auto-selecting a
    cloud-only world starts a second list worker that replaces the first.
    The first worker's stale queued 'finished' used to set
    self.cloud_worker = None while the replacement was still running; the
    replacement then got finalized from inside its own run() and Qt aborted
    the process with "QThread: Destroyed while thread is still running".
    """
    from main import CloudWorker

    with tempfile.TemporaryDirectory() as tmp:
        settings = isolated_settings(Path(tmp))
        # Cloud not configured -> MainWindow starts no worker at all.
        window = MainWindow(settings=settings)
        assert window.cloud_worker is None

        old = CloudWorker("list", {"cloud_enabled": False}, {}, 0)
        new = CloudWorker("list", {"cloud_enabled": False}, {}, 0)
        # Wire the same connections _start_cloud_worker makes.
        old.finished.connect(window._on_cloud_worker_finished)
        new.finished.connect(window._on_cloud_worker_finished)
        window.cloud_worker = new

        old.finished.emit()   # stale finished from the replaced worker
        assert window.cloud_worker is new, \
            "stale finished must not clear the live worker"

        new.finished.emit()   # the live worker finishing clears it
        assert window.cloud_worker is None
        print("stale finished does not clear a replaced worker")


def test_download_keeps_local_copy():
    """Downloading a cloud-only backup must leave a local copy.

    Regression: the download worker wrote the zip into a temp dir and
    _on_cloud_result deleted it after restoring, so the backup stayed
    "cloud only" in the UI even after it was downloaded and loaded into
    the game. The downloaded backup must survive in the local Backups
    folder (merging to "Local + Cloud").
    """
    import zipfile

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        settings = isolated_settings(tmp)
        settings.setValue("custom_zomboid_dir", str(tmp / "Zomboid"))
        for key, value in {
            "cloud_enabled": True,
            "cloud_endpoint": "https://s3.amazonaws.com",
            "cloud_bucket": "test-bucket",
            "cloud_region": "us-east-1",
            "cloud_access_key": "AKIA-test",
            "cloud_secret": "secret",
            "cloud_limit_gb": 1.0,
            "cloud_min_backups_per_world": 3,
        }.items():
            settings.setValue(key, value)
        settings.sync()

        # A cloud backup made on another device: zip + metadata.json.
        folder = "Wirmaple73_2026-07-31_16-21-10"
        cloud_dir = tmp / "cloud" / folder
        cloud_dir.mkdir(parents=True)
        src_world = tmp / "src" / "Wirmaple73"
        src_world.mkdir(parents=True)
        (src_world / "map.bin").write_bytes(b"map-data")
        with zipfile.ZipFile(cloud_dir / "save.zip", "w") as zf:
            for f in src_world.rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(src_world.parent))
        (cloud_dir / "metadata.json").write_text(json.dumps({
            "world_name": "Wirmaple73",
            "gamemode": "Sandbox",
            "description": "cloud backup",
            "created": datetime.now().isoformat(),
        }))

        entry = {
            "folder": folder,
            "world_name": "Wirmaple73",
            "metadata": {"world_name": "Wirmaple73", "gamemode": "Sandbox"},
            "size": (cloud_dir / "save.zip").stat().st_size,
            "date": datetime.now() - timedelta(days=1),
            "keys": [f"zomboidvault/Wirmaple73/{folder}/save.zip"],
            "cloud": True,
        }

        MainWindow._start_cloud_worker = lambda self, op, payload: False
        window = MainWindow(settings=settings)
        window._cloud_backups = [entry]
        window._cloud_list_loaded = True
        window._load_worlds()
        cloud_only = [
            window.worlds_panel.worlds_list.item(i).data(256)
            for i in range(window.worlds_panel.worlds_list.count())
        ]
        assert any(w.get("cloud_only") for w in cloud_only), \
            "world must start cloud-only"

        # Simulate the download worker's result: zip in a temp dir.
        window._download_restore_world = window.selected_world
        temp_dir = tmp / "ZomboidVault_cloud" / folder
        temp_dir.mkdir(parents=True)
        shutil.copy(cloud_dir / "save.zip", temp_dir / "save.zip")
        window._on_cloud_result({
            "ok": True, "op": "download",
            "generation": window._cloud_generation,
            "download_path": str(temp_dir / "save.zip"),
            "temp_dir": str(temp_dir), "message": "",
            "cloud_backups": None, "deleted": None,
            "failed_dirs": [], "removed": None,
        })

        # The backup now lives in the local Backups folder...
        local_copy = window.backup_manager.backups_dir / folder
        assert (local_copy / "save.zip").exists(), \
            "downloaded backup must be kept locally"

        # ...and merges to "Local + Cloud" instead of "Cloud only".
        window._load_backups("Wirmaple73")
        merged = [
            window.backups_panel.backups_list.item(i).data(256)
            for i in range(window.backups_panel.backups_list.count())
        ]
        assert len(merged) == 1, merged
        b = merged[0]
        assert b.get("cloud") and b.get("backup_dir"), b
        assert (local_copy / "save.zip") == b["backup_dir"] / "save.zip", b
        print("downloaded backup is kept locally (Local + Cloud)")


def test_accept_releases_running_test_worker():
    """accept() must wait out a still-running test-connection worker.

    QDialog.accept() hides the dialog without emitting closeEvent(), so a
    worker still running at that point used to be garbage-collected while
    its thread ran on — Qt aborts the whole app with "QThread: Destroyed
    while thread is still running".
    """
    from PySide6.QtCore import QThread
    import time

    class _SlowWorker(QThread):
        def run(self):
            time.sleep(1.0)

    dialog = SettingsDialog(
        current_path=Path("/home/user/Zomboid"),
        default_path=Path("/home/user/Zomboid"),
        using_custom=False,
        minimize_to_tray=False,
        backup_limit_gb=5.0,
        min_backups_per_world=3,
        autosave_interval=10,
    )
    worker = _SlowWorker()
    dialog._test_worker = worker
    worker.start()
    dialog.accept()  # must wait for the worker instead of crashing
    assert not worker.isRunning()
    assert dialog._test_worker is None
    print("accept() waits out a running test worker safely")


if __name__ == "__main__":
    test_backfill_queues_missing_only()
    test_backfill_skips_when_unconfigured()
    test_cloud_limit_ui_uses_mb()
    test_stale_finished_does_not_clear_replacement()
    test_download_keeps_local_copy()
    test_accept_releases_running_test_worker()
    print("\nALL TESTS PASSED")
