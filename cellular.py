"""Cellular connectivity manager for SIM7600G-H 4G HAT (B).

Uses RNDIS mode for internet connectivity. The modem appears as a USB
network interface (usb0) that auto-connects on boot.
Monitors connection status and handles reconnection.
"""

import subprocess
import time
import logging

import serial

import config

logger = logging.getLogger(__name__)

_AT_TIMEOUT = 5


class CellularManager:
    """Manage SIM7600G-H modem in RNDIS mode."""

    def __init__(self):
        self._backoff = 1

    def open(self):
        """Verify modem is responding and SIM is ready."""
        # Wait for ttyUSB2 to appear (modem may still be booting)
        for i in range(30):
            try:
                resp = self._send_at("AT")
                if resp is not None:
                    break
            except Exception:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("SIM7600G-H not responding on " + config.MODEM_PORT)

        # Disable echo
        self._send_at("ATE0")

        # Check SIM card
        resp = self._send_at("AT+CPIN?", expect="+CPIN:")
        if resp and "READY" not in resp:
            raise RuntimeError("SIM card not ready: " + resp)

        # Wait for network registration (up to 60 seconds)
        for i in range(60):
            resp = self._send_at("AT+CREG?", expect="+CREG:")
            if resp:
                parts = resp.split(",")
                if len(parts) >= 2:
                    stat = parts[1].strip()
                    if stat in ("1", "5"):  # 1=home, 5=roaming
                        break
            time.sleep(1)

        logger.info("SIM7600G-H modem initialized on %s", config.MODEM_PORT)

    def close(self):
        """Nothing to close in RNDIS mode."""
        pass

    def connect(self):
        """Ensure usb0 interface is up with an IP address."""
        if self.is_connected():
            return True

        logger.info("Bringing up cellular connection...")

        # Check if usb0 exists
        try:
            result = subprocess.run(
                ["ip", "link", "show", "usb0"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode != 0:
                logger.error("usb0 interface not found - modem may not be in RNDIS mode")
                return False
        except Exception:
            return False

        # Bring interface up and get IP via DHCP
        try:
            subprocess.run(["sudo", "ip", "link", "set", "usb0", "up"],
                           capture_output=True, timeout=5)
            subprocess.run(["sudo", "dhclient", "usb0"],
                           capture_output=True, timeout=30)
        except Exception:
            logger.exception("Failed to bring up usb0")
            return False

        # Verify connectivity
        time.sleep(2)
        if self.is_connected():
            self._backoff = 1
            logger.info("Cellular connection established")
            return True

        logger.error("usb0 up but no connectivity")
        return False

    def disconnect(self):
        """Release DHCP lease on usb0."""
        try:
            subprocess.run(["sudo", "dhclient", "-r", "usb0"],
                           capture_output=True, timeout=10)
        except Exception:
            pass

    def is_connected(self):
        """Check if usb0 has an IP and can reach the internet."""
        try:
            result = subprocess.run(
                ["ip", "addr", "show", "usb0"],
                capture_output=True, text=True, timeout=5,
            )
            if "inet " not in result.stdout:
                return False

            # Quick connectivity check
            result = subprocess.run(
                ["ping", "-c", "1", "-W", "3", "-I", "usb0", "8.8.8.8"],
                capture_output=True, timeout=10,
            )
            return result.returncode == 0
        except Exception:
            return False

    def ensure_connected(self):
        """Ensure connectivity, reconnecting with backoff if needed.

        Returns True if connected, False if reconnect failed.
        """
        if self.is_connected():
            return True

        logger.warning("Cellular connection lost. Reconnecting (backoff: %ds)...",
                       self._backoff)
        time.sleep(self._backoff)
        success = self.connect()
        if not success:
            # Cap at 60s: for a life-safety device we want to retry
            # connectivity at least once a minute, and it keeps the
            # systemd watchdog timing sane.
            self._backoff = min(self._backoff * 2, 60)
        return success

    def get_signal_strength(self):
        """Query signal strength (RSSI).

        Returns:
            int: Signal strength in dBm, or None if unavailable.
        """
        resp = self._send_at("AT+CSQ", expect="+CSQ:")
        if resp:
            try:
                rssi_str = resp.split(":")[1].strip().split(",")[0]
                rssi = int(rssi_str)
                if rssi == 99:
                    return None
                return -113 + (rssi * 2)
            except (IndexError, ValueError):
                pass
        return None

    def _send_at(self, command, expect="OK", timeout=None):
        """Send an AT command and wait for response."""
        timeout = timeout or _AT_TIMEOUT
        try:
            with serial.Serial(config.MODEM_PORT, config.MODEM_BAUD,
                               timeout=timeout) as ser:
                ser.reset_input_buffer()
                ser.write((command + "\r\n").encode())

                response_lines = []
                deadline = time.time() + timeout
                while time.time() < deadline:
                    line = ser.readline().decode(errors="ignore").strip()
                    if not line:
                        continue
                    response_lines.append(line)
                    if expect and expect in line:
                        return line
                    if "ERROR" in line:
                        return None

                return "\n".join(response_lines) if response_lines else None
        except Exception:
            return None
