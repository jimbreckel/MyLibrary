#!/bin/bash
# ==============================================================================
# MyLibrary Automated Daily & Weekly NAS Backup (PostgreSQL 18 Incremental)
# ==============================================================================
# Policy:
#   1. Stage-and-Verify First:
#      Captures the PostgreSQL 18 cluster via pg_basebackup (throttled to 64 MB/s,
#      spread checkpoint, CRC32C manifest), verifies every block/file via
#      pg_verifybackup, backs up SQLite + app/DevStack configs, and checks
#      SHA-256 checksums BEFORE touching any existing backup. If anything fails,
#      all previous daily and weekly backups remain 100% untouched.
#   2. Weekly FULL Baseline (every Sunday, or --force-full / --force-weekly):
#      Takes a complete plain-format pg_basebackup of the cluster (~51 GB,
#      ~13-15 min at 64 MB/s) and promotes it via hardlinks (cp -al) into:
#        /volume1/syspool_backup/MyLibrary/weekly/
#      Keeps up to 2 weekly snapshots (never deleting a base referenced by an
#      active daily incremental backup).
#   3. Daily INCREMENTAL (Mon-Sat, anchored to weekly/latest full backup):
#      Uses PostgreSQL 18 native `pg_basebackup --incremental=<manifest>` to
#      copy only changed 8 KB blocks + WAL (~1-3 min, tiny I/O footprint).
#      Automatically falls back to a FULL backup if no valid weekly base exists
#      or if WAL summaries expired.
#   4. Daily Rotation (2 verified copies):
#      Keeps 2 verified daily backups across distinct calendar days in:
#        /volume1/syspool_backup/MyLibrary/daily/
#
# Usage:
#   ./backup_mylibrary.sh                 # Scheduled run (FULL on Sun / no base, INCREMENTAL Mon-Sat)
#   ./backup_mylibrary.sh --force-full    # Force a FULL pg_basebackup (+ promote weekly anchor)
#   ./backup_mylibrary.sh --force-weekly  # Alias to force a FULL backup + weekly promotion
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
PG_MAX_RATE="${PG_MAX_RATE:-64M}"
MAX_INC_BASE_AGE_DAYS="${MAX_INC_BASE_AGE_DAYS:-10}"

DAILY_KEEP=2
WEEKLY_KEEP=2
WEEKLY_PROMOTE_DOW=7  # 7 = Sunday (ISO day of week: 1=Mon .. 7=Sun)
MIN_CATALOG_ITEMS="${MIN_CATALOG_ITEMS:-1000}"

DOCKER_BIN="/usr/local/bin/docker"
if [ ! -x "${DOCKER_BIN}" ]; then
    DOCKER_BIN="$(command -v docker || true)"
fi

FORCE_WEEKLY=0
FORCE_FULL=0
SHOW_STATUS_ONLY=0
for arg in "$@"; do
    case "${arg}" in
        --force-full) FORCE_FULL=1 ;;
        --force-weekly) FORCE_WEEKLY=1; FORCE_FULL=1 ;;
        --status) SHOW_STATUS_ONLY=1 ;;
        *)
            echo "Unknown option: ${arg}" >&2
            echo "Usage: $0 [--force-full] [--force-weekly] [--status]" >&2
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
    local backup_mode="${7:-}"
    local base_snap="${8:-}"

    local daily_list weekly_list
    daily_list="$(find "${DAILY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'daily_*' -printf '%f\n' 2>/dev/null | sort || true)"
    weekly_list="$(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'weekly_*' -printf '%f\n' 2>/dev/null | sort || true)"

    python3 - "${STATUS_JSON}" "${APP_STATUS_JSON}" "${ok_flag}" "${msg}" "${snap_path}" "${weekly_path}" "${dur_sec}" "${total_bytes}" "${daily_list}" "${weekly_list}" "${backup_mode}" "${base_snap}" <<'PY' || true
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
    backup_mode,
    base_snap,
) = sys.argv[1:13]

daily_snaps = [x for x in daily_raw.splitlines() if x.strip()]
weekly_snaps = [x for x in weekly_raw.splitlines() if x.strip()]

