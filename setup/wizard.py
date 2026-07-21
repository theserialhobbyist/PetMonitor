#!/usr/bin/env python3
"""PetMonitor Pi-side setup wizard.

Generates a validated ``petmonitor.toml``, installs the systemd service, and
runs post-setup validation. Stdlib-only.

Pre-fills every prompt from a handoff bundle (petmonitor-handoff.json) produced
by the PC-side ``firebase-setup.py`` when one is present, so a user who
configured everything on their computer just presses Enter through the Pi run
(and only enters the SMTP password, if email is enabled). Without a handoff it
prompts for everything.

Idempotent: re-running shows each stored value as the default; Enter keeps it.
Existing files are backed up to ``*.bak`` first.

Normally launched by ``setup.sh`` (which sets up prereqs + the venv), but can
also be run directly on re-runs:
    ~/petmonitor-venv/bin/python setup/wizard.py [--handoff PATH]
"""

import argparse
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (  # noqa: E402
    _c, hdr, info, ok, warn, err,
    ask, ask_bool, ask_int, ask_float, v_bucket, rand_topic,
    Raw, write_toml, atomic_write, load_existing_toml, g,
    verify_key, load_handoff, find_handoff,
)


# Sentinel for "no Firebase web config available on the Pi" (lives on the PC).
def _hb(handoff, *path, default=None):
    """Read a nested value from the handoff dict by key path."""
    node = handoff
    for part in path:
        if not isinstance(node, dict):
            return default
        node = node.get(part)
    return default if node is None else node


# =======================================================================
# Wizard sections (handoff-aware: handoff value becomes the prompt default)
# =======================================================================

def section_device(cfg, handoff):
    hdr("Device identity")
    info("A unique id for this monitor (used as the Firestore document id and")
    info("must match the dashboard). Lowercase letters, numbers and dashes.")
    default = _hb(handoff, "device_id", default=g(cfg, "device", "id", "petmonitor-01"))
    return ask("Device id", default)


def section_firebase(cfg, handoff):
    """On the Pi we only need the project id (to verify the key) and the
    storage bucket (for camera uploads). The web apiKey/appId live on the PC."""
    hdr("Firebase project")
    project_id = _hb(handoff, "firebase", "project_id",
                     default=g(cfg, "firebase", "_project_id", "your-project-id"))
    bucket = _hb(handoff, "firebase", "storage_bucket",
                 default=g(cfg, "firebase", "storage_bucket",
                           f"{project_id}.firebasestorage.app"))
    if _hb(handoff, "firebase", "project_id"):
        info(f"From handoff: project '{project_id}', bucket '{bucket}'.")
    else:
        project_id = ask("Firebase project id", project_id)
        bucket = ask("Storage bucket", f"{project_id}.firebasestorage.app",
                     validate=v_bucket)
    return {"project_id": project_id, "bucket": bucket}


def section_service_account(fb, skip_system):
    hdr("Service account key (device credential)")
    dest = "/etc/petmonitor/firebase-service-account.json"
    info("The device uploads using a service-account key (separate from the web")
    info("config). In the Firebase Console: Project Settings -> Service Accounts")
    info("-> Generate New Private Key. Copy the JSON onto the Pi at:")
    info(f"    {dest}")
    if skip_system:
        warn("Non-Pi host: skipping service-account verification.")
        return dest
    while True:
        input(_c("0;37", "  Press Enter once the key file is in place (or type 'skip'): "))
        if not os.path.isfile(dest):
            try:
                resp = input(_c("0;37", "  File not found. Type 'skip' to continue anyway, or Enter to retry: ")).strip().lower()
            except EOFError:
                resp = "skip"
            if resp == "skip":
                warn("Continuing without a verified key; uploads will fail until it's placed.")
                return dest
            continue
        problem = verify_key(dest, fb["project_id"])
        if problem:
            err(problem)
            continue
        try:
            os.chmod(dest, 0o600)
        except PermissionError:
            subprocess.run(["sudo", "chmod", "600", dest], check=False)
        ok("service-account key verified and locked down (chmod 600)")
        return dest


