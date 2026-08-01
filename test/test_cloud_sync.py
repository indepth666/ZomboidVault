"""Functional tests for cloud_sync against moto's in-memory S3.

Run from the repo root:  .venv/bin/python test/test_cloud_sync.py
Requires: pip install moto   (dev-only dependency, not in requirements.txt)
"""
import sys
import json
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from moto import mock_aws
import boto3

from cloud_sync import CloudSyncManager, _settings_from_dict, CloudSyncError

# moto intercepts requests to AWS endpoints regardless of credentials,
# so the tests use the default S3 endpoint (the app itself never hardcodes it).
CONFIG = {
    "cloud_enabled": True,
    "cloud_endpoint": "https://s3.amazonaws.com",
    "cloud_bucket": "test-bucket",
    "cloud_region": "us-east-1",
    "cloud_access_key": "AKIA-test",
    "cloud_secret": "secret",
    "cloud_limit_gb": 1.0,
    "cloud_min_backups_per_world": 3,
}


def make_backup_dir(base: Path, world: str, ts: str, desc: str) -> Path:
    folder = base / f"{world}_{ts}"
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text(json.dumps({
        # datetime.now().isoformat() format, as written by BackupManager
        "world_name": world, "description": desc,
        "created": f"{ts.split('_')[0]}T{ts.split('_')[1].replace('-', ':')}",
        "gamemode": "Sandbox",
    }))
    with zipfile.ZipFile(folder / "save.zip", "w") as zf:
        zf.writestr(f"{world}/map.bin", f"data-{ts}".encode())
    return folder


def test_roundtrip_and_merge():
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="test-bucket")
        manager = CloudSyncManager(_settings_from_dict(dict(CONFIG)))

        # upload three backups for one world
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dirs = [
                make_backup_dir(base, "Muldraugh", f"2026-08-0{i}_10-00-00", f"backup {i}")
                for i in range(1, 4)
            ]
            for d in dirs:
                manager.upload_backup(d)

        backups = manager.get_cloud_backups()
        assert len(backups) == 3, backups
        assert all(b["world_name"] == "Muldraugh" for b in backups)
        assert all(b["metadata"]["description"] for b in backups)
        # newest first
        assert backups[0]["date"] > backups[1]["date"] > backups[2]["date"]
        assert backups[0]["size"] > 0
        print("roundtrip + grouping OK")

        # download one and verify zip content
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            zip_path = manager.download_backup(backups[0], dest)
            with zipfile.ZipFile(zip_path) as zf:
                # backups[0] is the newest (2026-08-03)
                assert zf.read("Muldraugh/map.bin") == b"data-2026-08-03_10-00-00"
            assert (dest / backups[0]["folder"] / "metadata.json").exists()
        print("download OK")

        # delete one
        manager.delete_cloud_backup(backups[2])
        remaining = manager.get_cloud_backups()
        assert len(remaining) == 2
        print("delete OK")

        # test_connection (2 backups left = 4 objects)
        msg = manager.test_connection()
        assert "Connected" in msg and "4 object(s)" in msg
        print(f"test_connection OK: {msg}")


def test_enforce_limit_and_orphan_gc():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="test-bucket")
        manager = CloudSyncManager(_settings_from_dict(dict(CONFIG)))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 5 backups for world A, 2 for world B
            for i in range(1, 6):
                manager.upload_backup(
                    make_backup_dir(base, "A", f"2026-07-{i:02d}_10-00-00", f"a{i}"))
            for i in range(1, 3):
                manager.upload_backup(
                    make_backup_dir(base, "B", f"2026-07-{i:02d}_10-00-00", f"b{i}"))

        # craft an orphan group (metadata.json only)
        s3.put_object(Bucket="test-bucket",
                      Key="zomboidvault/A/A_2026-06-01_10-00-00/metadata.json",
                      Body=b"{}")

        # tiny limit: force deletions, min 1 per world
        deleted = manager.enforce_limit(1, 1)
        # 7 backups total, one floor backup per world survives
        assert len(deleted) == 5, len(deleted)
        remaining = manager.get_cloud_backups()
        counts = Counter(b["world_name"] for b in remaining)
        assert counts == {"A": 1, "B": 1}, counts
        print(f"enforce_limit OK: removed {len(deleted)}, remaining {counts}")

        # orphans GC'd
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket="test-bucket")["Contents"]]
        assert not any(
            k.endswith("metadata.json") and "/A_2026-06-01_10-00-00/" in k
            for k in keys
        )
        print("orphan GC OK")


def test_errors():
    with mock_aws():
        manager = CloudSyncManager(_settings_from_dict(dict(CONFIG)))
        try:
            manager.upload_backup(Path("/nonexistent"))
            assert False, "expected CloudSyncError"
        except CloudSyncError as exc:
            assert "Missing save.zip" in str(exc)
        # unconfigured
        assert not CloudSyncManager(_settings_from_dict({})).is_configured()
        print("error paths OK")


def test_config_persistence():
    s = _settings_from_dict(dict(CONFIG))
    m = CloudSyncManager(s)
    assert m.is_configured()
    m.save_config({"cloud_limit_gb": 4.5, "cloud_min_backups_per_world": 7})
    assert m.get_config()["cloud_limit_gb"] == 4.5
    assert m.get_config()["cloud_min_backups_per_world"] == 7
    # clamps
    m.save_config({"cloud_limit_gb": 0.1, "cloud_min_backups_per_world": 0})
    cfg = m.get_config()
    assert cfg["cloud_limit_gb"] == 0.5 and cfg["cloud_min_backups_per_world"] == 1
    print("config OK")


if __name__ == "__main__":
    test_roundtrip_and_merge()
    test_enforce_limit_and_orphan_gc()
    test_errors()
    test_config_persistence()
    print("\nALL TESTS PASSED")
