# ZomboidVault

<p align="center">
  <img src=".github/assets/backpack_tray_icon.png" alt="ZomboidVault backpack icon" width="128">
</p>

Lightweight PySide6 desktop app to back up Project Zomboid saves. It lists worlds, creates/restores ZIP backups, and runs an optional auto-save timer. The entire app lives in `main.py` + `backup_manager.py` with one dependency (PySide6).

Inspired by [PZSaveManager](https://github.com/Wirmaple73/PZSaveManager).

## Latest Release

**ZomboidVault v1.0.5 is now available.** Windows users can download the ready-to-run executable without installing Python:

[Download ZomboidVault.exe for Windows](https://github.com/indepth666/ZomboidVault/releases/latest/download/ZomboidVault.exe)

See the [latest release notes](https://github.com/indepth666/ZomboidVault/releases/latest) for details.

## Screenshot

![ZomboidVault Main Window](.github/screenshots/main.png)

## Platform Support

**Developed and tested on Linux.** While the application has been designed with cross-platform compatibility in mind using PySide6 and platform-agnostic code (automatic path detection for Windows, macOS, and Linux), it has only been thoroughly tested on Linux systems.

The application *should* work seamlessly on Windows and macOS, as care has been taken to:
- Use `pathlib` for cross-platform path handling
- Implement OS-specific default directory detection
- Support platform-specific file managers and commands

**If you encounter any issues on Windows or macOS, please [open an issue](https://github.com/indepth666/ZomboidVault/issues).**

## Installation

### Linux & macOS

```bash
git clone https://github.com/indepth666/ZomboidVault.git
cd ZomboidVault
pip install -r requirements.txt
python main.py
```

### Windows

Download the latest standalone [ZomboidVault.exe](https://github.com/indepth666/ZomboidVault/releases/latest/download/ZomboidVault.exe) and run it directly. Python is not required.

Alternatively, use the same method as Linux/macOS above.

## Usage

- Left panel: select a world.
- Right panel: view backups, metadata, and auto-save settings.
- Toolbar (or hotkeys) handles refresh, create, restore, delete, and "open folder".

## Preferences

`Settings → Preferences` lets you customize:
- Zomboid data folder location.
- Whether closing the window minimizes to the system tray.
- Whether ZomboidVault launches automatically when you log in.
- Maximum `Backups` folder size (default 5 GB).
- Minimum backups to keep per world during auto-cleanup (default 3).

When the folder exceeds the limit, the app deletes the oldest backups per world without going below the minimum, then notifies you. If space is still tight, a warning prompts you to raise the limit or remove files manually.

## Starting minimized to the tray

Enable **Launch ZomboidVault when I log in** in `Settings → Preferences` to install the appropriate user-level startup entry on Linux, Windows, or macOS. The app starts directly in the system tray instead of opening the main window.

You can also run `python main.py --minimized` manually to get the same minimized behavior.

## Tips

- The header above the world list shows the combined backup size for the selected world.
- Auto-save uses a single `QTimer`; leaving the window open is enough to keep periodic backups running.
- The toolbar’s folder icon opens the backups directory in your file manager for quick inspection.