def section_notifications(cfg, handoff):
    """In the bundle flow notifications come from the handoff; the only thing
    asked here is the SMTP password (kept off the PC by design)."""
    hb_notify = handoff.get("notify") if isinstance(handoff, dict) else None

    if hb_notify:
        hdr("Notifications (from handoff)")
        n = {
            "ntfy": dict(hb_notify.get("ntfy", {})),
            "pushover": dict(hb_notify.get("pushover", {})),
            "email": dict(hb_notify.get("email", {})),
        }
        enabled = [k for k in ("ntfy", "pushover", "email") if n[k].get("enabled")]
        info("Channels enabled on the PC: " + (", ".join(enabled) or "none"))
        em = n["email"]
        if em.get("enabled") and em.get("password_pending", False):
            info("\n  Email is enabled but its password was not stored on the PC.")
            em["password"] = ask("SMTP password / app password",
                                  em.get("password", ""), secret=True,
                                  allow_empty=False)
        em.pop("password_pending", None)
        n["email"] = em
        return n

    # No handoff -> full interactive flow (standalone path).
    return _notifications_interactive(cfg)


def _notifications_interactive(cfg):
    hdr("Notifications (critical alerts)")
    info("Alerts go over the cellular DATA connection. Enable ANY combination;")
    info("each enabled channel fires on every alert. Configure at LEAST one.")
    notify = {}

    info("\n  ntfy (https://ntfy.sh) - free, no account, buzzes loudly.")
    nt_en = ask_bool("Enable ntfy?", default=not bool(cfg))
    nt = {"enabled": nt_en,
          "server": g(cfg, "notify.ntfy", "server", "https://ntfy.sh"),
          "topic": g(cfg, "notify.ntfy", "topic", rand_topic())}
    if nt_en:
        nt["server"] = ask("ntfy server", nt["server"])
        nt["topic"] = ask("ntfy topic (long/unguessable; subscribe to it in the app)",
                          nt["topic"])
    notify["ntfy"] = nt

    info("\n  Pushover (https://pushover.net) - $4.99 one-time, repeats until ack.")
    po_en = ask_bool("Enable Pushover?", default=g(cfg, "notify.pushover", "enabled", False))
    po = {"enabled": po_en,
          "token": g(cfg, "notify.pushover", "token", "YOUR_PUSHOVER_APP_TOKEN"),
          "user_key": g(cfg, "notify.pushover", "user_key", "YOUR_PUSHOVER_USER_KEY"),
          "retry": g(cfg, "notify.pushover", "retry", 30),
          "expire": g(cfg, "notify.pushover", "expire", 7200),
          "sound": g(cfg, "notify.pushover", "sound", "alien")}
    if po_en:
        po["token"] = ask("Pushover app token", po["token"])
        po["user_key"] = ask("Pushover user key", po["user_key"])
        po["sound"] = ask("Alert sound", po["sound"])
    notify["pushover"] = po

    info("\n  Email (SMTP) - optional backup. Use a THROWAWAY account, never your")
    info("  personal password (Gmail: use a 16-char App Password).")
    em_en = ask_bool("Enable email?", default=g(cfg, "notify.email", "enabled", False))
    em = {"enabled": em_en,
          "smtp_host": g(cfg, "notify.email", "smtp_host", "smtp.gmail.com"),
          "smtp_port": g(cfg, "notify.email", "smtp_port", 587),
          "username": g(cfg, "notify.email", "username", "you@gmail.com"),
          "password": g(cfg, "notify.email", "password", "your-app-password"),
          "from": g(cfg, "notify.email", "from", "you@gmail.com"),
          "to": g(cfg, "notify.email", "to", [])}
    if em_en:
        em["smtp_host"] = ask("SMTP host", em["smtp_host"])
        em["smtp_port"] = ask_int("SMTP port", em["smtp_port"])
        em["username"] = ask("SMTP username", em["username"])
        em["password"] = ask("SMTP password / app password", em["password"], secret=True)
        em["from"] = ask("From address", em["username"])
        recips = ask("Recipient(s), comma-separated", ",".join(em["to"]) or "you@example.com")
        em["to"] = [r.strip() for r in recips.split(",") if r.strip()]
    notify["email"] = em

    if not (nt_en or po_en or em_en):
        warn("No notification channel enabled - a monitor that can't alert is useless.")
        if ask_bool("Go back and enable one now?", default=True):
            return _notifications_interactive(cfg)
    return notify


