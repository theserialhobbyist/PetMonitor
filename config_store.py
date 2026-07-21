"""Runtime threshold store with clear source-of-truth precedence.

The alert thresholds (high/low temp, high humidity) can be edited from the
web dashboard. To make that work sanely we define ONE precedence rule:

    Firestore (live)  >  local state cache  >  TOML defaults

- TOML provides the initial/seed values (config.py).
- Firestore is the authoritative runtime source when reachable -- this is
  what the dashboard writes to.
- A small local JSON state file caches the last-known values so the device
  keeps the user's dashboard edits across reboots even when offline.

The user's hand-authored petmonitor.toml is never rewritten (so comments
and formatting are preserved); persistence happens in the state file.

Usage:
    store = ThresholdStore(uploader)   # uploader may be None / offline
    store.refresh()                    # call each loop; cheap, handles errors
    store.temp_high_f, store.temp_low_f, store.humidity_high
"""

import json
import logging
import os
from pathlib import Path

import config

logger = logging.getLogger(__name__)

# Keys as stored in Firestore (camelCase, matching the dashboard) and the
# local state file.
_FS_TEMP_HIGH = "tempHighF"
_FS_TEMP_LOW = "tempLowF"
_FS_HUM_HIGH = "humidityHigh"
_FS_PHOTOS_ENABLED = "photosEnabled"


class ThresholdStore:
    """Holds the effective thresholds, refreshed from Firestore each loop."""

    def __init__(self, uploader=None):
        self._uploader = uploader

        # Start from TOML defaults...
        self.temp_high_f = float(config.TEMP_HIGH_F)
        self.temp_low_f = float(config.TEMP_LOW_F)
        self.humidity_high = float(config.HUMIDITY_HIGH)

        # Runtime soft-toggle for photos (the dashboard can pause uploads to
        # save cellular data). Defaults to True; only meaningful when the
        # camera feature is enabled in TOML (config.CAMERA_ENABLED).
        self.photos_enabled = True

        # ...then overlay the cached state file (last-known dashboard edits).
        self._load_state()

        self._seeded = False  # have we pushed defaults to Firestore yet?

    # --- public API -----------------------------------------------------

    def as_dict(self):
        return {
            _FS_TEMP_HIGH: self.temp_high_f,
            _FS_TEMP_LOW: self.temp_low_f,
            _FS_HUM_HIGH: self.humidity_high,
        }

    def refresh(self):
        """Pull the latest config from Firestore and apply it.

        Safe to call every loop: any network/parse error is swallowed and
        the current (cached/default) values are retained.
        """
        if self._uploader is None:
            return

        try:
            remote = self._uploader.get_device_config()
        except Exception:
            logger.debug("Could not fetch remote config; using cached values")
            return

        if not remote:
            # No config doc yet -> seed Firestore with our current values
            # so the dashboard shows correct starting points.
            self._seed_remote()
            return

        changed = self._apply_remote(remote)
        if changed:
            self._save_state()
            logger.info(
                "Thresholds updated from dashboard: high=%.1fF low=%.1fF hum=%.1f%%",
                self.temp_high_f, self.temp_low_f, self.humidity_high,
            )

    # --- internals ------------------------------------------------------

    def _apply_remote(self, remote):
        """Apply remote values; return True if anything changed."""
        changed = False
        for attr, key in (
            ("temp_high_f", _FS_TEMP_HIGH),
            ("temp_low_f", _FS_TEMP_LOW),
            ("humidity_high", _FS_HUM_HIGH),
        ):
            if key in remote and remote[key] is not None:
                try:
                    val = float(remote[key])
                except (TypeError, ValueError):
                    continue
                if val != getattr(self, attr):
                    setattr(self, attr, val)
                    changed = True

        # Photos toggle (boolean). Absent in Firestore -> leave as-is
        # (defaults to True), so existing deployments keep uploading.
        if _FS_PHOTOS_ENABLED in remote and remote[_FS_PHOTOS_ENABLED] is not None:
            val = bool(remote[_FS_PHOTOS_ENABLED])
            if val != self.photos_enabled:
                self.photos_enabled = val
                changed = True
                logger.info("Photo uploads %s from dashboard",
                            "ENABLED" if val else "PAUSED")
        return changed

    def _seed_remote(self):
        """Push current values up so the dashboard has something to show."""
        if self._seeded or self._uploader is None:
            return
        try:
            self._uploader.set_device_config(self.as_dict())
            self._seeded = True
            logger.info("Seeded dashboard config with current thresholds")
        except Exception:
            logger.debug("Failed to seed remote config (will retry)")

    def _load_state(self):
        path = Path(config.STATE_PATH)
        if not path.is_file():
            return
        try:
            with open(path) as f:
                state = json.load(f)
            t = state.get("thresholds", {})
            self.temp_high_f = float(t.get(_FS_TEMP_HIGH, self.temp_high_f))
            self.temp_low_f = float(t.get(_FS_TEMP_LOW, self.temp_low_f))
            self.humidity_high = float(t.get(_FS_HUM_HIGH, self.humidity_high))
            self.photos_enabled = bool(
                state.get(_FS_PHOTOS_ENABLED, self.photos_enabled)
            )
            logger.info("Loaded cached thresholds from %s", path)
        except Exception:
            logger.warning("Could not read state file %s; using defaults", path)

    def _save_state(self):
        path = Path(config.STATE_PATH)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            with open(tmp, "w") as f:
                json.dump({
                    "thresholds": self.as_dict(),
                    _FS_PHOTOS_ENABLED: self.photos_enabled,
                }, f)
            os.replace(tmp, path)  # atomic
        except Exception:
            logger.warning("Could not write state file %s", path)
