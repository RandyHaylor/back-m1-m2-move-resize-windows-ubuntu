#!/usr/bin/env bash
#
# install.sh — set up the back+m1/m2 window move/resize remapper as a dedicated, least-privilege
# system service.
#
# Usage:
#   sudo ./install.sh                       # uses the default device-name match ("impact")
#   sudo ./install.sh "logitech"            # grab the mouse whose name contains "logitech"
#   sudo ./install.sh "logitech" 0.4        # ...and set the back-tap cutoff to 0.4s
#
# What it does (idempotent):
#   1. Installs the python3-evdev dependency (apt).
#   2. Creates the system user `mouseremap` (no login, no home) and adds it to the `input` group.
#   3. Installs a udev rule so /dev/uinput is group `input` mode 0660 (lets the service write the
#      virtual device without root). Reloads udev.
#   4. Copies the daemon to /usr/local/lib/mouse-back-hold-super-remap/.
#   5. Installs the systemd service (plus a drop-in for your device match / cutoff), enables and
#      starts it.
#
# Written with plain individual commands (no && / $() chaining beyond unavoidable shell idioms).

set -euo pipefail

DEVICE_NAME_MATCH="${1:-}"
BACK_TAP_MAX_SECONDS="${2:-}"

SERVICE_ACCOUNT_NAME="mouseremap"
INSTALL_DIR="/usr/local/lib/mouse-back-hold-super-remap"
DAEMON_FILENAME="mouse_back_hold_super_remap.py"
UDEV_RULE_FILENAME="99-uinput-input-group.rules"
SYSTEMD_UNIT_FILENAME="mouse-back-hold-super-remap.service"
DROP_IN_DIR="/etc/systemd/system/${SYSTEMD_UNIT_FILENAME}.d"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$(id -u)" -ne 0 ]; then
    echo "This installer must be run as root. Try: sudo ./install.sh" >&2
    exit 1
fi

echo "[1/5] Installing python3-evdev (system-wide, so the service account can import it)..."
apt-get update -qq
apt-get install -y python3-evdev
echo "    dependency present"

echo "[2/5] Ensuring service account '${SERVICE_ACCOUNT_NAME}' exists and is in the 'input' group..."
if id "${SERVICE_ACCOUNT_NAME}" >/dev/null 2>&1; then
    echo "    user already exists"
else
    useradd --system --no-create-home --shell /usr/sbin/nologin "${SERVICE_ACCOUNT_NAME}"
    echo "    created system user"
fi
usermod -aG input "${SERVICE_ACCOUNT_NAME}"
echo "    added to 'input' group"

echo "[3/5] Installing udev rule for /dev/uinput..."
install -m 0644 "${SCRIPT_DIR}/${UDEV_RULE_FILENAME}" "/etc/udev/rules.d/${UDEV_RULE_FILENAME}"
udevadm control --reload-rules
udevadm trigger /dev/uinput || true
echo "    udev rule installed and reloaded"

echo "[4/5] Installing daemon to ${INSTALL_DIR}..."
install -d -m 0755 "${INSTALL_DIR}"
install -m 0755 "${SCRIPT_DIR}/${DAEMON_FILENAME}" "${INSTALL_DIR}/${DAEMON_FILENAME}"
echo "    daemon installed"

echo "[5/5] Installing and starting systemd service..."
install -m 0644 "${SCRIPT_DIR}/${SYSTEMD_UNIT_FILENAME}" "/etc/systemd/system/${SYSTEMD_UNIT_FILENAME}"

# Write a drop-in only if the user passed overrides, so re-running without args doesn't clobber.
if [ -n "${DEVICE_NAME_MATCH}" ] || [ -n "${BACK_TAP_MAX_SECONDS}" ]; then
    install -d -m 0755 "${DROP_IN_DIR}"
    {
        echo "[Service]"
        if [ -n "${DEVICE_NAME_MATCH}" ]; then
            echo "Environment=MOUSE_REMAP_DEVICE_MATCH=${DEVICE_NAME_MATCH}"
        fi
        if [ -n "${BACK_TAP_MAX_SECONDS}" ]; then
            echo "Environment=MOUSE_REMAP_BACK_TAP_MAX_SECONDS=${BACK_TAP_MAX_SECONDS}"
        fi
    } > "${DROP_IN_DIR}/override.conf"
    echo "    wrote override: device-match='${DEVICE_NAME_MATCH}' cutoff='${BACK_TAP_MAX_SECONDS}'"
fi

systemctl daemon-reload
systemctl enable "${SYSTEMD_UNIT_FILENAME}"
systemctl restart "${SYSTEMD_UNIT_FILENAME}"
echo "    service enabled and started"

echo
echo "Done. Check status with:  systemctl status ${SYSTEMD_UNIT_FILENAME}"
echo "Follow logs with:         journalctl -u ${SYSTEMD_UNIT_FILENAME} -f"
echo
echo "NOTE: if /dev/uinput permissions only took effect now, a reboot (or replugging the mouse)"
echo "      guarantees the udev rule and group membership are fully applied."