def section_thresholds(cfg, handoff):
    hdr("Thresholds & intervals")
    a = handoff.get("alerts", {}) if isinstance(handoff, dict) else {}
    iv = handoff.get("intervals", {}) if isinstance(handoff, dict) else {}
    if a or iv:
        info("Using thresholds from handoff (edit later in the dashboard or TOML).")
        return {
            "temp_high_f": a.get("temp_high_f", g(cfg, "alerts", "temp_high_f", 85.0)),
            "temp_low_f": a.get("temp_low_f", g(cfg, "alerts", "temp_low_f", 40.0)),
            "humidity_high": a.get("humidity_high", g(cfg, "alerts", "humidity_high", 85.0)),
            "cooldown": a.get("cooldown", g(cfg, "alerts", "cooldown", 900)),
            "sensor": iv.get("sensor", g(cfg, "intervals", "sensor", 60)),
        }
    info("Initial alert thresholds (also editable live from the dashboard).")
    return {
        "temp_high_f": ask_float("High temp alert (F)", g(cfg, "alerts", "temp_high_f", 85.0)),
        "temp_low_f": ask_float("Low temp alert (F)", g(cfg, "alerts", "temp_low_f", 40.0)),
        "humidity_high": ask_float("High humidity alert (%)", g(cfg, "alerts", "humidity_high", 85.0)),
        "cooldown": ask_int("Alert cooldown (s)", g(cfg, "alerts", "cooldown", 900)),
        "sensor": ask_int("Seconds between readings", g(cfg, "intervals", "sensor", 60)),
    }


def section_camera(cfg, fb, handoff, skip_system):
    hdr("Camera (optional pet photos)")
    hb_cam = handoff.get("camera") if isinstance(handoff, dict) else None
    if hb_cam:
        info("Using camera settings from handoff (enabled=%s)." % hb_cam.get("enabled", False))
        cam = dict(hb_cam)
        if cam.get("enabled") and "your-project-id" in fb["bucket"]:
            err("Camera enabled but bucket is still the placeholder; disabling.")
            cam["enabled"] = False
        return cam

    info("OPTIONAL. Photos need Firebase Cloud Storage, which requires the BLAZE")
    info("billing plan (credit card on file). The core monitor stays free.")
    en = ask_bool("Enable camera photos?", default=g(cfg, "camera", "enabled", False))
    cam = {
        "enabled": en,
        "width": g(cfg, "camera", "width", 1280),
        "height": g(cfg, "camera", "height", 960),
        "quality": g(cfg, "camera", "quality", 70),
        "interval": g(cfg, "camera", "interval", 600),
        "min_signal_dbm": g(cfg, "camera", "min_signal_dbm", -105),
        "photo_dir": g(cfg, "camera", "photo_dir", "/var/lib/petmonitor/photos"),
        "photo_db_path": g(cfg, "camera", "photo_db_path", "/var/lib/petmonitor/photos.db"),
        "buffer_max": g(cfg, "camera", "buffer_max", 200),
    }
    if en:
        if "your-project-id" in fb["bucket"]:
            err("Camera needs a real storage bucket, but the bucket is still the placeholder.")
            warn("Disabling camera. Re-run after setting a real bucket and enabling Blaze.")
            cam["enabled"] = False
        else:
            cam["interval"] = ask_int("Capture interval (s)", cam["interval"])
            if not skip_system and shutil.which("rpicam-jpeg") is None:
                warn("rpicam-jpeg not found on PATH; capture will fail until libcamera apps are present.")
    return cam


def section_cellular(cfg, handoff):
    hdr("Cellular (SIM7600G-H)")
    hb = handoff.get("cellular") if isinstance(handoff, dict) else None
    if hb:
        info("Using cellular settings from handoff.")
        return {"modem_port": hb.get("modem_port", "/dev/ttyUSB2"),
                "modem_baud": hb.get("modem_baud", 115200),
                "apn": hb.get("apn", "hologram")}
    return {
        "modem_port": ask("Modem AT port", g(cfg, "cellular", "modem_port", "/dev/ttyUSB2")),
        "modem_baud": ask_int("Modem baud", g(cfg, "cellular", "modem_baud", 115200)),
        "apn": ask("APN", g(cfg, "cellular", "apn", "hologram")),
    }


