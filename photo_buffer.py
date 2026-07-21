"""SQLite + filesystem buffer for camera photos.

Mirrors local_buffer.py: JPEG bytes live as files on disk, while a small
SQLite table tracks each photo's metadata and sync status so uploads
survive connectivity gaps. Pruning a synced record also deletes its JPEG
so the SD card cannot fill up.

Like the camera module, this is only used when the camera feature is
enabled (config.CAMERA_ENABLED).
"""

import os
import sqlite3
import logging

import config

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    path TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    synced INTEGER NOT NULL DEFAULT 0
);
"""


class PhotoBuffer:
    """SQLite-backed metadata store for on-disk JPEG photos."""

    def __init__(self):
        self._conn = None

    def open(self):
        """Open or create the database and ensure the photo directory exists."""
        os.makedirs(os.path.dirname(config.PHOTO_DB_PATH), exist_ok=True)
        os.makedirs(config.PHOTO_DIR, exist_ok=True)
        self._conn = sqlite3.connect(config.PHOTO_DB_PATH)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(_SCHEMA)
        self._conn.commit()
        logger.info("Photo buffer opened: %s", config.PHOTO_DB_PATH)

    def close(self):
        """Close the database."""
        if self._conn:
            self._conn.close()
            self._conn = None

    def store(self, meta):
        """Store photo metadata for an already-written JPEG file.

        Args:
            meta: dict with timestamp, path, width, height, size_bytes keys.
        Returns:
            int: Row ID of the stored record.
        """
        cursor = self._conn.execute(
            "INSERT INTO photos (timestamp, path, width, height, size_bytes) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                meta["timestamp"],
                meta["path"],
                meta["width"],
                meta["height"],
                meta["size_bytes"],
            ),
        )
        self._conn.commit()
        return cursor.lastrowid

    def get_unsynced(self, limit=10):
        """Get unsynced photos, oldest first.

        Args:
            limit: Maximum number of photos to return.
        Returns:
            list of sqlite3.Row objects.
        """
        cursor = self._conn.execute(
            "SELECT * FROM photos WHERE synced = 0 ORDER BY id ASC LIMIT ?",
            (limit,),
        )
        return cursor.fetchall()

    def mark_synced(self, row_ids):
        """Mark photos as successfully uploaded.

        Args:
            row_ids: Iterable of row IDs to mark.
        """
        if not row_ids:
            return
        placeholders = ",".join("?" for _ in row_ids)
        self._conn.execute(
            f"UPDATE photos SET synced = 1 WHERE id IN ({placeholders})",
            list(row_ids),
        )
        self._conn.commit()

    def prune_synced(self, keep=None):
        """Remove old synced photos and delete their JPEG files.

        Keeps the most recent ``keep`` synced records; older synced records
        are deleted from the DB and their on-disk JPEG files removed.

        Args:
            keep: Number of synced photos to retain (default config.PHOTO_BUFFER_MAX).
        """
        if keep is None:
            keep = config.PHOTO_BUFFER_MAX

        rows = self._conn.execute(
            "SELECT id, path FROM photos WHERE synced = 1 AND id NOT IN "
            "(SELECT id FROM photos WHERE synced = 1 ORDER BY id DESC LIMIT ?)",
            (keep,),
        ).fetchall()

        for row in rows:
            try:
                if os.path.isfile(row["path"]):
                    os.remove(row["path"])
            except OSError:
                logger.debug("Could not delete photo file %s", row["path"])

        if rows:
            ids = [row["id"] for row in rows]
            placeholders = ",".join("?" for _ in ids)
            self._conn.execute(
                f"DELETE FROM photos WHERE id IN ({placeholders})", ids
            )
            self._conn.commit()
            logger.info("Pruned %d old photo(s) from local buffer", len(rows))