payload = {
    "ok": ok_flag == "true",
    "message": msg,
    "backup_mode": backup_mode,
    "base_snapshot": base_snap,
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

STAGE_NAME="run_${TS_STR}_$$"
STAGE_DIR="${STAGING_ROOT}/${STAGE_NAME}"
FINAL_DAILY_DIR=""
FINAL_WEEKLY_DIR=""
BACKUP_MODE="full"
BASE_WEEKLY_NAME=""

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
        write_status_json "false" "Backup failed (exit ${rc}); previous backups intact" "" "" "${dur}" "0" "${BACKUP_MODE}" "${BASE_WEEKLY_NAME}"
    fi
}
trap cleanup_on_exit EXIT

# Clean up any leftover stale staging dirs older than 2 days
find "${STAGING_ROOT}" -mindepth 1 -maxdepth 1 -type d -mtime +2 -exec chmod -R u+w {} + -exec rm -rf {} + 2>/dev/null || true

mkdir -p "${STAGE_DIR}"
log "======================================================================"
log "Starting MyLibrary NAS Backup (date=${DATE_STR}, week=${ISO_WEEK}, stage=${STAGE_DIR})"
log "Policy: PostgreSQL 18 Native Incremental | Weekly FULL keep=${WEEKLY_KEEP} | Daily keep=${DAILY_KEEP} | MaxRate=${PG_MAX_RATE}"
log "======================================================================"

if [ -z "${DOCKER_BIN}" ] || [ ! -x "${DOCKER_BIN}" ]; then
    log "ERROR: Docker binary not found."
    exit 1
fi

# Verify PostgreSQL container is healthy before starting
if ! "${DOCKER_BIN}" exec "${PG_CONTAINER}" pg_isready -U "${PG_USER}" >/dev/null 2>&1; then
    log "ERROR: PostgreSQL container '${PG_CONTAINER}' is not ready."
    exit 1
fi

PG_IMAGE="$("${DOCKER_BIN}" inspect --format '{{.Config.Image}}' "${PG_CONTAINER}" 2>/dev/null || true)"
if [ -z "${PG_IMAGE}" ]; then
    PG_IMAGE="postgres:18"
fi

# Gentle I/O & CPU scheduling so web UI and NAS operations stay responsive
NICE_WRAP=()
if command -v ionice >/dev/null 2>&1; then
    NICE_WRAP+=(ionice -c2 -n7)
fi
if command -v nice >/dev/null 2>&1; then
    NICE_WRAP+=(nice -n 19)
fi

# Decide FULL vs INCREMENTAL (anchored to weekly/latest full pg_base backup)
MODE_REASON=""
BASE_WEEKLY_HOST=""
BASE_MANIFEST_IN_CONTAINER=""
if [ "${FORCE_FULL}" -eq 1 ]; then
    BACKUP_MODE="full"
    MODE_REASON="forced (--force-full / --force-weekly)"
elif [ "${DOW}" -eq "${WEEKLY_PROMOTE_DOW}" ]; then
    BACKUP_MODE="full"
    MODE_REASON="scheduled Sunday weekly full backup"
else
    if [ -L "${WEEKLY_DIR}/latest" ]; then
        BASE_WEEKLY_HOST="$(readlink -f "${WEEKLY_DIR}/latest" 2>/dev/null || true)"
    fi
    if [ -n "${BASE_WEEKLY_HOST}" ] && [ -f "${BASE_WEEKLY_HOST}/pg_base/backup_manifest" ] && [ -s "${BASE_WEEKLY_HOST}/pg_base/backup_manifest" ]; then
        BASE_EPOCH="$(stat -c '%Y' "${BASE_WEEKLY_HOST}/pg_base/backup_manifest" 2>/dev/null || echo 0)"
        BASE_AGE_DAYS=$(( (START_EPOCH - BASE_EPOCH) / 86400 ))
        if [ "${BASE_AGE_DAYS}" -lt "${MAX_INC_BASE_AGE_DAYS}" ]; then
            BACKUP_MODE="incremental"
            BASE_WEEKLY_NAME="$(basename "${BASE_WEEKLY_HOST}")"
            BASE_MANIFEST_IN_CONTAINER="/backup/weekly/${BASE_WEEKLY_NAME}/pg_base/backup_manifest"
            MODE_REASON="anchored to ${BASE_WEEKLY_NAME} (age=${BASE_AGE_DAYS}d)"
        else
            BACKUP_MODE="full"
            MODE_REASON="latest weekly base ${BASE_WEEKLY_NAME:-unknown} is ${BASE_AGE_DAYS}d old (>=${MAX_INC_BASE_AGE_DAYS}d)"
        fi
    else
        BACKUP_MODE="full"
        MODE_REASON="no valid PostgreSQL 18 weekly full pg_base manifest found"
    fi
