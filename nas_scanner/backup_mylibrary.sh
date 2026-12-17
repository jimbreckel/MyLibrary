#!/bin/bash
# ==============================================================================
# MyLibrary Automated Daily & Weekly NAS Backup
# ==============================================================================
# Policy:
#   1. Stage-and-Verify First:
#      Dumps all databases and configs into a temporary .staging directory and
#      verifies archive headers, SQLite integrity, tar listings, and SHA-256
#      checksums BEFORE touching any existing backup. If anything fails, all
#      previous daily and weekly backups remain 100% untouched.
#   2. Daily Rotation (2 verified copies):
#      Keeps 2 verified daily backups across distinct calendar days in:
#        /volume1/syspool_backup/MyLibrary/daily/
#      Re-running on the same calendar day replaces only today's earlier copy
#      after verification, never evicting yesterday's known-good backup.
#   3. Weekly Rotation (up to 2 weeks / 2 verified weekly copies):
#      Every Sunday (or when weekly/ is empty, or with --force-weekly), promotes
#      the verified daily snapshot via hardlinks (cp -al) into:
#        /volume1/syspool_backup/MyLibrary/weekly/
#      and prunes weekly snapshots older than the 2 most recent weeks.
#
# Usage:
#   ./backup_mylibrary.sh                 # Normal scheduled daily (+Sunday weekly) run
#   ./backup_mylibrary.sh --force-weekly  # Force weekly snapshot promotion on this run
#   ./backup_mylibrary.sh --status        # Print current daily & weekly backup inventory
# ==============================================================================

set -euo pipefail

export PATH="/usr/local/bin:/usr/syno/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"

BACKUP_ROOT="${BACKUP_ROOT:-/volume1/syspool_backup/MyLibrary}"
DAILY_DIR="${BACKUP_ROOT}/daily"
WEEKLY_DIR="${BACKUP_ROOT}/weekly"
STAGING_ROOT="${BACKUP_ROOT}/.staging"
LOG_DIR="${BACKUP_ROOT}/logs"
LOG_FILE="${LOG_DIR}/backup.log"
STATUS_JSON="${BACKUP_ROOT}/latest_status.json"
APP_STATUS_JSON="${APP_STATUS_JSON:-/volume1/common/MyLibrary/nas_scanner/logs/backup_status.json}"
APP_LOG_MIRROR="${APP_LOG_MIRROR:-/volume1/common/MyLibrary/nas_scanner/logs/backup.log}"

MYLIBRARY_DIR="${MYLIBRARY_DIR:-/volume1/common/MyLibrary}"
DEVSTACK_DIR="${DEVSTACK_DIR:-/volume1/common/DevStack}"
SCANNER_SQLITE="${SCANNER_SQLITE:-${MYLIBRARY_DIR}/nas_scanner/scanner_state.db}"

PG_CONTAINER="${PG_CONTAINER:-devstack_postgres}"
PG_USER="${PG_USER:-admin}"
BOOK_DB="${BOOK_DB:-BookDB}"
REQUIRED_TABLES="${REQUIRED_TABLES:-catalog_catalogitem catalog_filelocation processed_files ai_usage_daily}"
EXTRA_DBS=("sfconnect_multitenant")

DAILY_KEEP=2
WEEKLY_KEEP=2
WEEKLY_PROMOTE_DOW=7  # 7 = Sunday (ISO day of week: 1=Mon .. 7=Sun)
MIN_CATALOG_ITEMS="${MIN_CATALOG_ITEMS:-1000}"
MIN_DUMP_BYTES="${MIN_DUMP_BYTES:-104857600}"

DOCKER_BIN="/usr/local/bin/docker"
if [ ! -x "${DOCKER_BIN}" ]; then
    DOCKER_BIN="$(command -v docker || true)"
fi

FORCE_WEEKLY=0
SHOW_STATUS_ONLY=0
for arg in "$@"; do
    case "${arg}" in
        --force-weekly) FORCE_WEEKLY=1 ;;
        --status) SHOW_STATUS_ONLY=1 ;;
        *)
            echo "Unknown option: ${arg}" >&2
            echo "Usage: $0 [--force-weekly] [--status]" >&2
            exit 2
            ;;
    esac
