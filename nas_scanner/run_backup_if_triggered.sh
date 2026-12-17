#!/bin/bash
# Checks for a web-UI backup trigger flag and launches backup_mylibrary.sh in the background if not already running.
set -euo pipefail

export PATH="/usr/local/bin:/usr/syno/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"

TRIGGER_FLAG="/volume1/common/MyLibrary/nas_scanner/logs/trigger_backup.flag"
BACKUP_SCRIPT="/volume1/common/MyLibrary/nas_scanner/backup_mylibrary.sh"
LOCK_FILE="/tmp/mylibrary_backup.lock"

if [ ! -f "${TRIGGER_FLAG}" ]; then
    exit 0
fi

MODE="$(head -n 1 "${TRIGGER_FLAG}" 2>/dev/null | tr -d '\r\n ' || true)"
rm -f "${TRIGGER_FLAG}"

# Check if backup lock is already held
if [ -f "${LOCK_FILE}" ]; then
    exec 9>"${LOCK_FILE}"
    if ! flock -n 9; then
        exit 0
    fi
    flock -u 9
fi

if [ "${MODE}" = "force_weekly" ]; then
    nohup "${BACKUP_SCRIPT}" --force-weekly >/dev/null 2>&1 &
else
    nohup "${BACKUP_SCRIPT}" >/dev/null 2>&1 &
fi
