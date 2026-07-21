"""Device status indicator.

Provides a single place to report the device's overall health state. The
base ``StatusIndicator`` logs state transitions; ``LedIndicator`` adds an
onboard-LED "program alive" heartbeat on top.

The onboard green ACT LED blinks at ~1 Hz while the main loop is alive and
goes dark when the program stops or hangs -- a genuine liveness signal (the
SIM7600 HAT already provides power/network LEDs, so we only need to answer
"is PetMonitor actually running?"). The LED is a single colour, so it is NOT
used to encode DeviceState; state changes are still surfaced via logging.

Calling code only ever uses ``set_state`` (health) and, for the LED backend,
``heartbeat``/``start``/``stop``. ``get_indicator()`` picks the backend based
on ``config.STATUS_LED_ENABLED``.
"""

import logging
import os
import threading
import time
from enum import Enum

import config

logger = logging.getLogger(__name__)


class DeviceState(Enum):
    """Overall device health, in rough priority order (worst last)."""

    OK = "ok"                          # running + cellular data connected
    NO_CONNECTIVITY = "no_connectivity"  # running, no cellular data
    SENSOR_FAULT = "sensor_fault"      # sensor read failing
    NO_ALERT_CHANNEL = "no_alert_channel"  # no valid notification channel


class StatusIndicator:
    """Base indicator. Tracks the current state and logs transitions.

    Subclasses override ``_on_state_change`` to drive hardware. The public
    interface is ``set_state`` plus the no-op ``heartbeat``/``start``/``stop``
    lifecycle hooks (overridden by ``LedIndicator``).
    """

    def __init__(self):
        self._state = None

    def set_state(self, state):
        """Set the current device state. No-op if unchanged."""
        if state == self._state:
            return
        previous = self._state
        self._state = state
        logger.info("Device state: %s -> %s",
                    previous.value if previous else "(init)", state.value)
        self._on_state_change(state)

    @property
    def state(self):
        return self._state

    # --- lifecycle hooks (no-ops in the log-only base) ------------------

    def heartbeat(self):
        """Mark the main loop as alive (used by LED backends)."""

    def start(self):
        """Start any background indicator activity (e.g. blink thread)."""

    def stop(self):
        """Stop background activity and release hardware."""

    def _on_state_change(self, state):
        """Hook for hardware backends. Base implementation warns loudly
        on the states that mean the device cannot do its job."""
        if state == DeviceState.NO_ALERT_CHANNEL:
            logger.error(
                "NO NOTIFICATION CHANNEL CONFIGURED -- alerts cannot be "
                "delivered. Configure Pushover, ntfy, and/or email in "
                "petmonitor.toml."
            )
        elif state == DeviceState.SENSOR_FAULT:
            logger.error("Sensor fault -- readings unavailable.")
        elif state == DeviceState.NO_CONNECTIVITY:
            logger.warning("No cellular data connectivity.")


class LedIndicator(StatusIndicator):
    """Blinks the onboard ACT LED while the main loop is alive.

    A daemon thread toggles the LED's ``brightness`` at half the configured
    blink period, but only while the main loop's heartbeat is fresh; if the
    loop hangs (stale heartbeat) the LED is forced dark. On any sysfs error
    or missing permission the backend disables itself and the program is
    unaffected (the log-only behaviour of the base class remains).
    """

    def __init__(self, led_path=None, blink_ms=None, stale_s=None):
        super().__init__()
        self._blink_ms = blink_ms if blink_ms is not None else config.STATUS_LED_BLINK_MS
        self._stale_s = stale_s if stale_s is not None else config.STATUS_LED_STALE_S

        self._base = self._resolve_led_path(led_path or config.STATUS_LED_PATH)
        self._brightness = os.path.join(self._base, "brightness") if self._base else None
        self._trigger = os.path.join(self._base, "trigger") if self._base else None

        self._available = self._base is not None
        self._last_beat = time.monotonic()
        self._led_on = False
        self._stop_evt = threading.Event()
        self._thread = None

        if not self._available:
            logger.warning(
                "Status LED unavailable (no writable LED at %s or led0); "
                "running without LED heartbeat.", config.STATUS_LED_PATH
            )
            return

        # Take manual control of the LED away from its default trigger.
        self._write(self._trigger, "none")
        self._write(self._brightness, "0")

    # --- path resolution ------------------------------------------------

    @staticmethod
    def _resolve_led_path(preferred):
        """Return a writable LED base dir, trying the configured path then
        the older led0 name. Returns None if none is usable."""
        candidates = [preferred]
        # Fall back to /sys/class/leds/led0 on older kernels.
        if os.path.basename(preferred.rstrip("/")) != "led0":
            candidates.append("/sys/class/leds/led0")
        for base in candidates:
            brightness = os.path.join(base, "brightness")
            if os.access(brightness, os.W_OK):
                return base
        return None

    # --- public API -----------------------------------------------------

    def heartbeat(self):
        self._last_beat = time.monotonic()

    def start(self):
        if not self._available:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        logger.info("Status LED active on %s (blink %dms)",
                    self._base, self._blink_ms)

    def stop(self):
        self._stop_evt.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        # Leave the LED off on exit: dark == not running.
        if self._available:
            self._write(self._brightness, "0")

    # --- internals ------------------------------------------------------

    def _run(self):
        # Toggle at half the period so a full on+off spans blink_ms.
        half = max(0.05, self._blink_ms / 2000.0)
        while not self._stop_evt.wait(half):
            if not self._available:
                return
            age = time.monotonic() - self._last_beat
            if age <= self._stale_s:
                self._led_on = not self._led_on
                self._write(self._brightness, "1" if self._led_on else "0")
            elif self._led_on:
                # Loop looks hung -> force dark and stop toggling.
                self._led_on = False
                self._write(self._brightness, "0")

    def _write(self, path, value):
        if not self._available:
            return
        try:
            with open(path, "w") as f:
                f.write(value)
                f.flush()
        except Exception:
            # First failure disables the feature; never crash the caller.
            self._available = False
            logger.warning("Status LED write failed (%s); disabling LED.", path)


# Module-level singleton so every component reports into the same indicator.
def _build_indicator():
    if getattr(config, "STATUS_LED_ENABLED", False):
        return LedIndicator()
    return StatusIndicator()


_indicator = _build_indicator()


def get_indicator():
    """Return the active status indicator (singleton)."""
    return _indicator
