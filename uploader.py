"""Firebase upload module using REST APIs.

Uses Firebase REST APIs directly instead of firebase-admin SDK to avoid
the grpcio dependency, which cannot be compiled on ARMv6 (Pi Zero W).

Authentication uses a service account JSON key to generate OAuth2 tokens.
"""

import json
import time
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

import config

logger = logging.getLogger(__name__)

_FIRESTORE_URL = "https://firestore.googleapis.com/v1"
_STORAGE_URL = "https://storage.googleapis.com/storage/v1"
_STORAGE_UPLOAD_URL = "https://storage.googleapis.com/upload/storage/v1"
_TOKEN_URL = "https://oauth2.googleapis.com/token"

# OAuth2 scopes. datastore = Firestore; devstorage.read_write = Cloud Storage
# (only used by the optional camera feature, but harmless to request always).
_SCOPES = (
    "https://www.googleapis.com/auth/datastore "
    "https://www.googleapis.com/auth/devstorage.read_write"
)


class Uploader:
    """Upload sensor data to Firebase via REST API."""

    def __init__(self):
        self._project_id = None
        self._service_account = None
        self._access_token = None
        self._token_expiry = 0

    def open(self):
        """Load service account credentials."""
        with open(config.FIREBASE_CRED_PATH) as f:
            self._service_account = json.load(f)

        self._project_id = self._service_account["project_id"]

        # Test authentication
        self._get_token()
        logger.info("Firebase uploader initialized (project: %s)", self._project_id)

    def _get_token(self):
        """Get or refresh OAuth2 access token using service account JWT."""
        if self._access_token and time.time() < self._token_expiry - 60:
            return self._access_token

        import jwt  # PyJWT - lightweight, pure Python

        now = int(time.time())
        payload = {
            "iss": self._service_account["client_email"],
            "scope": _SCOPES,
            "aud": _TOKEN_URL,
            "iat": now,
            "exp": now + 3600,
        }

        signed_jwt = jwt.encode(
            payload,
            self._service_account["private_key"],
            algorithm="RS256",
        )

        resp = requests.post(_TOKEN_URL, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": signed_jwt,
        }, timeout=30)
        resp.raise_for_status()

        token_data = resp.json()
        self._access_token = token_data["access_token"]
        self._token_expiry = now + token_data.get("expires_in", 3600)

        return self._access_token

    def _auth_headers(self):
        """Return Authorization header dict."""
        return {"Authorization": f"Bearer {self._get_token()}"}

    def upload_reading(self, reading):
        """Upload a sensor reading to Firestore.

        Args:
            reading: dict with temperature_c, temperature_f, humidity,
                     pressure_hpa keys.
        Returns:
            bool: True if upload succeeded.
        """
        try:
            ts = datetime.utcnow().isoformat() + "Z"
            doc_data = {
                "fields": {
                    "temperature_c": {"doubleValue": reading["temperature_c"]},
                    "temperature_f": {"doubleValue": reading["temperature_f"]},
                    "humidity": {"doubleValue": reading["humidity"]},
                    "pressure_hpa": {"doubleValue": reading["pressure_hpa"]},
                    "timestamp": {"timestampValue": ts},
                }
            }

            url = (
                f"{_FIRESTORE_URL}/projects/{self._project_id}"
                f"/databases/(default)/documents"
                f"/devices/{config.DEVICE_ID}/readings"
            )
            resp = requests.post(url, json=doc_data,
                                 headers=self._auth_headers(), timeout=30)
            resp.raise_for_status()

            # Update device status
            self._update_status(ts)

            logger.debug("Reading uploaded to Firestore")
            return True
        except Exception:
            logger.exception("Failed to upload reading")
            return False

    def upload_readings_batch(self, rows):
        """Upload multiple buffered readings to Firestore.

        Args:
            rows: list of sqlite3.Row objects from LocalBuffer.get_unsynced().
        Returns:
            list of row IDs that were successfully uploaded.
        """
        synced_ids = []

        for row in rows:
            try:
                doc_data = {
                    "fields": {
                        "temperature_c": {"doubleValue": row["temperature_c"]},
                        "temperature_f": {"doubleValue": row["temperature_f"]},
                        "humidity": {"doubleValue": row["humidity"]},
                        "pressure_hpa": {"doubleValue": row["pressure_hpa"]},
                        "timestamp": {"timestampValue": row["timestamp"]},
                    }
                }

                url = (
                    f"{_FIRESTORE_URL}/projects/{self._project_id}"
                    f"/databases/(default)/documents"
                    f"/devices/{config.DEVICE_ID}/readings"
                )
                resp = requests.post(url, json=doc_data,
                                     headers=self._auth_headers(), timeout=30)
                resp.raise_for_status()
                synced_ids.append(row["id"])
            except Exception:
                logger.exception("Failed to upload row %d", row["id"])
                break  # Stop on first failure to avoid burning data

        if synced_ids:
            ts = datetime.utcnow().isoformat() + "Z"
            self._update_status(ts)
            logger.info("Uploaded %d buffered reading(s)", len(synced_ids))

        return synced_ids

    def _update_status(self, timestamp):
        """Update the device's lastSeen status in Firestore."""
        try:
            patch_data = {
                "fields": {
                    "status": {
                        "mapValue": {
                            "fields": {
                                "lastSeen": {"timestampValue": timestamp},
                            }
                        }
                    }
                }
            }

            url = (
                f"{_FIRESTORE_URL}/projects/{self._project_id}"
                f"/databases/(default)/documents"
                f"/devices/{config.DEVICE_ID}"
                f"?updateMask.fieldPaths=status"
            )
            requests.patch(url, json=patch_data,
                           headers=self._auth_headers(), timeout=15)
        except Exception:
            logger.debug("Failed to update device status")

    def get_device_config(self):
        """Read the device's 'config' map (alert thresholds) from Firestore.

        Returns a plain dict like {"tempHighF": 85.0, ...}, or None if the
        device document or config field does not exist. Raises on network
        errors so the caller can fall back to cached values.
        """
        url = (
            f"{_FIRESTORE_URL}/projects/{self._project_id}"
            f"/databases/(default)/documents"
            f"/devices/{config.DEVICE_ID}"
        )
        resp = requests.get(url, headers=self._auth_headers(), timeout=15)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()

        fields = resp.json().get("fields", {})
        cfg = fields.get("config", {}).get("mapValue", {}).get("fields")
        if not cfg:
            return None

        out = {}
        for key, val in cfg.items():
            # Thresholds arrive as double/integer; the photos toggle as bool.
            if "doubleValue" in val:
                out[key] = float(val["doubleValue"])
            elif "integerValue" in val:
                out[key] = float(val["integerValue"])
            elif "booleanValue" in val:
                out[key] = bool(val["booleanValue"])
        return out or None

    def set_device_config(self, cfg):
        """Seed/patch the device's 'config' map in Firestore.

        Args:
            cfg: dict like {"tempHighF": 85.0, "tempLowF": 40.0,
                            "humidityHigh": 85.0}.
        """
        config_fields = {
            key: {"doubleValue": float(value)} for key, value in cfg.items()
        }
        patch_data = {
            "fields": {
                "config": {"mapValue": {"fields": config_fields}}
            }
        }
        url = (
            f"{_FIRESTORE_URL}/projects/{self._project_id}"
            f"/databases/(default)/documents"
            f"/devices/{config.DEVICE_ID}"
            f"?updateMask.fieldPaths=config"
        )
        resp = requests.patch(url, json=patch_data,
                              headers=self._auth_headers(), timeout=15)
        resp.raise_for_status()

    # --- Camera / photos (optional Blaze feature) -----------------------

    def upload_photo(self, local_path, object_name):
        """Upload a JPEG file to Cloud Storage.

        Args:
            local_path: Path to the local JPEG file.
            object_name: Storage object name, e.g. "photos/<deviceId>/<ts>.jpg".
        Returns:
            bool: True if the upload succeeded.
        """
        try:
            with open(local_path, "rb") as f:
                body = f.read()

            url = (
                f"{_STORAGE_UPLOAD_URL}/b/{config.FIREBASE_STORAGE_BUCKET}/o"
                f"?uploadType=media&name={quote(object_name, safe='')}"
            )
            headers = self._auth_headers()
            headers["Content-Type"] = "image/jpeg"
            resp = requests.post(url, data=body, headers=headers, timeout=60)
            resp.raise_for_status()
            logger.debug("Photo uploaded to Storage: %s", object_name)
            return True
        except Exception:
            logger.exception("Failed to upload photo %s", object_name)
            return False

    def write_photo_metadata(self, meta):
        """Write a photo metadata document to Firestore.

        Args:
            meta: dict with timestamp, path (storage object name), width,
                  height, size_bytes keys.
        Returns:
            bool: True if the document was created.
        """
        try:
            doc_data = {
                "fields": {
                    "timestamp": {"timestampValue": meta["timestamp"]},
                    "path": {"stringValue": meta["path"]},
                    "width": {"integerValue": str(meta["width"])},
                    "height": {"integerValue": str(meta["height"])},
                    "size_bytes": {"integerValue": str(meta["size_bytes"])},
                }
            }
            url = (
                f"{_FIRESTORE_URL}/projects/{self._project_id}"
                f"/databases/(default)/documents"
                f"/devices/{config.DEVICE_ID}/photos"
            )
            resp = requests.post(url, json=doc_data,
                                 headers=self._auth_headers(), timeout=30)
            resp.raise_for_status()
            return True
        except Exception:
            logger.exception("Failed to write photo metadata")
            return False

    def delete_photo_object(self, object_name):
        """Delete a photo object from Cloud Storage.

        Returns:
            bool: True if deleted (or already gone).
        """
        try:
            url = (
                f"{_STORAGE_URL}/b/{config.FIREBASE_STORAGE_BUCKET}/o"
                f"/{quote(object_name, safe='')}"
            )
            resp = requests.delete(url, headers=self._auth_headers(), timeout=30)
            if resp.status_code in (200, 204, 404):
                return True
            resp.raise_for_status()
            return True
        except Exception:
            logger.exception("Failed to delete photo object %s", object_name)
            return False

    def prune_old_photos(self, max_age_hours=24):
        """Delete Storage objects + Firestore docs for photos older than the
        retention window.

        Returns:
            int: Number of photo documents pruned.
        """
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
            url = (
                f"{_FIRESTORE_URL}/projects/{self._project_id}"
                f"/databases/(default)/documents"
                f"/devices/{config.DEVICE_ID}/photos"
            )
            pruned = 0
            page_token = None
            while True:
                params = {"pageSize": 100}
                if page_token:
                    params["pageToken"] = page_token
                resp = requests.get(url, params=params,
                                    headers=self._auth_headers(), timeout=30)
                resp.raise_for_status()
                payload = resp.json()

                for doc in payload.get("documents", []):
                    fields = doc.get("fields", {})
                    ts_str = fields.get("timestamp", {}).get("timestampValue")
                    if not ts_str:
                        continue
                    ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    if ts >= cutoff:
                        continue

                    object_name = fields.get("path", {}).get("stringValue")
                    if object_name:
                        self.delete_photo_object(object_name)

                    # doc["name"] is the full resource path; delete it directly.
                    del_resp = requests.delete(
                        f"{_FIRESTORE_URL}/{doc['name']}",
                        headers=self._auth_headers(), timeout=30,
                    )
                    if del_resp.status_code in (200, 204):
                        pruned += 1

                page_token = payload.get("nextPageToken")
                if not page_token:
                    break

            if pruned:
                logger.info("Pruned %d old photo(s) from Firebase", pruned)
            return pruned
        except Exception:
            logger.exception("Failed to prune old photos")
            return 0
