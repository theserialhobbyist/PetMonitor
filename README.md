# PetMonitor

An RV / travel-trailer pet monitor built on a Raspberry Pi Zero 2 W. It
measures temperature, humidity, and pressure with a BME280 sensor and
uploads readings over 4G cellular to a Firebase dashboard. When conditions
exceed safe thresholds it sends a **critical push notification** to your
phone (Pushover, ntfy, and/or email) — designed to be impossible to miss.

The alert is a tiny request over the cellular **data** connection, so it
stays reliable even on weak signal (a few hundred bytes with patient
retries gets through where a normal app would time out). Pushover's
emergency priority even repeats until you acknowledge it.

> **Why not SMS?** An earlier design sent SMS directly from the modem, but
> Hologram device-originated SMS comes from a `+882` number that US
> carriers (e.g. T-Mobile) silently filter as spam — so it never arrived.
> Push notifications over data are both reliable and free of carrier/A2P
> registration headaches. See the notifications section below.

## Hardware

| Component | Connection | Purpose |
|-----------|-----------|---------|
| Raspberry Pi Zero 2 W | — | Main controller (64-bit, Cortex-A53) |
| BME280 | I2C bus 1 (GPIO 2/3, addr 0x76) | Temperature, humidity, pressure |
| SIM7600G-H 4G HAT (B) | USB (RNDIS, `usb0`) | Cellular data (Hologram SIM) |
| DC-DC converter | 12V → 5V | Power from trailer battery |

The SIM7600G-H connects over its **USB pogo pins**, not UART. In RNDIS
mode it appears as a network interface (`usb0`) that the device uses for
all data, including alert delivery.

### Wiring (BME280)

| BME280 Pin | Pi Pin | Notes |
|-----------|--------|-------|
| VIN / VCC | Pin 1 (3.3V) | |
| GND | Pin 9 (GND) | |
| SDA | Pin 3 (GPIO 2) | I2C data |
| SCL | Pin 5 (GPIO 3) | I2C clock |

Address 0x76 = SDO tied to GND (set `i2c_addr` to `0x77` if SDO → VCC).

## Software Setup

The guided installer runs in **two stages, on two machines**: first a Firebase +
dashboard wizard on your computer, then a device wizard on the Pi. The first
stage produces a *handoff bundle* you copy to the Pi, so you only answer the
questions once.

### Stage 1 — on your computer (`firebase-setup.py`)

On the machine where you deploy the dashboard (it has Node.js and this repo):

```bash
python firebase-setup.py
```

It will:

- collect your device id, Firebase web config, notification channels,
  thresholds, optional camera, and cellular settings (everything **except** the
  SMTP password, which you enter on the Pi),
- write `dashboard/firebase-config.js`,
- run `firebase deploy --only hosting,firestore:rules,storage` if
  `firebase-tools` is installed (guiding `firebase login` / `.firebaserc` if
  needed), or print the exact commands otherwise, and
- generate a **`petmonitor-pi-bundle/`** folder with everything the Pi needs
  (`petmonitor-handoff.json` + a `READ-ME-FIRST.txt`).