done

mkdir -p "${DAILY_DIR}" "${WEEKLY_DIR}" "${STAGING_ROOT}" "${LOG_DIR}"
chmod 755 "${BACKUP_ROOT}" "${DAILY_DIR}" "${WEEKLY_DIR}" "${STAGING_ROOT}" "${LOG_DIR}" 2>/dev/null || true

if [ "${SHOW_STATUS_ONLY}" -eq 1 ]; then
    echo "=== MyLibrary Backup Root: ${BACKUP_ROOT} ==="
    echo ""
    echo "--- Daily Snapshots (keep ${DAILY_KEEP}) ---"
    ls -lh "${DAILY_DIR}" 2>/dev/null || true
    echo ""
    echo "--- Weekly Snapshots (keep ${WEEKLY_KEEP}) ---"
    ls -lh "${WEEKLY_DIR}" 2>/dev/null || true
    echo ""
    if [ -f "${STATUS_JSON}" ]; then
        echo "--- Latest Status JSON ---"
        cat "${STATUS_JSON}"
        echo ""
    fi
    exit 0
fi

log() {
    local ts line
    ts="$(date '+%Y-%m-%d %H:%M:%S %Z')"
    line="[${ts}] $*"
    echo "${line}" | tee -a "${LOG_FILE}"
    chmod 644 "${LOG_FILE}" 2>/dev/null || true
    if [ -n "${APP_LOG_MIRROR}" ]; then
        mkdir -p "$(dirname "${APP_LOG_MIRROR}")" 2>/dev/null || true
        echo "${line}" >> "${APP_LOG_MIRROR}" 2>/dev/null || true
        chmod 644 "${APP_LOG_MIRROR}" 2>/dev/null || true
    fi
}

write_status_json() {
    local ok_flag="$1"
    local msg="$2"
    local snap_path="$3"
    local weekly_path="$4"
    local dur_sec="$5"
    local total_bytes="$6"

    local daily_list weekly_list
    daily_list="$(find "${DAILY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'daily_*' -printf '%f\n' 2>/dev/null | sort || true)"
    weekly_list="$(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'weekly_*' -printf '%f\n' 2>/dev/null | sort || true)"

    python3 - "${STATUS_JSON}" "${APP_STATUS_JSON}" "${ok_flag}" "${msg}" "${snap_path}" "${weekly_path}" "${dur_sec}" "${total_bytes}" "${daily_list}" "${weekly_list}" <<'PY' || true
import json, os, sys
from datetime import datetime, timezone

(
    status_path,
    app_status_path,
    ok_flag,
    msg,
    snap_path,
    weekly_path,
    dur_sec,
    total_bytes,
    daily_raw,
    weekly_raw,
) = sys.argv[1:11]

daily_snaps = [x for x in daily_raw.splitlines() if x.strip()]
weekly_snaps = [x for x in weekly_raw.splitlines() if x.strip()]

payload = {
    "ok": ok_flag == "true",
    "message": msg,
    "updated_at": datetime.now(timezone.utc).isoformat(),
    "latest_daily_snapshot": snap_path,
    "latest_weekly_snapshot": weekly_path,
    "duration_seconds": int(float(dur_sec or 0)),
    "latest_size_bytes": int(total_bytes or 0),
    "latest_size_gb": round(int(total_bytes or 0) / (1024 ** 3), 2),
    "daily_retention_target": 2,
    "weekly_retention_target": 2,
    "daily_snapshots": daily_snaps,
    "weekly_snapshots": weekly_snaps,
}

serialized = json.dumps(payload, indent=2) + "\n"
for target in (status_path, app_status_path):
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        pass
PY
}

# Prevent overlapping backup runs
LOCK_FILE="${LOCK_FILE:-/tmp/mylibrary_backup.lock}"
exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
    log "ERROR: Another backup_mylibrary.sh process is already running (lock: ${LOCK_FILE}). Exiting."
    exit 1
fi

