# ZomboidVault

Lightweight PySide6 desktop app to back up Project Zomboid saves. It lists worlds, creates/restores ZIP backups, and runs an optional auto-save timer. The entire app lives in `main.py` + `backup_manager.py` with one dependency (PySide6).

Inspired by [PZSaveManager](https://github.com/Wirmaple73/PZSaveManager).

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

For convenience, a standalone `.exe` is available: download `ZomboidVault-Windows.exe` from the [Releases](https://github.com/indepth666/ZomboidVault/releases) page and run it directly.

Alternatively, use the same method as Linux/macOS above.

## Usage

- Left panel: select a world.
- Right panel: view backups, metadata, and auto-save settings.
- Toolbar (or hotkeys) handles refresh, create, restore, delete, and "open folder".

## Preferences

`Settings → Preferences` lets you customize:
- Zomboid data folder location.
- Whether closing the window minimizes to the system tray.
- Maximum `Backups` folder size (default 5 GB).
- Minimum backups to keep per world during auto-cleanup (default 3).
- Cloud backup settings (Cloudflare R2 or any S3-compatible endpoint).

When the folder exceeds the limit, the app deletes the oldest backups per world without going below the minimum, then notifies you. If space is still tight, a warning prompts you to raise the limit or remove files manually.

## Cloud backup (Cloudflare R2)

Every backup (manual and auto-save) is mirrored to an R2 bucket, and local backups that predate cloud sync are backfilled automatically on the first cloud listing. Cloud copies are shown in the backups list with a `(cloud)` tag, restore works from the cloud even when the local copy was deleted, and deleting a backup removes both copies.

### Setup

1. In the [Cloudflare dashboard](https://dash.cloudflare.com), create an R2 bucket.
2. Create an R2 API token scoped with **Object Read & Write** to that bucket (R2 → Account Details → Manage API Tokens). Note the **Access Key ID** and **Secret Access Key** — the secret is only shown once.
3. In ZomboidVault: `Settings → Preferences` → enable **Cloud sync** and fill in:
   - **Endpoint**: `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` (your account ID is in the dashboard; EU jurisdiction buckets use `https://<ACCOUNT_ID>.eu.r2.cloudflarestorage.com`)
   - **Bucket**, **Region** (`auto` for R2), **Access Key ID**, **Secret Access Key**
   - Use **Test connection** to verify before saving.

Any S3-compatible service (MinIO, Backblaze B2, …) works too — just point the endpoint, region and credentials at it.

### Space protection

Cloud storage costs money ($0.015/GB-month on R2 plus per-operation fees), so a runaway auto-save loop must stay bounded:

- **Max cloud size** (default 1024 MB, configured in MB): after every upload batch the app lists the bucket, and if the total under the `zomboidvault/` prefix exceeds the limit it deletes the oldest cloud backups — while always keeping at least **Keep at least per world** (default 3) per world. You are notified when old cloud backups are removed.
- Orphan objects (e.g. a failed upload that only wrote `metadata.json`) are garbage-collected by the same pass.

### Notes & limitations

- **Credentials are stored in plaintext** in your system settings (same mechanism as the rest of the app's preferences). Do not use an API token with broader permissions than this bucket.
- Cloud objects live under the `zomboidvault/<world>/<backup>/` prefix in your bucket, mirroring the local backup folder names 1:1.
- Uploads run in a background thread; if one fails (e.g. offline), the backup stays queued and is retried on the next backup, refresh or world selection.

### Syncing between devices

To restore your saves on a new device: install the app, enable cloud sync with the same bucket and credentials, and wait for the cloud listing. Worlds that only exist in the cloud appear in the world list tagged `[CLOUD ONLY]` — select one and press **Restore** to download the newest backup and reconstruct the world locally (the backup list lets you pick an older point in time). After a restore the world is a normal local world, and any new backups of it are uploaded as usual.

## Tips

- The header above the world list shows the combined backup size for the selected world.
- Auto-save uses a single `QTimer`; leaving the window open is enough to keep periodic backups running.
- The toolbar’s folder icon opens the backups directory in your file manager for quick inspection.
