"""systemd watchdog + readiness notification.

Lets systemd detect a *hung* PetMonitor process (not just a crashed one)
and restart it. This matters for an unattended life-safety device: if the
main loop ever wedges, systemd recovers it automatically.

Design notes:
- Talks to systemd directly over the NOTIFY_SOCKET Unix socket (stdlib
  only -- no sdnotify/systemd-python dependency for replicators to install).
- If not running under systemd (e.g. ``python3 main.py`` by hand), every
  method is a clean no-op, so manual runs are unaffected.
- A dedicated daemon thread pings the watchdog independently of the main
  loop's blocking operations (cellular reconnect backoff, slow uploads),
  but ONLY while the main loop's heartbeat is fresh. So:
    * long legitimate network operations do NOT trip the watchdog, but
    * a genuinely stuck main loop (stale heartbeat) DOES -> systemd restart.
"""

import logging
import os
import socket
import threading
import time

logger = logging.getLogger(__name__)


class Watchdog:
    def __init__(self, heartbeat_stale_s=320):
        """
        Args:
            heartbeat_stale_s: if the main loop hasn't called pet() within
                this many seconds, the thread stops pinging systemd, which
                causes a watchdog-triggered restart. Must be larger than the
                longest legitimate blocking op (cellular backoff ~60s, plus
                stacked upload/notification retries) with margin.
        """
        self._addr = os.environ.get("NOTIFY_SOCKET")
        self._sock = None
        self._last_pet = time.time()
        self._stale = heartbeat_stale_s
        self._stop = threading.Event()
        self._thread = None

        # systemd sets WATCHDOG_USEC when WatchdogSec= is configured.
        usec = os.environ.get("WATCHDOG_USEC")
        self._watchdog_interval = (int(usec) / 1_000_000.0) if usec else None

        if self._addr:
            # Abstract namespace sockets start with '@' -> NUL byte.
            path = "\0" + self._addr[1:] if self._addr.startswith("@") else self._addr
            try:
                self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                self._resolved_path = path
            except Exception:
                logger.warning("Could not open systemd notify socket")
                self._sock = None
        else:
            logger.info("Not running under systemd; watchdog disabled (no-op).")

    # --- public API -----------------------------------------------------

    def ready(self):
        """Tell systemd initialization is complete (for Type=notify)."""
        self._notify("READY=1")

    def start(self):
        """Begin the background pinger thread (if under systemd)."""
        if not self._sock or not self._watchdog_interval:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        logger.info(
            "Watchdog active (ping every %.0fs, heartbeat stale at %ds)",
            self._watchdog_interval / 2, self._stale,
        )

    def pet(self):
        """Main loop calls this each iteration to prove it is alive."""
        self._last_pet = time.time()

    def stop(self):
        self._stop.set()

    # --- internals ------------------------------------------------------

    def _run(self):
        # Ping at half the watchdog interval (systemd's recommendation).
        interval = self._watchdog_interval / 2
        while not self._stop.wait(interval):
            age = time.time() - self._last_pet
            if age <= self._stale:
                self._notify("WATCHDOG=1")
            else:
                # Main loop appears hung -> stop pinging, let systemd restart.
                logger.error(
                    "Main loop heartbeat stale (%.0fs) -- withholding "
                    "watchdog ping; systemd will restart.", age
                )

    def _notify(self, message):
        if not self._sock:
            return
        try:
            self._sock.sendto(message.encode(), self._resolved_path)
        except Exception:
            logger.debug("Failed to send '%s' to systemd", message)