START_EPOCH="$(date +%s)"
DATE_STR="$(date '+%Y-%m-%d')"
TS_STR="$(date '+%Y-%m-%d_%H%M%S')"
ISO_WEEK="$(date '+%G-W%V')"
DOW="$(date '+%u')"

STAGE_DIR="${STAGING_ROOT}/run_${TS_STR}_$$"
FINAL_DAILY_DIR=""
FINAL_WEEKLY_DIR=""

cleanup_on_exit() {
    local rc=$?
    if [ ${rc} -ne 0 ]; then
        local now_ep dur
        now_ep="$(date +%s)"
        dur=$((now_ep - START_EPOCH))
        log "ERROR: Backup failed with exit code ${rc} after ${dur}s. Existing daily/weekly backups were NOT modified."
        if [ -n "${STAGE_DIR}" ] && [ -d "${STAGE_DIR}" ]; then
            chmod -R u+w "${STAGE_DIR}" 2>/dev/null || true
            rm -rf "${STAGE_DIR}" 2>/dev/null || true
        fi
        write_status_json "false" "Backup failed (exit ${rc}); previous backups intact" "" "" "${dur}" "0"
    fi
}
trap cleanup_on_exit EXIT

# Clean up any leftover stale staging dirs older than 2 days
find "${STAGING_ROOT}" -mindepth 1 -maxdepth 1 -type d -mtime +2 -exec chmod -R u+w {} + -exec rm -rf {} + 2>/dev/null || true

mkdir -p "${STAGE_DIR}"
log "======================================================================"
log "Starting MyLibrary NAS Backup (date=${DATE_STR}, week=${ISO_WEEK}, stage=${STAGE_DIR})"
log "Policy: Daily keep=${DAILY_KEEP} distinct days | Weekly keep=${WEEKLY_KEEP} weeks"
log "======================================================================"

if [ -z "${DOCKER_BIN}" ] || [ ! -x "${DOCKER_BIN}" ]; then
    log "ERROR: Docker binary not found."
    exit 1
fi

# Verify PostgreSQL container is healthy before starting dump
if ! "${DOCKER_BIN}" exec "${PG_CONTAINER}" pg_isready -U "${PG_USER}" >/dev/null 2>&1; then
    log "ERROR: PostgreSQL container '${PG_CONTAINER}' is not ready."
    exit 1
fi

# Gentle I/O & CPU scheduling so web UI and NAS operations stay responsive
NICE_WRAP=()
if command -v ionice >/dev/null 2>&1; then
    NICE_WRAP+=(ionice -c2 -n7)
fi
if command -v nice >/dev/null 2>&1; then
    NICE_WRAP+=(nice -n 19)
fi

# 1. Capture live row counts for manifest & sanity check
log "[1/6] Querying BookDB row counts and dumping PostgreSQL cluster globals..."
if [ "${BOOK_DB}" = "BookDB" ]; then
    BOOKDB_COUNTS="$(
        "${DOCKER_BIN}" exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${BOOK_DB}" -At -c \
        "SELECT (SELECT count(*) FROM catalog_catalogitem), (SELECT count(*) FROM processed_files), (SELECT count(*) FROM ai_usage_daily);"
    )"
    IFS='|' read -r CATALOG_ITEM_COUNT PROCESSED_FILES_COUNT AI_DAILY_COUNT <<< "${BOOKDB_COUNTS}"
else
    CATALOG_ITEM_COUNT="${MIN_CATALOG_ITEMS}"
    PROCESSED_FILES_COUNT=0
    AI_DAILY_COUNT=0
fi
log "      BookDB counts: catalog_items=${CATALOG_ITEM_COUNT:-0}, processed_files=${PROCESSED_FILES_COUNT:-0}, ai_usage_daily=${AI_DAILY_COUNT:-0}"

if [ "${CATALOG_ITEM_COUNT:-0}" -lt "${MIN_CATALOG_ITEMS}" ]; then
    log "ERROR: Refusing to take backup because catalog_catalogitem count (${CATALOG_ITEM_COUNT:-0}) is unexpectedly low (<${MIN_CATALOG_ITEMS})!"
    exit 1
fi

