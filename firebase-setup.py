#!/usr/bin/env python3
"""PetMonitor PC-side setup wizard (Firebase + dashboard).

Run this on the computer where you deploy the dashboard (it has Node.js / the
repo). It:

  1. Collects your Firebase web config + device id and most device settings
     (notifications, thresholds, camera, cellular) -- everything EXCEPT the SMTP
     password, which you enter later on the Pi.
  2. Writes dashboard/firebase-config.js.
  3. Runs `firebase deploy` (hosting + Firestore/Storage rules) if firebase-tools
     is available; otherwise prints the exact commands.
  4. Generates a handoff bundle folder (petmonitor-pi-bundle/) that you copy to
     the Pi, where `./setup.sh` reads it to finish device setup.

Stdlib-only; runs with system Python (no venv needed on the PC):
    python firebase-setup.py

The service-account key is the one real secret and is NOT placed in the bundle:
the wizard guides you to download it and copy it to the Pi separately.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "setup"))
from common import (  # noqa: E402
    _c, hdr, info, ok, warn, err,
    ask, ask_bool, ask_int, ask_float, v_bucket, rand_topic,
    atomic_write, load_existing_toml, g,
    HANDOFF_NAME, HANDOFF_VERSION,
)


def running_on_pi():
    if os.path.isfile("/etc/rpi-issue"):
        return True
    try:
        with open("/proc/device-tree/model") as f:
            return "raspberry" in f.read().lower()
    except Exception:
        return False


# =======================================================================
# Sections
# =======================================================================

def section_device(cfg):
    hdr("Device identity")
    info("A unique id for this monitor (Firestore doc id + dashboard). It must")
    info("match what you enter on the Pi. Lowercase letters, numbers, dashes.")
    return ask("Device id", g(cfg, "device", "id", "petmonitor-01"))


def section_firebase(cfg):
    hdr("Firebase web config")
    info("From the Firebase Console: Project Settings -> General -> Your apps ->")
    info("Web app -> SDK setup -> Config. NOT secret (ships in the browser).")
    project_id = ask("Firebase project id", "your-project-id")
    api_key = ask("Web API key", "YOUR_WEB_API_KEY")
    app_id = ask("App id", "YOUR_APP_ID")
    auth_domain = ask("Auth domain", f"{project_id}.firebaseapp.com")
    bucket = ask("Storage bucket", f"{project_id}.firebasestorage.app", validate=v_bucket)
    return {"project_id": project_id, "api_key": api_key, "app_id": app_id,
            "auth_domain": auth_domain, "bucket": bucket}


def section_notifications(cfg):
    hdr("Notifications (critical alerts)")
    info("Enable ANY combination; configure at LEAST one. Entered here on the PC")
    info("EXCEPT the SMTP password -- you'll type that on the Pi for safety.")
    notify = {}

    info("\n  ntfy (https://ntfy.sh) - free, no account, buzzes loudly.")
    nt_en = ask_bool("Enable ntfy?", default=True)
    nt = {"enabled": nt_en, "server": "https://ntfy.sh", "topic": rand_topic()}
    if nt_en:
        nt["server"] = ask("ntfy server", nt["server"])
        nt["topic"] = ask("ntfy topic (long/unguessable; subscribe in the app)", nt["topic"])
    notify["ntfy"] = nt

    info("\n  Pushover (https://pushover.net) - $4.99 one-time, repeats until ack.")
    po_en = ask_bool("Enable Pushover?", default=False)
    po = {"enabled": po_en, "token": "", "user_key": "", "retry": 30,
          "expire": 7200, "sound": "alien"}
    if po_en:
        po["token"] = ask("Pushover app token", "YOUR_PUSHOVER_APP_TOKEN")
        po["user_key"] = ask("Pushover user key", "YOUR_PUSHOVER_USER_KEY")
        po["sound"] = ask("Alert sound", "alien")
    notify["pushover"] = po

    info("\n  Email (SMTP) - optional backup. Use a THROWAWAY account.")
    em_en = ask_bool("Enable email?", default=False)
    em = {"enabled": em_en, "smtp_host": "smtp.gmail.com", "smtp_port": 587,
          "username": "", "from": "", "to": [], "password_pending": False}
    if em_en:
        em["smtp_host"] = ask("SMTP host", em["smtp_host"])
        em["smtp_port"] = ask_int("SMTP port", em["smtp_port"])
        em["username"] = ask("SMTP username", "you@gmail.com")
        em["from"] = ask("From address", em["username"])
        recips = ask("Recipient(s), comma-separated", "you@example.com")
        em["to"] = [r.strip() for r in recips.split(",") if r.strip()]
        em["password_pending"] = True  # entered on the Pi
        info("  (You'll enter the SMTP password on the Pi.)")
    notify["email"] = em

    if not (nt_en or po_en or em_en):
        warn("No channel enabled - a monitor that can't alert is useless.")
        if ask_bool("Enable one now?", default=True):
            return section_notifications(cfg)
    return notify


def section_thresholds(cfg):
    hdr("Thresholds & intervals")
    return {
        "temp_high_f": ask_float("High temp alert (F)", 85.0),
        "temp_low_f": ask_float("Low temp alert (F)", 40.0),
        "humidity_high": ask_float("High humidity alert (%)", 85.0),
        "cooldown": ask_int("Alert cooldown (s)", 900),
        "sensor": ask_int("Seconds between readings", 60),
    }


def section_camera(cfg, fb):
    hdr("Camera (optional pet photos)")
    info("OPTIONAL. Needs Firebase Cloud Storage = the BLAZE billing plan")
    info("(credit card). Core monitor stays free. ~$0 within Blaze's free tier.")
    en = ask_bool("Enable camera photos?", default=False)
    cam = {"enabled": en, "width": 1280, "height": 960, "quality": 70,
           "interval": 600, "min_signal_dbm": -105,
           "photo_dir": "/var/lib/petmonitor/photos",
           "photo_db_path": "/var/lib/petmonitor/photos.db", "buffer_max": 200}
    if en:
        if "your-project-id" in fb["bucket"]:
            err("Camera needs a real bucket; the bucket is still the placeholder. Disabling.")
            cam["enabled"] = False
        else:
            cam["interval"] = ask_int("Capture interval (s)", cam["interval"])
    return cam


def section_cellular(cfg):
    hdr("Cellular (SIM7600G-H)")
    return {"modem_port": ask("Modem AT port", "/dev/ttyUSB2"),
            "modem_baud": ask_int("Modem baud", 115200),
            "apn": ask("APN", "hologram")}


# =======================================================================
# Dashboard config + deploy
# =======================================================================

def write_dashboard_config(repo, fb, device_id):
    js = f"""// PetMonitor dashboard configuration. Generated by firebase-setup.py.