fi
log "Selected backup mode: ${BACKUP_MODE^^} (${MODE_REASON})"

# Verify summarize_wal is enabled (required for incremental backups)
SUMM_WAL="$("${DOCKER_BIN}" exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres -At -c "SHOW summarize_wal;" 2>/dev/null || echo "off")"
if [ "${SUMM_WAL}" != "on" ]; then
    log "WARNING: summarize_wal is '${SUMM_WAL}' (expected 'on'). Switching to FULL backup."
    BACKUP_MODE="full"
    BASE_WEEKLY_NAME=""
    BASE_MANIFEST_IN_CONTAINER=""
fi

# 1. Capture live row counts for manifest & sanity check + globals.sql reference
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

# 2. Take PostgreSQL 18 physical backup via pg_basebackup (FULL or INCREMENTAL)
PG_BASE_HOST="${STAGE_DIR}/pg_base"
PG_BASE_IN_CONTAINER="/backup/.staging/${STAGE_NAME}/pg_base"

run_pg_basebackup_full() {
    "${NICE_WRAP[@]}" "${DOCKER_BIN}" run --rm \
        --network "container:${PG_CONTAINER}" \
        -v "${BACKUP_ROOT}:/backup" \
        "${PG_IMAGE}" \
        pg_basebackup -h 127.0.0.1 -p 5432 -U "${PG_USER}" \
        --format=plain \
        --checkpoint=spread \
        --wal-method=stream \
        --manifest-checksums=CRC32C \
        --max-rate="${PG_MAX_RATE}" \
        -D "${PG_BASE_IN_CONTAINER}"
}

if [ "${BACKUP_MODE}" = "incremental" ]; then
    log "[2/6] Taking PostgreSQL 18 INCREMENTAL pg_basebackup (base=${BASE_WEEKLY_NAME}, max-rate=${PG_MAX_RATE})..."
    if ! "${NICE_WRAP[@]}" "${DOCKER_BIN}" run --rm \
        --network "container:${PG_CONTAINER}" \
        -v "${BACKUP_ROOT}:/backup" \
        "${PG_IMAGE}" \
        pg_basebackup -h 127.0.0.1 -p 5432 -U "${PG_USER}" \
        --format=plain \
        --checkpoint=spread \
        --wal-method=stream \
        --manifest-checksums=CRC32C \
        --max-rate="${PG_MAX_RATE}" \
        --incremental="${BASE_MANIFEST_IN_CONTAINER}" \
        -D "${PG_BASE_IN_CONTAINER}"; then
        log "WARNING: Incremental pg_basebackup failed (e.g. missing WAL summaries). Falling back to FULL backup..."
        chmod -R u+w "${PG_BASE_HOST}" 2>/dev/null || true
        rm -rf "${PG_BASE_HOST}"
        BACKUP_MODE="full"
        BASE_WEEKLY_NAME=""
        BASE_MANIFEST_IN_CONTAINER=""
        run_pg_basebackup_full
    fi
else
    log "[2/6] Taking PostgreSQL 18 FULL pg_basebackup (image=${PG_IMAGE}, max-rate=${PG_MAX_RATE})..."
    run_pg_basebackup_full
fi

if [ ! -s "${PG_BASE_HOST}/backup_manifest" ]; then
    log "ERROR: ${PG_BASE_HOST}/backup_manifest is missing or empty!"
    exit 1
fi

PG_BASE_BYTES="$(du -sb "${PG_BASE_HOST}" | awk '{print $1}')"
PG_BASE_HUMAN="$(du -sh "${PG_BASE_HOST}" | awk '{print $1}')"
log "      Completed ${BACKUP_MODE^^} pg_basebackup (size=${PG_BASE_HUMAN})"

# 3. Verify PostgreSQL 18 backup cryptographically via pg_verifybackup
log "[3/6] Verifying ${BACKUP_MODE^^} backup with pg_verifybackup..."
"${NICE_WRAP[@]}" "${DOCKER_BIN}" run --rm \
    -v "${BACKUP_ROOT}:/backup" \
    "${PG_IMAGE}" \
    pg_verifybackup "${PG_BASE_IN_CONTAINER}"
