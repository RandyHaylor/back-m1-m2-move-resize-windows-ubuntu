#!/usr/bin/env bash
#
# uninstall.sh — remove the mouse-back-hold-super-remap service and its files. Run with sudo.
# Leaves the `mouseremap` user and the udev rule in place by default (harmless); pass --purge to
# also remove them.

set -euo pipefail

SERVICE_ACCOUNT_NAME="mouseremap"
INSTALL_DIR="/usr/local/lib/mouse-back-hold-super-remap"
UDEV_RULE_FILENAME="99-uinput-input-group.rules"
SYSTEMD_UNIT_FILENAME="mouse-back-hold-super-remap.service"

if [ "$(id -u)" -ne 0 ]; then
    echo "This uninstaller must be run as root. Try: sudo ./uninstall.sh" >&2
    exit 1
fi

PURGE="no"
if [ "${1:-}" = "--purge" ]; then
    PURGE="yes"
fi

systemctl disable --now "${SYSTEMD_UNIT_FILENAME}" || true
rm -f "/etc/systemd/system/${SYSTEMD_UNIT_FILENAME}"
systemctl daemon-reload
rm -rf "${INSTALL_DIR}"
echo "Service and daemon files removed."

if [ "${PURGE}" = "yes" ]; then
    rm -f "/etc/udev/rules.d/${UDEV_RULE_FILENAME}"
    udevadm control --reload-rules
    if id "${SERVICE_ACCOUNT_NAME}" >/dev/null 2>&1; then
        userdel "${SERVICE_ACCOUNT_NAME}" || true
    fi
    echo "Purged udev rule and '${SERVICE_ACCOUNT_NAME}' user."
else
    echo "Left udev rule and '${SERVICE_ACCOUNT_NAME}' user in place (use --purge to remove)."
fi