self.PETMONITOR_FIREBASE_CONFIG = {{
  apiKey: {json.dumps(fb["api_key"])},
  authDomain: {json.dumps(fb["auth_domain"])},
  projectId: {json.dumps(fb["project_id"])},
  storageBucket: {json.dumps(fb["bucket"])},
  appId: {json.dumps(fb["app_id"])},
}};
self.PETMONITOR_DEVICE_ID = {json.dumps(device_id)};
"""
    path = os.path.join(repo, "dashboard", "firebase-config.js")
    atomic_write(path, js, mode=0o644)
    ok(f"wrote {path}")


_DEPLOY_CMD = ["firebase", "deploy", "--only", "hosting,firestore:rules,storage"]


def deploy(repo, fb):
    hdr("Deploy dashboard + rules")
    firebase = shutil.which("firebase")
    if not firebase:
        warn("firebase-tools not found. Deploy manually from this folder:")
        print("    npm install -g firebase-tools")
        print("    firebase login")
        print("    " + " ".join(_DEPLOY_CMD))
        return False

    if not ask_bool("Run 'firebase deploy' now?", default=True):
        info("Skipping deploy. Run it later: " + " ".join(_DEPLOY_CMD))
        return False

    _ensure_firebaserc(repo, fb["project_id"])

    for attempt in (1, 2):
        info("Running: " + " ".join(_DEPLOY_CMD))
        rc = subprocess.run(_DEPLOY_CMD, cwd=repo).returncode
        if rc == 0:
            ok("dashboard + rules deployed")
            return True
        if attempt == 1:
            warn("Deploy failed. This is usually a login issue - trying 'firebase login'.")
            subprocess.run(["firebase", "login"], cwd=repo)
        else:
            err("Deploy still failing. Run it manually once logged in:")
            print("    " + " ".join(_DEPLOY_CMD))
    return False


def _ensure_firebaserc(repo, project_id):
    path = os.path.join(repo, ".firebaserc")
    if os.path.isfile(path):
        return
    if ask_bool(f"No .firebaserc found. Create one for project '{project_id}'?", default=True):
        atomic_write(path, json.dumps(
            {"projects": {"default": project_id}}, indent=2) + "\n", mode=0o644)
        ok("wrote .firebaserc")


# =======================================================================
# Bundle
# =======================================================================

def write_bundle(repo, bundle_dir, answers, deployed):
    hdr("Pi handoff bundle")
    os.makedirs(bundle_dir, exist_ok=True)

    fb = answers["fb"]
    handoff = {
        "version": HANDOFF_VERSION,
        "device_id": answers["device_id"],
        "firebase": {"project_id": fb["project_id"], "storage_bucket": fb["bucket"]},
        "notify": answers["notify"],
        "alerts": {k: answers["thresholds"][k] for k in
                   ("temp_high_f", "temp_low_f", "humidity_high", "cooldown")},
        "intervals": {"sensor": answers["thresholds"]["sensor"]},
        "camera": answers["camera"],
        "cellular": answers["cellular"],
    }
    hpath = os.path.join(bundle_dir, HANDOFF_NAME)
    atomic_write(hpath, json.dumps(handoff, indent=2) + "\n", mode=0o600)
    ok(f"wrote {hpath}")

    # Informational copy of the dashboard config (non-secret).
    src_js = os.path.join(repo, "dashboard", "firebase-config.js")
    if os.path.isfile(src_js):
        shutil.copy2(src_js, os.path.join(bundle_dir, "firebase-config.js"))

    email_pending = answers["notify"].get("email", {}).get("password_pending", False)
    readme = _readme_text(answers["device_id"], fb, deployed, email_pending)
    atomic_write(os.path.join(bundle_dir, "READ-ME-FIRST.txt"), readme, mode=0o644)
    ok(f"bundle ready: {bundle_dir}")
    return bundle_dir


def _readme_text(device_id, fb, deployed, email_pending):
    smtp_line = ("\n  - You WILL be asked for your SMTP password during ./setup.sh "
                 "(it was intentionally not stored here).\n" if email_pending else "\n")
    deploy_line = ("The dashboard + rules were already deployed from your computer.\n"
                   if deployed else
                   "NOTE: the dashboard was NOT deployed yet. From your computer run:\n"
                   "    firebase deploy --only hosting,firestore:rules,storage\n")
    return f"""PetMonitor - Pi setup bundle