if [ "${BACKUP_MODE}" = "incremental" ]; then
    log "      Verified INCREMENTAL pg_basebackup via pg_verifybackup (base=${BASE_WEEKLY_NAME}, size=${PG_BASE_HUMAN})"
else
    log "      Verified FULL pg_basebackup via pg_verifybackup (size=${PG_BASE_HUMAN})"
fi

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
# (Top-level archives + pg_base/backup_manifest; every data file inside pg_base/
#  was already CRC32C verified by pg_verifybackup above.)
log "[6/6] Computing and verifying SHA-256 checksums..."
(
    cd "${STAGE_DIR}"
    find . -maxdepth 1 -type f ! -name 'SHA256SUMS*' -printf '%P\n' | sort | xargs -r sha256sum > SHA256SUMS.tmp
    sha256sum pg_base/backup_manifest >> SHA256SUMS.tmp
    mv SHA256SUMS.tmp SHA256SUMS
    sha256sum -c SHA256SUMS >/dev/null
)

TOTAL_STAGE_BYTES="$(du -sb "${STAGE_DIR}" | awk '{print $1}')"
END_EPOCH="$(date +%s)"
DURATION_SEC=$((END_EPOCH - START_EPOCH))

python3 - "${STAGE_DIR}/manifest.json" "${TS_STR}" "${DATE_STR}" "${ISO_WEEK}" "${CATALOG_ITEM_COUNT}" "${PROCESSED_FILES_COUNT}" "${TOTAL_STAGE_BYTES}" "${DURATION_SEC}" "${BACKUP_MODE}" "${BASE_WEEKLY_NAME}" "${PG_BASE_BYTES}" <<'PY'
import json, os, sys
from datetime import datetime, timezone

(
    manifest_path,
    ts_str,
    date_str,
    iso_week,
    cat_cnt,
    proc_cnt,
    total_bytes,
    dur_sec,
    backup_mode,
    base_snap,
    pg_base_bytes,
) = sys.argv[1:12]
stage_dir = os.path.dirname(manifest_path)
files = {}
for fn in sorted(os.listdir(stage_dir)):
    fp = os.path.join(stage_dir, fn)
    if os.path.isfile(fp):
        files[fn] = os.path.getsize(fp)

if backup_mode == "incremental":
    pg_label = f"pg_base/ (PostgreSQL 18 INCREMENTAL vs {base_snap})"
    restore_examples = {
        "verify_backup": "docker run --rm -v /volume1/syspool_backup/MyLibrary:/backup postgres:18 pg_verifybackup /backup/daily/<snap>/pg_base",
        "combine_restore": f"docker run --rm -v /volume1/syspool_backup/MyLibrary:/backup postgres:18 pg_combinebackup -o /backup/restore_merged /backup/weekly/{base_snap}/pg_base /backup/daily/<snap>/pg_base",
        "restore_app_configs": "tar -xzf mylibrary_app.tar.gz -C /volume1/common/",
    }
else:
    pg_label = "pg_base/ (PostgreSQL 18 FULL)"
    restore_examples = {
        "verify_backup": "docker run --rm -v /volume1/syspool_backup/MyLibrary:/backup postgres:18 pg_verifybackup /backup/weekly/<snap>/pg_base",
        "restore_cluster": "Stop devstack_postgres, replace /volume1/common/DevStack/data/postgres/18/docker with pg_base/, start devstack_postgres",
        "restore_app_configs": "tar -xzf mylibrary_app.tar.gz -C /volume1/common/",
    }

files[pg_label] = int(pg_base_bytes or 0)

