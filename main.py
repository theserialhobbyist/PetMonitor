#!/usr/bin/env python3
"""PetMonitor main application.

Runs on the Raspberry Pi Zero 2 W. Reads sensor data every minute,
buffers locally, uploads to Firebase over cellular, and sends critical
alerts (Pushover / ntfy / email) over the data connection when thresholds
are exceeded.
"""

import os
import signal
import sys
import time
import logging
from datetime import datetime

import config
from bme280 import BME280
from cellular import CellularManager
from local_buffer import LocalBuffer
from uploader import Uploader
from config_store import ThresholdStore
from notifier import NotificationManager
from status import DeviceState, get_indicator
from watchdog import Watchdog

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("petmonitor")

# Global flag for clean shutdown
_running = True


def shutdown_handler(signum, frame):
    global _running
    logger.info("Shutdown signal received (%s)", signal.Signals(signum).name)
    _running = False


def main():
    global _running

    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)

    logger.info("PetMonitor starting (device: %s)", config.DEVICE_ID)

    status = get_indicator()

    # Initialize components
    sensor = BME280(config.BME280_I2C_BUS, config.BME280_I2C_ADDR)
    cell = CellularManager()
    buf = LocalBuffer()
    uploader = Uploader()

    # Camera is optional and off by default (requires Firebase Blaze plan).
    camera = None
    photo_buf = None
    if config.CAMERA_ENABLED:
        from camera import Camera
        from photo_buffer import PhotoBuffer
        camera = Camera()
        photo_buf = PhotoBuffer()
        logger.info("Camera feature ENABLED (interval %ds)", config.CAMERA_INTERVAL)

    try:
        sensor.open()
        buf.open()
        if photo_buf:
            photo_buf.open()
        cell.open()
        cell.connect()
        uploader.open()
    except Exception:
        logger.exception("Failed to initialize. Retrying components individually...")
        try:
            sensor.open()
        except Exception:
            logger.exception("BME280 init failed - cannot proceed")
            return 1
        try:
            buf.open()
        except Exception:
            logger.exception("Local buffer init failed - cannot proceed")
            return 1
        try:
            cell.open()
            cell.connect()
        except Exception:
            logger.warning("Cellular init failed - will retry later")
        try:
            uploader.open()
        except Exception:
            logger.warning("Firebase init failed - readings will be buffered locally")

    # Live thresholds (Firestore > state cache > TOML) and notifications.
    thresholds = ThresholdStore(uploader)
    notifier = NotificationManager(thresholds)

    # systemd watchdog: tell systemd we're ready, then start the heartbeat
    # pinger. No-op when not run under systemd.
    watchdog = Watchdog()
    watchdog.ready()
    watchdog.start()

    # Onboard ACT LED heartbeat (no-op for the log-only indicator).
    status.start()

    last_sensor_time = 0
    last_prune_time = 0
    last_config_time = 0
    last_photo_time = 0
    prune_interval = 3600       # Prune synced readings once per hour
    config_interval = 60        # Refresh thresholds from dashboard each minute

    logger.info("PetMonitor running. Sensor every %ds.", config.SENSOR_INTERVAL)

    while _running:
        now = time.time()

        # Prove to systemd (and the status LED) the main loop is alive.
        watchdog.pet()
        status.heartbeat()

        # --- Refresh thresholds from the dashboard (cheap, error-safe) ---
        if now - last_config_time >= config_interval:
            last_config_time = now
            thresholds.refresh()

        # --- Sensor reading ---
        if now - last_sensor_time >= config.SENSOR_INTERVAL:
            last_sensor_time = now
            try:
                reading = sensor.read()
                logger.info(
                    "Sensor: %.1f°F (%.1f°C), %.1f%% RH, %.1f hPa",
                    reading["temperature_f"],
                    reading["temperature_c"],
                    reading["humidity"],
                    reading["pressure_hpa"],
                )

                # Always buffer locally first
                buf.store(reading)

                # Check thresholds and send alerts over data
                notifier.check_and_alert(reading)

            except Exception:
                logger.exception("Sensor read failed")
                status.set_state(DeviceState.SENSOR_FAULT)

        # --- Capture a photo (optional) ---
        # Gated on BOTH the TOML feature switch (camera != None) and the live
        # dashboard toggle (thresholds.photos_enabled), which the user can flip
        # off to stop using cellular data for photos. Skipping capture entirely
        # (not just upload) means zero data and nothing buffered to burst later.
        if (camera and thresholds.photos_enabled
                and now - last_photo_time >= config.CAMERA_INTERVAL):
            last_photo_time = now
            try:
                ts = datetime.utcnow().isoformat() + "Z"
                fname = ts.replace(":", "-") + ".jpg"
                dest = os.path.join(config.PHOTO_DIR, fname)
                if camera.capture_jpeg(dest):
                    photo_buf.store({
                        "timestamp": ts,
                        "path": dest,
                        "width": config.CAMERA_WIDTH,
                        "height": config.CAMERA_HEIGHT,
                        "size_bytes": os.path.getsize(dest),
                    })
                    logger.info("Photo captured: %s", fname)
            except Exception:
                logger.exception("Photo capture failed")

        # --- Upload sensor data + report connectivity status ---
        if cell.is_connected():
            # Only override OK if we still have a usable alert channel.
            if notifier.has_channels():
                status.set_state(DeviceState.OK)
            unsynced = buf.get_unsynced()
            if unsynced:
                synced_ids = uploader.upload_readings_batch(unsynced)
                if synced_ids:
                    buf.mark_synced(synced_ids)

            # --- Upload photos AFTER data, only if signal is adequate ---
            # Also respects the live dashboard toggle: while photos are paused
            # we hold any already-buffered shots locally rather than spending
            # cellular data on them. They upload once the user re-enables.
            if photo_buf and thresholds.photos_enabled:
                sig = cell.get_signal_strength()
                if sig is None or sig >= config.CAMERA_MIN_SIGNAL_DBM:
                    for row in photo_buf.get_unsynced():
                        object_name = (
                            f"photos/{config.DEVICE_ID}/"
                            f"{os.path.basename(row['path'])}"
                        )
                        if uploader.upload_photo(row["path"], object_name):
                            uploader.write_photo_metadata({
                                "timestamp": row["timestamp"],
                                "path": object_name,
                                "width": row["width"],
                                "height": row["height"],
                                "size_bytes": row["size_bytes"],
                            })
                            photo_buf.mark_synced([row["id"]])
                        else:
                            break  # stop on first failure; retry next loop
                else:
                    logger.debug("Skipping photo upload (signal %d dBm)", sig)
        else:
            status.set_state(DeviceState.NO_CONNECTIVITY)
            cell.ensure_connected()

        # --- Prune old synced readings (and photos) ---
        if now - last_prune_time >= prune_interval:
            last_prune_time = now
            buf.prune_synced()
            if photo_buf:
                photo_buf.prune_synced()
                if cell.is_connected():
                    uploader.prune_old_photos(max_age_hours=24)

        # Sleep until next sensor read
        sleep_time = max(0.5, (last_sensor_time + config.SENSOR_INTERVAL) - time.time())
        time.sleep(min(sleep_time, 5.0))  # Wake at least every 5s for responsiveness

    # Clean shutdown
    logger.info("Shutting down...")
    watchdog.stop()
    status.stop()
    sensor.close()
    cell.close()
    buf.close()
    if photo_buf:
        photo_buf.close()
    logger.info("PetMonitor stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