"${NICE_WRAP[@]}" "${DOCKER_BIN}" exec "${PG_CONTAINER}" pg_dumpall -U "${PG_USER}" --globals-only > "${STAGE_DIR}/globals.sql"
if [ ! -s "${STAGE_DIR}/globals.sql" ] || ! grep -q "PostgreSQL database cluster dump" "${STAGE_DIR}/globals.sql"; then
    log "ERROR: globals.sql verification failed."
    exit 1
fi

# 2. Dump auxiliary databases in devstack_postgres
log "[2/6] Dumping auxiliary databases (${EXTRA_DBS[*]})..."
for db_name in "${EXTRA_DBS[@]}"; do
    db_exists="$("${DOCKER_BIN}" exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres -At -c "SELECT 1 FROM pg_database WHERE datname='${db_name}';" || true)"
    if [ "${db_exists}" = "1" ]; then
        dump_file="${STAGE_DIR}/${db_name}.dump"
        "${NICE_WRAP[@]}" "${DOCKER_BIN}" exec "${PG_CONTAINER}" \
            pg_dump -U "${PG_USER}" -Fc --compress=zstd:3 "${db_name}" > "${dump_file}"
        toc_lines="$("${DOCKER_BIN}" exec -i "${PG_CONTAINER}" pg_restore --list < "${dump_file}" | wc -l)"
        if [ "${toc_lines}" -lt 5 ]; then
            log "ERROR: ${db_name}.dump failed pg_restore --list verification (toc_lines=${toc_lines})."
            exit 1
        fi
        log "      Verified ${db_name}.dump (toc_entries=${toc_lines}, size=$(du -h "${dump_file}" | awk '{print $1}'))"
    fi
done

# 3. Dump primary BookDB with PostgreSQL 18 native zstd:3 compression & verify TOC
log "[3/6] Dumping primary PostgreSQL database '${BOOK_DB}' (custom format, zstd:3)..."
BOOK_DUMP="${STAGE_DIR}/${BOOK_DB}.dump"
"${NICE_WRAP[@]}" "${DOCKER_BIN}" exec "${PG_CONTAINER}" \
    pg_dump -U "${PG_USER}" -Fc --compress=zstd:3 "${BOOK_DB}" > "${BOOK_DUMP}"

BOOK_DUMP_BYTES="$(stat -c '%s' "${BOOK_DUMP}")"
if [ "${BOOK_DUMP_BYTES}" -lt "${MIN_DUMP_BYTES}" ]; then
    log "ERROR: ${BOOK_DB}.dump is unexpectedly small (${BOOK_DUMP_BYTES} bytes < ${MIN_DUMP_BYTES})."
    exit 1
fi

log "      Verifying ${BOOK_DB}.dump archive integrity via pg_restore --list..."
BOOK_TOC_FILE="${STAGE_DIR}/${BOOK_DB}.toc.txt"
"${NICE_WRAP[@]}" "${DOCKER_BIN}" exec -i "${PG_CONTAINER}" pg_restore --list < "${BOOK_DUMP}" > "${BOOK_TOC_FILE}"
BOOK_TOC_COUNT="$(wc -l < "${BOOK_TOC_FILE}")"

for required_tbl in ${REQUIRED_TABLES}; do
    if ! grep -q "${required_tbl}" "${BOOK_TOC_FILE}"; then
        log "ERROR: Required table '${required_tbl}' missing from ${BOOK_DB}.dump TOC!"
        exit 1
    fi
done
rm -f "${BOOK_TOC_FILE}"
log "      Verified ${BOOK_DB}.dump (${BOOK_TOC_COUNT} TOC entries, size=$(du -h "${BOOK_DUMP}" | awk '{print $1}'))"

