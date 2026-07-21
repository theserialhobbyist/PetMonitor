"""Notification delivery over the cellular DATA connection.

Replaces the old modem-SMS approach (alerts.py), which failed because
Hologram device-originated SMS comes from a +882 number that US carriers
filter. Instead we deliver alerts via small HTTPS requests, which are
reliable even on weak signal because the payload is tiny and there is no
long-lived connection -- one short POST with generous timeouts + retries.

Three independent channels, any combination enabled in petmonitor.toml:

  - Pushover  : push notification; supports EMERGENCY priority that repeats
                until the user acknowledges it (best for life-safety).
  - ntfy      : free push notification; buzzes loudly (urgent) but does not
                repeat until acknowledged.
  - Email     : SMTP backup; universal, no app required.

All enabled channels fire on each alert, and all share one cooldown so the
user is never spammed (which risks them muting notifications).
"""

import logging
import smtplib
import time
from email.message import EmailMessage

import requests

import config
from status import DeviceState, get_indicator

logger = logging.getLogger(__name__)

# Weak-signal hardening: long timeout, a few retries with backoff. A tiny
# alert can squeak through a marginal link if we are patient.
_HTTP_TIMEOUT = 30          # seconds per attempt
_HTTP_RETRIES = 4           # total attempts
_HTTP_BACKOFF = 5           # base seconds, grows each retry


def _post_with_retry(url, **kwargs):
    """POST with retries/backoff tuned for marginal connectivity.

    Returns True on a 2xx response, False otherwise.
    """
    last_err = None
    for attempt in range(1, _HTTP_RETRIES + 1):
        try:
            resp = requests.post(url, timeout=_HTTP_TIMEOUT, **kwargs)
            if 200 <= resp.status_code < 300:
                return True
            last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as e:
            last_err = str(e)
        if attempt < _HTTP_RETRIES:
            time.sleep(_HTTP_BACKOFF * attempt)
    logger.warning("POST to %s failed after %d attempts: %s",
                   url, _HTTP_RETRIES, last_err)
    return False


# --- Channels -----------------------------------------------------------

class PushoverChannel:
    name = "pushover"
    _URL = "https://api.pushover.net/1/messages.json"

    def is_configured(self):
        return bool(config.PUSHOVER_TOKEN and config.PUSHOVER_USER_KEY)

    def send(self, title, message, critical):
        data = {
            "token": config.PUSHOVER_TOKEN,
            "user": config.PUSHOVER_USER_KEY,
            "title": title,
            "message": message,
        }
        if config.PUSHOVER_SOUND:
            data["sound"] = config.PUSHOVER_SOUND
        if critical:
            # Emergency priority: repeats until acknowledged.
            data.update({
                "priority": 2,
                "retry": config.PUSHOVER_RETRY,
                "expire": config.PUSHOVER_EXPIRE,
            })
        else:
            data["priority"] = 0
        return _post_with_retry(self._URL, data=data)


class NtfyChannel:
    name = "ntfy"

    def is_configured(self):
        return bool(config.NTFY_TOPIC)

    def send(self, title, message, critical):
        url = config.NTFY_SERVER.rstrip("/") + "/" + config.NTFY_TOPIC
        headers = {
            "Title": title,
            "Priority": "urgent" if critical else "default",
            "Tags": "warning" if critical else "information_source",
        }
        return _post_with_retry(
            url, data=message.encode("utf-8"), headers=headers
        )


class EmailChannel:
    name = "email"

    def is_configured(self):
        return bool(
            config.EMAIL_SMTP_HOST
            and config.EMAIL_USERNAME
            and config.EMAIL_PASSWORD
            and config.EMAIL_TO
        )

    def send(self, title, message, critical):
        last_err = None
        for attempt in range(1, _HTTP_RETRIES + 1):
            try:
                msg = EmailMessage()
                msg["Subject"] = title
                msg["From"] = config.EMAIL_FROM or config.EMAIL_USERNAME
                msg["To"] = ", ".join(config.EMAIL_TO)
                msg.set_content(message)

                with smtplib.SMTP(config.EMAIL_SMTP_HOST,
                                  config.EMAIL_SMTP_PORT,
                                  timeout=_HTTP_TIMEOUT) as s:
                    s.starttls()
                    s.login(config.EMAIL_USERNAME, config.EMAIL_PASSWORD)
                    s.send_message(msg)
                return True
            except Exception as e:
                last_err = str(e)
                if attempt < _HTTP_RETRIES:
                    time.sleep(_HTTP_BACKOFF * attempt)
        logger.warning("Email send failed after %d attempts: %s",
                       _HTTP_RETRIES, last_err)
        return False