def verify_modem(skip_system):
    hdr("Cellular connectivity check")
    if skip_system:
        warn("Non-Pi host: skipping modem check.")
        return
    info("The SIM7600 must be in RNDIS mode (one-time: AT+CUSBPIDSWITCH=9011,1,1)")
    info("and ModemManager disabled. Checking for a usb0 IP...")
    try:
        out = subprocess.run(["ip", "addr", "show", "usb0"],
                             capture_output=True, text=True, timeout=5).stdout
        if "inet " in out:
            ok("usb0 has an IP address")
        else:
            warn("usb0 exists but has no IP yet (may need a reboot after the mode switch).")
    except Exception:
        warn("usb0 interface not found. See the README cellular setup; not required to finish.")


# --- assembling + writing -----------------------------------------------

def build_and_write(repo, answers, handoff_used):
    fb = answers["fb"]
    n = answers["notify"]
    th = answers["thresholds"]
    cam = answers["camera"]
    cell = answers["cellular"]

    sections = [
        ("device", {"id": answers["device_id"]}),
        ("sensor", {"i2c_bus": 1, "i2c_addr": Raw("0x76")}),
        ("intervals", {"sensor": th["sensor"]}),
        ("alerts", {"temp_high_f": th["temp_high_f"], "temp_low_f": th["temp_low_f"],
                    "humidity_high": th["humidity_high"], "cooldown": th["cooldown"]}),
        ("notify.pushover", n["pushover"]),
        ("notify.ntfy", n["ntfy"]),
        ("notify.email", n["email"]),
        ("camera", cam),
        ("status", {"led_enabled": True, "led_path": "/sys/class/leds/ACT",
                    "blink_ms": 1000, "stale_s": 10}),
        ("cellular", cell),
        ("firebase", {"cred_path": answers["cred_path"], "storage_bucket": fb["bucket"]}),
        ("buffer", {"db_path": "/var/lib/petmonitor/readings.db",
                    "state_path": "/var/lib/petmonitor/state.json"}),
    ]
    toml_path = os.path.join(repo, "petmonitor.toml")
    write_toml(toml_path, sections)
    ok(f"wrote {toml_path} (chmod 600)")

    # Standalone path only: if there's no handoff (PC wizard didn't run) and a
    # dashboard/ dir exists, also generate firebase-config.js for the all-on-Pi
    # flow. In the normal bundle flow the PC owns the dashboard, so we skip it.
    if not handoff_used and os.path.isdir(os.path.join(repo, "dashboard")):
        web = answers.get("web")
        if web:
            _write_dashboard_config(repo, web, answers["device_id"])
    return toml_path


def _write_dashboard_config(repo, web, device_id):
    import json as _json
    js = f"""// PetMonitor dashboard configuration. Generated by setup/wizard.py.
self.PETMONITOR_FIREBASE_CONFIG = {{
  apiKey: {_json.dumps(web["api_key"])},
  authDomain: {_json.dumps(web["auth_domain"])},
  projectId: {_json.dumps(web["project_id"])},
  storageBucket: {_json.dumps(web["bucket"])},
  appId: {_json.dumps(web["app_id"])},
}};
self.PETMONITOR_DEVICE_ID = {_json.dumps(device_id)};
"""
    js_path = os.path.join(repo, "dashboard", "firebase-config.js")
    atomic_write(js_path, js, mode=0o644)
    ok(f"wrote {js_path}")


# --- systemd install ----------------------------------------------------

def install_service(repo, user, skip_system):
    hdr("systemd service")
    if skip_system:
        warn("Non-Pi host: skipping service install.")
        return
    unit_src = os.path.join(repo, "petmonitor.service")
    subprocess.run(["sudo", "cp", unit_src, "/etc/systemd/system/petmonitor.service"], check=True)
    subprocess.run(["sudo", "systemctl", "daemon-reload"], check=True)
    subprocess.run(["sudo", "systemctl", "enable", "--now", "petmonitor"], check=True)
    ok("service installed, enabled and started")


