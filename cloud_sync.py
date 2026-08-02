"""
Cloud backup sync for ZomboidVault via Cloudflare R2 (S3-compatible API).

Pure logic, no Qt imports. boto3 is imported lazily so the app still runs
without it installed — cloud features then report a readable error.
Object key layout mirrors the local backups folder 1:1:

    zomboidvault/<world_name>/<world_name>_<YYYY-MM-DD_HH-MM-SS>/save.zip
    zomboidvault/<world_name>/<world_name>_<YYYY-MM-DD_HH-MM-SS>/metadata.json
"""
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Optional

OBJECT_PREFIX = "zomboidvault"
LIST_PAGE_SIZE = 1000
DELETE_BATCH_SIZE = 1000

DEFAULT_CONFIG = {
    "cloud_enabled": False,
    "cloud_endpoint": "",
    "cloud_bucket": "",
    "cloud_region": "auto",
    "cloud_access_key": "",
    "cloud_secret": "",
    "cloud_limit_gb": 1.0,
    "cloud_min_backups_per_world": 3,
}


class CloudSyncError(Exception):
    """User-facing cloud error with a readable message."""


def resolve_world_name(metadata: dict, folder_name: str) -> str:
    """
    Resolve the world name from backup metadata, falling back to the
    backup folder name ({world_name}_{YYYY-MM-DD}_{HH-MM-SS}).

    Mirrors BackupManager.get_backups() world-name resolution.
    """
    world_name = metadata.get('world_name')
    if not world_name:
        parts = folder_name.split('_')
        if len(parts) >= 3:
            timestamp_pattern = parts[-2] + '_' + parts[-1]
            world_name = folder_name.replace('_' + timestamp_pattern, '')
    return world_name or folder_name


def _settings_from_dict(data: dict):
    """Duck-typed QSettings stand-in backed by a plain dict.

    Lets CloudSyncManager be built inside the worker thread from a config
    snapshot, and keeps the manager unit-testable without Qt.
    """

    class _DictSettings:
        def __init__(self, values):
            self._values = values

        def value(self, key, default=None, type=None):
            value = self._values.get(key, default)
            if type is bool:
                return bool(value)
            if type is int:
                return int(value)
            if type is float:
                return float(value)
            return value

        def setValue(self, key, value):
            self._values[key] = value

    return _DictSettings(data)


def _translate_error(exc: Exception) -> CloudSyncError:
    """Convert boto3/botocore errors into user-facing messages."""
    try:
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError:
        return CloudSyncError(str(exc))

    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        messages = {
            "InvalidAccessKeyId": "Invalid credentials — check the Access Key ID.",
            "SignatureDoesNotMatch": "Invalid credentials — check the Secret Access Key.",
            "NoSuchBucket": "Bucket not found — check the bucket name and account endpoint.",
            "AccessDenied": "Permission denied — the API token needs Object Read & Write "
                            "access to this bucket.",
            "PermanentRedirect": "Wrong endpoint or region — check the endpoint URL.",
        }
        if code in messages:
            return CloudSyncError(messages[code])
        return CloudSyncError(f"S3 error: {code or exc}")
    if isinstance(exc, BotoCoreError):
        return CloudSyncError(
            "Network error — could not reach the storage endpoint. Check your connection."
        )
    return CloudSyncError(str(exc))


