"""SQLite local buffer for sensor readings.

Stores readings locally so they survive connectivity gaps.
Tracks sync status per reading for reliable upload.
"""

import os
import sqlite3
import logging
from datetime import datetime

import config

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    temperature_c REAL NOT NULL,
    temperature_f REAL NOT NULL,
    humidity REAL NOT NULL,
    pressure_hpa REAL NOT NULL,
    synced INTEGER NOT NULL DEFAULT 0
);
"""


class LocalBuffer:
    """SQLite-backed local buffer for sensor readings."""

    def __init__(self):
        self._conn = None

    def open(self):
        """Open or create the database."""
        os.makedirs(os.path.dirname(config.DB_PATH), exist_ok=True)
        self._conn = sqlite3.connect(config.DB_PATH)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(_SCHEMA)
        self._conn.commit()
        logger.info("Local buffer opened: %s", config.DB_PATH)

    def close(self):
        """Close the database."""
        if self._conn:
            self._conn.close()
            self._conn = None

    def store(self, reading):
        """Store a sensor reading.

        Args:
            reading: dict from BME280.read() with temperature_c, temperature_f,
                     humidity, pressure_hpa keys.
        Returns:
            int: Row ID of the stored reading.
        """
        ts = datetime.utcnow().isoformat() + "Z"
        cursor = self._conn.execute(
            "INSERT INTO readings (timestamp, temperature_c, temperature_f, "
            "humidity, pressure_hpa) VALUES (?, ?, ?, ?, ?)",
            (
                ts,
                reading["temperature_c"],
                reading["temperature_f"],
                reading["humidity"],
                reading["pressure_hpa"],
            ),
        )
        self._conn.commit()
        return cursor.lastrowid

    def get_unsynced(self, limit=60):
        """Get unsynced readings, oldest first.

        Args:
            limit: Maximum number of readings to return.
        Returns:
            list of sqlite3.Row objects.
        """
        cursor = self._conn.execute(
            "SELECT * FROM readings WHERE synced = 0 ORDER BY id ASC LIMIT ?",
            (limit,),
        )
        return cursor.fetchall()

    def mark_synced(self, row_ids):
        """Mark readings as successfully uploaded.

        Args:
            row_ids: Iterable of row IDs to mark.
        """
        if not row_ids:
            return
        placeholders = ",".join("?" for _ in row_ids)
        self._conn.execute(
            f"UPDATE readings SET synced = 1 WHERE id IN ({placeholders})",
            list(row_ids),
        )
        self._conn.commit()

    def prune_synced(self, keep=1440):
        """Remove old synced readings, keeping the most recent ones.

        Args:
            keep: Number of synced readings to retain (default 1440 = 1 day at 1/min).
        """
        self._conn.execute(
            "DELETE FROM readings WHERE synced = 1 AND id NOT IN "
            "(SELECT id FROM readings WHERE synced = 1 ORDER BY id DESC LIMIT ?)",
            (keep,),
        )
        self._conn.commit()
