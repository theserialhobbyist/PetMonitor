#!/usr/bin/env bash
#
# PetMonitor setup bootstrap.
#
# Installs system prerequisites, enables the I2C + serial interfaces, creates
# the Python virtual environment, sets up the onboard ACT LED permissions, and
# then hands off to the interactive Python wizard (setup/wizard.py) which
# generates petmonitor.toml + dashboard/firebase-config.js, installs the
# systemd service, and runs post-setup validation.
#
# Safe to re-run: every step is guarded and becomes a no-op once satisfied.
#
# Usage:
#   ./setup.sh                 # full setup
#   ./setup.sh --skip-system   # skip apt/raspi-config/tmpfiles (config only)
#
set -euo pipefail

# --- locate the repo (this script's dir) --------------------------------
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

VENV_DIR="${PETMONITOR_VENV:-$HOME/petmonitor-venv}"
SERVICE_USER="${SUDO_USER:-$USER}"
SKIP_SYSTEM=0
HANDOFF=""
while [ $# -gt 0 ]; do
    case "$1" in
        --skip-system) SKIP_SYSTEM=1 ;;
        --handoff) shift; HANDOFF="${1:-}" ;;
        --handoff=*) HANDOFF="${1#*=}" ;;
    esac
    shift
done

# --- pretty output ------------------------------------------------------
if [ -t 1 ]; then
    C_INFO=$'\033[0;36m'; C_OK=$'\033[0;32m'; C_WARN=$'\033[0;33m'
    C_ERR=$'\033[0;31m'; C_RST=$'\033[0m'
else
    C_INFO=''; C_OK=''; C_WARN=''; C_ERR=''; C_RST=''
fi
info() { echo "${C_INFO}==>${C_RST} $*"; }
ok()   { echo "${C_OK}  ok${C_RST} $*"; }
warn() { echo "${C_WARN}warn${C_RST} $*" >&2; }
err()  { echo "${C_ERR}error${C_RST} $*" >&2; }

trap 'err "setup failed on line $LINENO"; exit 1' ERR

# --- environment sanity -------------------------------------------------
IS_PI=0
if [ -f /etc/rpi-issue ] || grep -qi raspberry /proc/device-tree/model 2>/dev/null; then
    IS_PI=1
fi
HAS_APT=0
command -v apt-get >/dev/null 2>&1 && HAS_APT=1

if [ "$IS_PI" -eq 0 ]; then
    warn "This does not look like a Raspberry Pi (intended: Pi OS Lite Bookworm)."
    warn "System steps (apt, raspi-config, tmpfiles, systemd) will be skipped."
    SKIP_SYSTEM=1
fi

echo
info "PetMonitor setup"
echo "    repo:        $REPO_DIR"
echo "    venv:        $VENV_DIR"
echo "    service user: $SERVICE_USER"
echo "    system steps: $([ "$SKIP_SYSTEM" -eq 1 ] && echo skipped || echo yes)"
echo

# =======================================================================
# 1. System prerequisites
# =======================================================================
if [ "$SKIP_SYSTEM" -eq 0 ] && [ "$HAS_APT" -eq 1 ]; then
    info "Installing system packages (apt)…"
    NEED_PKGS=()
    for pkg in python3-full python3-venv i2c-tools ppp; do
        dpkg -s "$pkg" >/dev/null 2>&1 || NEED_PKGS+=("$pkg")
    done
    if [ "${#NEED_PKGS[@]}" -gt 0 ]; then
        sudo apt-get update -qq
        sudo apt-get install -y "${NEED_PKGS[@]}"
        ok "installed: ${NEED_PKGS[*]}"
    else
        ok "all system packages already present"
    fi

    # --- 2. Enable interfaces (idempotent via raspi-config nonint) ------
    if command -v raspi-config >/dev/null 2>&1; then
        info "Enabling I2C + serial hardware interfaces…"
        # get_* returns 0 when ENABLED for i2c; 1 when disabled.
        if [ "$(sudo raspi-config nonint get_i2c)" != "0" ]; then
            sudo raspi-config nonint do_i2c 0 && ok "I2C enabled"
        else
            ok "I2C already enabled"
        fi
        # Serial: console OFF (1), hardware UART ON (0) for the modem.
        sudo raspi-config nonint do_serial_cons 1 2>/dev/null || true
        sudo raspi-config nonint do_serial_hw 0 2>/dev/null || true
        ok "serial console off, hardware UART on"
    else
        warn "raspi-config not found; enable I2C/serial manually if needed."
    fi
else
    info "Skipping apt + interface steps."
fi

# =======================================================================
# 3. Python virtual environment
# =======================================================================
if [ ! -x "$VENV_DIR/bin/python" ]; then
    info "Creating virtual environment at $VENV_DIR…"
    python3 -m venv --system-site-packages "$VENV_DIR"
    ok "venv created"
else
    ok "venv already exists"
fi

info "Installing Python dependencies (requirements.txt)…"
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet -r "$REPO_DIR/requirements.txt"
ok "dependencies installed"

# =======================================================================
# 4. Data + config directories
# =======================================================================
info "Creating data directories…"
sudo mkdir -p /var/lib/petmonitor /etc/petmonitor
sudo chown "$SERVICE_USER:$SERVICE_USER" /var/lib/petmonitor
ok "/var/lib/petmonitor and /etc/petmonitor ready"

# =======================================================================
# 5. Onboard ACT LED permissions (status heartbeat)
# =======================================================================
if [ "$SKIP_SYSTEM" -eq 0 ]; then
    info "Configuring onboard ACT LED permissions…"
    # gpio group membership for the service user.
    if getent group gpio >/dev/null 2>&1; then
        if ! id -nG "$SERVICE_USER" | tr ' ' '\n' | grep -qx gpio; then
            sudo usermod -aG gpio "$SERVICE_USER"
            ok "added $SERVICE_USER to gpio group (takes effect next login/service start)"
        else
            ok "$SERVICE_USER already in gpio group"
        fi
    else
        warn "no 'gpio' group on this system; LED heartbeat may need manual perms"
    fi
    # tmpfiles rule grants group write to the LED sysfs deterministically.
    if [ -f "$REPO_DIR/petmonitor-leds.conf" ]; then
        sudo cp "$REPO_DIR/petmonitor-leds.conf" /etc/tmpfiles.d/
        sudo systemd-tmpfiles --create /etc/tmpfiles.d/petmonitor-leds.conf 2>/dev/null || true
        ok "ACT LED tmpfiles rule installed"
    fi
else
    info "Skipping LED permission setup."
fi

# =======================================================================
# 6. Hand off to the interactive wizard
# =======================================================================
# Auto-detect a handoff bundle (from firebase-setup.py on the PC) if not given.
if [ -z "$HANDOFF" ]; then
    for cand in "$REPO_DIR/petmonitor-handoff.json" \
                "$REPO_DIR/petmonitor-pi-bundle/petmonitor-handoff.json"; do
        [ -f "$cand" ] && { HANDOFF="$cand"; break; }
    done
fi
[ -n "$HANDOFF" ] && info "Using handoff bundle: $HANDOFF"

echo
info "Launching the configuration wizard…"
echo
WIZ_ARGS=(--repo "$REPO_DIR" --venv "$VENV_DIR" --user "$SERVICE_USER")
[ "$SKIP_SYSTEM" -eq 1 ] && WIZ_ARGS+=(--skip-system)
[ -n "$HANDOFF" ] && WIZ_ARGS+=(--handoff "$HANDOFF")
exec "$VENV_DIR/bin/python" "$REPO_DIR/setup/wizard.py" "${WIZ_ARGS[@]}"
