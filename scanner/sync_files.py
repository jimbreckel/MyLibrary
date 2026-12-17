import os
import sys
import json
import time
import sqlite3
import argparse
import requests
from utils.metadata_parser import extract_metadata
from utils.lock import ScannerLock, LockError

DB_PATH = 'scanner_state.db'

# Auto-backoff thresholds so NAS Btrfs defragmentation / RAID scrubbing is never fought for IOPS,
# normalized by actual filesystem stat/readdir operations so dense 3-letter Fiction shards
# (with thousands of files across 25 folders) never trigger false-positive pauses:
_IO_WINDOW_DIRS = 25
_IO_MODERATE_SEC = 2.5
_IO_SEVERE_SEC = 5.5
_IO_MODERATE_MS_PER_OP = 40.0
_IO_SEVERE_MS_PER_OP = 85.0
_IO_PAUSE_STEP_SEC = 45.0
_IO_MAX_PAUSE_STEPS = 12


def _read_loadavg_1m() -> float:
    try:
        with open('/proc/loadavg', 'r', encoding='utf-8') as f:
            return float(f.read().split()[0])
    except Exception:
        return 0.0


def _probe_dir_io_seconds(probe_dir: str, max_entries: int = 12) -> float:
    """Measure wall-clock time to stat up to `max_entries` entries in an adjacent directory."""
    t0 = time.monotonic()
    target = probe_dir
    try:
        parent = os.path.dirname(probe_dir.rstrip('/\\'))
        if parent and os.path.isdir(parent):
            # Pick a sibling directory not just walked so we don't only hit hot dentry cache
            with os.scandir(parent) as pit:
                for p_ent in pit:
                    if p_ent.is_dir(follow_symlinks=False) and p_ent.path > probe_dir:
                        target = p_ent.path
                        break
        os.stat(target)
        with os.scandir(target) as it:
            for idx, entry in enumerate(it):
                if idx >= max_entries:
                    break
                try:
                    entry.stat(follow_symlinks=False)
                except OSError:
                    pass
    except OSError:
        pass
    return time.monotonic() - t0


def _maybe_yield_for_nas_io(
    probe_dir: str,
    window_count: int,
    window_elapsed: float,
    was_throttled: bool,
    label: str = 'dirs',
    stat_ops: int = 0,
) -> bool:
    """
    Automatically pause or throttle directory/stat scanning ONLY when per-operation NAS latency
    actually spikes (e.g. during Btrfs filesystem defragmentation or RAID data scrubbing),
    not merely when 25 large directories contain thousands of files at healthy ~3-10ms/stat speed.
    Emits periodic log lines during pauses so `docker_scanner_loop.py`'s 15m watchdog stays alive.
    """
    eff_ops = max(1, int(stat_ops or window_count))
    ms_per_op = (window_elapsed * 1000.0) / eff_ops
    load_1m = _read_loadavg_1m()

    is_severe = window_elapsed >= _IO_SEVERE_SEC and (
        ms_per_op >= _IO_SEVERE_MS_PER_OP
        or (load_1m >= 10.0 and ms_per_op >= _IO_MODERATE_MS_PER_OP)
    )
    if is_severe:
        print(
            f"  [IO-THROTTLE] Severe NAS disk I/O contention detected "
            f"({window_count} {label} / {eff_ops} stats took {window_elapsed:.1f}s = {ms_per_op:.1f}ms/op, load={load_1m:.1f} at {probe_dir}). "
            f"Pausing scanner for {int(_IO_PAUSE_STEP_SEC)}s to yield IOPS to NAS maintenance & Web UI...",
            flush=True,
        )
        for step in range(1, _IO_MAX_PAUSE_STEPS + 1):
            time.sleep(_IO_PAUSE_STEP_SEC)
            probe_dt = _probe_dir_io_seconds(probe_dir)
            cur_load = _read_loadavg_1m()
            if probe_dt < 0.35 and cur_load < 12.0:
                print(
                    f"  [IO-THROTTLE] NAS disk probe recovered ({probe_dt:.2f}s, load={cur_load:.1f} after {int(step * _IO_PAUSE_STEP_SEC)}s pause) — resuming walk.",
                    flush=True,
                )
                return True
            if step < _IO_MAX_PAUSE_STEPS:
                print(
                    f"  [IO-THROTTLE] NAS disk I/O still saturated (probe={probe_dt:.2f}s, load={cur_load:.1f}, step {step}/{_IO_MAX_PAUSE_STEPS}); "
                    f"sleeping another {int(_IO_PAUSE_STEP_SEC)}s...",
                    flush=True,
                )
        return True

    is_moderate = window_elapsed >= _IO_MODERATE_SEC and ms_per_op >= _IO_MODERATE_MS_PER_OP
    if is_moderate:
        if not was_throttled:
            print(
                f"  [IO-THROTTLE] Elevated NAS disk latency ({window_count} {label} / {eff_ops} stats took {window_elapsed:.2f}s = {ms_per_op:.1f}ms/op); throttling walk pace...",
                flush=True,
            )
        time.sleep(1.5)
        return True

    if was_throttled:
        print(
            f"  [IO-THROTTLE] NAS disk I/O latency back to normal ({window_count} {label} / {eff_ops} stats in {window_elapsed:.2f}s = {ms_per_op:.1f}ms/op) — full speed resumed.",
            flush=True,
        )
    return False