# --- validation ---------------------------------------------------------

def validate(repo, toml_path, skip_system):
    hdr("Post-setup validation")
    results = []

    try:
        env = dict(os.environ, PETMONITOR_CONFIG=toml_path)
        check = subprocess.run(
            [sys.executable, "-c",
             "import config; "
             "assert 'your-project-id' not in (config.FIREBASE_STORAGE_BUCKET or ''); "
             "print('config-ok')"],
            cwd=repo, env=env, capture_output=True, text=True, timeout=20)
        if "config-ok" in check.stdout:
            results.append(("config loads cleanly", True))
        else:
            results.append((f"config load: {check.stderr.strip()[:120]}", False))
    except Exception as e:
        results.append((f"config load error: {e}", False))

    if not skip_system:
        try:
            env = dict(os.environ, PETMONITOR_CONFIG=toml_path)
            check = subprocess.run(
                [sys.executable, "-c",
                 "import config; from bme280 import BME280; "
                 "s=BME280(config.BME280_I2C_BUS, config.BME280_I2C_ADDR); "
                 "s.open(); r=s.read(); s.close(); "
                 "print('bme-ok', round(r['temperature_f'],1))"],
                cwd=repo, env=env, capture_output=True, text=True, timeout=20)
            if "bme-ok" in check.stdout:
                results.append((f"BME280 read ({check.stdout.split('bme-ok')[1].strip()} F)", True))
            else:
                results.append(("BME280 read failed (check wiring / i2cdetect -y 1)", False))
        except Exception as e:
            results.append((f"BME280 error: {e}", False))

        try:
            st = subprocess.run(["systemctl", "is-active", "petmonitor"],
                                capture_output=True, text=True).stdout.strip()
            results.append((f"service is-active: {st}", st == "active"))
        except Exception as e:
            results.append((f"service check error: {e}", False))

    print()
    for label, passed in results:
        (ok if passed else err)(label)
    return all(p for _, p in results)


def final_summary(handoff_used, skip_system):
    hdr("Next steps")
    if not handoff_used:
        info("Deploy the dashboard + rules from a machine with Node.js:")
        print("    firebase deploy --only hosting,firestore:rules,storage")
    info("Create dashboard logins: Firebase Console -> Authentication -> Users.")
    info("View device logs anytime:  journalctl -u petmonitor -f")
    if skip_system:
        warn("System steps were skipped (non-Pi host). Re-run ./setup.sh on the Pi.")


# --- main ---------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--venv", default="")
    ap.add_argument("--user", default=os.environ.get("USER", "petmonitor"))
    ap.add_argument("--handoff", default="")
    ap.add_argument("--skip-system", action="store_true")
    args = ap.parse_args()

    repo = os.path.abspath(args.repo)
    toml_path = os.path.join(repo, "petmonitor.toml")
    existing = load_existing_toml(toml_path)

    handoff_path = find_handoff(args.handoff, [repo, os.getcwd()])
    handoff = load_handoff(handoff_path)
    handoff_used = bool(handoff)

    print(_c("1;32", "\nPetMonitor device wizard"))
    if handoff_used:
        info(f"Using handoff bundle: {handoff_path}")
    elif existing:
        info("Existing petmonitor.toml found - press Enter at any prompt to keep a value.")

    answers = {}
    answers["device_id"] = section_device(existing, handoff)
    answers["fb"] = section_firebase(existing, handoff)
    answers["cred_path"] = section_service_account(answers["fb"], args.skip_system)
    answers["notify"] = section_notifications(existing, handoff)
    answers["thresholds"] = section_thresholds(existing, handoff)
    answers["camera"] = section_camera(existing, answers["fb"], handoff, args.skip_system)
    answers["cellular"] = section_cellular(existing, handoff)

    toml_path = build_and_write(repo, answers, handoff_used)
    verify_modem(args.skip_system)
    install_service(repo, args.user, args.skip_system)
    passed = validate(repo, toml_path, args.skip_system)
    final_summary(handoff_used, args.skip_system)

    print()
    if passed:
        ok("Setup complete.")
        return 0
    warn("Setup finished with warnings - review the validation results above.")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(130)
