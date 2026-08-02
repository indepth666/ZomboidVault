#!/usr/bin/env python3
"""
ZomboidVault - Simple Zomboid backup manager
A minimalist backup manager in ~200 lines of code.

Features:
- Auto-save with QTimer
- Manual backup/restore
- Simple GUI with PySide6
"""
import sys
import shutil
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional
from collections import Counter

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QListWidget, QListWidgetItem, QPushButton, QLabel, QInputDialog,
    QMessageBox, QSpinBox, QGroupBox, QFormLayout, QSplitter,
    QSystemTrayIcon, QMenu, QDialog, QLineEdit, QFileDialog,
    QDialogButtonBox, QCheckBox, QDoubleSpinBox, QToolBar, QSizePolicy,
    QScrollArea, QFrame
)
from PySide6.QtCore import Qt, QTimer, QSettings, Signal, QSize, QThread, QRectF, QPointF
from PySide6.QtGui import (
    QFont, QIcon, QAction, QPainter, QPixmap, QPen, QColor, QPolygonF
)

from backup_manager import BackupManager
from cloud_sync import CloudSyncManager, CloudSyncError, _settings_from_dict


def _arrow_head(painter, x, y, direction_deg, length):
    """Draw two short wing lines at an arrowhead pointing along direction_deg."""
    import math
    for delta in (155.0, 205.0):  # direction + 180 +/- 25
        rad = math.radians(direction_deg + delta)
        painter.drawLine(
            QPointF(x, y),
            QPointF(x + length * math.cos(rad), y - length * math.sin(rad)),
        )


def _toolbar_icon(kind: str) -> QIcon:
    """Paint a small monochrome toolbar icon in the app's accent color.

    QIcon.fromTheme inherits the desktop icon theme; dark themes return
    white glyphs that vanish against this app's light toolbar. Hand-painted
    icons stay visible regardless of the system theme.
    """
    accent = QColor("#0984e3")
    pixmap = QPixmap(40, 40)  # 2x backing, painted in 20x20 logical space
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(2.0, 2.0)
    pen = QPen(accent)
    pen.setWidthF(1.5)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    if kind == "play":
        painter.setBrush(accent)
        painter.setPen(Qt.NoPen)
        painter.drawPolygon(QPolygonF([
            QPointF(7.2, 5.2), QPointF(7.2, 14.8), QPointF(15.8, 10.0),
        ]))
    elif kind == "refresh":
        # Circular arrow: arc from bottom-right around the top to
        # bottom-left (gap at the bottom), arrowhead at the top-right.
        painter.drawArc(QRectF(3.0, 3.0, 14.0, 14.0), 315 * 16, 270 * 16)
        _arrow_head(painter, 14.5, 5.6, 135.0, 3.0)
    elif kind == "restore":
        painter.drawArc(QRectF(5.5, 4.5, 10.0, 10.0), 10 * 16, 170 * 16)
        _arrow_head(painter, 5.5, 9.5, 180.0, 3.2)
        painter.drawLine(QPointF(16.2, 6.0), QPointF(16.2, 15.0))
    elif kind == "folder":
        back = QPolygonF([
            QPointF(3.5, 7.0), QPointF(5.5, 7.0), QPointF(8.0, 4.5),
            QPointF(16.5, 6.5), QPointF(16.5, 14.5), QPointF(3.5, 14.5),
        ])
        painter.drawPolygon(back)
        front = QPolygonF([
            QPointF(3.5, 10.5), QPointF(16.5, 10.5),
            QPointF(16.5, 15.5), QPointF(3.5, 15.5),
        ])
        painter.drawPolygon(front)
    elif kind == "new":
        painter.drawRoundedRect(QRectF(3.5, 3.5, 13.0, 13.0), 2.5, 2.5)
        painter.drawRoundedRect(QRectF(5.5, 11.5, 9.0, 5.0), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(11.0, 4.8, 5.0, 3.8), 1.0, 1.0)
    elif kind == "delete":
        painter.drawLine(QPointF(8.5, 3.8), QPointF(11.5, 3.8))       # handle
        painter.drawLine(QPointF(5.2, 6.0), QPointF(14.8, 6.0))       # lid
        body = QPolygonF([
            QPointF(7.4, 6.0), QPointF(6.9, 16.0),
            QPointF(13.1, 16.0), QPointF(12.6, 6.0),
        ])
        painter.drawPolygon(body)
        painter.drawLine(QPointF(9.3, 8.0), QPointF(9.3, 13.8))
        painter.drawLine(QPointF(10.7, 8.0), QPointF(10.7, 13.8))

    painter.end()
    # The 40x40 backing then displays as a crisp 20x20 icon on HiDPI screens.
    pixmap.setDevicePixelRatio(2.0)
    return QIcon(pixmap)


class WorldsPanel(QWidget):
    """Encapsulates the worlds list and refresh button."""

    world_selected = Signal(object)
    refresh_requested = Signal()

    def __init__(self):
        super().__init__()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.title_label = QLabel("Your Worlds")
        self.title_label.setProperty("class", "header")
        layout.addWidget(self.title_label)

        self.worlds_list = QListWidget()
        self.worlds_list.itemSelectionChanged.connect(self._emit_selection)
        layout.addWidget(self.worlds_list)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.setProperty("class", "secondary")
        refresh_btn.clicked.connect(lambda: self.refresh_requested.emit())
        layout.addWidget(refresh_btn)

    def set_worlds(self, worlds: list[dict], active_world_names: set[str]):
        self.worlds_list.clear()

        for world in worlds:
            is_active = world['name'] in active_world_names
            world['is_active'] = is_active
            status = " [ACTIVE]" if is_active else ""
            cloud_tag = " [CLOUD ONLY]" if world.get('cloud_only') else ""
            item_text = f"{world['name']} ({world['gamemode']}){status}{cloud_tag}"

            item = QListWidgetItem(item_text)
            item.setData(Qt.UserRole, world)
            self.worlds_list.addItem(item)

    def select_first(self):
        if self.worlds_list.count() > 0:
            self.worlds_list.setCurrentRow(0)

    def select_world_by_name(self, name: str) -> bool:
        for i in range(self.worlds_list.count()):
            item = self.worlds_list.item(i)
            world = item.data(Qt.UserRole)
            if world['name'] == name:
                self.worlds_list.setCurrentRow(i)
                return True
        return False

    def current_world(self):
        items = self.worlds_list.selectedItems()
        return items[0].data(Qt.UserRole) if items else None

    def clear(self):
        self.worlds_list.clear()
        self.world_selected.emit(None)
        self.update_backup_size(None)

    def _emit_selection(self):
        self.world_selected.emit(self.current_world())

    def update_backup_size(self, size_bytes: Optional[int]):
        if size_bytes is None:
            self.title_label.setText("Your Worlds")
            return

        size_mb = size_bytes / (1024 ** 2)
        self.title_label.setText(f"Your Worlds (Backup size: {size_mb:.1f} MB)")