# 4. Consistent hot backup of SQLite scanner_state.db
if [ -f "${SCANNER_SQLITE}" ] && [ -s "${SCANNER_SQLITE}" ]; then
    log "[4/6] Taking consistent online SQLite backup of scanner_state.db..."
    RAW_SQLITE_STAGE="${STAGE_DIR}/scanner_state.sqlite3"
    "${NICE_WRAP[@]}" sqlite3 "${SCANNER_SQLITE}" ".timeout 30000" ".backup '${RAW_SQLITE_STAGE}'"
    SQLITE_CHECK="$(sqlite3 "${RAW_SQLITE_STAGE}" "PRAGMA quick_check;" | head -n 1)"
    if [ "${SQLITE_CHECK}" != "ok" ]; then
        log "ERROR: scanner_state.sqlite3 failed PRAGMA quick_check: ${SQLITE_CHECK}"
        exit 1
    fi
    "${NICE_WRAP[@]}" "${DOCKER_BIN}" exec -i "${PG_CONTAINER}" zstd -3 -c < "${RAW_SQLITE_STAGE}" > "${STAGE_DIR}/scanner_state.sqlite3.zst"
    "${NICE_WRAP[@]}" "${DOCKER_BIN}" exec -i "${PG_CONTAINER}" zstd -t < "${STAGE_DIR}/scanner_state.sqlite3.zst"
    rm -f "${RAW_SQLITE_STAGE}"
    log "      Verified scanner_state.sqlite3.zst (size=$(du -h "${STAGE_DIR}/scanner_state.sqlite3.zst" | awk '{print $1}'))"
else
    log "[4/6] scanner_state.db is empty or absent; skipping SQLite archive."
fi

# 5. Archive MyLibrary application/configs/APKs and DevStack infrastructure configs
log "[5/6] Archiving MyLibrary app/configs and DevStack configs..."
MYLIB_TAR="${STAGE_DIR}/mylibrary_app.tar.gz"
"${NICE_WRAP[@]}" tar -czf "${MYLIB_TAR}" \
    --exclude='@eaDir' \
    --exclude='#recycle' \
    --exclude='.git' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='nas_scanner/logs/*' \
    --exclude='nas_scanner/*.db' \
    --exclude='nas_scanner/*.db-shm' \
    --exclude='nas_scanner/*.db-wal' \
    --exclude='nas_scanner/*.bak' \
    --exclude='*.db' \
    -C "$(dirname "${MYLIBRARY_DIR}")" "$(basename "${MYLIBRARY_DIR}")"
tar -tzf "${MYLIB_TAR}" >/dev/null
log "      Verified mylibrary_app.tar.gz (size=$(du -h "${MYLIB_TAR}" | awk '{print $1}'))"

if [ -d "${DEVSTACK_DIR}" ]; then
    DEVSTACK_TAR="${STAGE_DIR}/devstack_config.tar.gz"
    "${NICE_WRAP[@]}" tar -czf "${DEVSTACK_TAR}" \
        --exclude='@eaDir' \
        --exclude='data' \
        --exclude='data/*' \
        -C "$(dirname "${DEVSTACK_DIR}")" "$(basename "${DEVSTACK_DIR}")"
    tar -tzf "${DEVSTACK_TAR}" >/dev/null
    log "      Verified devstack_config.tar.gz (size=$(du -h "${DEVSTACK_TAR}" | awk '{print $1}'))"
fi