manifest = {
    "snapshot_timestamp": ts_str,
    "snapshot_date": date_str,
    "iso_week": iso_week,
    "backup_mode": backup_mode,
    "base_snapshot": base_snap,
    "pg_base_size_bytes": int(pg_base_bytes or 0),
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
    "restore_examples": restore_examples,
}
with open(manifest_path, "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, indent=2)
    fh.write("\n")
PY

# Mark directories traversable (755) and files read-only (444)
find "${STAGE_DIR}" -type d -exec chmod 755 {} +
find "${STAGE_DIR}" -type f -exec chmod 444 {} +

# ==============================================================================
# ATOMIC PROMOTION & ROTATION (only reached after 100% verification passes!)
# ==============================================================================
FINAL_DAILY_DIR="${DAILY_DIR}/daily_${TS_STR}"
mv "${STAGE_DIR}" "${FINAL_DAILY_DIR}"
ln -sfn "${FINAL_DAILY_DIR}" "${DAILY_DIR}/latest"
log "Promoted verified ${BACKUP_MODE^^} daily snapshot -> ${FINAL_DAILY_DIR}"

# 1) Same-day deduplication: remove only earlier snapshots from TODAY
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

# 3) Weekly FULL anchor promotion & rotation (up to ${WEEKLY_KEEP} weeks)
#    Promote whenever BACKUP_MODE == "full" so weekly/latest is always a verified FULL pg_base anchor.
SHOULD_PROMOTE_WEEKLY=0
WEEKLY_REASON=""
if [ "${BACKUP_MODE}" = "full" ]; then
    SHOULD_PROMOTE_WEEKLY=1
    WEEKLY_REASON="${MODE_REASON}"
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

    # Remove any other directory from the exact same ISO week (only if not referenced by active daily)
    ACTIVE_BASES="$(python3 - "${DAILY_DIR}" <<'PY'
import json, os, sys
daily_dir = sys.argv[1]
refs = set()
for name in os.listdir(daily_dir):
    mf = os.path.join(daily_dir, name, "manifest.json")
    if os.path.isfile(mf):
        try:
            d = json.load(open(mf, encoding="utf-8"))
            b = d.get("base_snapshot") or ""
            if b:
                refs.add(b)
        except Exception:
            pass
print(" ".join(sorted(refs)))
PY
)"
    while IFS= read -r same_week_dir; do
        [ -z "${same_week_dir}" ] && continue
        if [ "${same_week_dir}" != "${FINAL_WEEKLY_DIR}" ]; then
            sw_name="$(basename "${same_week_dir}")"
            if [[ " ${ACTIVE_BASES} " == *" ${sw_name} "* ]]; then
                log "Keeping ${sw_name} (still referenced by active daily incremental)"
                continue
            fi
            chmod -R u+w "${same_week_dir}" 2>/dev/null || true
            rm -rf "${same_week_dir}"
        fi
    done < <(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name "weekly_${ISO_WEEK}_*" | sort)

    chmod 755 "${FINAL_WEEKLY_DIR}"
    ln -sfn "${FINAL_WEEKLY_DIR}" "${WEEKLY_DIR}/latest"
    log "Promoted verified FULL weekly anchor (${WEEKLY_REASON}) -> ${FINAL_WEEKLY_DIR}"

    # Rotate weekly backups to keep up to ${WEEKLY_KEEP} weeks (never deleting referenced base)
    mapfile -t ALL_WEEKLIES < <(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'weekly_*' | sort)
    WEEKLY_TOTAL="${#ALL_WEEKLIES[@]}"
    if [ "${WEEKLY_TOTAL}" -gt "${WEEKLY_KEEP}" ]; then
        W_REMOVE=$((WEEKLY_TOTAL - WEEKLY_KEEP))
        for ((i = 0; i < W_REMOVE; i++)); do
            old_weekly="${ALL_WEEKLIES[$i]}"
            ow_name="$(basename "${old_weekly}")"
            if [[ " ${ACTIVE_BASES} " == *" ${ow_name} "* ]]; then
                log "Keeping old weekly anchor ${ow_name} (still referenced by active daily incremental)"
                continue
            fi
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

STATUS_MSG="Backup completed and verified (PostgreSQL 18 ${BACKUP_MODE^^})"
write_status_json "true" "${STATUS_MSG}" "${FINAL_DAILY_DIR}" "${FINAL_WEEKLY_DIR}" "${DURATION_SEC}" "${TOTAL_STAGE_BYTES}" "${BACKUP_MODE}" "${BASE_WEEKLY_NAME}"

HUMAN_SIZE="$(du -sh "${FINAL_DAILY_DIR}" | awk '{print $1}')"
log "SUCCESS: Backup finished in ${DURATION_SEC}s (mode=${BACKUP_MODE^^}, size=${HUMAN_SIZE})."
log "         Active daily snapshots:  $(find "${DAILY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'daily_*' -printf '%f ' | sort)"
log "         Active weekly snapshots: $(find "${WEEKLY_DIR}" -mindepth 1 -maxdepth 1 -type d -name 'weekly_*' -printf '%f ' | sort)"