def _connect_db():
    try:
        from epubmeta.pg_scanner_db import connect_scanner_db
        return connect_scanner_db(DB_PATH, timeout=30.0)
    except Exception:
        return sqlite3.connect(DB_PATH, timeout=30.0)


def process_file_metadata(args):
    abspath, item_type = args
    try:
        meta = extract_metadata(abspath, item_type=item_type)
        meta['item_type'] = item_type
        return abspath, meta, None
    except Exception as e:
        return abspath, None, str(e)


def process_tobooks_drop_folder():
    """
    Priority 1 Pre-Stage: Automatically organize incoming books from `/toBooks` into `/books/<Category>/<Shard>/`.
    """
    try:
        from pathlib import Path
        from orgbooks.organizer import process_tobooks_directory
        tobooks_dir = Path('/toBooks')
        books_dir = Path('/books')
        if tobooks_dir.exists() and books_dir.exists():
            tb_res = process_tobooks_directory(tobooks_dir, books_dir)
            if tb_res:
                print(f"\n[OrgBooks] Organized {len(tb_res)} incoming book(s) from {tobooks_dir} into {books_dir}:", flush=True)
                for r in tb_res:
                    if r.get('ok'):
                        print(f"  [OrgBooks] {r.get('status_msg')}", flush=True)
                    else:
                        print(f"  [OrgBooks] Error: {r.get('error')}", flush=True)
    except Exception as e_tb:
        print(f"Warning: OrgBooks check failed: {e_tb}", flush=True)


def process_periodicals_drop_folder(
    drop_path_str='/toMags',
    force_adult=False,
    epubmeta_config=None,
    server_url=None,
    api_token=None,
    defer_on_ai_budget=True,
    is_manual=False,
):
    """
    Priority 2/3 Pre-Stage: Organize incoming periodicals from `/toMags` into `/periodicals`
    (or `/xtoAdult` into `/xAdult` when `force_adult=True`), and immediately sync newly
    moved files to BookDB so daily periodicals don't wait behind multi-hour `/books` runs.
    """
    organized_targets = []
    try:
        from pathlib import Path
        from orgperiodicals.crawler import find_files
        from orgperiodicals.organizer import identify_and_organize_periodical
        from orgperiodicals.cli import clean_empty_dirs

        # Automated scanner runs strictly without AI on magazines ($0.00 Gemini spend);
        # manual UI queue pushes (`is_manual=True`) may still use Gemini cover analysis on demand.
        gemini_key = (
            ((epubmeta_config or {}).get('gemini_api_key') or os.environ.get('GEMINI_API_KEY'))
            if is_manual
            else None
        )
        periodicals_dir = Path('/periodicals')
        adult_dir = Path('/xAdult')

        drop_dir = Path(drop_path_str)
        if not drop_dir.exists() or not drop_dir.is_dir():
            return organized_targets
        files = list(find_files(drop_dir, max_depth=3))
        if not files:
            return organized_targets
        moved_old_paths = []
        deferred_budget_cnt = 0
        print(f"\n[OrgPeriodicals] Organizing {len(files)} incoming file(s) from {drop_dir}...", flush=True)
        for fp in files:
            old_abspath = os.path.abspath(str(fp))
            try:
                res = identify_and_organize_periodical(
                    file_path=fp,
                    periodicals_dir=periodicals_dir if periodicals_dir.exists() else None,
                    adult_dir=adult_dir if adult_dir.exists() else None,
                    gemini_key=gemini_key,
                    move_file=True,
                    force_adult=force_adult,
                    defer_on_ai_budget=defer_on_ai_budget,
                    is_manual=is_manual,
                )
                if res.get('deferred_ai_budget'):
                    deferred_budget_cnt += 1
                    print(f"  [OrgPeriodicals] QUEUED (daily $3 AI budget reached, keeping in {drop_dir.name} for tomorrow): {fp.name}", flush=True)
                    continue
                status_msg = str(res.get('status_msg') or '')
                print(f"  [OrgPeriodicals] {status_msg}", flush=True)
                target_path = res.get('target_path')
                if target_path and status_msg.startswith('SUCCESS:') and Path(target_path).exists():
                    new_abspath = os.path.abspath(str(target_path))
                    organized_targets.append(new_abspath)
                    if old_abspath != new_abspath and not os.path.exists(old_abspath):
                        moved_old_paths.append(old_abspath)
            except Exception as f_err:
                print(f"  [OrgPeriodicals] Error organizing {fp.name}: {f_err}", flush=True)
        try:
            clean_empty_dirs(drop_dir, adult_dir if force_adult else periodicals_dir)
        except Exception:
            pass
        if deferred_budget_cnt:
            print(f"[OrgPeriodicals] Left {deferred_budget_cnt} ambiguous file(s) queued in {drop_dir} to process on next daily AI budget cycle.", flush=True)

        if organized_targets and server_url and api_token:
            init_local_db()
            synced_batch = []
            print(f"[OrgPeriodicals] Immediately syncing {len(organized_targets)} organized periodical(s) to BookDB...", flush=True)
            for abspath in organized_targets:
                try:
                    st = os.stat(abspath)
                    modified_at = str(st.st_mtime)
                    size = st.st_size
                    _, meta, err = process_file_metadata((abspath, 'MAGAZINE'))
                    if err or not meta:
                        print(f"  [OrgPeriodicals] Metadata warning for {os.path.basename(abspath)}: {err}", flush=True)
                        continue
                    if send_to_server(server_url, api_token, meta):
                        synced_batch.append((abspath, modified_at, size, meta.get('file_hash')))
                except Exception as s_err:
                    print(f"  [OrgPeriodicals] Immediate sync warning for {os.path.basename(abspath)}: {s_err}", flush=True)
            if synced_batch:
                update_cached_states_batch(synced_batch)
            if moved_old_paths:
                if send_deleted_paths_to_server(server_url, api_token, moved_old_paths):
                    remove_cached_states_batch(moved_old_paths)
    except Exception as e:
        print(f"Warning: OrgPeriodicals check failed for {drop_path_str}: {e}", flush=True)
    return organized_targets