# 6. Compute & verify SHA-256 checksums + manifest.json
log "[6/6] Computing and verifying SHA-256 checksums..."
(
    cd "${STAGE_DIR}"
    sha256sum ./* > SHA256SUMS.tmp
    mv SHA256SUMS.tmp SHA256SUMS
    sha256sum -c SHA256SUMS >/dev/null
)

TOTAL_STAGE_BYTES="$(du -sb "${STAGE_DIR}" | awk '{print $1}')"
END_EPOCH="$(date +%s)"
DURATION_SEC=$((END_EPOCH - START_EPOCH))

python3 - "${STAGE_DIR}/manifest.json" "${TS_STR}" "${DATE_STR}" "${ISO_WEEK}" "${CATALOG_ITEM_COUNT}" "${PROCESSED_FILES_COUNT}" "${TOTAL_STAGE_BYTES}" "${DURATION_SEC}" <<'PY'
import json, os, sys
from datetime import datetime, timezone

manifest_path, ts_str, date_str, iso_week, cat_cnt, proc_cnt, total_bytes, dur_sec = sys.argv[1:9]
stage_dir = os.path.dirname(manifest_path)
files = {}
for fn in sorted(os.listdir(stage_dir)):
    fp = os.path.join(stage_dir, fn)
    if os.path.isfile(fp):
        files[fn] = os.path.getsize(fp)

manifest = {
    "snapshot_timestamp": ts_str,
    "snapshot_date": date_str,
    "iso_week": iso_week,
    "created_at_utc": datetime.now(timezone.utc).isoformat(),
    "verified": True,
    "duration_seconds": int(dur_sec),
    "total_size_bytes": int(total_bytes),
    "total_size_gb": round(int(total_bytes) / (1024 ** 3), 2),
    "bookdb_counts": {
        "catalog_catalogitem": int(cat_cnt),
        "processed_files": int(proc_cnt),
    },
    "files": files,
    "restore_examples": {
        "verify_bookdb": "docker exec -i devstack_postgres pg_restore --list < BookDB.dump | head -n 40",
        "restore_bookdb": "docker exec -i devstack_postgres pg_restore -U admin -d BookDB --clean --if-exists --no-owner < BookDB.dump",
        "restore_app_configs": "tar -xzf mylibrary_app.tar.gz -C /volume1/common/",
    },
}
with open(manifest_path, "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, indent=2)
    fh.write("\n")
PY

# Mark archive files read-only against accidental modification (world-readable for web dashboard)
chmod 444 "${STAGE_DIR}"/*
chmod 755 "${STAGE_DIR}"

# ==============================================================================
# ATOMIC PROMOTION & ROTATION (only reached after 100% verification passes!)
# ==============================================================================
FINAL_DAILY_DIR="${DAILY_DIR}/daily_${TS_STR}"
mv "${STAGE_DIR}" "${FINAL_DAILY_DIR}"
ln -sfn "${FINAL_DAILY_DIR}" "${DAILY_DIR}/latest"
log "Promoted verified daily snapshot -> ${FINAL_DAILY_DIR}"

# 1) Same-day deduplication: if an earlier snapshot from TODAY (daily_YYYY-MM-DD_*) exists,
#    remove only that older same-day snapshot so yesterday's backup is NEVER evicted by a manual re-run!
while IFS= read -r same_day_old; do
    [ -z "${same_day_old}" ] && continue
    if [ "${same_day_old}" != "${FINAL_DAILY_DIR}" ]; then
        log "Replacing earlier same-day daily snapshot: ${same_day_old}"
        chmod -R u+w "${same_day_old}" 2>/dev/null || true
        rm -rf "${same_day_old}"
    fi
done < <(find "${DAILY_DIR}" -mindepth 1 -maxdepth 1 -type d -name "daily_${DATE_STR}_*" | sort)

# 2) Rotate daily backups to keep the ${DAILY_KEEP} most recent distinct daily snapshots
mapfile -t ALL_DAILIES < <(find "${DAILY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'daily_*' | sort)
DAILY_COUNT="${#ALL_DAILIES[@]}"
if [ "${DAILY_COUNT}" -gt "${DAILY_KEEP}" ]; then
    REMOVE_COUNT=$((DAILY_COUNT - DAILY_KEEP))
    for ((i = 0; i < REMOVE_COUNT; i++)); do
        old_daily="${ALL_DAILIES[$i]}"
        log "Rotating out old daily snapshot (keeping ${DAILY_KEEP}): ${old_daily}"
        chmod -R u+w "${old_daily}" 2>/dev/null || true
        rm -rf "${old_daily}"
    done
fi

# 3) Weekly backup promotion & rotation (up to ${WEEKLY_KEEP} weeks)
EXISTING_WEEKLY_COUNT="$(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'weekly_*' | wc -l)"
SHOULD_PROMOTE_WEEKLY=0
if [ "${FORCE_WEEKLY}" -eq 1 ]; then
    SHOULD_PROMOTE_WEEKLY=1
    WEEKLY_REASON="forced (--force-weekly)"
elif [ "${EXISTING_WEEKLY_COUNT}" -eq 0 ]; then
    SHOULD_PROMOTE_WEEKLY=1
    WEEKLY_REASON="initial baseline (weekly/ was empty)"
elif [ "${DOW}" -eq "${WEEKLY_PROMOTE_DOW}" ]; then
    SHOULD_PROMOTE_WEEKLY=1
    WEEKLY_REASON="scheduled Sunday weekly snapshot"
fi

if [ "${SHOULD_PROMOTE_WEEKLY}" -eq 1 ]; then
    WEEKLY_STAGE="${STAGING_ROOT}/weekly_${ISO_WEEK}_${TS_STR}_$$"
    cp -al "${FINAL_DAILY_DIR}" "${WEEKLY_STAGE}"
    chmod u+w "${WEEKLY_STAGE}"

    FINAL_WEEKLY_DIR="${WEEKLY_DIR}/weekly_${ISO_WEEK}_${DATE_STR}"
    if [ -d "${FINAL_WEEKLY_DIR}" ]; then
        OLD_SAME_WEEK="${FINAL_WEEKLY_DIR}.old_$$"
        mv "${FINAL_WEEKLY_DIR}" "${OLD_SAME_WEEK}"
        mv "${WEEKLY_STAGE}" "${FINAL_WEEKLY_DIR}"
        chmod -R u+w "${OLD_SAME_WEEK}" 2>/dev/null || true
        rm -rf "${OLD_SAME_WEEK}"
    else
        mv "${WEEKLY_STAGE}" "${FINAL_WEEKLY_DIR}"
    fi

    # Remove any other directory from the exact same ISO week (if date differed via --force-weekly)
    while IFS= read -r same_week_dir; do
        [ -z "${same_week_dir}" ] && continue
        if [ "${same_week_dir}" != "${FINAL_WEEKLY_DIR}" ]; then
            chmod -R u+w "${same_week_dir}" 2>/dev/null || true
            rm -rf "${same_week_dir}"
        fi
    done < <(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name "weekly_${ISO_WEEK}_*" | sort)

    chmod 755 "${FINAL_WEEKLY_DIR}"
    ln -sfn "${FINAL_WEEKLY_DIR}" "${WEEKLY_DIR}/latest"
    log "Promoted verified weekly snapshot (${WEEKLY_REASON}) -> ${FINAL_WEEKLY_DIR}"

    # Rotate weekly backups to keep up to ${WEEKLY_KEEP} weeks
    mapfile -t ALL_WEEKLIES < <(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'weekly_*' | sort)
    WEEKLY_TOTAL="${#ALL_WEEKLIES[@]}"
    if [ "${WEEKLY_TOTAL}" -gt "${WEEKLY_KEEP}" ]; then
        W_REMOVE=$((WEEKLY_TOTAL - WEEKLY_KEEP))
        for ((i = 0; i < W_REMOVE; i++)); do
            old_weekly="${ALL_WEEKLIES[$i]}"
            log "Rotating out old weekly snapshot (keeping ${WEEKLY_KEEP} weeks): ${old_weekly}"
            chmod -R u+w "${old_weekly}" 2>/dev/null || true
            rm -rf "${old_weekly}"
        done
    fi
else
    if [ -L "${WEEKLY_DIR}/latest" ]; then
        FINAL_WEEKLY_DIR="$(readlink -f "${WEEKLY_DIR}/latest" || true)"
    fi
fi

# Rotate backup.log if it exceeds 10 MB
if [ -f "${LOG_FILE}" ] && [ "$(stat -c '%s' "${LOG_FILE}")" -gt 10485760 ]; then
    mv "${LOG_FILE}" "${LOG_FILE}.1"
fi

write_status_json "true" "Backup completed and verified" "${FINAL_DAILY_DIR}" "${FINAL_WEEKLY_DIR}" "${DURATION_SEC}" "${TOTAL_STAGE_BYTES}"

HUMAN_SIZE="$(du -sh "${FINAL_DAILY_DIR}" | awk '{print $1}')"
log "SUCCESS: Backup finished in ${DURATION_SEC}s (size=${HUMAN_SIZE})."
log "         Active daily snapshots:  $(find "${DAILY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'daily_*' -printf '%f ' | sort)"
log "         Active weekly snapshots: $(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'weekly_*' -printf '%f ' | sort)"
log "======================================================================"
