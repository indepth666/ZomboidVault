"""Create and remove the current user's ZomboidVault autostart entry."""

import os
import platform
import plistlib
import sys
from pathlib import Path


APP_ID = "ZomboidVault"


def _launch_arguments() -> list[str]:
    """Return the command used to relaunch this exact installation."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve()), "--minimized"]
    return [
        str(Path(sys.executable).resolve()),
        str((Path(__file__).resolve().parent / "main.py")),
        "--minimized",
    ]


def _entry_path() -> Path:
    system = platform.system()
    if system == "Windows":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise RuntimeError("The Windows APPDATA directory could not be found.")
        return (
            Path(appdata)
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Startup"
            / f"{APP_ID}.cmd"
        )
    if system == "Darwin":
        return Path.home() / "Library" / "LaunchAgents" / "com.zomboidvault.app.plist"

    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return config_home / "autostart" / f"{APP_ID}.desktop"


def is_autostart_enabled() -> bool:
    """Return whether the app's user-level autostart entry exists."""
    return _entry_path().is_file()


def _desktop_quote(argument: str) -> str:
    """Quote one freedesktop Exec argument without invoking a shell."""
    escaped = argument.replace("\\", "\\\\")
    for character in ('"', "`", "$"):
        escaped = escaped.replace(character, f"\\{character}")
    return f'"{escaped}"'


def set_autostart_enabled(enabled: bool) -> None:
    """Install or remove the user-level autostart entry."""
    entry = _entry_path()
    if not enabled:
        entry.unlink(missing_ok=True)
        return

    entry.parent.mkdir(parents=True, exist_ok=True)
    arguments = _launch_arguments()
    system = platform.system()

    if system == "Windows":
        command = " ".join(f'"{arg.replace(chr(34), chr(34) * 2)}"' for arg in arguments)
        entry.write_text(f"@echo off\r\nstart \"\" {command}\r\n", encoding="utf-8")
    elif system == "Darwin":
        payload = {
            "Label": "com.zomboidvault.app",
            "ProgramArguments": arguments,
            "RunAtLoad": True,
        }
        with entry.open("wb") as plist_file:
            plistlib.dump(payload, plist_file)
    else:
        command = " ".join(_desktop_quote(arg) for arg in arguments)
        entry.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_ID}\n"
            f"Comment=Start {APP_ID} in the system tray\n"
            f"Exec={command}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
