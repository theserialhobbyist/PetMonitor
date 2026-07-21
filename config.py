"""PetMonitor configuration.

Settings are loaded from a TOML file so no per-user data lives in source.
Copy ``petmonitor.toml.example`` to ``petmonitor.toml`` and edit it.

Resolution order for the config file path:
  1. ``PETMONITOR_CONFIG`` environment variable, if set
  2. ``petmonitor.toml`` next to this file
If no file is found, built-in defaults are used (placeholders only -- the
device will run but notifications have no real destinations).

A few individual settings may still be overridden by environment variables
for convenience (handy inside the systemd unit).

Note on thresholds: the values here are *defaults / initial seed* values.
At runtime the effective thresholds come from config_store, which layers
dashboard edits (Firestore) and a local cache on top of these (see
config_store.py).
"""

import os
import tomllib
from pathlib import Path

# --- Locate and load the TOML config ------------------------------------

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "petmonitor.toml"
_CONFIG_PATH = Path(os.environ.get("PETMONITOR_CONFIG", _DEFAULT_CONFIG_PATH))

if _CONFIG_PATH.is_file():
    with open(_CONFIG_PATH, "rb") as _f:
        _cfg = tomllib.load(_f)
else:
    _cfg = {}

_device = _cfg.get("device", {})
_sensor = _cfg.get("sensor", {})
_intervals = _cfg.get("intervals", {})
_alerts = _cfg.get("alerts", {})
_cellular = _cfg.get("cellular", {})
_firebase = _cfg.get("firebase", {})
_buffer = _cfg.get("buffer", {})
_notify = _cfg.get("notify", {})
_camera = _cfg.get("camera", {})
_status = _cfg.get("status", {})


def _env(name, default):
    """Environment override helper (returns default if unset)."""
    return os.environ.get(name, default)


# --- Device Identity ---
DEVICE_ID = _env("PETMONITOR_DEVICE_ID", _device.get("id", "petmonitor-01"))

# --- BME280 Sensor ---
BME280_I2C_BUS = _sensor.get("i2c_bus", 1)        # BSC1 (GPIO 2/3)
BME280_I2C_ADDR = _sensor.get("i2c_addr", 0x76)   # SDO tied to GND

# --- Intervals (seconds) ---
SENSOR_INTERVAL = _intervals.get("sensor", 60)    # 1 minute

# --- Alert Thresholds (defaults / initial seed; see config_store) ---
TEMP_HIGH_F = _alerts.get("temp_high_f", 85.0)    # Alert if above
TEMP_LOW_F = _alerts.get("temp_low_f", 40.0)      # Alert if below
HUMIDITY_HIGH = _alerts.get("humidity_high", 85.0)  # Alert if above (%)
ALERT_COOLDOWN = _alerts.get("cooldown", 900)     # 15 min between repeats

# --- Cellular (SIM7600G-H) ---
MODEM_PORT = _env("PETMONITOR_MODEM_PORT", _cellular.get("modem_port", "/dev/ttyUSB2"))
MODEM_BAUD = _cellular.get("modem_baud", 115200)
PPP_APN = _cellular.get("apn", "hologram")

# --- Firebase ---
FIREBASE_CRED_PATH = _env(
    "FIREBASE_CRED",
    _firebase.get("cred_path", "/etc/petmonitor/firebase-service-account.json"),
)
FIREBASE_STORAGE_BUCKET = _env(
    "FIREBASE_BUCKET", _firebase.get("storage_bucket", "")
)