class BackupsPanel(QWidget):
    """Handles backup list display and related buttons."""

    backup_selected = Signal(object)
    create_backup_clicked = Signal()
    restore_backup_clicked = Signal()
    delete_backup_clicked = Signal()

    def __init__(self):
        super().__init__()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        label = QLabel("Backups")
        label.setProperty("class", "header")
        layout.addWidget(label)

        self.backups_list = QListWidget()
        self.backups_list.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.backups_list)

        self.info_label = QLabel("Select a backup to view details")
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet(
            "background: white; border: 1px solid #dfe6e9; border-radius: 8px;"
            "padding: 16px; color: #636e72;"
        )
        self.info_label.setMinimumHeight(100)
        layout.addWidget(self.info_label)

    def set_world_available(self, has_world: bool):
        if not has_world:
            self.clear_backups(message="Select a world to view backups")

    def set_backups(self, backups: list[dict]):
        self.backups_list.clear()

        for backup in backups:
            metadata = backup['metadata']
            desc = metadata.get('description', 'No description')
            date_str = backup['date'].strftime("%Y-%m-%d %H:%M:%S")
            size_mb = backup['size'] / (1024 ** 2)
            item_text = f"{desc} - {date_str} ({size_mb:.1f} MB)"
            if backup.get('cloud'):
                item_text += "  (cloud)"

            item = QListWidgetItem(item_text)
            item.setData(Qt.UserRole, backup)
            self.backups_list.addItem(item)

        if not backups:
            self.info_label.setText("No backups found for this world")
            self.backup_selected.emit(None)
        else:
            self.backups_list.setCurrentRow(0)

    def clear_backups(self, message: str = "No backup selected"):
        self.backups_list.clear()
        self.info_label.setText(message)
        self.backup_selected.emit(None)

    def selected_backup(self):
        items = self.backups_list.selectedItems()
        return items[0].data(Qt.UserRole) if items else None

    def _on_selection_changed(self):
        backup = self.selected_backup()
        has_backup = backup is not None

        if has_backup:
            metadata = backup['metadata']
            if backup.get('cloud') and not backup.get('backup_dir'):
                location = "Cloud only"
            elif backup.get('cloud'):
                location = "Local + Cloud"
            else:
                location = "Local only"
            info = (
                "<b>Backup Info:</b><br>"
                f"World: {metadata.get('world_name', 'Unknown')}<br>"
                f"Description: {metadata.get('description', 'No description')}<br>"
                f"Created: {backup['date'].strftime('%Y-%m-%d %H:%M:%S')}<br>"
                f"Size: {backup['size'] / (1024**2):.2f} MB<br>"
                f"Location: {location}"
            )
            self.info_label.setText(info)
        else:
            self.info_label.setText("No backup selected")

        self.backup_selected.emit(backup)


class CloudWorker(QThread):
    """Runs one cloud operation off the UI thread.

    Emits a single result dict: {ok, op, message, cloud_backups, deleted,
    download_path, temp_dir, failed_dirs, removed, generation}.
    On failure ok is False and message is the user-facing error text.
    """

    result = Signal(object)

    def __init__(self, op: str, config: dict, payload: dict, generation: int):
        super().__init__()
        self.op = op
        self.config = config
        self.payload = payload
        self.generation = generation

    def run(self):
        manager = CloudSyncManager(_settings_from_dict(self.config))
        try:
            if self.op == "upload_chain":
                self._run_upload_chain(manager)
            elif self.op == "list":
                cloud_backups = manager.get_cloud_backups()
                self._emit(ok=True, cloud_backups=cloud_backups)
            elif self.op == "delete":
                manager.delete_cloud_backup(self.payload["entry"])
                self._emit(ok=True, removed=self.payload["entry"].get("folder"))
            elif self.op == "download":
                entry = self.payload["entry"]
                dest = Path(tempfile.gettempdir()) / "ZomboidVault_cloud" / entry["folder"]
                zip_path = manager.download_backup(entry, dest)
                self._emit(ok=True, download_path=str(zip_path), temp_dir=str(dest))
            elif self.op == "test":
                self._emit(ok=True, message=manager.test_connection())
        except CloudSyncError as exc:
            self._emit(ok=False, message=str(exc))
        except Exception as exc:  # never leave the UI stuck in "syncing…"
            print(f"Cloud worker error ({self.op}): {exc}")
            self._emit(ok=False, message=f"Unexpected error: {exc}")

    def _run_upload_chain(self, manager):
        """Upload all queued backups, enforce the space cap, re-list."""
        pending = [Path(p) for p in self.payload.get("pending", [])]
        failed = []
        errors = []
        for backup_dir in pending:
            try:
                manager.upload_backup(backup_dir)
            except CloudSyncError as exc:
                failed.append(backup_dir)
                errors.append(f"{backup_dir.name}: {exc}")

        # A failure in the final steps must not hide the per-upload results
        # above — failed uploads need re-queueing.
        deleted = None
        cloud_backups = None
        try:
            limit_bytes = float(self.config.get("cloud_limit_gb", 1.0)) * (1024 ** 3)
            min_per_world = int(self.config.get("cloud_min_backups_per_world", 3))
            deleted = manager.enforce_limit(limit_bytes, min_per_world)
            cloud_backups = manager.get_cloud_backups()
        except CloudSyncError as exc:
            errors.append(str(exc))

        self._emit(
            ok=not failed and not errors,
            message="; ".join(errors),
            cloud_backups=cloud_backups,
            deleted=deleted,
            failed_dirs=[str(p) for p in failed],
        )

    def __del__(self):
        # Never let the QThread object be destroyed while its thread is
        # still running — Qt aborts the whole process with "QThread:
        # Destroyed while thread is still running". Defensive last resort;
        # callers are supposed to wait() first. Waiting from the thread's
        # own run() would deadlock ("Thread tried to wait on itself"),
        # so skip that case — the worker must stay referenced by
        # MainWindow until finished (see _on_cloud_worker_finished).
        try:
            running = self.isRunning()
            own_thread = self.isCurrentThread()
        except RuntimeError:
            return  # C++ object already destroyed (interpreter shutdown)
        if running and not own_thread:
            self.wait()

    def _emit(self, ok: bool, message: str = "", **extra):
        result = {
            "ok": ok,
            "op": self.op,
            "message": message,
            "cloud_backups": None,
            "deleted": None,
            "download_path": None,
            "temp_dir": None,
            "failed_dirs": [],
            "removed": None,
            "generation": self.generation,
        }
        result.update(extra)
        self.result.emit(result)