============================

Device id : {device_id}
Project   : {fb['project_id']}
Bucket    : {fb['storage_bucket'] if 'storage_bucket' in fb else fb['bucket']}

{deploy_line}
To finish setup ON THE RASPBERRY PI:

  1. Copy this entire folder to the Pi, e.g.:
       scp -r petmonitor-pi-bundle petmonitor@<pi-host>:~/

  2. Copy your SERVICE-ACCOUNT KEY to the Pi SEPARATELY (it is secret and is
     deliberately NOT in this bundle). In the Firebase Console:
       Project Settings -> Service Accounts -> Generate New Private Key
     Then:
       scp firebase-service-account.json petmonitor@<pi-host>:/tmp/
       ssh petmonitor@<pi-host> 'sudo mkdir -p /etc/petmonitor && \\
         sudo mv /tmp/firebase-service-account.json /etc/petmonitor/ && \\
         sudo chmod 600 /etc/petmonitor/firebase-service-account.json'

  3. On the Pi, run the installer from the PetMonitor repo. Put this bundle
     folder next to setup.sh (or pass --handoff):
       cd ~/PetMonitor
       cp -r ~/petmonitor-pi-bundle .
       ./setup.sh
     The installer auto-detects this bundle and pre-fills every prompt -- just
     press Enter to accept each value.{smtp_line}
  4. Don't forget: create dashboard logins in the Firebase Console under
     Authentication -> Users.

You can delete this bundle after setup completes.
"""


# =======================================================================
# main
# =======================================================================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--bundle", default="")
    args = ap.parse_args()

    repo = os.path.abspath(args.repo)
    bundle_dir = os.path.abspath(args.bundle) if args.bundle else \
        os.path.join(repo, "petmonitor-pi-bundle")

    print(_c("1;32", "\nPetMonitor cloud + dashboard wizard (run on your computer)"))
    if running_on_pi():
        warn("This looks like a Raspberry Pi. Run this on your COMPUTER instead;")
        warn("on the Pi run ./setup.sh. Continuing anyway if you insist.")
        if not ask_bool("Continue here?", default=False):
            return 1

    cfg = load_existing_toml(os.path.join(repo, "petmonitor.toml"))

    info("First, in the Firebase Console (https://console.firebase.google.com):")
    info("  - create the project; enable Firestore, Hosting, and Storage;")
    info("  - Authentication -> enable Email/Password.")
    input(_c("0;37", "  Press Enter when ready to continue... "))

    answers = {}
    answers["device_id"] = section_device(cfg)
    answers["fb"] = section_firebase(cfg)
    answers["notify"] = section_notifications(cfg)
    answers["thresholds"] = section_thresholds(cfg)
    answers["camera"] = section_camera(cfg, answers["fb"])
    answers["cellular"] = section_cellular(cfg)

    write_dashboard_config(repo, answers["fb"], answers["device_id"])
    deployed = deploy(repo, answers["fb"])
    write_bundle(repo, bundle_dir, answers, deployed)

    hdr("Done on the PC")
    info("Next: copy the bundle folder (and your service-account key) to the Pi,")
    info("then run ./setup.sh there. See the bundle's READ-ME-FIRST.txt.")
    if not deployed:
        warn("Remember to deploy: firebase deploy --only hosting,firestore:rules,storage")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(130)