# --- Manager ------------------------------------------------------------

class NotificationManager:
    """Threshold checking + multi-channel alert delivery with cooldown.

    Drop-in replacement for the old AlertManager: same check_and_alert()
    interface, but it takes the live thresholds from a ThresholdStore and
    delivers over data instead of modem SMS.
    """

    def __init__(self, thresholds):
        """
        Args:
            thresholds: a ThresholdStore providing live temp/humidity limits.
        """
        self._thresholds = thresholds
        self._last_alerts = {}  # condition_key -> timestamp (shared cooldown)

        # Build the list of enabled + properly-configured channels.
        self._channels = []
        for enabled, channel in (
            (config.PUSHOVER_ENABLED, PushoverChannel()),
            (config.NTFY_ENABLED, NtfyChannel()),
            (config.EMAIL_ENABLED, EmailChannel()),
        ):
            if not enabled:
                continue
            if channel.is_configured():
                self._channels.append(channel)
                logger.info("Notification channel enabled: %s", channel.name)
            else:
                logger.error(
                    "Channel '%s' is enabled but missing credentials in "
                    "petmonitor.toml -- it will NOT be used.", channel.name
                )

        if not self._channels:
            # Life-safety device with no way to alert: report it loudly.
            # (For now this only logs; a future WS2812b LED will blink red.)
            get_indicator().set_state(DeviceState.NO_ALERT_CHANNEL)
            logger.error(
                "No usable notification channels configured. ALERTS WILL "
                "NOT BE DELIVERED. Enable and configure Pushover, ntfy, "
                "and/or email in petmonitor.toml."
            )

    def has_channels(self):
        return bool(self._channels)

    def check_and_alert(self, reading):
        """Check a reading against live thresholds; alert if exceeded."""
        temp_f = reading["temperature_f"]
        humidity = reading["humidity"]

        if temp_f > self._thresholds.temp_high_f:
            self._alert(
                "temp_high",
                "PetMonitor ALERT",
                f"Temperature is {temp_f:.1f}F (above "
                f"{self._thresholds.temp_high_f:.0f}F). Check on your pet.",
            )
        elif temp_f < self._thresholds.temp_low_f:
            self._alert(
                "temp_low",
                "PetMonitor ALERT",
                f"Temperature is {temp_f:.1f}F (below "
                f"{self._thresholds.temp_low_f:.0f}F). Check on your pet.",
            )

        if humidity > self._thresholds.humidity_high:
            self._alert(
                "humidity_high",
                "PetMonitor ALERT",
                f"Humidity is {humidity:.1f}% (above "
                f"{self._thresholds.humidity_high:.0f}%). Check on your pet.",
            )

    def _alert(self, condition_key, title, message):
        """Fire all channels for a condition, respecting the shared cooldown."""
        now = time.time()
        last = self._last_alerts.get(condition_key, 0)
        if now - last < config.ALERT_COOLDOWN:
            logger.debug("Alert cooldown active for %s", condition_key)
            return
        self._last_alerts[condition_key] = now

        if not self._channels:
            logger.error("ALERT (undeliverable - no channels): %s", message)
            return

        logger.warning("ALERT: %s", message)
        for channel in self._channels:
            try:
                ok = channel.send(title, message, critical=True)
                if ok:
                    logger.info("Alert delivered via %s", channel.name)
                else:
                    logger.warning("Alert FAILED via %s", channel.name)
            except Exception:
                logger.exception("Alert error on channel %s", channel.name)