You also create the Firebase project + enable Auth/Firestore/Storage (the wizard
walks you through it) and generate the **service-account key** (kept out of the
bundle because it's secret — you copy it to the Pi separately).

### Stage 2 — on the Raspberry Pi (`./setup.sh`)

Flash **Raspberry Pi OS Lite (64-bit, Bookworm)**, wire up the BME280, copy the
bundle (and the service-account key) over, then:

```bash
git clone <your-fork-url> ~/PetMonitor
cd ~/PetMonitor
cp -r ~/petmonitor-pi-bundle .     # the folder from stage 1
./setup.sh
```

`./setup.sh` will:

- install system packages and enable the I2C + serial interfaces,
- create the Python virtual environment and install dependencies,
- set up the onboard ACT-LED permissions (tmpfiles + `gpio` group),
- **auto-detect the bundle** and pre-fill every prompt — just press Enter to
  accept each value (it only asks for the SMTP password, if email is enabled),
- generate `petmonitor.toml`, verify your service-account key (parses + project
  id matches), check the cellular `usb0` link,
- install + start the `petmonitor` systemd service, and
- run **post-setup checks** (config loads, BME280 reads, service active).

Both wizards are **safe to re-run** — press Enter to keep existing values;
existing files are backed up to `*.bak`. If you skip stage 1, `./setup.sh`
falls back to asking for everything itself.

<details>
<summary><strong>Advanced / manual setup</strong> (do it all by hand instead of the wizards)</summary>

### 1. Raspberry Pi OS

Flash **Raspberry Pi OS Lite (64-bit, Bookworm)**. Configure SSH, Wi-Fi,
hostname, and username during imaging.

```bash
# Enable I2C, disable the serial console
sudo raspi-config        # Interface Options -> I2C -> Enable
                         # Interface Options -> Serial -> login shell NO, hardware YES

# Install system packages
# (i2c-tools is NOT installed by default on Lite -- it provides i2cdetect)
sudo apt update
sudo apt install -y python3-full i2c-tools ppp

# Create a virtual environment (system site packages for RPi libs)
python3 -m venv --system-site-packages ~/petmonitor-venv
source ~/petmonitor-venv/bin/activate
pip install smbus2 pyserial requests "PyJWT[crypto]"

# Create data directories
sudo mkdir -p /var/lib/petmonitor /etc/petmonitor
sudo chown "$USER:$USER" /var/lib/petmonitor
```

Wire up the BME280 (see the wiring table above) and confirm it is detected
before continuing:

```bash
i2cdetect -y 1     # expect a device at 0x76 (or 0x77 if SDO -> VCC)
```

### 2. Cellular (SIM7600G-H, RNDIS mode)

```bash
# Switch the modem to RNDIS so it auto-connects as usb0 on boot
# (run once; the modem reboots into this mode)
#   AT+CUSBPIDSWITCH=9011,1,1   via /dev/ttyUSB2

# ModemManager grabs the serial port; disable it
sudo systemctl disable --now ModemManager
```

Insert the Hologram SIM. After a reboot, `ip addr show usb0` should show a
cellular IP. You can verify the modem on `/dev/ttyUSB2` with `lsusb`
(expect `1e0e:9011`, the RNDIS product id).

### 3. Firebase project

1. Create a project at [console.firebase.google.com](https://console.firebase.google.com).
   The free **Spark plan** is all you need — no billing/credit card required.
2. Enable **Firestore**, **Hosting**, and **Storage** (Storage is used once
   the camera feature is added).
3. **Authentication → Sign-in method →** enable **Email/Password**.
4. **Authentication → Users → Add user:** create an account for each person
   who should see the dashboard by entering their **email and a password**,
   then share those credentials with them. There is no public sign-up — the
   dashboard has no registration page, so only accounts you create here can
   log in. To remove someone's access later, delete their user here.
5. **Service account key (device only):** Project Settings → Service
   Accounts → Generate New Private Key. Copy it to the Pi as
   `/etc/petmonitor/firebase-service-account.json` and lock it down:
   ```bash
   sudo chmod 600 /etc/petmonitor/firebase-service-account.json
   ```
   **Never commit this file.** See [SECURITY.md](SECURITY.md).

### 4. Configure the device

```bash
cp petmonitor.toml.example petmonitor.toml
nano petmonitor.toml     # set device id, notification channels, bucket, etc.
```

All per-user settings live in `petmonitor.toml` (git-ignored). Nothing
personal is hardcoded in the Python source. Set up at least one
notification channel here (see the next section).

### 4a. Configure notifications (critical alerts)

Alerts are delivered over the cellular **data** connection. Enable **any
combination** of the three channels in `petmonitor.toml`; each enabled
channel fires on every alert, all sharing one cooldown. **Configure at
least one** — the device logs a loud error (and a future status LED will
blink red) if none is usable.

| Channel | Cost | Credentials | "Can't miss it" | Setup effort |
|---------|------|-------------|-----------------|--------------|
| **ntfy** | Free | **None** | Buzzes loudly (urgent), no repeat-until-ack | Easiest — pick a random topic, subscribe in the app |
| **Pushover** | $4.99 one-time/platform | API token (revocable) | **Yes** — emergency priority repeats until acknowledged, can override Do-Not-Disturb | Account → create an App (token) → copy User Key |
| **Email** | Free | SMTP login (a real password) | Depends on your mail app | Hardest — SMTP credentials in config |

**Recommendation:**
- **ntfy** is the easiest and is genuinely reliable — it needs **no account
  and no credentials**, just a randomly-named topic. This is the suggested
  default.
- **Pushover** is the best choice for life-safety because its emergency
  priority **repeats until you acknowledge it**. It uses a revocable API
  token, not a password.
- **Email** is an optional backup. Because it asks you to put real SMTP
  credentials in `petmonitor.toml`, **do not use your personal email
  password.** If you want email, use a **dedicated throwaway email account**
  (e.g. a new Gmail used only for this device) or an **API-based provider**
  (Brevo, Resend, SMTP2GO) so a leaked config never exposes a real inbox.
  For Gmail, you must use a 16-char *App Password* (Google Account →
  Security → 2-Step Verification → App passwords), never your login password.

The two push channels (ntfy + Pushover) already give you redundancy without
any email credentials, so email is entirely optional.

Thresholds (`temp_high_f`, etc.) are the *initial* values; you can also
adjust them live from the dashboard, and the device honors and caches those
edits across reboots.

### 5. Configure the dashboard

```bash
cd dashboard
cp firebase-config.example.js firebase-config.js
nano firebase-config.js  # paste your Firebase web config + device id
```

Find the web config in the Firebase Console: Project Settings → General →
Your apps → Web app → SDK setup. The web config is **not secret** (it ships
in the browser); your data is protected by the security rules instead.
`firebase-config.js` is git-ignored but still deploys to Hosting.

### 6. Deploy dashboard + rules

```bash
npm install -g firebase-tools
firebase login
firebase deploy --only hosting,firestore:rules,storage
```

That's the entire deploy. Everything runs on the free Spark plan. Critical
alerts are delivered by the device itself over its data connection (see
`notifier.py`), so they don't depend on any cloud backend.

### 7. Install the system service

```bash
sudo cp petmonitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now petmonitor

sudo systemctl status petmonitor
journalctl -u petmonitor -f
```

</details>

### Status LED (onboard ACT LED) — optional but recommended

The Pi's onboard green **ACT LED** is used as a "program alive" indicator: it
**blinks at ~1 Hz while PetMonitor is running** and **goes dark if the program
stops or hangs**. The SIM7600 HAT already shows power and network status, so
this just answers "is the monitor itself running?" at a glance — no extra
hardware needed.

While the service is running, the ACT LED no longer shows its default SD-card
activity. The feature is enabled by default (`[status] led_enabled = true`).

`./setup.sh` configures this automatically. To do it by hand: the service user
must be in the `gpio` group, and the LED's sysfs files must be group-writable.
The ACT LED registers very early in boot (before udev rules run), so we set the
permissions with **systemd-tmpfiles** instead of a udev rule — it applies
deterministically on every boot:

```bash
sudo cp petmonitor-leds.conf /etc/tmpfiles.d/
sudo usermod -aG gpio petmonitor
sudo systemd-tmpfiles --create /etc/tmpfiles.d/petmonitor-leds.conf
sudo systemctl restart petmonitor
```

As a safety net, the service unit also re-applies the permissions as root in an
`ExecStartPre` step, so the LED works even if the tmpfiles rule didn't apply.

If you skip this, PetMonitor still runs normally — it just logs a one-time
warning and leaves the LED alone. To disable the feature entirely, set
`led_enabled = false` under `[status]` in `petmonitor.toml`. On older kernels
where the LED is named `led0` instead of `ACT`, set
`led_path = "/sys/class/leds/led0"`.

Verify the permissions took effect (expect group `gpio` and `rw` for group):

```bash
ls -l /sys/class/leds/ACT/brightness   # -rw-rw-r-- 1 root gpio ...
```

## Optional: Camera (Blaze plan)

Pet photos are an **optional** feature that is **disabled by default**. The core
monitor (sensor readings, alerts, dashboard) runs entirely on Firebase's free
Spark plan with no credit card. Photos are the one exception.

**Why it needs Blaze:** As of **Feb 3, 2026**, Firebase Cloud Storage requires
the **Blaze (pay-as-you-go) billing plan** — the free Spark plan can no longer
serve a Storage bucket. (This is the same reason this project dropped Cloud
Functions.) Blaze has an "always free" tier (~5 GB stored, ~100 GB/mo download
in US multi-regions), so low-res photos at 24 h retention cost about **$0** in
practice — but Blaze **requires a credit card on file**.

If you want photos, opt in on your own deployment:

1. **Upgrade to Blaze** in the Firebase Console (Settings → Usage and billing).
2. **Set a budget + alert** (Billing → Budgets & alerts) so you're warned of
   any unexpected charges.
3. **Confirm the camera works** on the Pi — capture uses the system
   `rpicam-jpeg` binary, which ships with Pi OS Bookworm:

   ```bash
   # Enable the camera interface if needed
   sudo raspi-config            # Interface Options -> Camera (or legacy off)
   # Smoke test
   rpicam-jpeg -o /tmp/test.jpg --width 1280 --height 960 -n -t 1500
   ```

4. **Enable it in `petmonitor.toml`** and set your *real* Storage bucket name:

   ```toml
   [firebase]
   storage_bucket = "your-project-id.firebasestorage.app"

   [camera]
   enabled = true
   ```

   > ⚠️ **Use your actual bucket name** — the example ships with the literal
   > placeholder `your-project-id.firebasestorage.app`. If you leave it, photo
   > uploads fail with `404 Not Found` (the bucket doesn't exist) while sensor
   > readings keep working. Find the exact name in **Firebase Console →
   > Storage** (shown as `gs://<bucket>`); it is usually
   > `<your-project-id>.firebasestorage.app`, but older projects use
   > `<your-project-id>.appspot.com`.

5. Restart the service: `sudo systemctl restart petmonitor`.

How it behaves once enabled: a photo is captured every `interval` seconds
(default 10 min), buffered locally, and uploaded **only after** sensor data and
**only when the cellular signal is adequate** (`min_signal_dbm`) — sensor data
always has priority. Photos older than 24 h are pruned from Storage, Firestore,
and the local SD card automatically. Photos stay private: the dashboard fetches
them through authenticated `getDownloadURL()` links governed by `storage.rules`.

**Pausing photos from the dashboard:** once the camera feature is active, a
**Photo uploads** toggle appears in the dashboard's Alert Settings. Turning it
off tells the device (on its next config refresh, within ~1 min) to stop
capturing and uploading photos — saving cellular data when you don't need them
(e.g. while you're in the RV). Sensor readings and alerts are unaffected. The
setting is stored in Firestore (`config.photosEnabled`), cached on the device,
and survives reboots and offline periods. This is a soft runtime switch layered
on top of the TOML `[camera] enabled` feature flag; it does not require editing
files on the Pi.

## Configuration reference

### Required edits before first run

`petmonitor.toml` is copied from `petmonitor.toml.example` and ships with
**placeholder values**. At minimum, review/replace these before the device is
useful — anything left as a placeholder will silently misbehave (e.g. a wrong
bucket → `404` photo uploads, an unconfigured channel → no alerts):

| Key | Placeholder / default | You must… |
|-----|----------------------|-----------|
| `device.id` | `petmonitor-01` | Match this to `DEVICE_ID` in `dashboard/firebase-config.js`, or the dashboard won't find your device |
| `firebase.cred_path` | `/etc/petmonitor/firebase-service-account.json` | Place your service-account key here (chmod 600); without it nothing uploads |
| `firebase.storage_bucket` | `your-project-id.firebasestorage.app` | **Camera only** — set your real bucket (Console → Storage). Placeholder → `404` photo uploads |
| At least one `notify.*` channel | all `enabled = false` | Enable + configure Pushover, ntfy, **or** email — a monitor that can't alert is useless |
| `notify.pushover.token` / `user_key` | `YOUR_PUSHOVER_*` | Real Pushover app token + user key (if using Pushover) |
| `notify.ntfy.topic` | `petmonitor-XXXXXX-rv-alerts` | A long, unguessable topic you also subscribe to (if using ntfy) |
| `notify.email.username` / `password` | `you@gmail.com` / `your-app-password` | Real SMTP creds — use an **app password**, never your login (if using email) |
| `cellular.apn` | `hologram` | Your SIM provider's APN if not Hologram |

Tip: after editing, restart and watch the logs to confirm there are no
placeholder-related errors:

```bash
sudo systemctl restart petmonitor
journalctl -u petmonitor -f
```

### Full key reference

Edit `petmonitor.toml` (see `petmonitor.toml.example` for the full file):

| Section / key | Default | Description |
|---------------|---------|-------------|
| `device.id` | petmonitor-01 | Unique device id (must match dashboard) |
| `sensor.i2c_addr` | 0x76 | BME280 I2C address |
| `intervals.sensor` | 60 | Seconds between readings |
| `alerts.temp_high_f` | 85 | High-temp threshold (°F) — also editable in dashboard |
| `alerts.temp_low_f` | 40 | Low-temp threshold (°F) — also editable in dashboard |
| `alerts.humidity_high` | 85 | High-humidity threshold (%) — also editable in dashboard |
| `alerts.cooldown` | 900 | Seconds between repeat alerts (shared by all channels) |
| `notify.pushover.enabled` | false | Enable Pushover push notifications |
| `notify.pushover.expire` | 7200 | Emergency repeat window, seconds (2 h) |
| `notify.ntfy.enabled` | false | Enable ntfy push notifications |
| `notify.email.enabled` | false | Enable email alerts |
| `camera.enabled` | false | Enable optional photos (requires Firebase Blaze) |
| `camera.interval` | 600 | Seconds between photo captures (10 min) |
| `camera.min_signal_dbm` | -105 | Skip photo upload below this signal (data first) |
| `cellular.modem_port` | /dev/ttyUSB2 | Modem AT command port |
| `firebase.cred_path` | /etc/petmonitor/… | Service account key path |
| `buffer.state_path` | /var/lib/petmonitor/state.json | Cache for live dashboard thresholds |

A few keys can also be overridden by environment variables in the systemd
unit: `PETMONITOR_CONFIG`, `PETMONITOR_DEVICE_ID`, `FIREBASE_CRED`,
`FIREBASE_BUCKET`, `PETMONITOR_MODEM_PORT`.

## Project structure

```
PetMonitor/
├── main.py                  # Main application loop
├── config.py                # Loads petmonitor.toml
├── petmonitor.toml.example  # Config template (copy to petmonitor.toml)
├── bme280.py                # BME280 sensor driver
├── camera.py                # Optional Pi Camera capture (rpicam-jpeg)
├── cellular.py              # SIM7600G-H modem (RNDIS) manager
├── local_buffer.py          # SQLite local data buffer
├── photo_buffer.py          # Optional photo disk + SQLite buffer
├── uploader.py              # Firestore + Storage upload (REST + PyJWT)
├── notifier.py              # Critical alerts: Pushover / ntfy / email over data
├── config_store.py          # Live thresholds (Firestore > state cache > TOML)
├── status.py                # Device status indicator + onboard ACT LED heartbeat
├── requirements.txt
├── firebase-setup.py        # Stage 1 (PC): Firebase config + deploy + bundle
├── setup.sh                 # Stage 2 (Pi): bootstrap -> device wizard
├── setup/wizard.py          # Pi wizard: config + service install + validation
├── setup/common.py          # Shared wizard helpers (prompts, TOML, handoff)
├── petmonitor.service       # systemd unit
├── petmonitor-leds.conf     # tmpfiles: gpio group access to the ACT LED
├── firebase.json            # Firebase project config
├── firestore.rules          # Firestore security rules (auth required)
├── storage.rules            # Storage security rules (auth required)
└── dashboard/               # Web dashboard (Firebase Hosting)
    ├── index.html
    ├── style.css
    ├── auth.js                     # Login gate
    ├── app.js
    ├── firebase-config.example.js  # Config template (copy to firebase-config.js)
    └── manifest.json
```

## Estimated monthly cost

| Service | Cost |
|---------|------|
| Hologram SIM data + fee | ~$1.50 |
| Firebase (Spark free tier) | $0 |
| Notifications (ntfy + email) | $0 |
| Pushover (optional, recommended) | $4.99 one-time per phone |
| Camera photos (optional, Blaze) | ~$0 (within always-free tier; card required) |
| **Baseline** | **~$1.50/month** |

The baseline monitor runs entirely on the free Spark plan — no credit card, no
surprise bills. Notifications over data have **no per-message cost**. Pushover
is a one-time $4.99 app purchase if you want its repeat-until-acknowledged
emergency alerts; ntfy + email are completely free. The **optional camera**
feature requires the Firebase Blaze plan (credit card on file); low-res photos
at 24 h retention stay within Blaze's always-free tier, so actual cost is ≈ $0 —
see [Optional: Camera](#optional-camera-blaze-plan).

## Security

The dashboard requires email/password sign-in and the Firestore/Storage
rules deny all unauthenticated access. See [SECURITY.md](SECURITY.md) for
details and the secrets checklist before publishing.