def process_drop_folders_with_orgperiodicals(epubmeta_config=None, server_url=None, api_token=None):
    """Execute Books -> Magazines -> Adult drop folders and immediately sync organized periodicals."""
    process_tobooks_drop_folder()
    process_periodicals_drop_folder('/toMags', force_adult=False, epubmeta_config=epubmeta_config, server_url=server_url, api_token=api_token)
    process_periodicals_drop_folder('/xtoAdult', force_adult=True, epubmeta_config=epubmeta_config, server_url=server_url, api_token=api_token)


def upload_file_metadata(args):
    server_url, api_token, abspath, modified_at, size, metadata = args
    success = send_to_server(server_url, api_token, metadata)
    return abspath, modified_at, size, metadata.get('file_hash') if success else None, success


def init_local_db():
    """Initialize local SQLite DB to keep track of file sync state (incremental scanning)."""
    conn = _connect_db()
    cursor = conn.cursor()
    try:
        cursor.execute('PRAGMA journal_mode=DELETE')
        cursor.execute('PRAGMA synchronous=NORMAL')
    except Exception:
        pass
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS file_states (
            filepath TEXT PRIMARY KEY,
            modified_at TEXT,
            size INTEGER,
            hash TEXT,
            synced_at TEXT
        )
    ''')
    conn.commit()
    conn.close()


def load_all_cached_states(directory=None):
    """Load cached file states for `directory` into a compact tuple dictionary `(modified_at, size)`."""
    cache = {}
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        if directory:
            norm_dir = os.path.abspath(directory)
            dir_prefix = norm_dir if norm_dir.endswith(os.sep) else norm_dir + os.sep
            cursor.execute(
                'SELECT filepath, modified_at, size FROM file_states '
                'WHERE filepath LIKE ? OR filepath = ?',
                (dir_prefix + '%', norm_dir)
            )
        else:
            cursor.execute('SELECT filepath, modified_at, size FROM file_states')
        while True:
            rows = cursor.fetchmany(50000)
            if not rows:
                break
            for row in rows:
                cache[row[0]] = (row[1], row[2])
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Warning: Failed to load cache: {e}", flush=True)
    return cache


def update_cached_state(filepath, modified_at, size, file_hash):
    """Save the current sync state of a file."""
    conn = _connect_db()
    cursor = conn.cursor()
    import datetime
    now = datetime.datetime.utcnow().isoformat()
    cursor.execute('''
        INSERT INTO file_states (filepath, modified_at, size, hash, synced_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(filepath) DO UPDATE SET
            modified_at = excluded.modified_at,
            size = excluded.size,
            hash = excluded.hash,
            synced_at = excluded.synced_at
    ''', (filepath, modified_at, size, file_hash, now))
    conn.commit()
    conn.close()


def update_cached_states_batch(batch_data):
    """Save the current sync state of multiple files in a single transaction."""
    if not batch_data:
        return
    conn = _connect_db()
    cursor = conn.cursor()
    import datetime
    now = datetime.datetime.utcnow().isoformat()
    rows = [(item[0], item[1], item[2], item[3], now) for item in batch_data]
    cursor.executemany('''
        INSERT INTO file_states (filepath, modified_at, size, hash, synced_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(filepath) DO UPDATE SET
            modified_at = excluded.modified_at,
            size = excluded.size,
            hash = excluded.hash,
            synced_at = excluded.synced_at
    ''', rows)
    conn.commit()
    conn.close()


def remove_cached_states_batch(deleted_paths):
    """Remove deleted files from the local SQLite cache."""
    if not deleted_paths:
        return
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.executemany('DELETE FROM file_states WHERE filepath = ?', [(p,) for p in deleted_paths])
    conn.commit()
    conn.close()


def send_to_server(server_url, api_token, metadata):
    """Send the extracted file metadata to the Django central application."""
    url = f"{server_url.rstrip('/')}/api/sync/file/"
    headers = {
        'Authorization': f'Bearer {api_token}',
        'Content-Type': 'application/json'
    }
    try:
        response = requests.post(url, json=metadata, headers=headers, timeout=30)
        if response.status_code in (200, 201):
            print(f" Successfully synced: {metadata['file_name']}")
            return True
        else:
            err_preview = (response.text or "")[:300].replace("\n", " ")
            print(f" Failed to sync {metadata['file_name']}. Server returned status {response.status_code}: {err_preview}")
            return False
    except Exception as e:
        print(f" Error connecting to server: {e}")
        return False


def send_deleted_paths_to_server(server_url, api_token, deleted_paths, batch_size=200):
    """Notify central server of deleted paths in small batches, avoiding massive payloads."""
    if not deleted_paths:
        return True
    url = f"{server_url.rstrip('/')}/api/sync/cleanup/"
    headers = {
        'Authorization': f'Bearer {api_token}',
        'Content-Type': 'application/json'
    }
    total_pruned_locations = 0
    total_pruned_catalog = 0
    success_all = True

    for i in range(0, len(deleted_paths), batch_size):
        chunk = deleted_paths[i:i + batch_size]
        payload = {'deleted_paths': chunk}
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=30)
            if response.status_code == 200:
                data = response.json()
                total_pruned_locations += data.get('deleted_locations', 0)
                total_pruned_catalog += data.get('deleted_catalog_items', 0)
            else:
                err_preview = (response.text or "")[:300].replace("\n", " ")
                print(f" Failed to prune chunk of {len(chunk)} paths. Server status {response.status_code}: {err_preview}")
                success_all = False
        except Exception as e:
            print(f" Error connecting to server for cleanup: {e}")
            success_all = False

    if total_pruned_locations > 0 or total_pruned_catalog > 0:
        print(f" Cleaned up library index: pruned {total_pruned_locations} deleted locations and {total_pruned_catalog} empty catalog items.")
    else:
        print(f" Cleaned up library index: no obsolete items to remove.")
    return success_all


def scan_directory(
    directory,
    server_url,
    api_token,
    item_type='BOOK',
    force=False,
    recursive=True,
    epubmeta_config=None,
    calibre_libraries=None,
):
    """Scan directory, enrich metadata via epubmeta in a single walk, and sync files concurrently."""
    init_local_db()

    if item_type == 'AUDIOBOOK':
        supported_extensions = {'.mp3', '.m4b', '.m4a'}
    elif item_type == 'MAGAZINE':
        supported_extensions = {'.epub', '.pdf', '.mobi', '.azw', '.azw3', '.cbr', '.cbz'}
    else:
        supported_extensions = {'.epub', '.pdf', '.mobi', '.azw', '.azw3'}

    print(f"\nScanning: {directory} (Type: {item_type}, Recursive: {recursive})", flush=True)

    total_files = 0
    synced_files = 0
    skipped_files = 0
    failed_files = 0

    want_enrich = bool(item_type == 'BOOK' and epubmeta_config and epubmeta_config.get('enabled', False))
    enrich_allowed_exts = {'.epub', '.pdf', '.mobi', '.azw', '.azw3'}
    if epubmeta_config:
        if epubmeta_config.get('ignore_pdfs', False):
            enrich_allowed_exts.discard('.pdf')
        if epubmeta_config.get('pdf_only', False):
            enrich_allowed_exts = {'.pdf'}

    excluded_dirs = {
        '_quarantine', 'quarantine', 'bak', 'books_bad', '@eadir', '#recycle',
        '.recycle', '$recycle.bin', '.appledouble', '.trashes', '.spotlight-v100',
    }

    # 1. Load cached file states first and stream os.walk directly (avoiding a 1.48M-item scan_items list)
    files_to_parse = []  # list of (abspath, modified_at, size, name)
    unchanged_for_enrich = []  # list of abspath strings only for enrich_allowed_exts
    cache = load_all_cached_states(directory)

    def _inspect_entry(abspath: str, name: str):
        nonlocal total_files, skipped_files, failed_files
        total_files += 1
        try:
            stat = os.stat(abspath)
            modified_at = str(stat.st_mtime)
            size = 0 if os.path.isdir(abspath) else stat.st_size

            cached = cache.pop(abspath, None)
            is_unchanged = (
                not force
                and cached is not None
                and (cached[0] == modified_at or cached[0] == 'backfilled')
                and cached[1] == size
            )

            if is_unchanged:
                skipped_files += 1
                if want_enrich and os.path.splitext(abspath)[1].lower() in enrich_allowed_exts:
                    unchanged_for_enrich.append(abspath)
                return

            files_to_parse.append((abspath, modified_at, size, name))
        except Exception as e:
            print(f"  Error reading stats for {name}: {e}")
            failed_files += 1

    dirs_walked_count = 0
    if item_type == 'AUDIOBOOK':
        dirs_walked_count = 1
        print(f"  Walking directory: {directory} [dirs_walked={dirs_walked_count}]", flush=True)
        for name in os.listdir(directory):
            path = os.path.join(directory, name)
            if os.path.isdir(path):
                _inspect_entry(os.path.abspath(path), name)
    else:
        io_win_start = time.monotonic()
        io_win_dirs = 0
        io_win_ops = 0
        io_was_throttled = False
        for root, dirs, files in os.walk(directory):
            # Prioritize pure book folders ahead of magazine-like subfolders inside /books
            dirs[:] = sorted(
                [d for d in dirs if d.lower() not in excluded_dirs and not d.startswith('._')],
                key=lambda d: (1 if ('mag' in d.lower() or 'periodical' in d.lower()) else 0, d.lower()),
            )
            dirs_walked_count += 1
            io_win_dirs += 1
            io_win_ops += 1
            if dirs_walked_count <= 5 or root.count('/') <= 2 or dirs_walked_count % 100 == 0:
                print(f"  Walking directory: {root} [dirs_walked={dirs_walked_count}]", flush=True)
            if not recursive:
                dirs.clear()
            for file in files:
                if file.startswith('._') or file.startswith('.epubmeta_tmp_'):
                    continue
                ext = os.path.splitext(file)[1].lower()
                if ext not in supported_extensions:
                    continue
                filepath = os.path.join(root, file)
                io_win_ops += 1
                _inspect_entry(os.path.abspath(filepath), file)
            if io_win_dirs >= _IO_WINDOW_DIRS:
                win_dt = time.monotonic() - io_win_start
                io_was_throttled = _maybe_yield_for_nas_io(
                    root, io_win_dirs, win_dt, io_was_throttled, label='dirs', stat_ops=io_win_ops
                )
                io_win_dirs = 0
                io_win_ops = 0
                io_win_start = time.monotonic()
        print(f"  Finished walking {directory} [dirs_walked={dirs_walked_count}] (discovered {total_files} files)", flush=True)

    # Compute deleted paths now from remaining cache entries and free 1.48M-entry cache BEFORE EnrichmentSession loads
    norm_dir = os.path.abspath(directory)
    dir_prefix = norm_dir if norm_dir.endswith(os.sep) else norm_dir + os.sep
    deleted_paths = []
    del_check_cnt = 0
    del_win_start = time.monotonic()
    del_was_throttled = False
    for cached_path in cache.keys():
        if not (cached_path == norm_dir or cached_path.startswith(dir_prefix)):
            continue
        del_check_cnt += 1
        if not os.path.exists(cached_path):
            deleted_paths.append(cached_path)
        if del_check_cnt >= 50:
            del_dt = time.monotonic() - del_win_start
            del_was_throttled = _maybe_yield_for_nas_io(
                directory, del_check_cnt, del_dt, del_was_throttled, label='deleted-path checks', stat_ops=del_check_cnt
            )
            del_check_cnt = 0
            del_win_start = time.monotonic()
    del cache
    import gc
    gc.collect()

    # 2. Initialize unified epubmeta session after freeing file_states cache
    enrich_session = None
    new_enrich_candidates = []
    backfill_enrich_candidates = []
    total_backfill_eligible = 0
    if want_enrich:
        try:
            from epubmeta.scanner_integration import EnrichmentSession
            enrich_session = EnrichmentSession(
                scanner_db_path=DB_PATH,
                server_url=server_url,
                api_token=api_token,
                epubmeta_config=epubmeta_config,
                calibre_libraries=calibre_libraries,
            )
            max_keep_backfill = max((enrich_session.max_files or 4000) * 4, 16000)
            for abspath, _, _, _ in files_to_parse:
                if enrich_session.is_eligible_for_enrichment(abspath, cached_hash=None, force=force):
                    new_enrich_candidates.append(abspath)
            for abspath in unchanged_for_enrich:
                if enrich_session.is_eligible_for_enrichment(abspath, cached_hash=None, force=False):
                    total_backfill_eligible += 1
                    if len(backfill_enrich_candidates) < max_keep_backfill:
                        backfill_enrich_candidates.append(abspath)
        except Exception as em_err:
            print(f"Warning: Could not initialize epubmeta enrichment session: {em_err}", flush=True)
            enrich_session = None
    del unchanged_for_enrich
    if enrich_session:
        enrich_session.processed_map.clear()
        if enrich_session.mylibrary_client:
            enrich_session.mylibrary_client.skip_hashes.clear()
            enrich_session.mylibrary_client.skip_rel_paths.clear()
            enrich_session.mylibrary_client.complete_hashes.clear()
            enrich_session.mylibrary_client.complete_rel_paths.clear()
    gc.collect()

    # 3. Unified epubmeta Enrichment Pass (New/changed files prioritized first, then backfill up to max_files)
    quarantined_paths = []
    if enrich_session:
        enrich_res = enrich_session.run_enrichment_batch(
            new_candidates=new_enrich_candidates,
            backfill_candidates=backfill_enrich_candidates,
            scan_root=directory,
            total_backfill_eligible=total_backfill_eligible,
        )
        enriched_synced_set = enrich_res.get("enriched_synced_paths", set())
        quarantined_paths = enrich_res.get("quarantined_paths", [])
        quarantined_set = set(quarantined_paths)

        if enriched_synced_set or quarantined_set:
            remaining_to_parse = []
            for item in files_to_parse:
                abspath = item[0]
                if abspath in enriched_synced_set:
                    # Already enriched on disk, hashed, synced to BookDB, and recorded in file_states!
                    synced_files += 1
                elif abspath in quarantined_set or not os.path.exists(abspath):
                    # Moved to quarantine as corrupt
                    failed_files += 1
                else:
                    remaining_to_parse.append(item)
            files_to_parse = remaining_to_parse

    # Free enrichment structures before parallel metadata extraction to minimize RAM usage
    del enrich_session
    del new_enrich_candidates
    del backfill_enrich_candidates
    import gc
    gc.collect()

    # 4. Parallel Metadata Extraction & Concurrent Uploads (with strict per-file timeout so no file can hang the scanner)
    if files_to_parse:
        print(f"Found {len(files_to_parse)} files needing metadata extraction and syncing.", flush=True)
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed

        chunk_size = 250
        total_chunks = (len(files_to_parse) + chunk_size - 1) // chunk_size
        print(f"Processing in {total_chunks} chunks of {chunk_size}...", flush=True)

        with ThreadPoolExecutor(max_workers=4) as uploader:
            for i in range(0, len(files_to_parse), chunk_size):
                chunk = files_to_parse[i:i + chunk_size]
                chunk_idx = (i // chunk_size) + 1
                print(f"\n--- Processing Chunk {chunk_idx}/{total_chunks} ({len(chunk)} files) ---", flush=True)

                parsed_metadata = {}
                chunk_timeouts = 0
                for item in chunk:
                    abspath, modified_at, size, file_name = item
                    file_pool = ThreadPoolExecutor(max_workers=1)
                    try:
                        fut = file_pool.submit(process_file_metadata, (abspath, item_type))
                        res_path, meta, error = fut.result(timeout=20.0)
                        if error:
                            print(f"  Error extracting metadata for {file_name}: {error}", flush=True)
                            failed_files += 1
                        else:
                            parsed_metadata[res_path] = (meta, modified_at, size)
                    except FuturesTimeoutError:
                        chunk_timeouts += 1
                        print(f"  Timeout (20s) extracting metadata for {file_name}; using filename fallback.", flush=True)
                        fallback_meta = {
                            'file_name': file_name,
                            'file_path': abspath,
                            'file_size': size,
                            'file_format': os.path.splitext(file_name)[1][1:].upper() or 'BOOK',
                            'file_hash': '',
                            'title': os.path.splitext(file_name)[0],
                            'authors': 'Unknown Author',
                            'item_type': item_type,
                            'is_invalid': True,
                            'has_drm': False,
                        }
                        parsed_metadata[abspath] = (fallback_meta, modified_at, size)
                    except Exception as e:
                        print(f"  Exception extracting metadata for {file_name}: {e}", flush=True)
                        failed_files += 1
                    finally:
                        file_pool.shutdown(wait=False, cancel_futures=True)
                    if chunk_timeouts >= 2:
                        _maybe_yield_for_nas_io(directory, 25, _IO_SEVERE_SEC, True, label='timed-out file reads')
                        chunk_timeouts = 0

                if not parsed_metadata:
                    continue

                upload_tasks = {
                    uploader.submit(
                        upload_file_metadata,
                        (server_url, api_token, path, data[1], data[2], data[0])
                    ): path for path, data in parsed_metadata.items()
                }

                success_batch = []
                for future in as_completed(upload_tasks):
                    path = upload_tasks[future]
                    try:
                        abspath, modified_at, size, file_hash, success = future.result(timeout=35.0)
                        if success:
                            success_batch.append((abspath, modified_at, size, file_hash))
                            synced_files += 1
                        else:
                            failed_files += 1
                    except Exception as e:
                        print(f"  Exception during upload: {e}", flush=True)
                        failed_files += 1

                if success_batch:
                    update_cached_states_batch(success_batch)

    # 5. Deletion Pruning Phase (includes any files moved to quarantine during this run)
    print(f"Pruning deleted files from database...", flush=True)
    for q_path in quarantined_paths:
        if q_path not in deleted_paths:
            deleted_paths.append(q_path)

    if deleted_paths:
        print(f"Found {len(deleted_paths)} deleted/quarantined files to prune from server and local cache.")
        if send_deleted_paths_to_server(server_url, api_token, deleted_paths):
            remove_cached_states_batch(deleted_paths)
    else:
        print(f"No deleted files found under {directory}.")

    print(f"Scan Finished. Discovered: {total_files} | Synced: {synced_files} | Skipped: {skipped_files} | Failed: {failed_files}", flush=True)
    return total_files, synced_files, skipped_files, failed_files


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="MyLibrary Unified Off-Webpage File Scanner & Metadata Enricher")
    parser.add_argument('--dir', help="Directory path to scan (overrides config.json)")
    parser.add_argument('--type', default='BOOK', choices=['BOOK', 'MAGAZINE', 'AUDIOBOOK'], help="Item type for directory (default: BOOK)")
    parser.add_argument('--no-recursive', action='store_true', help='Do not scan subdirectories')
    parser.add_argument('--no-enrich', action='store_true', help='Skip epubmeta metadata enrichment pass')
    parser.add_argument('--server', help="Django server URL (overrides config.json)")
    parser.add_argument('--token', help="API Security Token (overrides config.json)")
    parser.add_argument('--force', action='store_true', help="Force re-scan and sync all files")

    args = parser.parse_args()

    # Defaults
    server_url = args.server or 'http://localhost:8000'
    api_token = args.token or 'super-secret-sync-token-12345'
    folders_to_scan = []
    epubmeta_config = None
    calibre_libraries = []

    # Check for config.json (prefer bind-mounted /config/config.json inside container)
    config_path = '/config/config.json' if os.path.exists('/config/config.json') else os.path.join(os.path.dirname(__file__), 'config.json')
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r') as f:
                config = json.load(f)
                server_url = args.server or config.get('server_url', server_url)
                api_token = args.token or config.get('api_token', api_token)
                epubmeta_config = config.get('epubmeta')
                calibre_libraries = config.get('calibre_libraries', [])

                if 'state_db' in config:
                    configured_path = config['state_db']
                    db_dir = os.path.dirname(configured_path)
                    if not db_dir or os.path.exists(db_dir):
                        DB_PATH = configured_path
                    else:
                        print(f"Warning: Directory for configured state_db '{db_dir}' does not exist. Falling back to local state DB '{DB_PATH}'.")

                if not args.dir:
                    folders_to_scan = config.get('scan_folders', [])
        except Exception as e:
            print(f"Warning: Failed to parse config.json: {e}")

    if args.no_enrich and epubmeta_config:
        epubmeta_config = {**epubmeta_config, 'enabled': False}

    if args.dir:
        default_rec = (args.type != 'AUDIOBOOK')
        recursive_val = False if args.no_recursive else default_rec
        folders_to_scan = [{'path': args.dir, 'type': args.type, 'recursive': recursive_val}]

    if not folders_to_scan:
        print("Error: No directories to scan. Please specify --dir or configure scan_folders in config.json.")
        sys.exit(1)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    logs_dir = os.path.join(base_dir, 'logs')
    os.makedirs(logs_dir, exist_ok=True)
    lock_file = os.path.join(logs_dir, 'nas_scanner.lock')
    try:
        with ScannerLock(lock_file):
            print(f"Connecting to central server: {server_url}")

            # Strictly prioritize scan folders: 1. Books (/books) -> 2. Audiobooks (/audiobooks) -> 3. Magazines (/periodicals) -> 4. Adult (/xAdult)
            def _folder_priority_key(f_cfg):
                p_str = str(f_cfg.get('path') or '').lower()
                f_type = str(f_cfg.get('type') or 'BOOK').upper()
                if f_type == 'BOOK' and 'adult' not in p_str:
                    return 0
                if f_type == 'AUDIOBOOK':
                    return 1
                if f_type == 'MAGAZINE' and 'adult' not in p_str and 'xadult' not in p_str:
                    return 2
                if 'adult' in p_str or 'xadult' in p_str:
                    return 3
                return 4

            folders_to_scan = sorted(folders_to_scan, key=_folder_priority_key)
            did_tobooks = False
            did_audiobooks_api = False
            did_tomags = False
            did_xtoadult = False

            total_dis = 0
            total_sync = 0
            total_skip = 0
            total_fail = 0

            # Strict sequential processing order:
            #   1. New Books  (/toBooks -> /books + epubmeta enrichment/queueing)
            #   2. Audiobooks (/audiobooks + full M4B metadata/cover/chapter TOC sync)
            #   3. Magazines  (/toMags -> /periodicals)
            #   4. Adult      (/xtoAdult -> /xAdult)
            for folder in folders_to_scan:
                path = folder.get('path')
                item_type = folder.get('type', 'BOOK')
                default_rec = (item_type != 'AUDIOBOOK')
                is_rec = False if args.no_recursive else folder.get('recursive', default_rec)

                if not path:
                    continue

                if not args.dir:
                    p_low = str(path).lower()
                    if item_type == 'BOOK' and not did_tobooks:
                        process_tobooks_drop_folder()
                        did_tobooks = True
                    elif item_type == 'MAGAZINE' and 'adult' not in p_low and not did_tomags:
                        process_periodicals_drop_folder(
                            '/toMags', force_adult=False, epubmeta_config=epubmeta_config,
                            server_url=server_url, api_token=api_token,
                        )
                        did_tomags = True
                    elif ('adult' in p_low or 'xadult' in p_low) and not did_xtoadult:
                        process_periodicals_drop_folder(
                            '/xtoAdult', force_adult=True, epubmeta_config=epubmeta_config,
                            server_url=server_url, api_token=api_token,
                        )
                        did_xtoadult = True

                if not os.path.exists(path):
                    print(f"Error: Directory path does not exist: {path}. Skipping.")
                    total_fail += 1
                    continue

                dis, sync, skip, fail = scan_directory(
                    path,
                    server_url,
                    api_token,
                    item_type,
                    args.force,
                    is_rec,
                    epubmeta_config=epubmeta_config if item_type == 'BOOK' else None,
                    calibre_libraries=calibre_libraries,
                )
                total_dis += dis
                total_sync += sync
                total_skip += skip
                total_fail += fail

                if item_type == 'AUDIOBOOK' and not did_audiobooks_api:
                    did_audiobooks_api = True
                    try:
                        from sync_audiobooks import trigger_audiobook_sync
                        print(f"\n[Audiobooks] Syncing M4B covers, chapters, and pruning removed folders via {server_url}...", flush=True)
                        ab_res = trigger_audiobook_sync(server_url, force=args.force)
                        ab_dis = int(ab_res.get('total_dirs') or 0)
                        ab_sync = int(ab_res.get('created') or 0) + int(ab_res.get('updated') or 0)
                        ab_skip = int(ab_res.get('skipped') or 0)
                        ab_pruned = int(ab_res.get('pruned') or 0)
                        ab_ch = int(ab_res.get('chapters_indexed') or 0)
                        print(
                            f"GLOBAL AUDIOBOOKS SYNC SUMMARY: Discovered: {ab_dis} | Synced: {ab_sync} | "
                            f"Skipped: {ab_skip} | Pruned: {ab_pruned} | Chapters Indexed: {ab_ch}",
                            flush=True,
                        )
                    except Exception as ab_err:
                        print(f"Warning: M4B Audiobook API sync failed: {ab_err}", flush=True)

                elif item_type == 'MAGAZINE' and not args.no_enrich:
                    try:
                        from orgperiodicals.non_ai_enricher import enrich_periodicals_without_ai
                        is_adult_scan = ('adult' in str(path).lower() or 'xadult' in str(path).lower())
                        default_batch = 1000 if is_adult_scan else 1500
                        per_batch = int((epubmeta_config or {}).get('periodicals_non_ai_batch_size') or default_batch)
                        enrich_periodicals_without_ai(
                            directory_prefix=path,
                            batch_limit=per_batch,
                            db_path=DB_PATH,
                            io_throttle_fn=_maybe_yield_for_nas_io,
                        )
                    except Exception as per_enr_err:
                        print(f"Warning: Periodicals Non-AI enrichment pass failed for {path}: {per_enr_err}", flush=True)

            print("\n==================================")
            print("GLOBAL SYNC SUMMARY:")
            print(f"  Discovered: {total_dis}")
            print(f"  Synced:     {total_sync}")
            print(f"  Skipped:    {total_skip}")
            print(f"  Failed:     {total_fail}")
            print("==================================")
    except LockError as e:
        print(f"Error: {e}")
        sys.exit(1)