class MainWindow(QMainWindow):
    """Main application window with world/backup management."""

    def __init__(self, settings: Optional[QSettings] = None):
        super().__init__()

        # Injectable for tests — a QSettings backed by a temp file keeps
        # the real app config untouched.
        self.settings = settings if settings is not None \
            else QSettings("ZomboidVault", "ZomboidVault")
        self.backup_manager = None
        self.tray_icon = None
        self.minimize_to_tray = self.settings.value("minimize_to_tray", False, bool)
        self.backup_limit_gb = float(self.settings.value("backup_limit_gb", 5.0, float))
        self.backup_limit_bytes = self.backup_limit_gb * (1024 ** 3)
        self.min_backups_per_world = max(1, self.settings.value("min_backups_per_world", 3, int))
        self.backup_warning_shown = False

        # Cloud sync state (R2 / S3-compatible)
        self.cloud = CloudSyncManager(self.settings)
        self.cloud_limit_gb = float(self.settings.value("cloud_limit_gb", 1.0, float))
        self.cloud_min_backups_per_world = max(
            1, self.settings.value("cloud_min_backups_per_world", 3, int))
        self._cloud_backups = []          # cached cloud entries, merged in _load_backups
        self._pending_uploads = []        # backup dirs awaiting upload
        self.cloud_worker = None
        self._cloud_generation = 0        # bumped on settings change; stale results dropped
        self._cloud_last_ok = True        # gates auto-retry after a failed upload batch
        self._cloud_list_loaded = False   # first cloud listing finished (or failed)
        self._last_cloud_refresh = datetime.now() - timedelta(hours=1)
        self._download_restore_world = None

        self._initialize_backup_manager()

        self.selected_world = None
        self.selected_backup = None

        self.setWindowTitle("ZomboidVault")
        self.setMinimumSize(1000, 700)
        self.resize(1200, 800)

        # Load stylesheet
        self._load_stylesheet()

        self._create_menu_bar()
        self._create_toolbar()
        self._create_ui()
        self._setup_tray_icon()
        self._setup_autosave()
        self._load_worlds()
        self._refresh_cloud_state()

    def _create_menu_bar(self):
        """Set up simple application menu."""
        menu_bar = self.menuBar()
        settings_menu = menu_bar.addMenu("Settings")

        configure_action = QAction("Preferences...", self)
        configure_action.triggered.connect(self._open_settings_dialog)
        settings_menu.addAction(configure_action)

    def _create_toolbar(self):
        """Top toolbar exposing main actions with icons/hotkeys."""
        toolbar = QToolBar("Main actions")
        toolbar.setMovable(False)
        toolbar.setIconSize(QSize(20, 20))
        toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(Qt.TopToolBarArea, toolbar)

        # Backup management group (icons are hand-painted: QIcon.fromTheme
        # picks up the desktop theme, which renders white on dark themes and
        # vanishes against this light toolbar)
        self.new_action = QAction(_toolbar_icon("new"), "New", self)
        self.new_action.setShortcut("Ctrl+N")
        self.new_action.setToolTip("Create new backup (Ctrl+N)")
        self.new_action.triggered.connect(self._create_backup)
        toolbar.addAction(self.new_action)

        self.restore_action = QAction(_toolbar_icon("restore"), "Restore", self)
        self.restore_action.setShortcut("Ctrl+R")
        self.restore_action.setToolTip("Restore selected backup (Ctrl+R)")
        self.restore_action.triggered.connect(self._restore_backup)
        toolbar.addAction(self.restore_action)

        self.delete_action = QAction(_toolbar_icon("delete"), "Delete", self)
        self.delete_action.setShortcut("Del")
        self.delete_action.setToolTip("Delete selected backup (Del)")
        self.delete_action.triggered.connect(self._delete_backup)
        toolbar.addAction(self.delete_action)

        toolbar.addSeparator()

        # Navigation group
        self.refresh_action = QAction(_toolbar_icon("refresh"), "Refresh", self)
        self.refresh_action.setShortcut("F5")
        self.refresh_action.setToolTip("Refresh worlds list (F5)")
        self.refresh_action.triggered.connect(self._load_worlds)
        toolbar.addAction(self.refresh_action)

        self.explorer_action = QAction(_toolbar_icon("folder"), "Open Folder", self)
        self.explorer_action.setToolTip("Open backups folder in file manager")
        self.explorer_action.triggered.connect(self._open_backups_directory)
        toolbar.addAction(self.explorer_action)

        toolbar.addSeparator()

        # Game control group
        self.launch_game_action = QAction(_toolbar_icon("play"), "Start Game", self)
        self.launch_game_action.setToolTip("Launch Project Zomboid via Steam")
        self.launch_game_action.triggered.connect(self._launch_game)
        toolbar.addAction(self.launch_game_action)

        # Add spacer to push game status to the right
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        toolbar.addWidget(spacer)

        # Game status label on the right
        self.game_status_label = QLabel("Game Inactive")
        status_font = QFont()
        status_font.setPointSize(11)
        status_font.setBold(True)
        self.game_status_label.setFont(status_font)
        self.game_status_label.setStyleSheet(
            "color: #636e72; padding: 4px 10px; background: #dfe6e9; border-radius: 12px;"
        )
        toolbar.addWidget(self.game_status_label)

        # Cloud sync status
        self.cloud_status_label = QLabel("Cloud: off")
        self.cloud_status_label.setFont(status_font)
        self.cloud_status_label.setToolTip("Cloud sync settings: Settings → Preferences")
        toolbar.addWidget(self.cloud_status_label)

        self._update_cloud_status("Cloud: off", "off")
        self._update_toolbar_state()

    def _open_backups_directory(self):
        path = self.backup_manager.backups_dir
        try:
            if sys.platform.startswith('darwin'):
                subprocess.check_call(['open', str(path)])
            elif sys.platform.startswith('win'):
                subprocess.check_call(['explorer', str(path)])
            else:
                subprocess.check_call(['xdg-open', str(path)])
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Open folder failed",
                f"Could not open the backups directory:\n{exc}"
            )

    def _launch_game(self):
        """Launch Project Zomboid via Steam."""
        steam_url = "steam://rungameid/108600"
        try:
            if sys.platform.startswith('darwin'):
                subprocess.Popen(['open', steam_url])
            elif sys.platform.startswith('win'):
                subprocess.Popen(['cmd', '/c', 'start', steam_url], shell=True)
            else:
                # Linux: try xdg-open first, fallback to steam command
                try:
                    subprocess.Popen(['xdg-open', steam_url])
                except FileNotFoundError:
                    subprocess.Popen(['steam', steam_url])
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Launch failed",
                f"Could not launch Project Zomboid:\n{exc}\n\nMake sure Steam is installed."
            )

    def _update_toolbar_state(self):
        has_world = self.selected_world is not None
        has_backup = self.selected_backup is not None

        if hasattr(self, 'new_action'):
            self.new_action.setEnabled(has_world)
        if hasattr(self, 'restore_action'):
            self.restore_action.setEnabled(has_backup)
        if hasattr(self, 'delete_action'):
            self.delete_action.setEnabled(has_backup)

    def _open_settings_dialog(self):
        """Open configuration dialog for custom Zomboid path."""
        current_custom = self.settings.value("custom_zomboid_dir", "", str)
        current_path = Path(current_custom).expanduser() if current_custom else self.backup_manager.get_base_dir()
        minimize_pref = self.settings.value("minimize_to_tray", False, bool)

        autosave_interval = self.settings.value("autosave_interval", 10, int)

        dialog = SettingsDialog(
            current_path=current_path,
            default_path=BackupManager.detect_default_zomboid_path(),
            using_custom=bool(current_custom),
            minimize_to_tray=minimize_pref,
            backup_limit_gb=self.backup_limit_gb,
            min_backups_per_world=self.min_backups_per_world,
            autosave_interval=autosave_interval,
            cloud_config=self.cloud.get_config(),
            parent=self
        )

        if dialog.exec() == QDialog.Accepted:
            selected_path = dialog.get_selected_path()
            if selected_path is None:
                self.settings.remove("custom_zomboid_dir")
            else:
                self.settings.setValue("custom_zomboid_dir", str(selected_path))

            self.minimize_to_tray = dialog.should_minimize_to_tray()
            self.settings.setValue("minimize_to_tray", self.minimize_to_tray)

            self.backup_limit_gb = dialog.get_backup_limit_gb()
            self.backup_limit_bytes = self.backup_limit_gb * (1024 ** 3)
            self.settings.setValue("backup_limit_gb", self.backup_limit_gb)

            self.min_backups_per_world = dialog.get_min_backups_per_world()
            self.settings.setValue("min_backups_per_world", self.min_backups_per_world)

            # Cloud sync settings
            cloud_config = dialog.get_cloud_config()
            self.cloud.save_config(cloud_config)
            self.cloud_limit_gb = float(cloud_config["cloud_limit_gb"])
            self.cloud_min_backups_per_world = max(
                1, int(cloud_config["cloud_min_backups_per_world"]))
            self._cloud_generation += 1   # invalidate in-flight worker results
            self._pending_uploads = []
            self._cloud_backups = []
            self._last_cloud_refresh = datetime.now() - timedelta(hours=1)
            if self.cloud.is_configured():
                print(f"Cloud sync enabled: {cloud_config['cloud_bucket']} "
                      f"@ {cloud_config['cloud_endpoint']}")
                self._start_cloud_worker("list", {})
            else:
                self._update_cloud_status("Cloud: off", "off")

            new_interval = dialog.get_autosave_interval()
            if new_interval != self.settings.value("autosave_interval", 10, int):
                self._update_autosave_interval(new_interval)

            self._initialize_backup_manager(show_errors=True)
            self._load_worlds()
            self._check_backup_usage(force=True)

    def _initialize_backup_manager(self, show_errors: bool = False):
        """Instantiate the backup manager using stored preferences."""
        custom_dir = self.settings.value("custom_zomboid_dir", "", str)
        custom_path = Path(custom_dir).expanduser() if custom_dir else None

        try:
            self.backup_manager = BackupManager(custom_path)
        except Exception as exc:
            if show_errors:
                QMessageBox.critical(
                    self,
                    "Zomboid Path Error",
                    f"Unable to use this folder:\n{exc}\n\nReverting to the auto-detected path."
                )
            else:
                print(f"Warning: could not use custom Zomboid directory: {exc}")

            self.settings.remove("custom_zomboid_dir")
            self.backup_manager = BackupManager()

        # Reset cached data if timers are already set up
        if hasattr(self, 'cached_worlds'):
            self.cached_worlds = []
        if hasattr(self, 'last_active_world'):
            self.last_active_world = None
        if hasattr(self, 'last_worlds_refresh'):
            self.last_worlds_refresh = datetime.now()

    def _check_backup_usage(self, force: bool = False):
        """Warn user if backup directory exceeds threshold."""
        total_size = self.backup_manager.get_total_backup_size()
        limit = self.backup_limit_bytes

        if total_size > limit:
            if self._enforce_backup_limit(total_size, limit):
                total_size = self.backup_manager.get_total_backup_size()

        if total_size >= limit:
            if force or not self.backup_warning_shown:
                self.backup_warning_shown = True
                total_gb = total_size / (1024 ** 3)
                limit_gb = limit / (1024 ** 3)
                QMessageBox.warning(
                    self,
                    "Backup folder is large",
                    "The backups directory currently uses "
                    f"{total_gb:.1f} GB (limit {limit_gb:.1f} GB).\n\n"
                    "Consider deleting older backups or raising the limit in Preferences."
                )
        else:
            self.backup_warning_shown = False

    def _enforce_backup_limit(self, total_size: int, limit: int) -> bool:
        """Delete oldest backups while keeping at least N per world."""
        backups = self.backup_manager.get_backups()
        if not backups:
            return False

        def resolve_world_name(backup_entry: dict) -> str:
            metadata = backup_entry['metadata']
            world_name = metadata.get('world_name')
            if world_name:
                return world_name
            return backup_entry['backup_dir'].name.split('_')[0]

        world_counts = Counter()
        for backup in backups:
            world_counts[resolve_world_name(backup)] += 1

        deletions = []
        for backup in sorted(backups, key=lambda b: b['date']):  # oldest first
            world_name = resolve_world_name(backup)
            if world_counts[world_name] <= self.min_backups_per_world:
                continue

            self.backup_manager.delete_backup(backup['backup_dir'])
            world_counts[world_name] -= 1
            total_size -= backup['size']
            deletions.append(backup)

            if total_size <= limit:
                break

        if deletions:
            freed_mb = sum(b['size'] for b in deletions) / (1024 ** 2)
            QMessageBox.information(
                self,
                "Old backups removed",
                "To stay under the configured limit, the app removed "
                f"{len(deletions)} older backups (freed {freed_mb:.1f} MB).\n"
                f"At least {self.min_backups_per_world} backups per world were kept."
            )
            if self.selected_world:
                self._load_backups(self.selected_world['name'])
            return True

        return False

    # ------------------------------------------------------------------
    # Cloud sync (R2 / S3-compatible)
    # ------------------------------------------------------------------

    def _update_cloud_status(self, text: str, state: str):
        """Update the toolbar cloud label. state: off | busy | ok | error."""
        styles = {
            "off": "color: #636e72; padding: 4px 10px; background: #dfe6e9; "
                   "border-radius: 12px; font-weight: bold;",
            "busy": "color: #8a6d3b; padding: 4px 10px; background: #fcf3dc; "
                    "border-radius: 12px; font-weight: bold;",
            "ok": "color: #0b8f5d; padding: 4px 10px; background: #d4edda; "
                  "border-radius: 12px; font-weight: bold;",
            "error": "color: #b02a37; padding: 4px 10px; background: #f8d7da; "
                     "border-radius: 12px; font-weight: bold;",
        }
        self.cloud_status_label.setText(text)
        self.cloud_status_label.setStyleSheet(styles.get(state, styles["off"]))

    def _cloud_summary_text(self) -> str:
        total_mb = sum(b["size"] for b in self._cloud_backups) / (1024 ** 2)
        return f"Cloud: ✓ synced ({total_mb:.0f} MB / {self.cloud_limit_gb * 1024:.0f} MB)"

    def _start_cloud_worker(self, op: str, payload: dict) -> bool:
        """Start a cloud worker if none is running and cloud is configured."""
        if not self.cloud.is_configured():
            return False
        if self.cloud_worker is not None and self.cloud_worker.isRunning():
            return False
        if op == "upload_chain":
            payload["pending"] = list(self._pending_uploads)
            self._pending_uploads = []
        busy_text = "Cloud: uploading…" if op == "upload_chain" else "Cloud: syncing…"
        self._update_cloud_status(busy_text, "busy")
        self.cloud_worker = CloudWorker(
            op, self.cloud.get_config(), payload, self._cloud_generation)
        self.cloud_worker.result.connect(self._on_cloud_result)
        self.cloud_worker.finished.connect(self._on_cloud_worker_finished)
        self.cloud_worker.start()
        return True

    def _queue_cloud_upload(self, backup_dir):
        """Queue a fresh backup for upload. No-op when cloud is disabled."""
        if not self.cloud.is_configured():
            return
        if backup_dir not in self._pending_uploads:
            self._pending_uploads.append(backup_dir)
        # If a worker is running it will drain the queue on its next cycle
        # (see _on_cloud_worker_finished).
        self._start_cloud_worker("upload_chain", {})

    def _queue_missing_local_backups(self):
        """Backfill: queue local backups that have no cloud counterpart.

        Called after a fresh cloud listing. Backups created before cloud
        sync was enabled (or on another machine) would otherwise never
        upload — only newly created backups go through _queue_cloud_upload.
        The upload chain's enforce_limit keeps the bucket within the
        configured cap, so a large backlog simply fills up to the limit.
        """
        if not self.cloud.is_configured() or not self._cloud_list_loaded:
            return
        cloud_folders = {b["folder"] for b in self._cloud_backups}
        queued = 0
        for backup in self.backup_manager.get_backups():  # newest first
            if backup["backup_dir"].name not in cloud_folders:
                self._queue_cloud_upload(backup["backup_dir"])
                queued += 1
        if queued:
            print(f"Cloud backfill: queued {queued} local backup(s) "
                  "missing from the cloud")

    def _refresh_cloud_state(self):
        """Async refresh of cloud backups (throttled). Drains pending uploads first."""
        if not self.cloud.is_configured():
            return
        now = datetime.now()
        if (now - self._last_cloud_refresh).total_seconds() < 30:
            return
        self._last_cloud_refresh = now
        if self._pending_uploads:
            self._start_cloud_worker("upload_chain", {})
        else:
            self._start_cloud_worker("list", {})

    def _on_cloud_result(self, result: dict):
        if result.get("generation") != self._cloud_generation:
            return  # settings changed mid-flight — drop stale result
        op = result["op"]

        if not result["ok"]:
            self._cloud_last_ok = False
            # Failed uploads stay queued; they are retried on the next
            # backup, refresh or world selection.
            if op == "upload_chain":
                for path in result.get("failed_dirs", []):
                    dir_path = Path(path)
                    if dir_path not in self._pending_uploads:
                        self._pending_uploads.append(dir_path)
            message = result.get("message") or "Unknown cloud error"
            self.cloud_status_label.setToolTip(message)
            self._update_cloud_status("Cloud: error", "error")
            if self.tray_icon:
                self.tray_icon.showMessage(
                    "Cloud sync error", message, QSystemTrayIcon.Critical, 4000)
            return

        self._cloud_last_ok = True
        self.cloud_status_label.setToolTip("Cloud sync settings: Settings → Preferences")

        if result.get("cloud_backups") is not None:
            self._cloud_backups = result["cloud_backups"]
            self._cloud_list_loaded = True
            # Sync local backups that predate cloud sync (or were made on
            # another machine) — they never went through _queue_cloud_upload.
            self._queue_missing_local_backups()

        if result.get("deleted"):
            freed_mb = sum(b["size"] for b in result["deleted"]) / (1024 ** 2)
            QMessageBox.information(
                self,
                "Old cloud backups removed",
                "To stay under the configured cloud limit, the app removed "
                f"{len(result['deleted'])} older cloud backup(s) "
                f"(freed {freed_mb:.0f} MB).\n"
                f"At least {self.cloud_min_backups_per_world} cloud backups "
                "per world were kept."
            )

        if op == "download":
            temp_dir = Path(result["temp_dir"])
            # Keep the downloaded backup as a local copy. Without this the
            # restore only leaves the extracted world — the backup itself
            # stays "cloud only" in the UI even though it was downloaded.
            local_dir = None
            if temp_dir.exists():
                local_dir = self.backup_manager.backups_dir / temp_dir.name
                local_dir.mkdir(parents=True, exist_ok=True)
                for f in temp_dir.iterdir():
                    if f.is_file():
                        shutil.copy2(f, local_dir / f.name)
            zip_path = (local_dir / "save.zip") if local_dir \
                else Path(result["download_path"])
            self._restore_from_path(zip_path, self._download_restore_world)
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            self._update_cloud_status(self._cloud_summary_text(), "ok")
        elif op == "delete":
            removed = result.get("removed")
            if removed:
                self._cloud_backups = [
                    b for b in self._cloud_backups if b.get("folder") != removed]
            self._update_cloud_status(self._cloud_summary_text(), "ok")
        else:  # upload_chain, list
            self._update_cloud_status(self._cloud_summary_text(), "ok")

        if self.selected_world:
            self._load_backups(self.selected_world["name"])
        else:
            self._load_worlds()  # may surface newly listed cloud-only worlds
        self._update_toolbar_state()

    def _on_cloud_worker_finished(self):
        # Only the current worker's finished signal may clear it. A stale
        # finished from a replaced worker (its result was processed after
        # a fresh worker started, e.g. right after saving Preferences)
        # would otherwise drop the live worker's last Python reference
        # while its thread still runs — the object then gets finalized
        # from inside its own run(), and Qt aborts the process with
        # "QThread: Destroyed while thread is still running".
        if self.sender() is not self.cloud_worker:
            return
        self.cloud_worker = None
        # Drain backups created while the previous upload was in flight.
        # Only retry automatically after a successful batch, otherwise a
        # broken endpoint would cause an endless retry loop.
        if (self._pending_uploads and self.cloud.is_configured()
                and self._cloud_last_ok):
            self._start_cloud_worker("upload_chain", {})

    def _merge_backups(self, local: list[dict], cloud: list[dict]) -> list[dict]:
        """Merge local and cloud backups by folder name.

        Local entries that also exist in the cloud gain a 'cloud' flag;
        cloud-only entries get synthesized dicts with path=None so the
        rest of the UI treats them uniformly.
        """
        by_folder = {}
        for entry in local:
            by_folder[entry["backup_dir"].name] = entry
        for entry in cloud:
            folder = entry["folder"]
            if folder in by_folder:
                by_folder[folder]["cloud"] = True
            else:
                by_folder[folder] = {
                    "path": None,
                    "backup_dir": None,
                    "metadata": entry["metadata"],
                    "size": entry["size"],
                    "date": entry["date"],
                    "cloud": True,
                    "folder": folder,
                    "world_name": entry["world_name"],
                    "keys": entry["keys"],
                }
        merged = list(by_folder.values())
        merged.sort(key=lambda b: b["date"], reverse=True)
        return merged

    def _load_stylesheet(self):
        """Load and apply custom stylesheet."""
        style_file = Path(__file__).parent / "style.qss"
        if style_file.exists():
            with open(style_file, 'r') as f:
                self.setStyleSheet(f.read())

    def _create_ui(self):
        """Create the user interface."""
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(16)

        # Main content splitter
        splitter = QSplitter(Qt.Horizontal)

        # Left panel: worlds list
        self.worlds_panel = WorldsPanel()
        self.worlds_panel.world_selected.connect(self._on_world_selected)
        self.worlds_panel.refresh_requested.connect(self._load_worlds)
        splitter.addWidget(self.worlds_panel)

        # Right panel: backups + autosave controls
        right_widget = QWidget()
        right_panel = QVBoxLayout(right_widget)
        right_panel.setContentsMargins(0, 0, 0, 0)
        right_panel.setSpacing(12)

        self.backups_panel = BackupsPanel()
        self.backups_panel.backup_selected.connect(self._on_backup_selected)
        self.backups_panel.create_backup_clicked.connect(self._create_backup)
        self.backups_panel.restore_backup_clicked.connect(self._restore_backup)
        self.backups_panel.delete_backup_clicked.connect(self._delete_backup)
        right_panel.addWidget(self.backups_panel)

        splitter.addWidget(right_widget)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)

        main_layout.addWidget(splitter)

    def _setup_tray_icon(self):
        """Set up system tray icon."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            print("System tray not available")
            return

        # Create tray icon
        self.tray_icon = QSystemTrayIcon(self)

        # Try to use a built-in icon or create a simple one
        # Using application icon or a default one
        icon = QIcon.fromTheme("document-save", QIcon.fromTheme("application-x-executable"))
        self.tray_icon.setIcon(icon)

        # Create tray menu
        tray_menu = QMenu()

        show_action = QAction("Show", self)
        show_action.triggered.connect(self.show)
        tray_menu.addAction(show_action)

        hide_action = QAction("Hide window (keep running)", self)
        hide_action.triggered.connect(self.hide)
        tray_menu.addAction(hide_action)

        tray_menu.addSeparator()

        quit_action = QAction("Quit app", self)
        quit_action.triggered.connect(self._quit_application)
        tray_menu.addAction(quit_action)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.setToolTip("ZomboidVault (window hides here when closed)")
        self.tray_icon.activated.connect(self._tray_icon_activated)

        self.tray_icon.show()

        # Show notification
        self.tray_icon.showMessage(
            "ZomboidVault",
            "The app keeps running in the background",
            QSystemTrayIcon.Information,
            2000
        )

    def _tray_icon_activated(self, reason):
        """Handle tray icon click."""
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            # Single click - toggle visibility
            if self.isVisible():
                self.hide()
            else:
                self.show()
                self.activateWindow()

    def _quit_application(self):
        """Quit the application completely."""
        if self.cloud_worker and self.cloud_worker.isRunning():
            self.cloud_worker.wait(10000)
        self.tray_icon.hide()
        QApplication.quit()

    def closeEvent(self, event):
        """Override close event to minimize to tray instead of closing."""
        if self.minimize_to_tray and self.tray_icon and self.tray_icon.isVisible():
            event.ignore()
            self.hide()
            self.tray_icon.showMessage(
                "ZomboidVault",
                "The app keeps running in the background.\nUse 'Quit' in the menu to exit.",
                QSystemTrayIcon.Information,
                2000
            )
        else:
            if self.cloud_worker and self.cloud_worker.isRunning():
                self.cloud_worker.wait(10000)
            event.accept()

    def _setup_autosave(self):
        """Set up auto-save timer."""
        self.autosave_timer = QTimer()
        self.autosave_timer.timeout.connect(self._do_autosave)

        # Timer to update countdown display (every second)
        self.countdown_timer = QTimer()
        self.countdown_timer.timeout.connect(self._update_countdown)
        self.countdown_timer.start(1000)  # Update every second

        # Separate timer for game status (less frequent to avoid slowdown)
        self.status_timer = QTimer()
        self.status_timer.timeout.connect(self._update_game_status)
        self.status_timer.start(3000)  # Update every 3 seconds

        # Cache for worlds list
        self.cached_worlds = []
        self.last_worlds_refresh = datetime.now()
        self.last_active_world = None  # Track active world changes

        # Get interval from settings
        interval_minutes = self.settings.value("autosave_interval", 10, int)
        self.autosave_interval_ms = interval_minutes * 60 * 1000
        self.autosave_start_time = datetime.now()
        self.autosave_timer.start(self.autosave_interval_ms)  # Convert to milliseconds

        print(f"Auto-save enabled: every {interval_minutes} minutes")
        print(
            "First auto-save will occur at: "
            f"{(self.autosave_start_time + __import__('datetime').timedelta(milliseconds=self.autosave_interval_ms)).strftime('%H:%M:%S')}"
        )

    def _update_autosave_interval(self, minutes: int):
        """Update auto-save interval."""
        self.settings.setValue("autosave_interval", minutes)
        self.autosave_interval_ms = minutes * 60 * 1000
        self.autosave_start_time = datetime.now()
        self.autosave_timer.start(self.autosave_interval_ms)
        print(f"Auto-save interval updated: {minutes} minutes")
        print(
            "Next auto-save at: "
            f"{(self.autosave_start_time + __import__('datetime').timedelta(milliseconds=self.autosave_interval_ms)).strftime('%H:%M:%S')}"
        )

    def _update_countdown(self):
        """Update countdown display for next auto-save."""
        # Countdown removed from UI - auto-save runs silently in background
        pass

    def _update_game_status(self):
        """Update game status indicator (optimized)."""
        # Refresh worlds list every 10 seconds
        now = datetime.now()
        if (now - self.last_worlds_refresh).total_seconds() > 10:
            self.cached_worlds = self.backup_manager.get_worlds()
            self.last_worlds_refresh = now

        if not self.cached_worlds:
            self.cached_worlds = self.backup_manager.get_worlds()

        # Single optimized call to check active worlds
        active_world_names = self.backup_manager.get_active_worlds(self.cached_worlds)

        # Check if active world changed - auto-select it
        if active_world_names and hasattr(self, 'last_active_world'):
            new_active = list(active_world_names)[0]  # Get first active world
            if new_active != self.last_active_world:
                # Active world changed, auto-select it
                if self.worlds_panel.select_world_by_name(new_active):
                    print(f"Auto-switched to active world: {new_active}")

        # Store current active world
        if active_world_names:
            self.last_active_world = list(active_world_names)[0]
        else:
            self.last_active_world = None

        if self.selected_world:
            self.selected_world['is_active'] = self.selected_world['name'] in active_world_names

        self._set_game_status(active_world_names)

    def _set_game_status(self, active_names: set[str]):
        """Update game status label in toolbar."""
        if active_names:
            preview = ", ".join(list(active_names)[:2])
            if len(active_names) > 2:
                preview += f" +{len(active_names)-2}"
            text = f"Game Active: {preview}"
            style = (
                "color: #0b8f5d; padding: 4px 10px; background: #d4edda; "
                "border-radius: 12px; font-weight: bold;"
            )
        else:
            text = "Game Inactive"
            style = (
                "color: #636e72; padding: 4px 10px; background: #dfe6e9; "
                "border-radius: 12px; font-weight: bold;"
            )

        self.game_status_label.setText(text)
        self.game_status_label.setStyleSheet(style)

    def _test_autosave(self):
        """Manually trigger auto-save for testing."""
        print("\nManual auto-save test triggered")
        self._do_autosave()
        # Reset timer
        self.autosave_start_time = datetime.now()
        self.autosave_timer.start(self.autosave_interval_ms)

    def _do_autosave(self):
        """Perform auto-save for active world."""
        print(f"\nAuto-save triggered at {datetime.now().strftime('%H:%M:%S')}")

        worlds = self.backup_manager.get_worlds()
        print(f"Total worlds found: {len(worlds)}")

        # Use optimized method to get active worlds
        active_world_names = self.backup_manager.get_active_worlds(worlds)
        print(f"Active worlds (game running): {len(active_world_names)}")

        # Get the full world objects for active worlds
        active_worlds = [w for w in worlds if w['name'] in active_world_names]

        if active_worlds:
            for w in active_worlds:
                print(f"  - Active: {w['name']} ({w['gamemode']})")

            saved_count = 0
            for world in active_worlds:
                try:
                    zip_path = self.backup_manager.create_backup(
                        world['path'],
                        description="Auto-save"
                    )
                    self._queue_cloud_upload(zip_path.parent)
                    print(f"Auto-save created for: {world['name']}")
                    saved_count += 1

                    # Refresh backups if this world is selected
                    if self.selected_world and self.selected_world['name'] == world['name']:
                        self._load_backups(world['name'])

                except Exception as e:
                    print(f"Auto-save failed: {e}")
                    if hasattr(self, 'tray_icon') and self.tray_icon:
                        self.tray_icon.showMessage(
                            "Auto-save error",
                            f"Failed to back up {world['name']}",
                            QSystemTrayIcon.Critical,
                            3000
                        )

            # Show success notification
            if saved_count > 0 and hasattr(self, 'tray_icon') and self.tray_icon:
                world_names = ", ".join([w['name'] for w in active_worlds[:2]])
                if len(active_worlds) > 2:
                    world_names += f" +{len(active_worlds)-2}"
                self.tray_icon.showMessage(
                    "Auto-save complete",
                    f"Backups created for: {world_names}",
                    QSystemTrayIcon.Information,
                    2000
                )

            if saved_count > 0:
                self._check_backup_usage()

            # Reset timer
            self.autosave_start_time = datetime.now()
        else:
            print("No active worlds detected - auto-save skipped")
            print("Tip: Auto-save only runs when Project Zomboid is running with a loaded world")
            # Reset timer anyway
            self.autosave_start_time = datetime.now()

    def _load_worlds(self):
        """Load and display all worlds (local + cloud-only)."""
        worlds = self.backup_manager.get_worlds()

        # Synthesize worlds that only exist in the cloud (e.g. saves made
        # on another device) so they can be restored from this one.
        local_names = {w['name'] for w in worlds}
        for backup in self._cloud_backups:
            name = backup['world_name']
            if name in local_names:
                continue
            local_names.add(name)
            gamemode = backup['metadata'].get('gamemode', 'Sandbox')
            worlds.append({
                'name': name,
                'path': self.backup_manager.saves_dir / gamemode / name,
                'gamemode': gamemode,
                'is_active': False,
                'last_modified': backup['date'],
                'cloud_only': True,
            })

        if not worlds:
            # On first start the cloud listing may still be in flight —
            # only warn once it has been loaded (or sync is disabled).
            if not self.cloud.is_configured() or self._cloud_list_loaded:
                self.worlds_panel.clear()
                self.backups_panel.clear_backups("No backups to display")
                QMessageBox.warning(
                    self,
                    "No Worlds Found",
                    "No Project Zomboid worlds found. Play the game to create a world first!"
                )
            return

        # Get active worlds
        active_world_names = self.backup_manager.get_active_worlds(worlds)

        self.worlds_panel.set_worlds(worlds, active_world_names)

        print(f"Loaded {len(worlds)} worlds")

        # Auto-select the active world, or the first world if none active
        if worlds:
            if active_world_names:
                # Select the first active world available
                active_world = next((w['name'] for w in worlds if w['name'] in active_world_names), None)
                if active_world and self.worlds_panel.select_world_by_name(active_world):
                    print(f"Auto-selected active world: {active_world}")
                else:
                    self.worlds_panel.select_first()
            else:
                # No active world, select the most recently modified world
                latest_world = max(worlds, key=lambda w: w.get('last_modified'), default=None)
                if latest_world and self.worlds_panel.select_world_by_name(latest_world['name']):
                    print(f"Auto-selected most recent world: {latest_world['name']}")
                else:
                    self.worlds_panel.select_first()

        self._check_backup_usage()

    def _on_world_selected(self, world):
        """Handle world selection change."""
        self.selected_world = world
        has_world = world is not None
        self.backups_panel.set_world_available(has_world)

        if has_world:
            self._load_backups(world['name'])
            self._refresh_cloud_state()
        else:
            self.backups_panel.clear_backups("Select a world to view backups")
            self.worlds_panel.update_backup_size(None)

        self._update_toolbar_state()

    def _load_backups(self, world_name: str):
        """Load backups for a world (local + cached cloud state)."""
        backups = self.backup_manager.get_backups(world_name)
        cloud = [b for b in self._cloud_backups if b["world_name"] == world_name]
        merged = self._merge_backups(backups, cloud)
        self.backups_panel.set_backups(merged)

        total_size = sum(b['size'] for b in merged)
        self.worlds_panel.update_backup_size(total_size if merged else 0)

        if backups or cloud:
            print(f"Loaded {len(merged)} backups for {world_name}")

    def _on_backup_selected(self, backup):
        """Track backup selection from the backups panel."""
        self.selected_backup = backup
        self._update_toolbar_state()

    def _create_backup(self):
        """Create a backup for selected world."""
        if not self.selected_world:
            return

        description, ok = QInputDialog.getText(
            self,
            "Create Backup",
            "Enter backup description:",
            text="Manual backup"
        )

        if not ok:
            return

        try:
            zip_path = self.backup_manager.create_backup(
                self.selected_world['path'],
                description
            )
            self._queue_cloud_upload(zip_path.parent)

            QMessageBox.information(self, "Success", "Backup created successfully!")

            # Refresh backups list
            self._load_backups(self.selected_world['name'])
            self._check_backup_usage()

        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to create backup:\n{e}")

    def _restore_backup(self):
        """Restore selected backup."""
        if not self.selected_backup or not self.selected_world:
            return

        # Check if world is active
        if self.selected_world['is_active']:
            QMessageBox.warning(
                self,
                "World Active",
                "Cannot restore backup while the world is active.\nPlease close the game first!"
            )
            return

        # Confirm
        reply = QMessageBox.question(
            self,
            "Confirm Restore",
            "Are you sure you want to restore this backup?\n\n"
            "This will OVERWRITE your current world!",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )

        if reply != QMessageBox.Yes:
            return

        if self.selected_backup.get("cloud") and not self.selected_backup.get("backup_dir"):
            # Cloud-only backup: download it first, then restore.
            self._download_restore_world = self.selected_world
            self.restore_action.setEnabled(False)
            self._start_cloud_worker("download", {"entry": self.selected_backup})
            return

        self._restore_from_path(self.selected_backup['path'], self.selected_world)

    def _restore_from_path(self, backup_path: Path, world: dict):
        """Restore a local backup zip into the given world."""
        try:
            self.backup_manager.restore_backup(backup_path, world['path'])
            QMessageBox.information(self, "Success", "Backup restored successfully!")
            # The restored world now exists locally (may have been cloud-only)
            self._load_worlds()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to restore backup:\n{e}")

    def _delete_backup(self):
        """Delete selected backup."""
        if not self.selected_backup:
            return

        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            "Are you sure you want to delete this backup?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )

        if reply != QMessageBox.Yes:
            return

        try:
            # Local copy (if any)
            if self.selected_backup.get('backup_dir'):
                self.backup_manager.delete_backup(self.selected_backup['backup_dir'])

            # Cloud copy (if present) — deleted asynchronously
            folder = (self.selected_backup.get('folder')
                      or self.selected_backup['backup_dir'].name)
            cloud_copy_exists = (
                self.selected_backup.get('cloud')
                or any(b.get('folder') == folder for b in self._cloud_backups)
            )
            if cloud_copy_exists and self.selected_world:
                self._start_cloud_worker("delete", {
                    "entry": {
                        "world_name": self.selected_world["name"],
                        "folder": folder,
                    }
                })

            QMessageBox.information(self, "Success", "Backup deleted successfully!")

            # Refresh backups list
            if self.selected_world:
                self._load_backups(self.selected_world['name'])
            self._check_backup_usage()

        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to delete backup:\n{e}")


class SettingsDialog(QDialog):
    """Simple dialog to configure paths, storage and cloud sync preferences."""

    def __init__(
        self,
        current_path: Path,
        default_path: Path,
        using_custom: bool,
        minimize_to_tray: bool,
        backup_limit_gb: float,
        min_backups_per_world: int,
        autosave_interval: int,
        cloud_config: Optional[dict] = None,
        parent=None,
    ):
        super().__init__(parent)

        self.setWindowTitle("Preferences")
        self._test_worker = None
        cloud_config = cloud_config or {}
        self.default_path = default_path
        self._last_custom_path = str(current_path) if using_custom else ""

        layout = QVBoxLayout(self)

        # The settings content lives in a scroll area so the dialog fits on
        # short screens (the cloud section pushed it past ~680 px).
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setStyleSheet("background-color: white;")

        content = QWidget()
        content.setStyleSheet("background-color: white;")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(4, 0, 8, 0)

        info_label = QLabel(
            "Choose which Zomboid folder the app should use.\n"
            "Stick with the auto-detected path if you are unsure."
        )
        info_label.setWordWrap(True)
        content_layout.addWidget(info_label)

        form_layout = QFormLayout()

        self.default_checkbox = QCheckBox("Use the auto-detected path")
        self.default_checkbox.setChecked(not using_custom)
        self.default_checkbox.toggled.connect(self._toggle_custom_path)
        form_layout.addRow("Mode:", self.default_checkbox)

        path_row = QHBoxLayout()
        self.path_edit = QLineEdit(str(current_path))
        self.path_edit.setPlaceholderText("/path/to/Zomboid")
        browse_btn = QPushButton("Browse")
        browse_btn.clicked.connect(self._browse_path)
        path_row.addWidget(self.path_edit)
        path_row.addWidget(browse_btn)
        form_layout.addRow("Zomboid folder:", path_row)

        self.tray_checkbox = QCheckBox("Keep app in system tray when closing the window")
        self.tray_checkbox.setChecked(minimize_to_tray)
        form_layout.addRow("Tray behavior:", self.tray_checkbox)

        self.autosave_spin = QSpinBox()
        self.autosave_spin.setRange(1, 120)
        self.autosave_spin.setSuffix(" min")
        self.autosave_spin.setValue(autosave_interval)
        form_layout.addRow("Auto-save interval:", self.autosave_spin)

        self.limit_spin = QDoubleSpinBox()
        self.limit_spin.setRange(0.5, 1000.0)
        self.limit_spin.setSuffix(" GB")
        self.limit_spin.setSingleStep(0.5)
        self.limit_spin.setValue(backup_limit_gb)
        form_layout.addRow("Max backup size:", self.limit_spin)

        self.min_per_world_spin = QSpinBox()
        self.min_per_world_spin.setRange(1, 20)
        self.min_per_world_spin.setValue(min_backups_per_world)
        form_layout.addRow("Keep at least per world:", self.min_per_world_spin)

        content_layout.addLayout(form_layout)

        # --- Cloud backup settings (Cloudflare R2 / S3-compatible) ---
        cloud_group = QGroupBox("Cloud backup (Cloudflare R2)")
        cloud_form = QFormLayout(cloud_group)

        self.cloud_enabled_check = QCheckBox("Enable cloud sync")
        self.cloud_enabled_check.setChecked(bool(cloud_config.get("cloud_enabled")))
        self.cloud_enabled_check.toggled.connect(self._set_cloud_fields_enabled)
        cloud_form.addRow("", self.cloud_enabled_check)

        self.cloud_endpoint_edit = QLineEdit(str(cloud_config.get("cloud_endpoint", "")))
        self.cloud_endpoint_edit.setPlaceholderText("https://<ACCOUNT_ID>.r2.cloudflarestorage.com")
        cloud_form.addRow("Endpoint:", self.cloud_endpoint_edit)

        self.cloud_bucket_edit = QLineEdit(str(cloud_config.get("cloud_bucket", "")))
        self.cloud_bucket_edit.setPlaceholderText("my-bucket")
        cloud_form.addRow("Bucket:", self.cloud_bucket_edit)

        self.cloud_region_edit = QLineEdit(str(cloud_config.get("cloud_region", "auto")))
        self.cloud_region_edit.setPlaceholderText("auto")
        cloud_form.addRow("Region:", self.cloud_region_edit)

        self.cloud_access_key_edit = QLineEdit(str(cloud_config.get("cloud_access_key", "")))
        cloud_form.addRow("Access Key ID:", self.cloud_access_key_edit)

        self.cloud_secret_edit = QLineEdit(str(cloud_config.get("cloud_secret", "")))
        self.cloud_secret_edit.setEchoMode(QLineEdit.Password)
        cloud_form.addRow("Secret Access Key:", self.cloud_secret_edit)

        # Stored as GB internally; the UI works in MB.
        self.cloud_limit_spin = QDoubleSpinBox()
        self.cloud_limit_spin.setRange(512.0, 1024000.0)   # 0.5 GB – 1000 GB
        self.cloud_limit_spin.setSuffix(" MB")
        self.cloud_limit_spin.setSingleStep(128.0)
        self.cloud_limit_spin.setValue(
            float(cloud_config.get("cloud_limit_gb", 1.0)) * 1024)
        cloud_form.addRow("Max cloud size:", self.cloud_limit_spin)

        self.cloud_min_spin = QSpinBox()
        self.cloud_min_spin.setRange(1, 20)
        self.cloud_min_spin.setValue(int(cloud_config.get("cloud_min_backups_per_world", 3)))
        cloud_form.addRow("Keep at least per world:", self.cloud_min_spin)

        self.test_button = QPushButton("Test connection")
        self.test_button.clicked.connect(self._test_cloud_connection)
        cloud_form.addRow("", self.test_button)

        note_label = QLabel(
            "Cloud backups are stored under the 'zomboidvault/' prefix in your bucket.\n"
            "Credentials are stored in plaintext in your system settings."
        )
        note_label.setWordWrap(True)
        note_label.setStyleSheet("color: #636e72; font-size: 11px;")
        cloud_form.addRow("", note_label)

        content_layout.addWidget(cloud_group)

        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

        self._toggle_custom_path(self.default_checkbox.isChecked())
        self._set_cloud_fields_enabled(self.cloud_enabled_check.isChecked())

        # Clamp the initial height to the screen so the dialog is never
        # taller than the display; the scroll area covers the rest.
        screen = self.screen()
        available = screen.availableGeometry() if screen is not None else None
        height = 680
        if available is not None:
            height = min(height, max(400, available.height() - 80))
        self.resize(620, height)

    def _set_cloud_fields_enabled(self, enabled: bool):
        for widget in (
            self.cloud_endpoint_edit, self.cloud_bucket_edit, self.cloud_region_edit,
            self.cloud_access_key_edit, self.cloud_secret_edit,
            self.cloud_limit_spin, self.cloud_min_spin,
        ):
            widget.setEnabled(enabled)

    def _test_cloud_connection(self):
        """Test the configured endpoint/credentials without leaving the dialog."""
        config = self.get_cloud_config()
        if not (config["cloud_endpoint"] and config["cloud_bucket"]
                and config["cloud_access_key"] and config["cloud_secret"]):
            QMessageBox.warning(
                self, "Missing settings",
                "Fill in endpoint, bucket and credentials first.")
            return
        self.test_button.setEnabled(False)
        self.test_button.setText("Testing…")
        self._test_worker = CloudWorker("test", config, {}, 0)
        self._test_worker.result.connect(self._on_test_result)
        self._test_worker.start()

    def _on_test_result(self, result: dict):
        self.test_button.setEnabled(True)
        self.test_button.setText("Test connection")
        if result["ok"]:
            QMessageBox.information(self, "Connection OK", result["message"])
        else:
            QMessageBox.critical(self, "Connection failed", result["message"])

    def _release_test_worker(self, timeout: int = 15000):
        """Stop and drop the connection-test worker.

        Must run on every exit path: accept() does not emit closeEvent(),
        so waiting in closeEvent alone leaves the worker thread running
        while the dialog (and its QThread) is garbage-collected — which
        crashes the whole app.
        """
        if self._test_worker is not None:
            if self._test_worker.isRunning():
                self._test_worker.wait(timeout)
            self._test_worker = None

    def closeEvent(self, event):
        self._release_test_worker()
        super().closeEvent(event)

    def _toggle_custom_path(self, use_default: bool):
        self.path_edit.setEnabled(not use_default)

        # When switching back to default, keep the last custom value in memory
        if use_default:
            if not self._last_custom_path:
                self._last_custom_path = self.path_edit.text().strip()
            self.path_edit.setText(str(self.default_path))
        else:
            self.path_edit.setText(self._last_custom_path or str(self.default_path))

    def _browse_path(self):
        directory = QFileDialog.getExistingDirectory(self, "Select the Zomboid folder", self.path_edit.text())
        if directory:
            self.path_edit.setText(directory)
            self._last_custom_path = directory

    def get_selected_path(self) -> Optional[Path]:
        if self.default_checkbox.isChecked():
            return None
        return Path(self.path_edit.text().strip()).expanduser()

    def should_minimize_to_tray(self) -> bool:
        return self.tray_checkbox.isChecked()

    def get_backup_limit_gb(self) -> float:
        return float(self.limit_spin.value())

    def get_min_backups_per_world(self) -> int:
        return int(self.min_per_world_spin.value())

    def get_autosave_interval(self) -> int:
        return int(self.autosave_spin.value())

    def get_cloud_config(self) -> dict:
        return {
            "cloud_enabled": self.cloud_enabled_check.isChecked(),
            "cloud_endpoint": self.cloud_endpoint_edit.text().strip(),
            "cloud_bucket": self.cloud_bucket_edit.text().strip(),
            "cloud_region": self.cloud_region_edit.text().strip() or "auto",
            "cloud_access_key": self.cloud_access_key_edit.text().strip(),
            "cloud_secret": self.cloud_secret_edit.text(),
            "cloud_limit_gb": float(self.cloud_limit_spin.value()) / 1024,
            "cloud_min_backups_per_world": int(self.cloud_min_spin.value()),
        }

    def accept(self):
        self._release_test_worker()
        if not self.default_checkbox.isChecked():
            path_text = self.path_edit.text().strip()
            if not path_text:
                QMessageBox.warning(self, "Invalid path", "Please provide a valid folder.")
                return

            candidate = Path(path_text).expanduser()
            if not candidate.exists():
                QMessageBox.warning(self, "Folder not found", "This directory does not exist.")
                return

            if not (candidate / "Saves").exists():
                QMessageBox.warning(
                    self,
                    "Missing data",
                    "This directory does not contain a 'Saves' subfolder.\n"
                    "Please double-check the selected location."
                )
                return

            self._last_custom_path = str(candidate)

        super().accept()

def main():
    """Application entry point."""
    app = QApplication(sys.argv)

    app.setApplicationName("ZomboidVault")
    app.setOrganizationName("ZomboidVault")

    window = MainWindow()
    window.show()

    code = app.exec()

    # Backstop for quit paths that don't go through closeEvent (e.g. the
    # OS closing the session). A QThread still running at interpreter
    # shutdown is destroyed by PySide6 without our __del__ ever running,
    # and Qt aborts the process with "QThread: Destroyed while thread is
    # still running". `window` keeps the worker alive, so wait it out.
    if window.cloud_worker and window.cloud_worker.isRunning():
        window.cloud_worker.wait()

    sys.exit(code)


if __name__ == "__main__":
    main()