def _build_client(config: dict):
    """Create a boto3 S3 client for the configured endpoint."""
    try:
        import boto3
        from botocore.config import Config as BotoConfig
    except ImportError:
        raise CloudSyncError(
            "Cloud sync requires boto3. Install it with: pip install boto3"
        )

    session = boto3.session.Session(
        aws_access_key_id=config.get("cloud_access_key", ""),
        aws_secret_access_key=config.get("cloud_secret", ""),
    )
    return session.client(
        "s3",
        endpoint_url=config.get("cloud_endpoint", ""),
        region_name=config.get("cloud_region") or "auto",
        config=BotoConfig(
            signature_version="s3v4",
            connect_timeout=10,
            read_timeout=60,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


class CloudClient:
    """Thin boto3 wrapper for the S3-compatible R2 API."""

    def __init__(self, config: dict):
        self.bucket = config.get("cloud_bucket", "")
        self.s3 = _build_client(config)

    def close(self):
        self.s3.close()

    def list_objects(self, prefix: str = "") -> list[dict]:
        """List all objects under prefix. Returns [{Key, Size, LastModified}]."""
        objects = []
        token = None
        try:
            while True:
                params = {
                    "Bucket": self.bucket,
                    "Prefix": prefix,
                    "MaxKeys": LIST_PAGE_SIZE,
                }
                if token:
                    params["ContinuationToken"] = token
                response = self.s3.list_objects_v2(**params)
                for item in response.get("Contents", []):
                    last_modified = item.get("LastModified")
                    objects.append({
                        "Key": item["Key"],
                        "Size": item["Size"],
                        "LastModified": last_modified.astimezone().replace(tzinfo=None)
                        if last_modified else None,
                    })
                if not response.get("IsTruncated") or not response.get("NextContinuationToken"):
                    break
                token = response["NextContinuationToken"]
        except Exception as exc:
            raise _translate_error(exc)
        return objects

    def upload_file(self, local_path: Path, key: str):
        try:
            self.s3.upload_file(str(local_path), self.bucket, key)
        except Exception as exc:
            raise _translate_error(exc)

    def download_file(self, key: str, local_path: Path):
        try:
            self.s3.download_file(self.bucket, key, str(local_path))
        except Exception as exc:
            raise _translate_error(exc)

    def delete_objects(self, keys: list[str]):
        """Delete objects in batches of DELETE_BATCH_SIZE."""
        try:
            for start in range(0, len(keys), DELETE_BATCH_SIZE):
                batch = [{"Key": k} for k in keys[start:start + DELETE_BATCH_SIZE]]
                self.s3.delete_objects(Bucket=self.bucket, Delete={"Objects": batch})
        except Exception as exc:
            raise _translate_error(exc)

    def get_object_body(self, key: str) -> Optional[bytes]:
        """Return the object body, or None if the object does not exist."""
        try:
            response = self.s3.get_object(Bucket=self.bucket, Key=key)
            return response["Body"].read()
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404"):
                return None
            raise _translate_error(exc)


class CloudSyncManager:
    """High-level cloud operations, configured via duck-typed QSettings."""

    def __init__(self, settings):
        self._settings = settings

    # -- configuration ---------------------------------------------------

    def is_configured(self) -> bool:
        """True when cloud sync is enabled and all connection fields are set."""
        if not self._settings.value("cloud_enabled", False, bool):
            return False
        return all(
            (self._settings.value(key, "", str) or "").strip()
            for key in ("cloud_endpoint", "cloud_bucket", "cloud_access_key", "cloud_secret")
        )

    def get_config(self) -> dict:
        """Snapshot of the current cloud configuration."""
        config = {}
        for key, default in DEFAULT_CONFIG.items():
            if isinstance(default, bool):
                config[key] = bool(self._settings.value(key, default, bool))
            elif isinstance(default, int):
                config[key] = int(self._settings.value(key, default, int))
            elif isinstance(default, float):
                config[key] = float(self._settings.value(key, default, float))
            else:
                config[key] = str(self._settings.value(key, default, str) or default)
        config["cloud_min_backups_per_world"] = max(1, config["cloud_min_backups_per_world"])
        config["cloud_limit_gb"] = max(0.5, config["cloud_limit_gb"])
        return config

    def save_config(self, config: dict):
        for key, value in config.items():
            self._settings.setValue(key, value)

    # -- operations ------------------------------------------------------

    def test_connection(self) -> str:
        """Verify credentials and endpoint. Returns a usage summary string."""
        client = CloudClient(self.get_config())
        try:
            objects = client.list_objects(OBJECT_PREFIX + "/")
            total = sum(o["Size"] for o in objects)
            return f"Connected: {len(objects)} object(s), {total / (1024 ** 3):.2f} GB in bucket"
        finally:
            client.close()

    def _world_name_for(self, backup_dir: Path) -> str:
        metadata = {}
        metadata_file = backup_dir / "metadata.json"
        if metadata_file.exists():
            try:
                metadata = json.loads(metadata_file.read_text())
            except Exception:
                pass
        return resolve_world_name(metadata, backup_dir.name)

    def upload_backup(self, backup_dir: Path):
        """Upload one local backup folder (save.zip + metadata.json)."""
        zip_file = backup_dir / "save.zip"
        if not zip_file.exists():
            raise CloudSyncError(f"Missing save.zip in backup folder: {backup_dir.name}")
        world_name = self._world_name_for(backup_dir)
        prefix = f"{OBJECT_PREFIX}/{world_name}/{backup_dir.name}/"
        client = CloudClient(self.get_config())
        try:
            client.upload_file(zip_file, prefix + "save.zip")
            metadata_file = backup_dir / "metadata.json"
            if metadata_file.exists():
                client.upload_file(metadata_file, prefix + "metadata.json")
        finally:
            client.close()

    def _read_metadata(self, client: CloudClient, key: str) -> dict:
        try:
            body = client.get_object_body(key)
            if body is None:
                return {}
            parsed = json.loads(body)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def _group_objects(self, client: CloudClient, objects: list[dict]) -> tuple[list[dict], list[str]]:
        """Split listed objects into backup entries and orphan keys.

        Returns (entries, orphan_keys). An entry needs a save.zip; groups
        without one (metadata-only leftovers) come back as orphan keys so
        the caller can garbage-collect them.
        """
        groups = {}
        for obj in objects:
            parts = obj["Key"].split("/")
            if len(parts) >= 3:
                groups.setdefault((parts[1], parts[2]), []).append(obj)

        entries = []
        orphan_keys = []
        for (_world, folder), objs in groups.items():
            zip_obj = next((o for o in objs if o["Key"].endswith("/save.zip")), None)
            if zip_obj is None:
                orphan_keys.extend(o["Key"] for o in objs)
                continue

            metadata = {}
            for obj in objs:
                if obj["Key"].endswith("/metadata.json"):
                    metadata = self._read_metadata(client, obj["Key"])
                    break

            date = zip_obj["LastModified"]
            if "created" in metadata:
                try:
                    date = datetime.fromisoformat(metadata["created"])
                except (TypeError, ValueError):
                    pass

            entries.append({
                "folder": folder,
                "world_name": resolve_world_name(metadata, folder),
                "metadata": metadata,
                "size": zip_obj["Size"],
                "date": date,
                "keys": [o["Key"] for o in objs],
                "cloud": True,
            })

        entries.sort(key=lambda e: e["date"], reverse=True)
        return entries, orphan_keys

    def get_cloud_backups(self) -> list[dict]:
        """List all cloud backups.

        Returns entries with {folder, world_name, metadata, size, date, keys, cloud}.
        """
        client = CloudClient(self.get_config())
        try:
            objects = client.list_objects(OBJECT_PREFIX + "/")
            entries, _ = self._group_objects(client, objects)
            return entries
        finally:
            client.close()

    def download_backup(self, entry: dict, dest_dir: Path) -> Path:
        """Download a cloud backup into dest_dir/<folder>/ and return the zip path."""
        folder_dir = dest_dir / entry["folder"]
        folder_dir.mkdir(parents=True, exist_ok=True)
        zip_key = f"{OBJECT_PREFIX}/{entry['world_name']}/{entry['folder']}/save.zip"
        local_zip = folder_dir / "save.zip"
        client = CloudClient(self.get_config())
        try:
            client.download_file(zip_key, local_zip)
            for key in entry.get("keys", []):
                if key.endswith("/metadata.json"):
                    client.download_file(key, folder_dir / "metadata.json")
        finally:
            client.close()
        return local_zip

    def delete_cloud_backup(self, entry: dict):
        """Delete every object of one cloud backup (its folder prefix)."""
        prefix = f"{OBJECT_PREFIX}/{entry['world_name']}/{entry['folder']}/"
        client = CloudClient(self.get_config())
        try:
            keys = [o["Key"] for o in client.list_objects(prefix)]
            if keys:
                client.delete_objects(keys)
        finally:
            client.close()

    def enforce_limit(self, limit_bytes: int, min_per_world: int) -> list[dict]:
        """Delete oldest cloud backups while total storage is over the limit,
        keeping at least min_per_world backups per world. Orphan objects are
        garbage-collected. Returns the list of removed backup entries."""
        client = CloudClient(self.get_config())
        try:
            objects = client.list_objects(OBJECT_PREFIX + "/")
            entries, orphan_keys = self._group_objects(client, objects)

            if orphan_keys:
                client.delete_objects(orphan_keys)

            total = sum(e["size"] for e in entries)
            counts = Counter(e["world_name"] for e in entries)
            deleted = []

            for entry in sorted(entries, key=lambda e: e["date"]):  # oldest first
                if total <= limit_bytes:
                    break
                if counts[entry["world_name"]] <= min_per_world:
                    continue

                keys = [
                    o["Key"] for o in objects
                    if o["Key"].startswith(
                        f"{OBJECT_PREFIX}/{entry['world_name']}/{entry['folder']}/"
                    )
                ]
                client.delete_objects(keys)
                counts[entry["world_name"]] -= 1
                total -= entry["size"]
                deleted.append(entry)

            return deleted
        finally:
            client.close()