# --- Camera (OPTIONAL, off by default) -----------------------------------
# Photos require Firebase Cloud Storage, which (as of Feb 2026) needs the
# Blaze billing plan. The core monitor stays Spark-free; the camera only
# activates when enabled here. Capture uses the system "rpicam-jpeg" binary.
CAMERA_ENABLED = bool(_camera.get("enabled", False))
CAMERA_WIDTH = int(_camera.get("width", 1280))
CAMERA_HEIGHT = int(_camera.get("height", 960))
CAMERA_QUALITY = int(_camera.get("quality", 70))
CAMERA_INTERVAL = int(_camera.get("interval", 600))          # 10 min
# Skip photo uploads when the signal is weaker than this (data stays first).
CAMERA_MIN_SIGNAL_DBM = int(_camera.get("min_signal_dbm", -105))
PHOTO_DIR = _camera.get("photo_dir", "/var/lib/petmonitor/photos")
PHOTO_DB_PATH = _camera.get("photo_db_path", "/var/lib/petmonitor/photos.db")
PHOTO_BUFFER_MAX = int(_camera.get("buffer_max", 200))

# --- Status LED (onboard ACT LED heartbeat) ------------------------------
# Blinks the Pi's onboard green ACT LED while the main loop is alive (dark =
# not running). Overrides the LED's normal SD-activity role while running.
# Writing the LED sysfs requires the service user to be in the 'gpio' group
# (see 99-petmonitor-leds.rules); the code no-ops gracefully if it can't.
STATUS_LED_ENABLED = bool(_status.get("led_enabled", True))
STATUS_LED_PATH = _status.get("led_path", "/sys/class/leds/ACT")
STATUS_LED_BLINK_MS = int(_status.get("blink_ms", 1000))   # full on+off period
STATUS_LED_STALE_S = int(_status.get("stale_s", 10))       # loop-fresh window

# --- Local Buffer ---
DB_PATH = _buffer.get("db_path", "/var/lib/petmonitor/readings.db")

# --- Local state cache (live thresholds persisted across reboots) ---
# Kept separate from the user's hand-authored TOML so comments/formatting
# are never clobbered. See config_store.py.
STATE_PATH = _buffer.get("state_path", "/var/lib/petmonitor/state.json")

# --- Notifications -------------------------------------------------------
# Alerts are delivered over the cellular DATA connection. Enable any
# combination of channels; each enabled channel fires on every alert
# (all sharing one cooldown). At least one valid channel should be
# configured -- the device logs a loud error if none is.

_po = _notify.get("pushover", {})
_nt = _notify.get("ntfy", {})
_em = _notify.get("email", {})

# Pushover (https://pushover.net) -- supports emergency priority that
# repeats until the alert is acknowledged. Recommended for life-safety.
PUSHOVER_ENABLED = bool(_po.get("enabled", False))
PUSHOVER_TOKEN = _po.get("token", "")
PUSHOVER_USER_KEY = _po.get("user_key", "")
PUSHOVER_RETRY = int(_po.get("retry", 30))       # seconds between repeats
PUSHOVER_EXPIRE = int(_po.get("expire", 7200))   # 2 h of repeating
# Alert sound name (see https://pushover.net/api#sounds). "alien" is the
# "Alien Alarm (long)" -- loud and urgent, good for a pet emergency. The
# plain chime ("pushover") is too pleasant. Users can also override the
# sound per-app in the Pushover phone app.
PUSHOVER_SOUND = _po.get("sound", "alien")

# ntfy (https://ntfy.sh) -- free, no account. Buzzes loudly (urgent) but
# does not repeat until acknowledged.
NTFY_ENABLED = bool(_nt.get("enabled", False))
NTFY_SERVER = _nt.get("server", "https://ntfy.sh")
NTFY_TOPIC = _nt.get("topic", "")

# Email backup (stdlib SMTP) -- universal, no app required.
EMAIL_ENABLED = bool(_em.get("enabled", False))
EMAIL_SMTP_HOST = _em.get("smtp_host", "")
EMAIL_SMTP_PORT = int(_em.get("smtp_port", 587))
EMAIL_USERNAME = _em.get("username", "")
EMAIL_PASSWORD = _em.get("password", "")
EMAIL_FROM = _em.get("from", _em.get("username", ""))
EMAIL_TO = _em.get("to", [])
