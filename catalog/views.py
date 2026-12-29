import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from django.conf import settings
from django.core.paginator import Paginator
from django.shortcuts import render
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import ListView, TemplateView
from django.db.models import Count, F, Q
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response

from .models import (
    CatalogItem,
    FileLocation,
    build_author_q_filter,
    clean_html_description,
    exclude_vx_restricted_queryset,
    format_normalized_authors_str,
    is_vx_restricted_path,
)
from .pg_scanner_db import connect_scanner_db, is_postgres_scanner_enabled
from .search import (
    SEARCH_KEYWORDS_SPEC,
    build_top_folder_q_filter,
    get_grouped_search_keywords_spec,
    get_keyword_autocomplete_suggestions,
    parse_search_query,
    perform_search,
)


_MAIN_DASHBOARD_CACHE: dict = {
    'expires_at': 0.0,
    'stats': None,
    'available_formats': None,
    '_refreshing': False,
}
_LAST_DROP_FOLDER_POLL_AT: float = 0.0


def _get_dashboard_meta_disk_paths() -> list[Path]:
    paths: list[Path] = []
    for d in (Path('/books_bad'), Path('/volume1/common/Media/Books_bad'), Path(r'U:\Media\Books_bad')):
        try:
            if d.exists() and d.is_dir():
                paths.append(d / '.dashboard_meta_cache.json')
                break
        except Exception:
            continue
    paths.append(Path('/tmp/mylibrary_dashboard_meta_cache.json'))
    return paths


def _get_cached_dashboard_meta() -> tuple[dict, list[str]]:
    """Return (stats_dict, available_formats_list) cached for 120s with stale-while-revalidate."""
    import time as _time
    now_mono = _time.monotonic()
    if (
        _MAIN_DASHBOARD_CACHE['stats'] is not None
        and _MAIN_DASHBOARD_CACHE['available_formats'] is not None
        and now_mono < _MAIN_DASHBOARD_CACHE['expires_at']
    ):
        return _MAIN_DASHBOARD_CACHE['stats'], _MAIN_DASHBOARD_CACHE['available_formats']

    if _MAIN_DASHBOARD_CACHE['stats'] is None or _MAIN_DASHBOARD_CACHE['available_formats'] is None:
        for p in _get_dashboard_meta_disk_paths():
            try:
                if p.exists():
                    age_s = max(0.0, _time.time() - p.stat().st_mtime)
                    data = json.loads(p.read_text(encoding='utf-8'))
                    if isinstance(data.get('stats'), dict) and isinstance(data.get('available_formats'), list) and 'archive_x_files_count' in data['stats']:
                        _MAIN_DASHBOARD_CACHE['stats'] = data['stats']
                        _MAIN_DASHBOARD_CACHE['available_formats'] = data['available_formats']
                        rem_ttl = max(0.0, 120.0 - age_s)
                        _MAIN_DASHBOARD_CACHE['expires_at'] = now_mono + rem_ttl
                        if age_s <= 600.0:
                            if rem_ttl <= 0.0 and not _MAIN_DASHBOARD_CACHE.get('_refreshing'):
                                _MAIN_DASHBOARD_CACHE['_refreshing'] = True
                                _MAIN_DASHBOARD_CACHE['expires_at'] = now_mono + 120.0
                                import threading
                                threading.Thread(target=_rebuild_dashboard_meta_cache, daemon=True).start()
                            return _MAIN_DASHBOARD_CACHE['stats'], _MAIN_DASHBOARD_CACHE['available_formats']
            except Exception:
                continue

    if (
        _MAIN_DASHBOARD_CACHE['stats'] is not None
        and _MAIN_DASHBOARD_CACHE['available_formats'] is not None
        and not _MAIN_DASHBOARD_CACHE.get('_refreshing')
    ):
        _MAIN_DASHBOARD_CACHE['_refreshing'] = True
        _MAIN_DASHBOARD_CACHE['expires_at'] = now_mono + 120.0
        import threading
        threading.Thread(target=_rebuild_dashboard_meta_cache, daemon=True).start()
        return _MAIN_DASHBOARD_CACHE['stats'], _MAIN_DASHBOARD_CACHE['available_formats']

    return _rebuild_dashboard_meta_cache()


_SCANNER_CYCLE_CACHE: dict = {
    'expires_at': 0.0,
    'metrics': None,
}


def _get_scanner_cycle_header_disk_paths() -> list[Path]:
    paths: list[Path] = []
    for d in (Path('/books_bad'), Path('/volume1/common/Media/Books_bad'), Path(r'U:\Media\Books_bad')):
        try:
            if d.exists() and d.is_dir():
                paths.append(d / '.scanner_cycle_header.json')
                break
        except Exception:
            continue
    paths.append(Path('/tmp/mylibrary_scanner_cycle_header.json'))
    return paths


def _get_scanner_cycle_metrics(
    fallback_total_files: int = 0,
    fallback_complete_bookdb: int = 0,
    fallback_total_processed: int = 0,
    is_scanning: bool = False,
) -> dict:
    """
    Parse and persist the enrichment queue metrics from `scanner.log` so that:
    1. `eligible_to_enrich_initial` and `skipped_complete_bookdb` are persisted to
       `.scanner_cycle_header.json` and never vanish when `scanner.log` grows past 512 KB.
    2. Both the Status Dashboard (`Remaining to Enrich`) and Catalog Sidebar (`Needs Enriching`)
       share the exact same live `remaining_to_enrich` count.
    """
    import time as _time
    now_m = _time.monotonic()
    if _SCANNER_CYCLE_CACHE['metrics'] is not None and now_m < _SCANNER_CYCLE_CACHE['expires_at']:
        return _SCANNER_CYCLE_CACHE['metrics']

    base_dir = Path(settings.BASE_DIR)
    nas_scanner_dir = base_dir / 'nas_scanner'
    scanner_dir = (
        base_dir / 'scanner'
        if not (nas_scanner_dir / 'scanner_state.db').exists() and (base_dir / 'scanner' / 'scanner_state.db').exists()
        else nas_scanner_dir
    )
    scanner_log_path = scanner_dir / 'logs' / 'scanner.log'
    config_file = scanner_dir / 'config.json'

    persisted: dict = {}
    for p in _get_scanner_cycle_header_disk_paths():
        try:
            if p.exists():
                persisted = json.loads(p.read_text(encoding='utf-8')) or {}
                if persisted:
                    break
        except Exception:
            continue

    eligible_to_enrich_initial = int(persisted.get('eligible_to_enrich_initial') or 0)
    skipped_complete_bookdb = int(persisted.get('skipped_complete_bookdb') or fallback_complete_bookdb or 0)
    new_changed_in_walk = int(persisted.get('new_changed_in_walk') or 0)
    persisted_dirs_walked = int(persisted.get('dirs_walked') or 0)
    cycle_inspected = int(persisted.get('cycle_inspected') or 0)
    cycle_net_used = int(persisted.get('cycle_net_used') or 0)
    cycle_net_cap = 4000
    if config_file.exists():
        try:
            cfg_data = json.loads(config_file.read_text(encoding='utf-8')) or {}
            em_cfg = cfg_data.get('epubmeta') or {}
            if em_cfg.get('max_files'):
                cycle_net_cap = max(4000, int(em_cfg['max_files'])) if int(em_cfg['max_files']) == 2500 else int(em_cfg['max_files'])
        except Exception:
            pass

    remaining_to_catalog = 0
    catalog_sync_chunk_info = ''
    discovered_files_total = int(persisted.get('discovered_files_total') or fallback_total_files or 0)
    header_dirty = False

    if scanner_log_path.exists():
        try:
            with scanner_log_path.open('rb') as lf:
                lf.seek(0, os.SEEK_END)
                fsize = lf.tell()
                lf.seek(max(0, fsize - 512 * 1024), os.SEEK_SET)
                tail_text = lf.read().decode('utf-8', errors='replace')

                elig_pattern = (
                    r'out of (\d+) eligible:\s*(\d+) new/changed,\s*(\d+) backfill;\s*'
                    r'skipped (\d+) previously processed,\s*(\d+) complete/DRM/invalid'
                )
                elig_matches_raw = list(re.finditer(elig_pattern, tail_text))
                # Filter out any anomalous startup match where PostgreSQL wasn't ready yet (skipped_previously_processed < 50000)
                elig_matches = [m for m in elig_matches_raw if int(m.group(4)) >= 50000]
                if not elig_matches and elig_matches_raw:
                    elig_matches = []
                # If the eligibility header scrolled past the 512 KB tail and hasn't been persisted yet,
                # scan up to the last 8 MB of scanner.log once to recover and persist it.
                if (not elig_matches and (skipped_complete_bookdb <= 300000 or eligible_to_enrich_initial <= 0 or eligible_to_enrich_initial > 300000) or persisted_dirs_walked <= 0) and fsize > 512 * 1024:
                    lf.seek(max(0, fsize - 8 * 1024 * 1024), os.SEEK_SET)
                    wider_text = lf.read().decode('utf-8', errors='replace')
                    elig_matches_wide = [m for m in re.finditer(elig_pattern, wider_text) if int(m.group(4)) >= 50000]
                    if elig_matches_wide:
                        m_w = elig_matches_wide[-1]
                        eligible_to_enrich_initial = int(m_w.group(1))
                        new_changed_in_walk = int(m_w.group(2))
                        skipped_complete_bookdb = int(m_w.group(5))
                        header_dirty = True
                    dw_wide = list(re.finditer(r'\[dirs_walked=(\d+)\]', wider_text))
                    if dw_wide:
                        persisted_dirs_walked = int(dw_wide[-1].group(1))
                        header_dirty = True

            last_elig_pos = -1
            if elig_matches:
                m_el = elig_matches[-1]
                last_elig_pos = m_el.start()
                new_elig = int(m_el.group(1))
                new_walk = int(m_el.group(2))
                new_skip_comp = int(m_el.group(5))
                if (
                    new_elig != eligible_to_enrich_initial
                    or new_skip_comp != skipped_complete_bookdb
                ):
                    header_dirty = True
                eligible_to_enrich_initial = new_elig
                new_changed_in_walk = new_walk
                skipped_complete_bookdb = new_skip_comp

            start_matches = list(re.finditer(r'Starting sync_files\.py at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})', tail_text))
            last_start_pos = start_matches[-1].start() if start_matches else 0

            prog_matches = list(
                re.finditer(r'\[(\d+)/(\d+)\s*\|\s*net:(\d+)/(\d+|all)\]\s*Inspecting', tail_text)
            )
            if prog_matches and prog_matches[-1].start() > max(last_elig_pos, last_start_pos):
                m_pr = prog_matches[-1]
                new_inspected = int(m_pr.group(1))
                new_elig_pr = int(m_pr.group(2))
                new_net = int(m_pr.group(3))
                if abs(new_inspected - cycle_inspected) >= 20 or (new_elig_pr != eligible_to_enrich_initial and new_elig_pr < 300000):
                    header_dirty = True
                cycle_inspected = new_inspected
                if new_elig_pr < 300000 or eligible_to_enrich_initial <= 0:
                    eligible_to_enrich_initial = new_elig_pr
                cycle_net_used = new_net
                if m_pr.group(4).isdigit() and is_scanning:
                    logged_cap = int(m_pr.group(4))
                    cycle_net_cap = 4000 if logged_cap == 2500 else logged_cap
            elif elig_matches or start_matches:
                cycle_inspected = 0
                cycle_net_used = 0

            parse_matches = list(
                re.finditer(r'Found (\d+) files needing metadata extraction and syncing', tail_text)
            )
            chunk_matches = list(
                re.finditer(r'Processing Chunk (\d+)/(\d+)\s*\((\d+) files\)', tail_text)
            )
            fin_matches = list(
                re.finditer(
                    r'Scan Finished\.\s*Discovered:\s*(\d+)\s*\|\s*Synced:\s*(\d+)\s*\|\s*Skipped:\s*(\d+)\s*\|\s*Failed:\s*(\d+)',
                    tail_text,
                )
            )
            for fm in reversed(fin_matches):
                disc_val = int(fm.group(1))
                if disc_val > 0:
                    discovered_files_total = max(discovered_files_total, disc_val)
                    break

            cycle_slice = tail_text[last_start_pos:]
            dw_matches = list(re.finditer(r'\[dirs_walked=(\d+)\]', cycle_slice))
            if dw_matches:
                dirs_walked = int(dw_matches[-1].group(1))
                if dirs_walked != persisted_dirs_walked:
                    header_dirty = True
            else:
                cnt_walk = cycle_slice.count('Walking directory:')
                dirs_walked = cnt_walk if cnt_walk > 0 else persisted_dirs_walked
            cycle_synced_log = 0
            cycle_skipped_log = 0
            cycle_failed_log = 0

            last_parse_pos = parse_matches[-1].start() if parse_matches else -1
            last_fin_pos = fin_matches[-1].start() if fin_matches else -1

            if fin_matches and fin_matches[-1].start() >= last_start_pos:
                fm_cur = fin_matches[-1]
                cycle_synced_log = int(fm_cur.group(2))
                cycle_skipped_log = int(fm_cur.group(3))
                cycle_failed_log = int(fm_cur.group(4))
            elif parse_matches and parse_matches[-1].start() >= last_start_pos:
                new_changed_in_walk = max(new_changed_in_walk, int(parse_matches[-1].group(1)))
                if chunk_matches and chunk_matches[-1].start() > last_parse_pos:
                    c_idx = int(chunk_matches[-1].group(1))
                    cycle_synced_log = max(0, (c_idx - 1) * 250 + int(chunk_matches[-1].group(3)))

            if last_parse_pos > last_fin_pos and is_scanning:
                total_to_parse = int(parse_matches[-1].group(1))
                if chunk_matches and chunk_matches[-1].start() > last_parse_pos:
                    c_idx = int(chunk_matches[-1].group(1))
                    c_tot = int(chunk_matches[-1].group(2))
                    remaining_to_catalog = max(0, total_to_parse - (c_idx - 1) * 250)
                    catalog_sync_chunk_info = f'Chunk {c_idx}/{c_tot}'
                else:
                    remaining_to_catalog = total_to_parse
            elif is_scanning and last_elig_pos > last_fin_pos:
                remaining_to_catalog = new_changed_in_walk
        except Exception:
            dirs_walked = 0
            cycle_synced_log = 0
            cycle_skipped_log = 0
            cycle_failed_log = 0
    else:
        dirs_walked = 0
        cycle_synced_log = 0
        cycle_skipped_log = 0
        cycle_failed_log = 0

    if eligible_to_enrich_initial > 0:
        remaining_to_enrich = max(0, eligible_to_enrich_initial - cycle_inspected)
    elif persisted.get('remaining_to_enrich'):
        remaining_to_enrich = int(persisted['remaining_to_enrich'])
    else:
        remaining_to_enrich = max(
            0, fallback_total_files - skipped_complete_bookdb - fallback_total_processed
        )

    result = {
        'eligible_to_enrich_initial': eligible_to_enrich_initial,
        'skipped_complete_bookdb': skipped_complete_bookdb,
        'new_changed_in_walk': new_changed_in_walk,
        'dirs_walked': dirs_walked,
        'cycle_synced_log': cycle_synced_log,
        'cycle_skipped_log': cycle_skipped_log,
        'cycle_failed_log': cycle_failed_log,
        'cycle_inspected': cycle_inspected,
        'cycle_net_used': cycle_net_used,
        'cycle_net_cap': cycle_net_cap,
        'remaining_to_enrich': remaining_to_enrich,
        'remaining_to_catalog': remaining_to_catalog,
        'catalog_sync_chunk_info': catalog_sync_chunk_info,
        'discovered_files_total': discovered_files_total,
    }
    _SCANNER_CYCLE_CACHE['metrics'] = result
    _SCANNER_CYCLE_CACHE['expires_at'] = now_m + 5.0

    if header_dirty or not persisted.get('remaining_to_enrich'):
        raw_json = json.dumps(result)
        for p in _get_scanner_cycle_header_disk_paths():
            try:
                p.write_text(raw_json, encoding='utf-8')
            except Exception:
                continue
    return result


def _rebuild_dashboard_meta_cache() -> tuple[dict, list[str]]:
    import datetime as _dt
    import time as _time
    today_dt = _dt.date.today()
    cutoff_1yr = today_dt - _dt.timedelta(days=365)
    catalog_agg = CatalogItem.objects.aggregate(
        total_items=Count('id'),
        books_count=Count('id', filter=Q(item_type='BOOK')),
        magazines_count=Count('id', filter=Q(item_type='MAGAZINE')),
        kindle_count=Count('id', filter=Q(item_type='KINDLE')),
        audible_count=Count('id', filter=Q(item_type='AUDIBLE')),
        audiobook_count=Count('id', filter=Q(item_type='AUDIOBOOK')),
        videos_count=Count('id', filter=Q(item_type='VIDEO')),
        recent_pub_count=Count('id', filter=Q(pub_date__gte=cutoff_1yr, pub_date__lte=today_dt)),
    )
    try:
        from django.db import connection as _meta_conn
        total_files = FileLocation.objects.count()
        if _meta_conn.vendor == 'postgresql':
            with _meta_conn.cursor() as _mcur:
                _mcur.execute(
                    """
                    SELECT COUNT(*), COUNT(DISTINCT catalog_item_id)
                    FROM catalog_filelocation
                    WHERE LOWER(catalog_top_folder(file_path)) = 'archive-x'
                    """
                )
                _vx_row = _mcur.fetchone() or (0, 0)
                vx_files_count = int(_vx_row[0] or 0)
                vx_items_count = int(_vx_row[1] or 0)
        else:
            vx_file_q = (
                Q(library_name__in=['Archive-X', 'NAS Archive-X'])
                | Q(file_path__startswith='/xAdult/')
                | Q(file_path__startswith='/xtoAdult/')
            )
            vx_files_count = FileLocation.objects.filter(vx_file_q).count()
            vx_items_count = CatalogItem.objects.filter(
                Q(files__library_name__in=['Archive-X', 'NAS Archive-X'])
                | Q(files__file_path__startswith='/xAdult/')
                | Q(files__file_path__startswith='/xtoAdult/')
            ).distinct().count()
        available_formats = list(
            FileLocation.objects.order_by().values_list('file_format', flat=True).distinct().order_by('file_format')
        )
    finally:
        pass
    stats = {
        'total_items': catalog_agg['total_items'] or 0,
        'total_files': total_files or 0,
        'books_count': catalog_agg['books_count'] or 0,
        'magazines_count': catalog_agg['magazines_count'] or 0,
        'archive_x_count': vx_items_count or 0,
        'archive_x_files_count': vx_files_count or 0,
        'kindle_count': catalog_agg['kindle_count'] or 0,
        'audible_count': catalog_agg['audible_count'] or 0,
        'audiobook_count': catalog_agg['audiobook_count'] or 0,
        'videos_count': catalog_agg['videos_count'] or 0,
        'recent_pub_count': catalog_agg['recent_pub_count'] or 0,
    }
    _MAIN_DASHBOARD_CACHE['stats'] = stats
    _MAIN_DASHBOARD_CACHE['available_formats'] = available_formats
    _MAIN_DASHBOARD_CACHE['expires_at'] = _time.monotonic() + 600.0
    _MAIN_DASHBOARD_CACHE['_refreshing'] = False
    try:
        disk_payload = json.dumps({'stats': stats, 'available_formats': available_formats})
        for p in _get_dashboard_meta_disk_paths():
            try:
                p.write_text(disk_payload, encoding='utf-8')
            except Exception:
                continue
    except Exception:
        pass
    try:
        summary_file = Path('/tmp/mylibrary_summary_counts.json')
        existing = {}
        if summary_file.exists():
            try:
                existing = json.loads(summary_file.read_text(encoding='utf-8')) or {}
            except Exception:
                existing = {}
        existing.update({
            'total_items': stats['total_items'],
            'total_files': stats['total_files'],
            'books_count': stats['books_count'],
            'magazines_count': stats['magazines_count'],
        })
        summary_file.write_text(json.dumps(existing), encoding='utf-8')
    except Exception:
        pass
    return stats, available_formats


def adjust_cached_books_count(delta: int) -> None:
    """Adjust in-memory and disk cached `books_count` and `total_items` when items are split or merged."""
    if not delta:
        return
    try:
        stats = _MAIN_DASHBOARD_CACHE.get('stats')
        if isinstance(stats, dict):
            if 'books_count' in stats:
                stats['books_count'] = max(0, int(stats['books_count'] or 0) + int(delta))
            if 'total_items' in stats:
                stats['total_items'] = max(0, int(stats['total_items'] or 0) + int(delta))
            disk_payload = json.dumps({
                'stats': stats,
                'available_formats': _MAIN_DASHBOARD_CACHE.get('available_formats') or [],
            })
            for p in _get_dashboard_meta_disk_paths():
                try:
                    p.write_text(disk_payload, encoding='utf-8')
                except Exception:
                    continue
    except Exception:
        pass


_FAST_EXCLUDE_WINDOW_CACHE: dict[str, dict] = {}
_FAST_EXCLUDE_DISK_FILE = Path('/tmp/mylibrary_needs_enriching_window.json')


def _get_fast_exclude_disk_paths() -> list[Path]:
    paths: list[Path] = [_FAST_EXCLUDE_DISK_FILE]
    for _d in (Path('/books_bad'), Path('/volume1/common/Media/Books_bad'), Path(r'U:\Media\Books_bad')):
        try:
            if _d.exists() and _d.is_dir():
                paths.append(_d / '.needs_enriching_window.json')
                break
        except Exception:
            continue
    return paths


def _load_fast_exclude_window(cache_key: str) -> dict:
    import time as _time
    import uuid as _uuid

    now_m = _time.monotonic()
    now_w = _time.time()
    win = _FAST_EXCLUDE_WINDOW_CACHE.get(cache_key)
    if win and (now_m - win.get('updated_at', 0.0) > 1800.0):
        win = None

    try:
        candidates_on_disk: list[tuple[float, Path]] = []
        for disk_p in _get_fast_exclude_disk_paths():
            try:
                if disk_p.exists():
                    st_mtime = disk_p.stat().st_mtime
                    if (now_w - st_mtime) < 1800.0:
                        candidates_on_disk.append((st_mtime, disk_p))
            except Exception:
                continue
        candidates_on_disk.sort(key=lambda pair: pair[0], reverse=True)
        for st_mtime, disk_p in candidates_on_disk:
            if win is not None and st_mtime <= float(win.get('disk_mtime', 0.0) or 0.0):
                break
            try:
                raw = json.loads(disk_p.read_text(encoding='utf-8')) or {}
            except Exception:
                continue
            entry = raw.get(cache_key)
            if isinstance(entry, dict):
                cands = [_uuid.UUID(str(x)) for x in (entry.get('candidate_ids') or ()) if x]
                win = {
                    'candidate_ids': cands,
                    'next_cursor': int(entry.get('next_cursor') or 0),
                    'last_title': str(entry.get('last_title') or ''),
                    'last_id': str(entry.get('last_id') or ''),
                    'exhausted_until': float(entry.get('exhausted_until') or 0.0),
                    'exhausted_complete_until': float(entry.get('exhausted_complete_until') or 0.0),
                    'updated_at': now_m,
                    'disk_mtime': st_mtime,
                }
                _FAST_EXCLUDE_WINDOW_CACHE[cache_key] = win
                break
    except Exception:
        pass

    if win is None:
        win = {
            'candidate_ids': [],
            'next_cursor': 0,
            'last_title': '',
            'last_id': '',
            'exhausted_until': 0.0,
            'exhausted_complete_until': 0.0,
            'updated_at': now_m,
            'disk_mtime': now_w,
        }
        _FAST_EXCLUDE_WINDOW_CACHE[cache_key] = win
    return win


def _save_fast_exclude_window(cache_key: str, win: dict) -> None:
    import threading as _threading
    import time as _time

    now_m = _time.monotonic()
    now_w = _time.time()
    win['updated_at'] = now_m
    win['disk_mtime'] = now_w
    _FAST_EXCLUDE_WINDOW_CACHE[cache_key] = win
    serialized_entry = {
        'next_cursor': int(win.get('next_cursor') or 0),
        'last_title': str(win.get('last_title') or ''),
        'last_id': str(win.get('last_id') or ''),
        'exhausted_until': float(win.get('exhausted_until') or 0.0),
        'exhausted_complete_until': float(win.get('exhausted_complete_until') or 0.0),
        'candidate_ids': [str(x) for x in (win.get('candidate_ids') or ())[:2500]],
    }
    tid = _threading.get_ident()
    for disk_p in _get_fast_exclude_disk_paths():
        try:
            existing: dict = {}
            if disk_p.exists():
                try:
                    existing = json.loads(disk_p.read_text(encoding='utf-8')) or {}
                except Exception:
                    existing = {}
            if len(existing) > 32:
                # Keep most recent 16 entries plus the new entry
                keep_keys = list(existing.keys())[-16:]
                existing = {k: existing[k] for k in keep_keys}
            existing[cache_key] = serialized_entry
            tmp_p = disk_p.with_suffix(f'.tmp.{os.getpid()}.{tid}')
            tmp_p.write_text(json.dumps(existing), encoding='utf-8')
            tmp_p.replace(disk_p)
            if disk_p == _FAST_EXCLUDE_DISK_FILE:
                try:
                    win['disk_mtime'] = disk_p.stat().st_mtime
                except Exception:
                    pass
        except Exception:
            continue


def _lookup_waterfall_cached_count(query: str, file_formats: list[str] | None = None, top_level_only: bool = False) -> int | None:
    """
    Look up a precomputed count from the Unenriched Books Waterfall cache (`/tmp`, `/books_bad`, or in-memory)
    for Waterfall drill-down queries (`missing:author`, `has:author @9999..0000@`, `has:author missing:year`,
    `has:author @YYYY@`, `has:author missing:year fletter:<X>`, with optional `format:epub|pdf|mobi|azw3`).
    Never triggers a DB refresh if no cached Waterfall payload is present.
    """
    raw_q = (query or '').strip()
    if not raw_q:
        return None
    wf = _UNENRICHED_WATERFALL_CACHE.get('data')
    if not isinstance(wf, dict) or not wf.get('totals'):
        for wf_path in _get_unenriched_waterfall_disk_paths():
            try:
                if wf_path.exists():
                    disk_wf = json.loads(wf_path.read_text(encoding='utf-8'))
                    if isinstance(disk_wf, dict) and disk_wf.get('totals'):
                        _UNENRICHED_WATERFALL_CACHE['data'] = disk_wf
                        wf = disk_wf
                        break
            except Exception:
                continue
    if not isinstance(wf, dict) or not wf.get('totals'):
        return None

    toks = [t.strip() for t in raw_q.split() if t.strip() and t.strip().lower() not in ('+enrich', '!enrich')]
    if not toks:
        return None
    fmt_set = {str(f).strip().lower() for f in (file_formats or ()) if str(f).strip()}
    core_toks: list[str] = []
    for tok in toks:
        tl = tok.lower()
        if tl.startswith(('format:', 'fmt:', 'ext:')):
            fmt_set.add(tl.split(':', 1)[1].strip())
        else:
            core_toks.append(tok)
    if len(fmt_set) > 1:
        return None
    fmt_key = 'total'
    if len(fmt_set) == 1:
        only_fmt = next(iter(fmt_set))
        if only_fmt in ('epub', 'pdf', 'mobi', 'azw3'):
            fmt_key = only_fmt
        else:
            return None

    norm_core = ' '.join(t.lower() for t in core_toks)
    if norm_core in ('missing:author', '-has:author'):
        b = wf.get('step1_unknown_author') or {}
        return int(b.get(fmt_key, 0) or 0) if fmt_key in b else None
    if norm_core in ('has:author @9999..0000@', '-missing:author @9999..0000@', 'has:author has:year', '-missing:author has:year'):
        b = wf.get('step2_has_year') or {}
        return int(b.get(fmt_key, 0) or 0) if fmt_key in b else None
    if norm_core in ('has:author missing:year', '-missing:author missing:year', 'has:author -has:year'):
        b = wf.get('step3_no_year') or {}
        return int(b.get(fmt_key, 0) or 0) if fmt_key in b else None

    if top_level_only:
        return None

    if len(core_toks) == 2 and core_toks[0].lower() in ('has:author', '-missing:author'):
        m_yr = re.fullmatch(r'@?(\d{4})@?|year:(\d{4})', core_toks[1].lower())
        if m_yr:
            yr_i = int(m_yr.group(1) or m_yr.group(2))
            for yr_row in (wf.get('step2_has_year') or {}).get('years') or ():
                if int(yr_row.get('year') or -1) == yr_i:
                    return int(yr_row.get(fmt_key, 0) or 0)
            return 0

    if len(core_toks) == 3 and {core_toks[0].lower(), core_toks[1].lower()} in (
        {'has:author', 'missing:year'},
        {'-missing:author', 'missing:year'},
    ):
        t3 = core_toks[2]
        if t3.lower().startswith(('fletter:', 'firstletter:', 'fileletter:', 'fname_char:', 'firstchar:')):
            fv = t3.split(':', 1)[1].strip().upper()
            if fv in ('0-9', '0..9', 'DIGIT', 'DIGITS', 'NUM', 'NUMBER'):
                target_key = '0-9'
            elif fv in ('SYM', 'SYMBOL', 'SYMBOLS', 'OTHER', 'PUNCT', '#'):
                target_key = 'SYM'
            else:
                target_key = fv
            for lrow in (wf.get('step3_no_year') or {}).get('letters') or ():
                if str(lrow.get('key') or '').upper() == target_key:
                    return int(lrow.get(fmt_key, 0) or 0)
                if len(target_key) == 1 and '0' <= target_key <= '9' and fmt_key == 'total':
                    for sp in lrow.get('sub_pills') or ():
                        if str(sp.get('digit') or '') == target_key:
                            return int(sp.get('total', 0) or 0)
    return None


_SKIP_PRECOMPLETE_BOOK_SQL_WHERE = (
    "NOT ("
    "((catalog_catalogitem.isbn IS NOT NULL AND btrim(catalog_catalogitem.isbn) <> '') "
    "OR (catalog_catalogitem.asin IS NOT NULL AND btrim(catalog_catalogitem.asin) <> '') "
    "OR catalog_catalogitem.pub_date IS NOT NULL) "
    "AND catalog_catalogitem.description IS NOT NULL AND btrim(catalog_catalogitem.description) <> '' "
    "AND catalog_catalogitem.authors IS NOT NULL AND btrim(catalog_catalogitem.authors) <> '' "
    "AND lower(btrim(catalog_catalogitem.authors)) NOT IN ('unknown', 'unknown author')"
    ")"
)


def _is_waterfall_queue_query(query: str) -> bool:
    """
    Return True when `query` is empty or is a pure Unenriched Books Waterfall / queue-slice query
    (status flags like `missing:author`, `has:author`, `missing:year`, `missing:desc`, `missing:isbn`,
    year tokens like `@2024@` / `@9999..0000@`, letter buckets `fletter:` / `tletter:`, `format:`, `type:book`, `sort:`),
    with no user free-text or specific book/author/title/category/tag/publisher/file/TOC search terms.
    """
    raw_q = (query or '').strip()
    if not raw_q:
        return True
    try:
        parsed = parse_search_query(raw_q)
    except Exception:
        return False
    if (
        parsed.get('free_terms')
        or parsed.get('whole_word_terms')
        or parsed.get('neg_free_terms')
        or parsed.get('neg_whole_word_terms')
    ):
        return False
    for canon_field, val, _neg in parsed.get('field_filters') or ():
        if canon_field == 'type' and str(val or '').strip().lower() in ('book', 'books'):
            continue
        if canon_field in ('format', 'fletter', 'tletter'):
            continue
        return False
    for flag, _neg in parsed.get('status_flags') or ():
        if flag in (
            'interesting', 'bad_metadata', 'bookmarked', 'reading', 'read', 'unread',
            'annotations', 'amazon', 'kindle', 'kindle_plus', 'audible',
        ):
            return False
    return True


class _PrecomputedCountPaginator(Paginator):
    """Paginator that uses a precomputed total count when available to skip full-table COUNT(*)."""

    # Two separate equality NOT EXISTS clauses allow PostgreSQL to use O(1) B-tree index probes
    # on processed_files(file_path) (<30ms even when 0 rows match across 27,000 candidates!).
    _UNPROC_EBOOK_SQL_WHERE = (
        "NOT EXISTS ("
        "SELECT 1 FROM catalog_filelocation fl_nx "
        "JOIN processed_files pf_nx ON pf_nx.file_path = fl_nx.file_path "
        "WHERE fl_nx.catalog_item_id = catalog_catalogitem.id"
        ") AND NOT EXISTS ("
        "SELECT 1 FROM catalog_filelocation fl_nx2 "
        "JOIN processed_files pf_nx2 ON pf_nx2.file_path = '/volume1/common/Media/Books/' || substr(fl_nx2.file_path, 8) "
        "WHERE fl_nx2.catalog_item_id = catalog_catalogitem.id "
        "AND left(fl_nx2.file_path, 7) = '/books/'"
        ") AND EXISTS ("
        "SELECT 1 FROM catalog_filelocation fl_eb "
        "WHERE fl_eb.catalog_item_id = catalog_catalogitem.id "
        "AND UPPER(COALESCE(fl_eb.file_format, '')) IN ("
        "'EPUB','PDF','MOBI','AZW','AZW3','DJVU','FB2',"
        "'CBZ','CBR','TXT','DOC','DOCX','RTF','CHM','HTML','HTM'"
        ") "
        "AND left(COALESCE(fl_eb.file_path, ''), 13) <> '/periodicals/' "
        "AND left(COALESCE(fl_eb.file_path, ''), 8) NOT IN ('/toMags/', '/xAdult/') "
        "AND left(COALESCE(fl_eb.file_path, ''), 10) <> '/xtoAdult/'"
        ")"
    )

    def __init__(self, object_list, per_page, precomputed_count=None, **kwargs):
        super().__init__(object_list, per_page, **kwargs)
        self._precomputed_count = precomputed_count
        self._fast_exclude_ids_set = getattr(object_list, '_fast_exclude_ids_set', None)
        self._fast_exclude_cache_key = getattr(object_list, '_fast_exclude_cache_key', None)

    def _build_base_unproc_qs(self):
        return self.object_list.extra(where=[self._UNPROC_EBOOK_SQL_WHERE])

    def _fill_fast_exclude_window(self, min_needed: int = 48) -> tuple[list, dict, int, str, bool]:
        import time as _time
        from django.db import connection as _dj_conn, transaction as _dj_tx

        memo = getattr(self, '_req_fill_memo', None)
        if memo is not None:
            memo_ids, memo_exhausted, memo_win, memo_cur, memo_lt = memo[:5]
            memo_exh_zero = bool(memo[5]) if len(memo) >= 6 else False
            if memo_exhausted or memo_exh_zero or len(memo_ids) >= min_needed:
                return list(memo_ids), memo_win, memo_cur, memo_lt, False

        excl_set = self._fast_exclude_ids_set
        if excl_set is None:
            excl_set = set()
        if len(excl_set) < 1000:
            try:
                from .opds import get_enriched_item_ids_index, get_tomags_item_ids
                enr_idx_live = get_enriched_item_ids_index()
                live_excl = enr_idx_live.get('excluded_from_needs_enriching_ids_set') or set(
                    enr_idx_live.get('excluded_from_needs_enriching_ids')
                    or enr_idx_live.get('enriched_ids')
                    or ()
                )
                if live_excl:
                    excl_set = set(live_excl) | set(get_tomags_item_ids(sync_disk=False)) | set(excl_set)
                    self._fast_exclude_ids_set = excl_set
            except Exception:
                pass

        cache_key = self._fast_exclude_cache_key or 'default'
        win = _load_fast_exclude_window(cache_key)
        matched_ids = [
            cid for cid in (win.get('candidate_ids') or ())
            if cid not in excl_set and str(cid) not in excl_set
        ]
        now_wall = _time.time()
        if (not matched_ids and now_wall < float(win.get('exhausted_until') or 0.0)) or (
            now_wall < float(win.get('exhausted_complete_until') or 0.0)
        ):
            if len(matched_ids) != len(win.get('candidate_ids') or ()):
                win['candidate_ids'] = matched_ids[:2500]
                if not matched_ids:
                    win['exhausted_until'] = max(float(win.get('exhausted_until') or 0.0), now_wall + 30.0)
                _save_fast_exclude_window(cache_key, win)
            self._req_fill_memo = (list(matched_ids), True, win, 0, '', True)
            return matched_ids, win, 0, '', False

        seen_matched = set(matched_ids)
        cursor = int(win.get('next_cursor') or 0)
        last_title = str(win.get('last_title') or '')
        last_id = str(win.get('last_id') or '')
        initial_cursor = cursor
        initial_last_title = last_title
        key_parts = cache_key.split('|')
        is_versioned_key = bool(key_parts and key_parts[0].startswith('v') and key_parts[0][1:].isdigit())
        sort_part = key_parts[4] if (is_versioned_key and len(key_parts) > 4) else (key_parts[3] if len(key_parts) > 3 else '')
        qs_order_by = tuple(getattr(getattr(self.object_list, 'query', None), 'order_by', ()) or ())
        use_title_keyset = sort_part in ('', 'title_asc') and qs_order_by in ((), ('title',))
        target_fill = max(min_needed + 24, 96)
        window_dirty = len(matched_ids) != len(win.get('candidate_ids') or ())
        scan_deadline = _time.monotonic() + 6.0
        exhausted_scan = False
        exhausted_from_zero = False
        timed_out_scan = False

        pg_live_verify = is_postgres_scanner_enabled()
        use_python_anti_join = len(excl_set) >= 1000

        def _eval_pg_bounded(fn, timeout_ms: int = 4500):
            if _dj_conn.vendor == 'postgresql':
                with _dj_tx.atomic(), _dj_conn.cursor() as _cur:
                    _cur.execute(f"SET LOCAL statement_timeout = '{int(timeout_ms)}';")
                    return fn()
            return fn()

        def _flush_pending_cands(cands_batch: list) -> None:
            if not cands_batch:
                return
            if pg_live_verify:
                for _off in range(0, len(cands_batch), 256):
                    _sub = cands_batch[_off:_off + 256]
                    valid_sub = set(
                        _eval_pg_bounded(
                            lambda _s=_sub: list(
                                CatalogItem.objects.filter(id__in=_s)
                                .extra(where=[self._UNPROC_EBOOK_SQL_WHERE])
                                .order_by()
                                .values_list('id', flat=True)
                            ),
                            timeout_ms=4000,
                        )
                    )
                    for _cid in _sub:
                        if _cid in valid_sub:
                            if _cid not in seen_matched:
                                matched_ids.append(_cid)
                                seen_matched.add(_cid)
                        else:
                            excl_set.add(_cid)
            else:
                for _cid in cands_batch:
                    if _cid not in seen_matched:
                        matched_ids.append(_cid)
                        seen_matched.add(_cid)

        if use_python_anti_join:
            # Fast Index-Only Scan path (~85ms across all 90,437 incomplete-book index entries):
            # avoid correlated 3-way NOT EXISTS / EXISTS subqueries in the outer scan and subtract
            # the in-memory `excl_set` (~783K processed/excluded UUIDs) in Python O(1), verifying
            # `_UNPROC_EBOOK_SQL_WHERE` only on the tiny surviving shortlist via PK lookup (~2ms).
            scan_base_qs = self.object_list.prefetch_related(None)
            fast_batch_sz = 32768

            for pass_idx in range(2):
                hit_end_of_pass = False
                pending_cands: list = []
                while len(matched_ids) < target_fill:
                    if len(matched_ids) >= min_needed and _time.monotonic() >= scan_deadline:
                        timed_out_scan = True
                        break
                    if _time.monotonic() >= scan_deadline + 4.0:
                        timed_out_scan = True
                        break
                    try:
                        if use_title_keyset:
                            keyset_qs = scan_base_qs.order_by('title', 'id')
                            if last_title:
                                if last_id:
                                    if _dj_conn.vendor == 'postgresql':
                                        scan_qs = keyset_qs.extra(
                                            where=["(catalog_catalogitem.title, catalog_catalogitem.id) > (%s, %s::uuid)"],
                                            params=[last_title, last_id],
                                        )
                                    else:
                                        scan_qs = keyset_qs.filter(Q(title__gt=last_title) | Q(title=last_title, id__gt=last_id))
                                else:
                                    scan_qs = keyset_qs.filter(title__gt=last_title)
                            else:
                                scan_qs = keyset_qs
                            cand_rows = _eval_pg_bounded(
                                lambda _q=scan_qs: list(_q.values_list('id', 'title')[:fast_batch_sz]),
                                timeout_ms=4500,
                            )
                        else:
                            _cur_off = cursor
                            cand_rows = _eval_pg_bounded(
                                lambda _o=_cur_off: list(scan_base_qs.values_list('id', flat=True)[_o:_o + fast_batch_sz]),
                                timeout_ms=4500,
                            )
                    except Exception:
                        timed_out_scan = True
                        break

                    if not cand_rows:
                        hit_end_of_pass = True
                        break

                    consumed_count = 0
                    last_consumed_id = last_id
                    last_consumed_title = last_title
                    for row_item in cand_rows:
                        if use_title_keyset:
                            cid, ctitle = row_item
                            last_consumed_id = str(cid)
                            last_consumed_title = str(ctitle or last_consumed_title)
                        else:
                            cid = row_item
                        consumed_count += 1
                        if cid not in excl_set and str(cid) not in excl_set and cid not in seen_matched:
                            pending_cands.append(cid)
                            if len(pending_cands) >= 256:
                                try:
                                    _flush_pending_cands(pending_cands)
                                except Exception:
                                    timed_out_scan = True
                                    pending_cands = []
                                    break
                                pending_cands = []
                                if len(matched_ids) >= target_fill:
                                    break

                    cursor += consumed_count
                    if use_title_keyset:
                        last_id = last_consumed_id
                        last_title = last_consumed_title
                    window_dirty = True
                    if timed_out_scan:
                        break
                    if consumed_count == len(cand_rows) and len(cand_rows) < fast_batch_sz:
                        hit_end_of_pass = True
                        break

                if pending_cands:
                    try:
                        _flush_pending_cands(pending_cands)
                    except Exception:
                        timed_out_scan = True
                    pending_cands = []

                started_from_zero = (initial_cursor == 0 and not initial_last_title)
                if timed_out_scan:
                    break
                if started_from_zero or pass_idx == 1:
                    if hit_end_of_pass:
                        exhausted_scan = True
                        if started_from_zero and len(matched_ids) < 2500:
                            exhausted_from_zero = True
                        cursor = 0
                        last_title = ''
                        last_id = ''
                    break
                if len(matched_ids) >= min_needed:
                    break
                cursor = 0
                last_title = ''
                last_id = ''
                initial_cursor = 0
                initial_last_title = ''
        else:
            # Cold fallback when `excl_set` has not hydrated yet: strictly bound each SQL probe to 3.5s
            base_unproc_qs = self._build_base_unproc_qs().prefetch_related(None)
            sql_batch_sz = max(target_fill + 32, 128)

            for pass_idx in range(2):
                hit_end_of_pass = False
                while len(matched_ids) < target_fill:
                    if len(matched_ids) >= min_needed and _time.monotonic() >= scan_deadline:
                        timed_out_scan = True
                        break
                    if _time.monotonic() >= scan_deadline + 2.0:
                        timed_out_scan = True
                        break
                    try:
                        if use_title_keyset:
                            keyset_qs = base_unproc_qs.order_by('title', 'id')
                            if last_title:
                                if last_id:
                                    if _dj_conn.vendor == 'postgresql':
                                        scan_qs = keyset_qs.extra(
                                            where=["(catalog_catalogitem.title, catalog_catalogitem.id) > (%s, %s::uuid)"],
                                            params=[last_title, last_id],
                                        )
                                    else:
                                        scan_qs = keyset_qs.filter(Q(title__gt=last_title) | Q(title=last_title, id__gt=last_id))
                                else:
                                    scan_qs = keyset_qs.filter(title__gt=last_title)
                            else:
                                scan_qs = keyset_qs
                            cand_rows = _eval_pg_bounded(
                                lambda _q=scan_qs: list(_q.values_list('id', 'title')[:sql_batch_sz]),
                                timeout_ms=3500,
                            )
                            if not cand_rows:
                                hit_end_of_pass = True
                                break
                            last_id = str(cand_rows[-1][0])
                            last_title = str(cand_rows[-1][1] or last_title)
                            cursor += len(cand_rows)
                            window_dirty = True
                            for cid, _ctitle in cand_rows:
                                if cid not in excl_set and str(cid) not in excl_set and cid not in seen_matched:
                                    matched_ids.append(cid)
                                    seen_matched.add(cid)
                            if len(cand_rows) < sql_batch_sz:
                                hit_end_of_pass = True
                                break
                        else:
                            _cur_off = cursor
                            cand_batch = _eval_pg_bounded(
                                lambda _o=_cur_off: list(base_unproc_qs.values_list('id', flat=True)[_o:_o + sql_batch_sz]),
                                timeout_ms=3500,
                            )
                            if not cand_batch:
                                hit_end_of_pass = True
                                break
                            cursor += len(cand_batch)
                            window_dirty = True
                            for cid in cand_batch:
                                if cid not in excl_set and str(cid) not in excl_set and cid not in seen_matched:
                                    matched_ids.append(cid)
                                    seen_matched.add(cid)
                            if len(cand_batch) < sql_batch_sz:
                                hit_end_of_pass = True
                                break
                    except Exception:
                        timed_out_scan = True
                        break

                if timed_out_scan:
                    break
                started_from_zero = (initial_cursor == 0 and not initial_last_title)
                if started_from_zero or pass_idx == 1:
                    if hit_end_of_pass:
                        exhausted_scan = True
                        if started_from_zero and len(matched_ids) < 2500:
                            exhausted_from_zero = True
                        cursor = 0
                        last_title = ''
                        last_id = ''
                    break
                if len(matched_ids) >= min_needed:
                    break
                cursor = 0
                last_title = ''
                last_id = ''
                initial_cursor = 0
                initial_last_title = ''

        if window_dirty or exhausted_scan:
            win['candidate_ids'] = matched_ids[:2500]
            win['next_cursor'] = cursor
            win['last_title'] = last_title
            win['last_id'] = last_id
            now_save_ts = _time.time()
            win['exhausted_until'] = (now_save_ts + 30.0) if (exhausted_scan and not matched_ids) else 0.0
            win['exhausted_complete_until'] = (now_save_ts + 45.0) if exhausted_from_zero else 0.0
            _save_fast_exclude_window(cache_key, win)
        self._req_fill_memo = (list(matched_ids), exhausted_scan, win, cursor, last_title, exhausted_from_zero)
        return matched_ids, win, cursor, last_title, window_dirty

    @cached_property
    def count(self):
        if self._precomputed_count is not None:
            return self._precomputed_count
        try:
            if self._fast_exclude_ids_set is not None:
                matched_ids, _win, cursor, _lt, _dirty = self._fill_fast_exclude_window(min_needed=48)
                memo = getattr(self, '_req_fill_memo', None)
                if memo is not None and len(memo) >= 6 and memo[5]:
                    return len(matched_ids)
                key_parts = (self._fast_exclude_cache_key or '').split('|')
                is_versioned_key = bool(key_parts and key_parts[0].startswith('v') and key_parts[0][1:].isdigit())
                if len(key_parts) > 6 and is_versioned_key:
                    q_part = key_parts[1]
                    fmt_part = [x for x in key_parts[6].split(',') if x]
                    wf_cnt = _lookup_waterfall_cached_count(q_part, fmt_part, top_level_only=False)
                    if wf_cnt is not None:
                        return max(wf_cnt, len(matched_ids))
                try:
                    from django.db import connection as _dj_conn, transaction as _dj_tx
                    with _dj_tx.atomic(), _dj_conn.cursor() as _cur:
                        _cur.execute("SET LOCAL statement_timeout = '3000';")
                        exact_cnt = int(self._build_base_unproc_qs().order_by().count())
                    return max(exact_cnt, len(matched_ids))
                except Exception:
                    if len(matched_ids) >= 72 and cursor >= 120:
                        return max(len(matched_ids), 1200)
                    return len(matched_ids[:1200])
            try:
                from django.db import connection as _dj_conn, transaction as _dj_tx
                with _dj_tx.atomic(), _dj_conn.cursor() as _cur:
                    _cur.execute("SET LOCAL statement_timeout = '4000';")
                    return int(self.object_list.order_by().count())
            except Exception:
                return len(list(self.object_list.values_list('id', flat=True)[:1200]))
        except Exception:
            return super().count

    def page(self, number):
        excl_set = self._fast_exclude_ids_set
        if excl_set is None:
            return super().page(number)
        number = self.validate_number(number)
        bottom = (number - 1) * self.per_page
        top = bottom + self.per_page
        if top + self.orphans >= self.count:
            top = self.count

        from .opds import _ENRICHED_PATHS_CACHE, get_file_enrich_diagnostic, is_file_enriched

        pg_live_verify = is_postgres_scanner_enabled()

        def _evict_ghost_enriched_paths(item_obj, files_seq):
            p_set = _ENRICHED_PATHS_CACHE.get('paths_set')
            ns_set = _ENRICHED_PATHS_CACHE.get('non_success_paths_set')
            st_map = _ENRICHED_PATHS_CACHE.get('status_by_path')
            for f_obj in files_seq:
                fp_raw = str(f_obj.file_path or '').strip().replace('\\', '/')
                if not fp_raw:
                    continue
                variants = [fp_raw]
                if fp_raw.startswith('/books/'):
                    variants.append('/volume1/common/Media/Books/' + fp_raw[7:])
                elif fp_raw.startswith('/volume1/common/Media/Books/'):
                    variants.append('/books/' + fp_raw[28:])
                for vp in variants:
                    if isinstance(p_set, set):
                        p_set.discard(vp)
                    if isinstance(ns_set, set):
                        ns_set.discard(vp)
                    if isinstance(st_map, dict):
                        st_map.pop(vp, None)
            for set_key in (
                'enriched_item_ids_set',
                'needs_review_item_ids_set',
                'strict_in_review_ids_set',
                'no_match_item_ids_set',
                'excluded_from_needs_enriching_ids_set',
            ):
                s_obj = _ENRICHED_PATHS_CACHE.get(set_key)
                if isinstance(s_obj, set):
                    s_obj.discard(item_obj.id)

        cache_key = self._fast_exclude_cache_key or 'default'
        try:
            matched_ids, win, cursor, last_title, window_dirty = self._fill_fast_exclude_window(min_needed=top + 24)
            cand_slice = matched_ids[bottom:top + 24]
            if not cand_slice:
                return self._get_page([], number, self)

            item_qs = CatalogItem.objects.filter(id__in=cand_slice)
            if pg_live_verify:
                item_qs = item_qs.extra(where=[self._UNPROC_EBOOK_SQL_WHERE])
            items_by_id = {
                it.id: it
                for it in item_qs.order_by().prefetch_related('files')
            }
            need_cnt = max(0, top - bottom)
            page_items = []
            stale_ids = set()
            for pid in cand_slice:
                it = items_by_id.get(pid)
                if not it:
                    stale_ids.add(pid)
                    excl_set.add(pid)
                    continue
                f_list = list(it.files.all())
                if it.item_type == 'MAGAZINE' or (
                    f_list
                    and all(
                        str(f.file_path or '').startswith(('/periodicals/', '/toMags/', '/xAdult/', '/xtoAdult/'))
                        for f in f_list
                    )
                ):
                    if it.item_type == 'BOOK':
                        it.item_type = 'MAGAZINE'
                        CatalogItem.objects.filter(id=it.id).update(item_type='MAGAZINE')
                    stale_ids.add(pid)
                    excl_set.add(pid)
                    continue
                if pg_live_verify:
                    _evict_ghost_enriched_paths(it, f_list)
                else:
                    already_done = any(
                        f.file_path and (is_file_enriched(f.file_path) or get_file_enrich_diagnostic(f.file_path) is not None)
                        for f in f_list
                    )
                    if already_done:
                        stale_ids.add(pid)
                        excl_set.add(pid)
                        continue
                page_items.append(it)
                if len(page_items) >= need_cnt:
                    break

            pre_memo = getattr(self, '_req_fill_memo', None)
            was_exhausted_complete = bool(pre_memo is not None and len(pre_memo) >= 6 and pre_memo[5])

            if stale_ids:
                import time as _st_time
                matched_ids = [cid for cid in matched_ids if cid not in stale_ids]
                win['candidate_ids'] = matched_ids[:2500]
                win['next_cursor'] = cursor
                win['last_title'] = last_title
                if was_exhausted_complete:
                    win['exhausted_until'] = (_st_time.time() + 30.0) if not matched_ids else 0.0
                else:
                    win['exhausted_until'] = 0.0
                    win['exhausted_complete_until'] = 0.0
                _save_fast_exclude_window(cache_key, win)
                if was_exhausted_complete:
                    self._req_fill_memo = (list(matched_ids), True, win, 0, '', True)
                else:
                    self._req_fill_memo = None
                    if len(page_items) < need_cnt and len(matched_ids) < top + 24:
                        matched_ids, win, cursor, last_title, _ = self._fill_fast_exclude_window(min_needed=top + 48)
                if self._precomputed_count is None and 'count' in self.__dict__:
                    try:
                        prev_cnt = int(self.__dict__['count'] or 0)
                        memo_now = getattr(self, '_req_fill_memo', None)
                        if memo_now is not None and len(memo_now) >= 6 and memo_now[5]:
                            self.__dict__['count'] = len(matched_ids)
                        elif prev_cnt > len(matched_ids):
                            self.__dict__['count'] = max(len(matched_ids), prev_cnt - len(stale_ids))
                    except Exception:
                        pass
                if len(page_items) < need_cnt and len(matched_ids) > bottom:
                    refill_slice = [cid for cid in matched_ids[bottom:top + 24] if cid not in items_by_id]
                    if refill_slice:
                        refill_qs = CatalogItem.objects.filter(id__in=refill_slice)
                        if pg_live_verify:
                            refill_qs = refill_qs.extra(where=[self._UNPROC_EBOOK_SQL_WHERE])
                        for it_extra in refill_qs.order_by().prefetch_related('files'):
                            items_by_id[it_extra.id] = it_extra
                        page_items = []
                        for pid in matched_ids[bottom:top + 24]:
                            it = items_by_id.get(pid)
                            if not it or pid in stale_ids:
                                if not it and pg_live_verify:
                                    stale_ids.add(pid)
                                    excl_set.add(pid)
                                continue
                            f_list = list(it.files.all())
                            if it.item_type == 'MAGAZINE' or (
                                f_list
                                and all(
                                    str(f.file_path or '').startswith(('/periodicals/', '/toMags/', '/xAdult/', '/xtoAdult/'))
                                    for f in f_list
                                )
                            ):
                                stale_ids.add(pid)
                                excl_set.add(pid)
                                continue
                            if pg_live_verify:
                                _evict_ghost_enriched_paths(it, f_list)
                            else:
                                already_done = any(
                                    f.file_path and (is_file_enriched(f.file_path) or get_file_enrich_diagnostic(f.file_path) is not None)
                                    for f in f_list
                                )
                                if already_done:
                                    stale_ids.add(pid)
                                    excl_set.add(pid)
                                    continue
                            page_items.append(it)
                            if len(page_items) >= need_cnt:
                                break

            final_memo = getattr(self, '_req_fill_memo', None)
            if final_memo is not None and len(final_memo) >= 6 and final_memo[5]:
                exact_rem = len(final_memo[0])
                self._precomputed_count = exact_rem
                self.__dict__['count'] = exact_rem
                if 'num_pages' in self.__dict__:
                    del self.__dict__['num_pages']

            return self._get_page(page_items, number, self)
        except Exception:
            return super().page(number)

    def validate_number(self, number):
        """
        Gracefully clamp out-of-range page numbers (e.g. when duplicate items are merged
        or moved to toMags and page 2 shrinks into page 1) instead of raising Http404.
        """
        try:
            if isinstance(number, float) and not number.is_integer():
                raise ValueError
            number = int(number)
        except (TypeError, ValueError):
            return 1
        if number < 1:
            return 1
        if number > self.num_pages:
            return max(1, self.num_pages)
        return number


class DashboardView(ListView):
    """
    Main dashboard view to display, search, and filter catalog items.
    Renders the modern glassmorphic web catalog UI.
    """
    model = CatalogItem
    template_name = 'catalog/index.html'
    context_object_name = 'items'
    paginate_by = 24

    def dispatch(self, request, *args, **kwargs):
        v_flag = (request.GET.get('v') or '').strip().lower()
        if v_flag == 'x':
            request.session['vx_unlocked'] = True
            request.session.set_expiry(0)
        elif v_flag in ('0', 'off', 'false', 'lock'):
            request.session['vx_unlocked'] = False
        return super().dispatch(request, *args, **kwargs)

    @staticmethod
    def _compute_bookmark_progress_groups(bm_data, amz_data, shelf=''):
        """
        Return bookmark progress maps and categorized ID sets for bookmarked items
        across Moon+ Reader (.po / .an) and Amazon Kindle bookmarks.
        """
        moon_meta_by_id = bm_data.get('moon_meta_by_id', {})
        amz_by_id = amz_data.get('by_item_id', {})
        amz_bm_ids = set(str(x) for x in amz_data.get('kindle_bookmarked_ids', []))
        moon_bm_ids = set(str(x) for x in bm_data.get('item_ids', []))

        if shelf == 'annotations':
            candidate_ids = [str(it.id) for it, meta in bm_data.get('items_with_meta', []) if meta.get('has_an')]
        elif shelf == 'bookmarked':
            candidate_ids = [str(x) for x in bm_data.get('item_ids', [])]
        elif shelf == 'amazon_bookmarked':
            candidate_ids = [str(x) for x in amz_data.get('kindle_bookmarked_ids', [])]
        elif shelf in ('amazon', 'kindle_plus', 'audible', 'audible_not_downloaded', 'amazon_only', 'amazon_matched', 'amazon_all'):
            # Within an Amazon shelf, consider items that have either Amazon or Moon+ bookmarks
            candidate_ids = [
                str(x) for x in amz_data.get('all_ids', [])
                if str(x) in amz_bm_ids or str(x) in moon_bm_ids
            ]
        else:
            # Union of Moon+ bookmarked items and Amazon bookmarked items, preserving Moon+ recency first
            seen = set()
            candidate_ids = []
            for x in list(bm_data.get('item_ids', [])) + list(amz_data.get('kindle_bookmarked_ids', [])):
                sx = str(x)
                if sx not in seen:
                    seen.add(sx)
                    candidate_ids.append(sx)

        pct_by_id = {}
        read_ids = []       # >= 99% (100% Read)
        unread_ids = []     # < 99% (Not yet 100% Read)
        reading_ids = []    # > 0% and < 99% (In Progress)
        unstarted_ids = []  # 0%

        for cid in candidate_ids:
            m_info = moon_meta_by_id.get(cid)
            a_info = amz_by_id.get(cid)
            m_pct = float(m_info.get('pct_val', 0.0)) if m_info else 0.0
            a_pct = float(a_info.get('percentage_read', 0) or 0) if a_info else 0.0
            if shelf == 'amazon_bookmarked':
                pct = a_pct if a_info else m_pct
            elif shelf in ('bookmarked', 'annotations'):
                pct = m_pct if m_info else a_pct
            else:
                pct = max(m_pct, a_pct)
            pct_by_id[cid] = pct
            if pct >= 99.0:
                read_ids.append(cid)
            else:
                unread_ids.append(cid)
                if pct > 0.0:
                    reading_ids.append(cid)
                else:
                    unstarted_ids.append(cid)

        return {
            'all_bm_ids': candidate_ids,
            'pct_by_id': pct_by_id,
            'read_ids': read_ids,
            'unread_ids': unread_ids,
            'reading_ids': reading_ids,
            'unstarted_ids': unstarted_ids,
        }

    def get_queryset(self):
        from django.db.models import Case, F, IntegerField, When
        from .opds import (
            _get_enriched_paths_list,
            ENRICHABLE_FORMATS,
            get_bad_metadata_item_ids,
            get_dynamic_amazon_shelf,
            get_dynamic_bookmarked_shelf,
            get_enriched_item_ids_index,
            get_enriched_tags_and_folders_index,
            get_interesting_item_ids,
            get_needs_cover_enriched_shelf,
            get_packt_books_shelf_ids,
            get_removed_protection_item_ids,
            get_tomags_item_ids,
        )

        vx_unlocked = bool(self.request.session.get('vx_unlocked', False))
        raw_query = self.request.GET.get('q', '').strip()
        query = re.sub(r'(?:^|\s)[+!]enrich\b', '', raw_query, flags=re.IGNORECASE).strip()
        shelf = self.request.GET.get('shelf', '').strip().lower()
        if not shelf and query:
            parsed_q_shelf = parse_search_query(query)
            if ('quarantined', False) in (parsed_q_shelf.get('status_flags') or []):
                shelf = 'quarantined_missing'
        if shelf in ('quarantined', 'quarantined_missing', 'quarantined_covered', 'quarantined_dismissed', 'quarantined_all'):
            return CatalogItem.objects.none()
        selected_tags = [t.strip() for t in self.request.GET.getlist('tag') if t.strip()]
        selected_tag = selected_tags[0] if selected_tags else ''
        selected_folders = [
            f.strip()
            for f in self.request.GET.getlist('folder')
            if f.strip() and (vx_unlocked or f.strip().lower() != 'archive-x')
        ]
        selected_folder = selected_folders[0] if selected_folders else ''
        selected_series = [s.strip() for s in self.request.GET.getlist('series') if s.strip()]
        selected_author = self.request.GET.get('author', '').strip()
        sort_by = self.request.GET.get('sort', '').strip().lower()
        if not sort_by and query:
            parsed_for_sort = parse_search_query(query)
            if parsed_for_sort.get('sort_override'):
                sort_by = parsed_for_sort['sort_override']
        if (selected_author or selected_series) and not sort_by:
            sort_by = 'pubdate_desc'
        read_status = self.request.GET.get('read_status', '').strip().lower()
        enrich_status = self.request.GET.get('enrich_status', '').strip().lower()

        # Extract filters
        item_types = [t for t in self.request.GET.getlist('type') if t]
        if 'AUDIBLE' in item_types and 'AUDIOBOOK' not in item_types:
            item_types.append('AUDIOBOOK')
        file_formats = [f for f in self.request.GET.getlist('format') if f]

        selected_id = self.request.GET.get('selected_id', '').strip()

        filters = {'vx_unlocked': vx_unlocked}
        if item_types:
            filters['item_type'] = item_types
        if file_formats:
            filters['file_format'] = file_formats
        if selected_folders:
            filters['folders'] = selected_folders
        if selected_series:
            filters['series'] = selected_series
        if selected_id:
            filters['selected_id'] = selected_id

        # Run Postgres full-text or similarity search (guard against any malformed query input so UI never dumps a 500 traceback)
        self._search_error_message = ''
        try:
            qs = perform_search(query, filters)
        except Exception as exc:
            self._search_error_message = f"Could not parse search query '{raw_query}': {exc}"
            return CatalogItem.objects.none()
        fast_exclude_ids_set = getattr(qs, '_fast_exclude_ids_set', None)
        if selected_author:
            qs = qs.filter(build_author_q_filter(selected_author))

        is_periodical_scope = _is_periodical_only_scope(item_types, selected_folders)
        is_audio_scope = _is_audio_only_scope(item_types, shelf)
        is_kindle_scope = _is_kindle_only_scope(item_types)
        if is_periodical_scope or is_audio_scope or is_kindle_scope:
            fast_exclude_ids_set = None

        needs_enr_active = (
            not is_periodical_scope
            and not is_audio_scope
            and not is_kindle_scope
            and (
                shelf == 'needs_enriching'
                or enrich_status == 'needs_enriching'
                or fast_exclude_ids_set is not None
            )
        )
        needs_enr_excl_set = None
        if needs_enr_active:
            enr_idx_pre = get_enriched_item_ids_index()
            excl_ids_pre = enr_idx_pre.get('excluded_from_needs_enriching_ids') or enr_idx_pre['enriched_ids']
            tm_excl_pre = set(get_tomags_item_ids(sync_disk=False))
            needs_enr_excl_set = (
                (enr_idx_pre.get('excluded_from_needs_enriching_ids_set') or set(excl_ids_pre))
                | tm_excl_pre
                | (set(fast_exclude_ids_set) if fast_exclude_ids_set else set())
            )
            if fast_exclude_ids_set is not None:
                fast_exclude_ids_set = needs_enr_excl_set

        bounded_id_scope = False

        def _filter_bounded_ids(id_list):
            nonlocal bounded_id_scope
            bounded_id_scope = True
            if needs_enr_excl_set is not None:
                return [
                    cid for cid in (id_list or ())
                    if cid not in needs_enr_excl_set and str(cid) not in needs_enr_excl_set
                ]
            return list(id_list or ())

        is_waterfall_queue_scope = (
            (not shelf or shelf == 'needs_enriching')
            and not selected_author
            and not selected_folders
            and not selected_tags
            and not selected_series
            and not read_status
            and (not item_types or item_types == ['BOOK'])
            and _is_waterfall_queue_query(query)
        )

        bm_data = None
        amz_data = None

        if shelf in ('bookmarked', 'annotations'):
            bm_data = get_dynamic_bookmarked_shelf()
            if shelf == 'annotations':
                bm_ids = [it.id for it, meta in bm_data.get('items_with_meta', []) if meta.get('has_an')]
            else:
                bm_ids = bm_data.get('item_ids', [])
            bm_ids = _filter_bounded_ids(bm_ids)
            qs = qs.filter(id__in=bm_ids)
            if bm_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(bm_ids)],
                    default=len(bm_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_bm_order=order_expr).order_by('_bm_order')
        elif shelf in ('amazon', 'kindle_plus', 'amazon_bookmarked', 'audible', 'audible_not_downloaded', 'amazon_only', 'amazon_matched', 'amazon_newer_edition', 'amazon_all'):
            amz_data = get_dynamic_amazon_shelf()
            if shelf == 'amazon':
                amz_ids = amz_data.get('kindle_purchased_ids', [])
            elif shelf == 'kindle_plus':
                amz_ids = amz_data.get('kindle_plus_ids', [])
            elif shelf == 'amazon_bookmarked':
                amz_ids = amz_data.get('kindle_bookmarked_ids', [])
            elif shelf == 'audible':
                amz_ids = amz_data.get('audible_ids', [])
            elif shelf == 'audible_not_downloaded':
                amz_ids = amz_data.get('audible_not_downloaded_ids', [])
            elif shelf == 'amazon_only':
                amz_ids = amz_data.get('amazon_only_ids', [])
            elif shelf == 'amazon_matched':
                amz_ids = amz_data.get('amazon_matched_ids', [])
            elif shelf == 'amazon_newer_edition':
                amz_ids = amz_data.get('amazon_newer_edition_ids', [])
            else:
                amz_ids = amz_data.get('all_ids', [])
            amz_ids = _filter_bounded_ids(amz_ids)
            qs = qs.filter(id__in=amz_ids)
            if amz_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(amz_ids)],
                    default=len(amz_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_amz_order=order_expr).order_by('_amz_order')
        elif shelf in ('ku_history', 'ku_audio', 'ku_missing_audio', 'ku_current'):
            from .opds import get_dynamic_ku_history_shelf
            ku_data = get_dynamic_ku_history_shelf()
            if shelf == 'ku_current':
                ku_ids = ku_data.get('ku_current_matched_ids', [])
            elif shelf == 'ku_missing_audio':
                ku_ids = ku_data.get('ku_missing_audio_matched_ids', [])
            elif shelf == 'ku_audio':
                ku_ids = ku_data.get('ku_audio_matched_ids', [])
            else:
                ku_ids = ku_data.get('ku_matched_ids', [])
            ku_ids = _filter_bounded_ids(ku_ids)
            qs = qs.filter(id__in=ku_ids)
            if ku_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(ku_ids)],
                    default=len(ku_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_ku_order=order_expr).order_by('_ku_order')
        elif shelf in ('packt_owned', 'springer_owned', 'publisher_owned', 'packt_only', 'springer_only', 'publisher_only', 'missing_owned', 'packt_missing_owned', 'springer_missing_owned', 'amazon_missing_owned'):
            from .opds import get_dynamic_publisher_owned_shelf
            pub_data = get_dynamic_publisher_owned_shelf()
            if shelf == 'packt_owned':
                pub_ids = pub_data.get('packt_ids', [])
            elif shelf == 'springer_owned':
                pub_ids = pub_data.get('springer_ids', [])
            elif shelf == 'packt_only':
                pub_ids = pub_data.get('packt_only_ids', [])
            elif shelf == 'springer_only':
                pub_ids = pub_data.get('springer_only_ids', [])
            elif shelf == 'publisher_only':
                pub_ids = pub_data.get('publisher_only_ids', [])
            elif shelf == 'packt_missing_owned':
                pub_ids = pub_data.get('packt_missing_owned_ids', [])
            elif shelf == 'springer_missing_owned':
                pub_ids = pub_data.get('springer_missing_owned_ids', [])
            elif shelf == 'amazon_missing_owned':
                if amz_data is None:
                    amz_data = get_dynamic_amazon_shelf()
                pub_ids = amz_data.get('amazon_missing_owned_ids', [])
            elif shelf == 'missing_owned':
                if amz_data is None:
                    amz_data = get_dynamic_amazon_shelf()
                pub_ids = list(dict.fromkeys(
                    list(amz_data.get('amazon_missing_owned_ids', []))
                    + list(pub_data.get('publisher_missing_owned_ids', []))
                ))
            else:
                pub_ids = pub_data.get('all_ids', [])
            pub_ids = _filter_bounded_ids(pub_ids)
            qs = qs.filter(id__in=pub_ids)
            if pub_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(pub_ids)],
                    default=len(pub_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_pub_owned_order=order_expr).order_by('_pub_owned_order')
        elif shelf == 'enriched':
            if is_periodical_scope:
                qs = qs.filter(_periodical_has_cover_q())
            elif is_audio_scope:
                qs = qs.filter(_audio_enriched_q())
            elif is_kindle_scope:
                qs = qs.filter(_kindle_enriched_q())
            else:
                enr_idx = get_enriched_item_ids_index()
                qs = qs.filter(id__in=enr_idx['enriched_ids'])
        elif shelf in ('no_match', 'no_isbn', 'not_found'):
            if is_periodical_scope:
                qs = qs.filter(_periodical_unorganized_q())
            elif is_audio_scope or is_kindle_scope:
                qs = CatalogItem.objects.none()
            else:
                enr_idx = get_enriched_item_ids_index()
                nm_ids = enr_idx.get('no_match_ids') or []
                qs = qs.filter(id__in=nm_ids)
                if nm_ids and not query and not sort_by:
                    order_expr = Case(
                        *[When(id=pk, then=pos) for pos, pk in enumerate(nm_ids[:1500])],
                        default=len(nm_ids),
                        output_field=IntegerField(),
                    )
                    qs = qs.annotate(_nm_order=order_expr).order_by('_nm_order', 'title')
        elif shelf in ('needs_review', 'in_review'):
            if is_periodical_scope or is_audio_scope or is_kindle_scope:
                qs = CatalogItem.objects.none()
            else:
                enr_idx = get_enriched_item_ids_index()
                rev_type = self.request.GET.get('review_type', '').strip().lower()
                strict_ids = enr_idx.get('strict_in_review_ids') or []
                if rev_type == 'all':
                    qs = qs.filter(id__in=enr_idx['needs_review_ids'])
                    if strict_ids and not query and not sort_by:
                        qs = qs.annotate(
                            _rev_prio=Case(
                                When(id__in=strict_ids, then=0),
                                default=1,
                                output_field=IntegerField(),
                            )
                        ).order_by('_rev_prio', 'title')
                else:
                    qs = qs.filter(id__in=strict_ids)
                    if strict_ids and not query and not sort_by:
                        order_expr = Case(
                            *[When(id=pk, then=pos) for pos, pk in enumerate(strict_ids[:1500])],
                            default=len(strict_ids),
                            output_field=IntegerField(),
                        )
                        qs = qs.annotate(_rev_order=order_expr).order_by('_rev_order', 'title')
        elif shelf == 'needs_enriching':
            if is_periodical_scope:
                qs = qs.filter(_periodical_missing_cover_q())
            elif is_audio_scope:
                qs = qs.filter(_audio_needs_enriching_q())
            elif is_kindle_scope:
                qs = qs.filter(_kindle_needs_enriching_q())
            else:
                if not item_types:
                    qs = qs.filter(item_type='BOOK')
                if is_waterfall_queue_scope:
                    qs = qs.extra(where=[_SKIP_PRECOMPLETE_BOOK_SQL_WHERE])
                fast_exclude_ids_set = needs_enr_excl_set
        elif shelf in ('removed_protection', 'nodrm'):
            rp_ids = _filter_bounded_ids(get_removed_protection_item_ids())
            qs = qs.filter(id__in=rp_ids)
            if not sort_by:
                qs = qs.order_by(F('created_at').desc(nulls_last=True), 'title')
        elif shelf in ('packt', 'packt_books'):
            packt_ids = _filter_bounded_ids(get_packt_books_shelf_ids())
            qs = qs.filter(id__in=packt_ids)
            if packt_ids and not query and (not sort_by or sort_by in ('filedate_desc', 'added_desc')):
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(packt_ids)],
                    default=len(packt_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_packt_order=order_expr).order_by('_packt_order')
            elif packt_ids and sort_by in ('filedate_asc', 'added_asc'):
                rev_ids = list(reversed(packt_ids))
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(rev_ids)],
                    default=len(rev_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_packt_order=order_expr).order_by('_packt_order')
        elif shelf == 'interesting':
            int_ids = _filter_bounded_ids(get_interesting_item_ids())
            qs = qs.filter(id__in=int_ids)
            if int_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(int_ids)],
                    default=len(int_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_int_order=order_expr).order_by('_int_order')
        elif shelf == 'illustrated':
            from .illustrations import get_all_illustrated_item_ids
            ill_ids = _filter_bounded_ids(get_all_illustrated_item_ids(include_inherited_audiobooks=True))
            qs = qs.filter(id__in=ill_ids)
        elif shelf == 'bad_metadata':
            bad_ids = _filter_bounded_ids(get_bad_metadata_item_ids())
            qs = qs.filter(id__in=bad_ids)
            if bad_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(bad_ids)],
                    default=len(bad_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_bad_order=order_expr).order_by('_bad_order')
        elif shelf in ('tomags', 'to_mags'):
            tm_ids = get_tomags_item_ids(sync_disk=True)
            qs = qs.filter(id__in=tm_ids)
            if tm_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(tm_ids)],
                    default=len(tm_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_tm_order=order_expr).order_by('_tm_order')
        elif shelf in ('missing_cover', 'missing_covers', 'needs_cover'):
            nc_data = get_needs_cover_enriched_shelf()
            cov_issue_filter = self.request.GET.get('cover_issue', '').strip().lower()
            if cov_issue_filter in ('generic_cover', 'generic_covers', 'template'):
                cov_issue_filter = 'generic'
            issue_map = nc_data.get('issue_by_id') or {}
            if cov_issue_filter in ('missing', 'text_only', 'generic'):
                nc_ids = [cid for cid in nc_data.get('item_ids', []) if issue_map.get(cid) == cov_issue_filter]
            else:
                nc_ids = nc_data.get('item_ids', [])
            qs = qs.filter(id__in=nc_ids)
            if nc_ids and not query and not sort_by:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(nc_ids[:1500])],
                    default=len(nc_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_nc_order=order_expr).order_by('_nc_order')
        elif shelf == 'recent_pub':
            import datetime as _dt
            today_dt = _dt.date.today()
            cutoff_1yr = today_dt - _dt.timedelta(days=365)
            qs = qs.filter(pub_date__gte=cutoff_1yr, pub_date__lte=today_dt)
            if not sort_by:
                qs = qs.order_by('-pub_date', 'title')
        elif shelf in ('recent_added', 'recently_added'):
            from .opds import get_recently_added_books_shelf_ids
            ra_ids = _filter_bounded_ids(get_recently_added_books_shelf_ids(limit=1200))
            qs = qs.filter(id__in=ra_ids)
            if ra_ids and not query and (not sort_by or sort_by in ('filedate_desc', 'added_desc')):
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(ra_ids)],
                    default=len(ra_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_ra_order=order_expr).order_by('_ra_order')
        elif shelf in ('audiobooks', 'nas_audiobooks'):
            from .opds import auto_sync_nas_audiobooks_if_changed
            sync_res = auto_sync_nas_audiobooks_if_changed('/audiobooks', run_async=True)
            if sync_res and (sync_res.get('created') or sync_res.get('pruned')):
                _MAIN_DASHBOARD_CACHE['expires_at'] = 0.0
            if query:
                qs = qs.filter(item_type='AUDIOBOOK')
            else:
                qs = CatalogItem.objects.prefetch_related('files').filter(item_type='AUDIOBOOK')
            if not sort_by:
                qs = qs.order_by('title')
        elif shelf in ('videos', 'video_courses', 'nas_videos'):
            from .video_courses import get_video_shelf_item_ids
            vid_ids = get_video_shelf_item_ids(sync_if_empty=True)
            if query:
                qs = qs.filter(id__in=vid_ids)
            else:
                qs = CatalogItem.objects.prefetch_related('files').filter(id__in=vid_ids)
            if not sort_by:
                qs = qs.order_by('title')
        elif shelf in ('avail_ku', 'avail_ku_audio', 'avail_audible', 'matchmaker_deals', 'book_series', 'next_in_series'):
            import uuid as _uuid_av
            from django.db.models.expressions import RawSQL
            from .store_availability import get_store_availability_shelf_ids
            mm_filter = (self.request.GET.get('mm_filter') or '').strip().lower() if shelf == 'matchmaker_deals' else ''
            avail_ids = _filter_bounded_ids(get_store_availability_shelf_ids(shelf, mm_filter=mm_filter))
            if not query and not selected_author and not selected_folders and not selected_series:
                # Direct primary-key lookup without 1.76M-row catalog_filelocation anti-join scan
                qs = CatalogItem.objects.prefetch_related('files').filter(item_type='BOOK', id__in=avail_ids)
                if item_types:
                    qs = qs.filter(item_type__in=item_types)
            else:
                qs = qs.filter(item_type='BOOK', id__in=avail_ids)
            if avail_ids and not sort_by:
                avail_uuids = [_uuid_av.UUID(str(x)) for x in avail_ids]
                qs = qs.annotate(
                    _avail_ord=RawSQL("array_position(%s::uuid[], catalog_catalogitem.id)", [avail_uuids])
                ).order_by('_avail_ord', 'title')

        # Apply Enrichment Status filter (Needs Enriching / Enriched / Needs Review / Moved to toMags / Missing Cover)
        if enrich_status in ('tomags', 'to_mags'):
            tm_ids = get_tomags_item_ids(sync_disk=True)
            qs = qs.filter(id__in=tm_ids)
        elif enrich_status in ('missing_cover', 'missing_covers', 'needs_cover'):
            nc_data = get_needs_cover_enriched_shelf()
            qs = qs.filter(id__in=nc_data.get('item_ids', []))
        elif enrich_status in ('needs_enriching', 'enriched', 'needs_review', 'in_review', 'no_match', 'no_isbn', 'not_found'):
            if is_periodical_scope:
                if enrich_status == 'enriched':
                    qs = qs.filter(_periodical_has_cover_q())
                elif enrich_status in ('no_match', 'no_isbn', 'not_found'):
                    qs = qs.filter(_periodical_unorganized_q())
                elif enrich_status in ('needs_review', 'in_review'):
                    qs = CatalogItem.objects.none()
                elif enrich_status == 'needs_enriching':
                    qs = qs.filter(_periodical_missing_cover_q())
            elif is_audio_scope:
                if enrich_status == 'enriched':
                    qs = qs.filter(_audio_enriched_q())
                elif enrich_status == 'needs_enriching':
                    qs = qs.filter(_audio_needs_enriching_q())
                else:
                    qs = CatalogItem.objects.none()
            elif is_kindle_scope:
                if enrich_status == 'enriched':
                    qs = qs.filter(_kindle_enriched_q())
                elif enrich_status == 'needs_enriching':
                    qs = qs.filter(_kindle_needs_enriching_q())
                else:
                    qs = CatalogItem.objects.none()
            else:
                enr_idx = get_enriched_item_ids_index()
                if enrich_status == 'enriched':
                    qs = qs.filter(id__in=enr_idx['enriched_ids'])
                elif enrich_status in ('no_match', 'no_isbn', 'not_found'):
                    nm_ids = enr_idx.get('no_match_ids') or []
                    qs = qs.filter(id__in=nm_ids)
                    if nm_ids and not query and not sort_by:
                        order_expr = Case(
                            *[When(id=pk, then=pos) for pos, pk in enumerate(nm_ids[:1500])],
                            default=len(nm_ids),
                            output_field=IntegerField(),
                        )
                        qs = qs.annotate(_nm_order=order_expr).order_by('_nm_order', 'title')
                elif enrich_status in ('needs_review', 'in_review'):
                    rev_type = self.request.GET.get('review_type', '').strip().lower()
                    strict_ids = enr_idx.get('strict_in_review_ids') or []
                    if rev_type == 'all':
                        qs = qs.filter(id__in=enr_idx['needs_review_ids'])
                        if strict_ids and not query and not sort_by:
                            qs = qs.annotate(
                                _rev_prio=Case(
                                    When(id__in=strict_ids, then=0),
                                    default=1,
                                    output_field=IntegerField(),
                                )
                            ).order_by('_rev_prio', 'title')
                    else:
                        qs = qs.filter(id__in=strict_ids)
                        if strict_ids and not query and not sort_by:
                            order_expr = Case(
                                *[When(id=pk, then=pos) for pos, pk in enumerate(strict_ids[:1500])],
                                default=len(strict_ids),
                                output_field=IntegerField(),
                            )
                            qs = qs.annotate(_rev_order=order_expr).order_by('_rev_order', 'title')
                elif enrich_status == 'needs_enriching':
                    if not item_types and shelf not in ('amazon', 'kindle_plus', 'amazon_bookmarked', 'audible', 'audible_not_downloaded', 'amazon_only', 'amazon_matched', 'amazon_newer_edition', 'amazon_all'):
                        qs = qs.filter(item_type='BOOK')
                    if is_waterfall_queue_scope:
                        qs = qs.extra(where=[_SKIP_PRECOMPLETE_BOOK_SQL_WHERE])
                    fast_exclude_ids_set = needs_enr_excl_set

        # Apply Read / Unread bookmark progress filter when requested
        if read_status in ('read', 'unread', 'reading', 'unstarted', 'bookmarked_all'):
            if bm_data is None:
                bm_data = get_dynamic_bookmarked_shelf()
            if amz_data is None:
                amz_data = get_dynamic_amazon_shelf()
            bm_groups = self._compute_bookmark_progress_groups(bm_data, amz_data, shelf=shelf)
            if read_status == 'read':
                target_bm_ids = bm_groups['read_ids']
            elif read_status == 'unread':
                target_bm_ids = bm_groups['unread_ids']
            elif read_status == 'reading':
                target_bm_ids = bm_groups['reading_ids']
            elif read_status == 'unstarted':
                target_bm_ids = bm_groups['unstarted_ids']
            else:
                target_bm_ids = bm_groups['all_bm_ids']
            target_bm_ids = _filter_bounded_ids(target_bm_ids)
            qs = qs.filter(id__in=target_bm_ids)
            if target_bm_ids and not query and not sort_by and not shelf:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(target_bm_ids)],
                    default=len(target_bm_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_bm_filter_order=order_expr).order_by('_bm_filter_order')

        if bounded_id_scope and fast_exclude_ids_set is not None:
            qs = qs.extra(where=[_PrecomputedCountPaginator._UNPROC_EBOOK_SQL_WHERE])
            fast_exclude_ids_set = None

        if selected_tags:
            tags_idx = get_enriched_tags_and_folders_index(need_paths=True)
            combined_tag_paths: list[str] = []
            for st in selected_tags:
                t_paths = tags_idx['tag_to_paths'].get(st, [])
                if not t_paths:
                    for k, v in tags_idx['tag_to_paths'].items():
                        if k.lower() == st.lower():
                            t_paths = v
                            break
                combined_tag_paths.extend(t_paths)
            qs = qs.filter(files__file_path__in=list(dict.fromkeys(combined_tag_paths))).distinct()

        # Note: selected_folders and selected_series are already applied via indexed RawSQL inside perform_search()

        # Apply explicit Sort By selection
        if sort_by == 'title_asc':
            qs = qs.order_by('title')
        elif sort_by == 'title_desc':
            qs = qs.order_by('-title')
        elif sort_by == 'author_asc':
            qs = qs.order_by('authors', 'title')
        elif sort_by == 'author_desc':
            qs = qs.order_by('-authors', 'title')
        elif sort_by == 'pubdate_desc':
            qs = qs.order_by(F('pub_date').desc(nulls_last=True), F('created_at').desc(nulls_last=True), 'title')
        elif sort_by == 'pubdate_asc':
            qs = qs.order_by(F('pub_date').asc(nulls_last=True), F('created_at').asc(nulls_last=True), 'title')
        elif sort_by in ('filedate_desc', 'added_desc') and shelf not in ('packt', 'packt_books'):
            qs = qs.order_by(F('created_at').desc(nulls_last=True), 'title')
        elif sort_by in ('filedate_asc', 'added_asc') and shelf not in ('packt', 'packt_books'):
            qs = qs.order_by(F('created_at').asc(nulls_last=True), 'title')
        elif sort_by == 'updated_desc':
            qs = qs.order_by('-updated_at', 'title')
        elif sort_by in ('progress_desc', 'progress_asc'):
            if bm_data is None:
                bm_data = get_dynamic_bookmarked_shelf()
            if amz_data is None:
                amz_data = get_dynamic_amazon_shelf()
            bm_groups = self._compute_bookmark_progress_groups(bm_data, amz_data, shelf=shelf)
            pct_map = bm_groups['pct_by_id']
            reverse_pct = sort_by == 'progress_desc'
            sorted_bm_ids = sorted(
                pct_map.keys(),
                key=lambda cid: (pct_map.get(cid, 0.0),),
                reverse=reverse_pct,
            )
            if sorted_bm_ids:
                order_expr = Case(
                    *[When(id=pk, then=pos) for pos, pk in enumerate(sorted_bm_ids)],
                    default=len(sorted_bm_ids),
                    output_field=IntegerField(),
                )
                qs = qs.annotate(_prog_order=order_expr).order_by('_prog_order', 'title')

        final_qs = qs.prefetch_related('files')
        if fast_exclude_ids_set is not None:
            final_qs._fast_exclude_ids_set = fast_exclude_ids_set
            final_qs._fast_exclude_cache_key = (
                f"v8|{query}|{shelf}|{enrich_status}|{sort_by}|"
                f"{','.join(sorted(item_types))}|{','.join(sorted(file_formats))}|"
                f"{','.join(sorted(selected_tags))}|{','.join(sorted(selected_folders))}|{','.join(sorted(selected_series))}|"
                f"{selected_author}|{read_status}|{vx_unlocked}|{int(is_waterfall_queue_scope)}"
            )
        return final_qs

    def get_paginator(self, queryset, per_page, orphans=0, allow_empty_first_page=True, **kwargs):
        from .opds import get_bad_metadata_item_ids, get_enriched_item_ids_index, get_interesting_item_ids, get_needs_cover_enriched_shelf, get_packt_books_shelf_ids, get_removed_protection_item_ids, get_tomags_item_ids, get_virtual_folders_summary

        vx_unlocked = bool(self.request.session.get('vx_unlocked', False))
        query = self.request.GET.get('q', '').strip()
        shelf = self.request.GET.get('shelf', '').strip().lower()
        selected_tags = [t.strip() for t in self.request.GET.getlist('tag') if t.strip()]
        selected_folders = [
            f.strip()
            for f in self.request.GET.getlist('folder')
            if f.strip() and (vx_unlocked or f.strip().lower() != 'archive-x')
        ]
        selected_series = [s.strip() for s in self.request.GET.getlist('series') if s.strip()]
        selected_author = self.request.GET.get('author', '').strip()
        read_status = self.request.GET.get('read_status', '').strip().lower()
        enrich_status = self.request.GET.get('enrich_status', '').strip().lower()
        item_types = [t for t in self.request.GET.getlist('type') if t]
        if 'AUDIBLE' in item_types and 'AUDIOBOOK' not in item_types:
            item_types.append('AUDIOBOOK')
        file_formats = [f for f in self.request.GET.getlist('format') if f]

        precomputed_count = None
        if (
            query
            and not selected_author
            and not selected_tags
            and not selected_folders
            and not selected_series
            and not read_status
            and (shelf == 'needs_enriching' or (not shelf and enrich_status == 'needs_enriching'))
            and (not item_types or item_types == ['BOOK'])
        ):
            precomputed_count = _lookup_waterfall_cached_count(query, file_formats, top_level_only=True)
        if precomputed_count is None and not query and not selected_author and not file_formats and not selected_tags and not selected_series and not read_status and len(selected_folders) == 1 and not shelf and not enrich_status and not item_types:
            fld_low_only = selected_folders[0].lower()
            cat_sum_only = _get_cached_status_catalog_agg() if fld_low_only in ('archive-x', 'periodicals') else None
            if isinstance(cat_sum_only, dict) and 'pure_mags_items' in cat_sum_only:
                if fld_low_only == 'archive-x' and vx_unlocked:
                    precomputed_count = int(cat_sum_only.get('vx_items') or 0)
                elif fld_low_only == 'periodicals':
                    precomputed_count = int(cat_sum_only.get('pure_mags_items') or 0)
            if precomputed_count is None:
                f_map = {k.lower(): c for k, c in get_virtual_folders_summary(vx_unlocked=vx_unlocked)}
                if fld_low_only in f_map and f_map[fld_low_only] > 0:
                    precomputed_count = f_map[fld_low_only]
        elif (
            not query
            and not selected_author
            and not file_formats
            and not selected_tags
            and not selected_series
            and not read_status
            and len(selected_folders) == 1
            and selected_folders[0].lower() in ('archive-x', 'periodicals')
            and (shelf or enrich_status) in ('needs_enriching', 'enriched', 'no_match', 'no_isbn', 'not_found', 'needs_review', 'in_review')
        ):
            cat_sum = _get_cached_status_catalog_agg()
            if isinstance(cat_sum, dict) and cat_sum.get('magazines_count') is not None:
                eff_st = shelf or enrich_status
                fld_low = selected_folders[0].lower()
                vx_i = int(cat_sum.get('vx_items') or 0)
                vx_c = int(cat_sum.get('vx_enriched') if 'vx_enriched' in cat_sum else (cat_sum.get('vx_with_cover') or 0))
                vx_rem = int(cat_sum['vx_needs_enriching']) if 'vx_needs_enriching' in cat_sum else max(0, vx_i - vx_c)
                vx_nm = int(cat_sum.get('vx_no_match') or 0)
                if fld_low == 'archive-x' and vx_unlocked:
                    if eff_st == 'enriched':
                        precomputed_count = vx_c
                    elif eff_st == 'needs_enriching':
                        precomputed_count = vx_rem
                    elif eff_st in ('no_match', 'no_isbn', 'not_found'):
                        precomputed_count = vx_nm
                    elif eff_st in ('needs_review', 'in_review'):
                        precomputed_count = 0
                elif fld_low == 'periodicals':
                    tot_m = int(cat_sum['pure_mags_items']) if 'pure_mags_items' in cat_sum else max(0, int(cat_sum.get('magazines_count') or 0) - vx_i)
                    cov_m = int(cat_sum['pure_mags_enriched']) if 'pure_mags_enriched' in cat_sum else max(0, int(cat_sum.get('mags_with_cover') or 0) - vx_c)
                    rem_m = int(cat_sum['pure_mags_needs_enriching']) if 'pure_mags_needs_enriching' in cat_sum else max(0, tot_m - cov_m)
                    nm_m = int(cat_sum['pure_mags_no_match']) if 'pure_mags_no_match' in cat_sum else max(0, tot_m - max(0, int(cat_sum.get('mags_organized') or 0) - vx_i))
                    if eff_st == 'enriched':
                        precomputed_count = cov_m
                    elif eff_st == 'needs_enriching':
                        precomputed_count = rem_m
                    elif eff_st in ('no_match', 'no_isbn', 'not_found'):
                        precomputed_count = nm_m
                    elif eff_st in ('needs_review', 'in_review'):
                        precomputed_count = 0
        elif not query and not selected_author and not file_formats and not selected_tags and not selected_folders and not selected_series and not read_status:
            if not shelf and not enrich_status:
                stats, _ = _get_cached_dashboard_meta()
                vx_sub = 0 if vx_unlocked else int(stats.get('archive_x_count') or 0)
                if not item_types:
                    precomputed_count = max(0, int(stats['total_items'] or 0) - vx_sub)
                else:
                    type_key_map = {
                        'BOOK': 'books_count',
                        'MAGAZINE': 'magazines_count',
                        'KINDLE': 'kindle_count',
                        'AUDIBLE': 'audible_count',
                        'AUDIOBOOK': 'audiobook_count',
                        'VIDEO': 'videos_count',
                    }
                    if all(t in type_key_map and type_key_map[t] in stats for t in item_types):
                        raw_sum = sum(int(stats.get(type_key_map[t]) or 0) for t in set(item_types))
                        if 'MAGAZINE' in set(item_types) and not vx_unlocked:
                            raw_sum = max(0, raw_sum - vx_sub)
                        precomputed_count = raw_sum
            elif (shelf == 'needs_enriching' or (not shelf and enrich_status == 'needs_enriching')) and (not item_types or item_types == ['BOOK']):
                stats, _ = _get_cached_dashboard_meta()
                enr_idx = get_enriched_item_ids_index()
                excl_cnt = len(enr_idx.get('excluded_from_needs_enriching_ids') or enr_idx.get('enriched_ids') or [])
                cyc = _get_scanner_cycle_metrics(
                    fallback_total_files=stats.get('total_files') or 0,
                    fallback_total_processed=excl_cnt,
                )
                precomputed_count = _resolve_needs_enriching_books_count(
                    books_count=int(stats.get('books_count') or 0),
                    excl_cnt=excl_cnt,
                    cyc_rem=int(cyc.get('remaining_to_enrich') or 0),
                )
            elif shelf in ('removed_protection', 'nodrm') and not item_types and not enrich_status:
                precomputed_count = len(get_removed_protection_item_ids())
            elif shelf in ('packt', 'packt_books') and not item_types and not enrich_status:
                precomputed_count = len(get_packt_books_shelf_ids())
            elif (shelf in ('no_match', 'no_isbn', 'not_found') or (not shelf and enrich_status in ('no_match', 'no_isbn', 'not_found'))) and (not item_types or item_types == ['BOOK']):
                enr_idx = get_enriched_item_ids_index()
                precomputed_count = len(enr_idx.get('no_match_ids') or [])
            elif (shelf in ('needs_review', 'in_review') or (not shelf and enrich_status in ('needs_review', 'in_review'))) and (not item_types or item_types == ['BOOK']):
                enr_idx = get_enriched_item_ids_index()
                rev_type = self.request.GET.get('review_type', '').strip().lower()
                if rev_type == 'all':
                    precomputed_count = len(enr_idx.get('needs_review_ids') or [])
                else:
                    precomputed_count = len(enr_idx.get('strict_in_review_ids') or [])
            elif (shelf == 'enriched' or (not shelf and enrich_status == 'enriched')) and (not item_types or item_types == ['BOOK']):
                enr_idx = get_enriched_item_ids_index()
                precomputed_count = len(enr_idx.get('enriched_ids') or [])
            elif item_types == ['MAGAZINE'] and (shelf or enrich_status) in ('needs_enriching', 'enriched', 'no_match', 'no_isbn', 'not_found', 'needs_review', 'in_review'):
                cat_sum = _get_cached_status_catalog_agg()
                if isinstance(cat_sum, dict) and cat_sum.get('magazines_count') is not None:
                    eff_st = shelf or enrich_status
                    vx_i = int(cat_sum.get('vx_items') or 0)
                    vx_c = int(cat_sum.get('vx_enriched') if 'vx_enriched' in cat_sum else (cat_sum.get('vx_with_cover') or 0))
                    vx_rem = int(cat_sum['vx_needs_enriching']) if 'vx_needs_enriching' in cat_sum else max(0, vx_i - vx_c)
                    vx_nm = int(cat_sum.get('vx_no_match') or 0)
                    pure_m = int(cat_sum['pure_mags_items']) if 'pure_mags_items' in cat_sum else max(0, int(cat_sum.get('magazines_count') or 0) - vx_i)
                    pure_c = int(cat_sum['pure_mags_enriched']) if 'pure_mags_enriched' in cat_sum else max(0, int(cat_sum.get('mags_with_cover') or 0) - vx_c)
                    pure_rem = int(cat_sum['pure_mags_needs_enriching']) if 'pure_mags_needs_enriching' in cat_sum else max(0, pure_m - pure_c)
                    pure_nm = int(cat_sum['pure_mags_no_match']) if 'pure_mags_no_match' in cat_sum else max(0, pure_m - max(0, int(cat_sum.get('mags_organized') or pure_m) - vx_i))
                    if eff_st == 'enriched':
                        precomputed_count = (pure_c + vx_c) if vx_unlocked else pure_c
                    elif eff_st == 'needs_enriching':
                        precomputed_count = (pure_rem + vx_rem) if vx_unlocked else pure_rem
                    elif eff_st in ('no_match', 'no_isbn', 'not_found'):
                        precomputed_count = (pure_nm + vx_nm) if vx_unlocked else pure_nm
                    elif eff_st in ('needs_review', 'in_review'):
                        precomputed_count = 0
            elif _is_audio_only_scope(item_types, shelf) and (shelf or enrich_status) in ('needs_enriching', 'enriched', 'no_match', 'no_isbn', 'not_found', 'needs_review', 'in_review'):
                eff_st = shelf or enrich_status
                cat_sum = _get_cached_status_catalog_agg()
                if eff_st in ('no_match', 'no_isbn', 'not_found', 'needs_review', 'in_review'):
                    precomputed_count = 0
                elif isinstance(cat_sum, dict) and 'audio_enriched' in cat_sum:
                    precomputed_count = int(cat_sum.get('audio_enriched') or 0) if eff_st == 'enriched' else int(cat_sum.get('audio_needs_enriching') or 0)
            elif _is_kindle_only_scope(item_types) and (shelf or enrich_status) in ('needs_enriching', 'enriched', 'no_match', 'no_isbn', 'not_found', 'needs_review', 'in_review'):
                eff_st = shelf or enrich_status
                cat_sum = _get_cached_status_catalog_agg()
                if eff_st in ('no_match', 'no_isbn', 'not_found', 'needs_review', 'in_review'):
                    precomputed_count = 0
                elif isinstance(cat_sum, dict) and 'kindle_with_cover' in cat_sum:
                    k_tot = int(cat_sum.get('kindle_count') or 0)
                    k_cov = int(cat_sum.get('kindle_with_cover') or 0)
                    precomputed_count = k_cov if eff_st == 'enriched' else max(0, k_tot - k_cov)
            elif shelf == 'interesting' and not item_types and not enrich_status:
                precomputed_count = len(get_interesting_item_ids())
            elif shelf == 'bad_metadata' and not item_types and not enrich_status:
                precomputed_count = len(get_bad_metadata_item_ids())
            elif shelf in ('audiobooks', 'nas_audiobooks') and not enrich_status:
                precomputed_count = CatalogItem.objects.filter(item_type='AUDIOBOOK').count()
            elif (shelf in ('tomags', 'to_mags') or (not shelf and enrich_status in ('tomags', 'to_mags'))) and not item_types:
                precomputed_count = len(get_tomags_item_ids(sync_disk=True))
            elif (shelf in ('missing_cover', 'missing_covers', 'needs_cover') or (not shelf and enrich_status in ('missing_cover', 'missing_covers', 'needs_cover'))) and not item_types:
                nc_d = get_needs_cover_enriched_shelf()
                cov_f = self.request.GET.get('cover_issue', '').strip().lower()
                if cov_f == 'missing':
                    precomputed_count = int(nc_d.get('missing_count') or 0)
                elif cov_f == 'text_only':
                    precomputed_count = int(nc_d.get('text_only_count') or 0)
                else:
                    precomputed_count = int(nc_d.get('count') or 0)
            elif shelf == 'recent_pub' and not item_types and not enrich_status:
                stats, _ = _get_cached_dashboard_meta()
                precomputed_count = stats.get('recent_pub_count')
            elif shelf in ('recent_added', 'recently_added') and not item_types and not enrich_status:
                from .opds import get_recently_added_books_shelf_ids
                precomputed_count = len(get_recently_added_books_shelf_ids(limit=1200))
            elif shelf in ('ku_history', 'ku_audio', 'ku_missing_audio', 'ku_current') and not item_types and not enrich_status:
                from .opds import get_dynamic_ku_history_shelf
                ku_d = get_dynamic_ku_history_shelf()
                if shelf == 'ku_current':
                    precomputed_count = len(ku_d.get('ku_current_matched_ids', []))
                elif shelf == 'ku_missing_audio':
                    precomputed_count = len(ku_d.get('ku_missing_audio_matched_ids', []))
                elif shelf == 'ku_audio':
                    precomputed_count = len(ku_d.get('ku_audio_matched_ids', []))
                else:
                    precomputed_count = len(ku_d.get('ku_matched_ids', []))
            elif shelf == 'audible_not_downloaded' and not item_types and not enrich_status:
                from .opds import get_dynamic_amazon_shelf
                amz_d = get_dynamic_amazon_shelf()
                precomputed_count = len(amz_d.get('audible_not_downloaded_ids') or [])
            elif shelf in ('avail_ku', 'avail_ku_audio', 'avail_audible', 'matchmaker_deals', 'book_series', 'next_in_series') and not item_types and not enrich_status:
                from .store_availability import get_store_availability_counts
                av_cnts = get_store_availability_counts()
                if shelf == 'avail_ku_audio':
                    precomputed_count = int(av_cnts.get('ku_audio_count') or 0)
                elif shelf == 'matchmaker_deals':
                    precomputed_count = None if (self.request.GET.get('mm_filter') or '').strip() else int(av_cnts.get('matchmaker_count') or 0)
                elif shelf == 'avail_audible':
                    precomputed_count = int(av_cnts.get('audible_purchasable_count') or 0)
                elif shelf == 'book_series':
                    precomputed_count = int(av_cnts.get('series_count') or 0)
                elif shelf == 'next_in_series':
                    precomputed_count = int(av_cnts.get('next_in_series_count') or 0)
                else:
                    precomputed_count = int(av_cnts.get('ku_any_count') or 0)
            elif shelf in ('packt_owned', 'springer_owned', 'publisher_owned', 'packt_only', 'springer_only', 'publisher_only', 'missing_owned', 'packt_missing_owned', 'springer_missing_owned', 'amazon_missing_owned') and not item_types and not enrich_status:
                from .opds import get_dynamic_amazon_shelf, get_dynamic_publisher_owned_shelf
                pub_d = get_dynamic_publisher_owned_shelf()
                if shelf == 'packt_owned':
                    precomputed_count = len(pub_d.get('packt_ids') or [])
                elif shelf == 'springer_owned':
                    precomputed_count = len(pub_d.get('springer_ids') or [])
                elif shelf == 'packt_only':
                    precomputed_count = len(pub_d.get('packt_only_ids') or [])
                elif shelf == 'springer_only':
                    precomputed_count = len(pub_d.get('springer_only_ids') or [])
                elif shelf == 'publisher_only':
                    precomputed_count = len(pub_d.get('publisher_only_ids') or [])
                elif shelf == 'packt_missing_owned':
                    precomputed_count = len(pub_d.get('packt_missing_owned_ids') or [])
                elif shelf == 'springer_missing_owned':
                    precomputed_count = len(pub_d.get('springer_missing_owned_ids') or [])
                elif shelf == 'amazon_missing_owned':
                    amz_d = get_dynamic_amazon_shelf()
                    precomputed_count = len(amz_d.get('amazon_missing_owned_ids') or [])
                elif shelf == 'missing_owned':
                    amz_d = get_dynamic_amazon_shelf()
                    precomputed_count = len(set(amz_d.get('amazon_missing_owned_ids') or []) | set(pub_d.get('publisher_missing_owned_ids') or []))
                else:
                    precomputed_count = len(pub_d.get('all_ids') or [])

        return _PrecomputedCountPaginator(
            queryset,
            per_page,
            precomputed_count=precomputed_count,
            orphans=orphans,
            allow_empty_first_page=allow_empty_first_page,
            **kwargs,
        )

    def paginate_queryset(self, queryset, page_size):
        """Clamp invalid or out-of-range ?page= values cleanly instead of raising a debug Http404 dump."""
        from django.core.paginator import EmptyPage, PageNotAnInteger
        paginator = self.get_paginator(
            queryset,
            page_size,
            orphans=self.get_paginate_orphans(),
            allow_empty_first_page=self.get_allow_empty(),
        )
        raw_page = self.kwargs.get(self.page_kwarg) or self.request.GET.get(self.page_kwarg) or 1
        try:
            page_number = int(raw_page)
        except (TypeError, ValueError):
            page_number = 1
        if page_number < 1:
            page_number = 1
        try:
            page = paginator.page(page_number)
        except (PageNotAnInteger, EmptyPage):
            fallback_num = max(1, paginator.num_pages)
            page = paginator.page(fallback_num)
        obj_list = list(page.object_list)
        if page.number == 1 and len(obj_list) == 0 and paginator.count > 0:
            paginator._precomputed_count = 0
            paginator.__dict__['count'] = 0
            if 'num_pages' in paginator.__dict__:
                paginator.__dict__['num_pages'] = 1
        return (paginator, page, obj_list, page.has_other_pages())

    def get_context_data(self, **kwargs):
        from .opds import (
            classify_cover_image,
            enrich_catalog_item_on_demand,
            evaluate_and_record_item_cover_status,
            get_bad_metadata_item_ids,
            get_dynamic_amazon_shelf,
            get_dynamic_bookmarked_shelf,
            get_dynamic_publisher_owned_shelf,
            get_enriched_item_ids_index,
            get_enriched_tags_and_folders_index,
            get_file_enrich_diagnostic,
            get_interesting_item_ids,
            get_needs_cover_enriched_shelf,
            get_packt_books_shelf_ids,
            get_removed_protection_item_ids,
            get_tomags_item_ids,
            is_file_enriched,
            ENRICHABLE_FORMATS,
            lookup_amazon_info_for_item,
            lookup_publisher_owned_info_for_item,
        )

        context = super().get_context_data(**kwargs)

        vx_unlocked = bool(self.request.session.get('vx_unlocked', False))
        context['vx_unlocked'] = vx_unlocked

        # Get query parameters to persist in pagination links
        query_params = self.request.GET.copy()
        for strip_k in ('page', 'v'):
            if strip_k in query_params:
                del query_params[strip_k]
        context['query_params'] = query_params.urlencode()

        raw_q = self.request.GET.get('q', '').strip()
        parsed_q = parse_search_query(raw_q)
        enrich_on_search = (
            (self.request.GET.get('enrich') or '').strip().lower() in ('1', 'true', 'yes')
            or parsed_q['enrich_on_search']
            or bool(re.search(r'(?:^|\s)[+!]enrich\b', raw_q, flags=re.IGNORECASE))
        )
        context['search_query'] = re.sub(r'(?:^|\s)[+!]enrich\b', '', raw_q, flags=re.IGNORECASE).strip()
        context['enrich_on_search'] = enrich_on_search
        context['search_keywords_spec'] = get_grouped_search_keywords_spec()
        context['active_search_badges'] = parsed_q['active_badges']
        context['search_error_message'] = getattr(self, '_search_error_message', '')
        context['selected_shelf'] = self.request.GET.get('shelf', '').strip().lower()
        if not context['selected_shelf'] and ('quarantined', False) in (parsed_q.get('status_flags') or []):
            context['selected_shelf'] = 'quarantined_missing'
        if context['selected_shelf'] == 'quarantined':
            context['selected_shelf'] = 'quarantined_missing'
        selected_tags = [t.strip() for t in self.request.GET.getlist('tag') if t.strip()]
        context['selected_tags'] = selected_tags
        context['selected_tag'] = selected_tags[0] if selected_tags else ''
        selected_folders = [
            f.strip()
            for f in self.request.GET.getlist('folder')
            if f.strip() and (vx_unlocked or f.strip().lower() != 'archive-x')
        ]
        context['selected_folders'] = selected_folders
        context['selected_folder'] = selected_folders[0] if selected_folders else ''
        selected_series = [s.strip() for s in self.request.GET.getlist('series') if s.strip()]
        context['selected_series_list'] = selected_series
        context['selected_series'] = selected_series[0] if selected_series else ''
        context['selected_author'] = self.request.GET.get('author', '').strip()
        context['selected_types'] = [t for t in self.request.GET.getlist('type') if t]
        context['selected_formats'] = [f for f in self.request.GET.getlist('format') if f]
        raw_sort = self.request.GET.get('sort', '').strip().lower()
        if not raw_sort and parsed_q.get('sort_override'):
            raw_sort = parsed_q['sort_override']
        if (context['selected_author'] or context['selected_series']) and not raw_sort:
            raw_sort = 'pubdate_desc'
        context['selected_sort'] = raw_sort
        try:
            import time as _drop_t
            global _LAST_DROP_FOLDER_POLL_AT
            now_drop_m = _drop_t.monotonic()
            if (now_drop_m - _LAST_DROP_FOLDER_POLL_AT) >= 30.0:
                _LAST_DROP_FOLDER_POLL_AT = now_drop_m
                from .opds import auto_sync_nas_audiobooks_if_changed, sync_tobooks_drop_folder
                sync_tobooks_drop_folder(run_async=True)
                auto_sync_nas_audiobooks_if_changed('/audiobooks', run_async=True)
        except Exception:
            pass
        context['selected_read_status'] = self.request.GET.get('read_status', '').strip().lower()
        context['selected_enrich_status'] = self.request.GET.get('enrich_status', '').strip().lower()
        raw_cov_issue = self.request.GET.get('cover_issue', '').strip().lower()
        if raw_cov_issue in ('generic_cover', 'generic_covers', 'template'):
            raw_cov_issue = 'generic'
        context['selected_cover_issue'] = raw_cov_issue
        context['selected_review_type'] = self.request.GET.get('review_type', '').strip().lower()

        raw_stats, available_formats = _get_cached_dashboard_meta()
        stats = dict(raw_stats)
        vx_cnt = int(raw_stats.get('archive_x_count') or 0)
        vx_files_cnt_meta = int(raw_stats.get('archive_x_files_count') or vx_cnt)
        raw_mags = int(raw_stats.get('magazines_count') or 0)
        if vx_cnt > 0 and raw_mags > vx_cnt:
            stats['magazines_count'] = raw_mags - vx_cnt
        if vx_unlocked:
            stats['archive_x_count'] = vx_cnt
        else:
            stats['archive_x_count'] = 0
            stats['total_items'] = max(0, int(raw_stats.get('total_items') or 0) - vx_cnt)
            stats['total_files'] = max(0, int(raw_stats.get('total_files') or 0) - vx_files_cnt_meta)
        context['available_formats'] = available_formats
        context['available_types'] = CatalogItem.ITEM_TYPES
        context['stats'] = stats

        from .opds import batch_lookup_processed_status_for_paths, get_fast_enriched_sidebar_counts
        fast_enr = get_fast_enriched_sidebar_counts()
        enr_cache_warm = bool(fast_enr.get('cache_warm'))
        enr_cnt = int(fast_enr.get('enriched_count') or 0)
        rev_cnt = int(fast_enr.get('needs_review_count') or 0)
        strict_rev_cnt = int(fast_enr.get('strict_in_review_count') or 0)
        no_match_cnt = int(fast_enr.get('no_match_count') or 0)
        no_isbn_rev_cnt = no_match_cnt or max(0, rev_cnt - strict_rev_cnt)
        excl_cnt = int(fast_enr.get('excluded_count') or enr_cnt)
        cyc_metrics = _get_scanner_cycle_metrics(
            fallback_total_files=stats.get('total_files') or 0,
            fallback_total_processed=excl_cnt,
        )
        needs_enr_cnt = _resolve_needs_enriching_books_count(
            books_count=int(stats.get('books_count') or 0),
            excl_cnt=excl_cnt,
            cyc_rem=int(cyc_metrics.get('remaining_to_enrich') or 0),
        )
        unr_fast = _get_cached_unenriched_summary(allow_sync=False)
        context['unenriched_reconciliation'] = (unr_fast or {}).get('reconciliation') or {}
        context['removed_protection_count'] = len(get_removed_protection_item_ids())
        context['packt_books_count'] = len(get_packt_books_shelf_ids())
        context['strict_in_review_count'] = strict_rev_cnt
        context['no_isbn_review_count'] = no_isbn_rev_cnt
        context['no_match_count'] = no_isbn_rev_cnt
        context['all_review_and_no_match_count'] = rev_cnt
        tm_ids = get_tomags_item_ids(sync_disk=(context['selected_shelf'] in ('tomags', 'to_mags') or context['selected_enrich_status'] in ('tomags', 'to_mags')))
        tm_cnt = len(tm_ids)
        context['tomags_count'] = tm_cnt
        nc_shelf = get_needs_cover_enriched_shelf()
        nc_cnt = int(nc_shelf.get('count') or 0)
        nc_issue_map = nc_shelf.get('issue_by_id') or {}
        context['missing_cover_count'] = nc_cnt
        context['missing_cover_only_count'] = int(nc_shelf.get('missing_count') or 0)
        context['text_only_cover_count'] = int(nc_shelf.get('text_only_count') or 0)
        context['generic_cover_count'] = int(nc_shelf.get('generic_count') or 0)
        context['enrich_status_counts'] = {
            'enriched': enr_cnt,
            'needs_enriching': needs_enr_cnt,
            'needs_review': strict_rev_cnt,
            'no_match': no_isbn_rev_cnt,
            'all_review': rev_cnt,
            'tomags': tm_cnt,
            'missing_cover': nc_cnt,
        }
        dropdown_enrich_counts = dict(context['enrich_status_counts'])
        context['is_periodical_scope'] = _is_periodical_only_scope(context.get('selected_types'), context.get('selected_folders'))
        context['is_audio_scope'] = _is_audio_only_scope(context.get('selected_types'), context.get('selected_shelf'))
        context['is_kindle_scope'] = _is_kindle_only_scope(context.get('selected_types'))
        if context['is_periodical_scope']:
            cat_sum = _get_cached_status_catalog_agg()
            if isinstance(cat_sum, dict) and cat_sum.get('magazines_count') is not None:
                sel_fld_low = [str(f).lower() for f in (context.get('selected_folders') or ())]
                vx_i = int(cat_sum.get('vx_items') or 0)
                vx_c = int(cat_sum.get('vx_enriched') if 'vx_enriched' in cat_sum else (cat_sum.get('vx_with_cover') or 0))
                vx_rem = int(cat_sum['vx_needs_enriching']) if 'vx_needs_enriching' in cat_sum else max(0, vx_i - vx_c)
                vx_nm = int(cat_sum.get('vx_no_match') or 0)
                pure_m = int(cat_sum['pure_mags_items']) if 'pure_mags_items' in cat_sum else max(0, int(cat_sum.get('magazines_count') or 0) - vx_i)
                pure_c = int(cat_sum['pure_mags_enriched']) if 'pure_mags_enriched' in cat_sum else max(0, int(cat_sum.get('mags_with_cover') or 0) - vx_c)
                pure_rem = int(cat_sum['pure_mags_needs_enriching']) if 'pure_mags_needs_enriching' in cat_sum else max(0, pure_m - pure_c)
                pure_nm = int(cat_sum['pure_mags_no_match']) if 'pure_mags_no_match' in cat_sum else max(0, pure_m - max(0, int(cat_sum.get('mags_organized') or pure_m) - vx_i))
                if sel_fld_low == ['archive-x'] and vx_unlocked:
                    cov_m, rem_m, nm_m = vx_c, vx_rem, vx_nm
                elif sel_fld_low == ['periodicals'] or not vx_unlocked:
                    cov_m, rem_m, nm_m = pure_c, pure_rem, pure_nm
                else:
                    cov_m, rem_m, nm_m = pure_c + vx_c, pure_rem + vx_rem, pure_nm + vx_nm
                dropdown_enrich_counts.update({
                    'enriched': cov_m,
                    'needs_enriching': rem_m,
                    'needs_review': 0,
                    'no_match': nm_m,
                })
            # Keep the live dropdown badge synced to the exact queue size on every Auto-Loop refresh
            if not context.get('search_query') and context.get('paginator') is not None:
                active_es = context.get('selected_enrich_status') or context.get('selected_shelf')
                if active_es == 'needs_enriching':
                    dropdown_enrich_counts['needs_enriching'] = context['paginator'].count
                elif active_es == 'enriched':
                    dropdown_enrich_counts['enriched'] = context['paginator'].count
                elif active_es in ('no_match', 'no_isbn', 'not_found'):
                    dropdown_enrich_counts['no_match'] = context['paginator'].count
        elif context['is_audio_scope']:
            cat_sum = _get_cached_status_catalog_agg()
            if isinstance(cat_sum, dict) and 'audio_enriched' in cat_sum:
                dropdown_enrich_counts.update({
                    'enriched': int(cat_sum.get('audio_enriched') or 0),
                    'needs_enriching': int(cat_sum.get('audio_needs_enriching') or 0),
                    'needs_review': 0,
                    'no_match': 0,
                })
        elif context['is_kindle_scope']:
            cat_sum = _get_cached_status_catalog_agg()
            if isinstance(cat_sum, dict) and 'kindle_with_cover' in cat_sum:
                k_tot = int(cat_sum.get('kindle_count') or 0)
                k_cov = int(cat_sum.get('kindle_with_cover') or 0)
                dropdown_enrich_counts.update({
                    'enriched': k_cov,
                    'needs_enriching': max(0, k_tot - k_cov),
                    'needs_review': 0,
                    'no_match': 0,
                })
        context['dropdown_enrich_counts'] = dropdown_enrich_counts

        # Virtual Bookshelves & Enriched Tags data
        interesting_ids_set = set(get_interesting_item_ids())
        context['interesting_count'] = len(interesting_ids_set)
        try:
            from .illustrations import get_all_illustrated_item_ids
            context['illustrated_count'] = len(get_all_illustrated_item_ids(include_inherited_audiobooks=True))
        except Exception:
            context['illustrated_count'] = 0
        bad_metadata_ids_set = set(get_bad_metadata_item_ids())
        context['bad_metadata_count'] = len(bad_metadata_ids_set)
        bm_data = get_dynamic_bookmarked_shelf()
        moon_meta_by_id = bm_data.get('moon_meta_by_id', {})
        context['bookmarked_count'] = len(bm_data.get('item_ids', []))
        context['annotations_count'] = sum(
            1 for _, m in bm_data.get('items_with_meta', []) if m.get('has_an')
        )

        amz_data = get_dynamic_amazon_shelf()
        context['amazon_counts'] = amz_data.get('counts', {})
        from .opds import compute_ku_24h_velocity_snapshot, get_dynamic_ku_history_shelf, lookup_ku_info_for_item
        ku_data = get_dynamic_ku_history_shelf()
        context['ku_counts'] = ku_data.get('counts', {})
        context['ku_current_items'] = ku_data.get('ku_current_items', [])
        context['ku_velocity'] = compute_ku_24h_velocity_snapshot(ku_data)
        from .app_options import get_app_options
        app_options = get_app_options()
        context['app_options'] = app_options
        context['app_options_json'] = json.dumps(app_options)
        from .store_availability import (
            ensure_store_availability_daemon_running,
            get_already_ku_or_audio_exclusion_sets,
            get_availability_map_for_items,
            get_store_availability_counts,
            get_worker_status_snapshot,
        )
        if app_options.get('store_avail_badges_enabled', True):
            ensure_store_availability_daemon_running()
        context['store_avail_counts'] = get_store_availability_counts()
        context['store_avail_shelf_active'] = context['selected_shelf'] in ('avail_ku', 'avail_ku_audio', 'avail_audible', 'matchmaker_deals', 'book_series', 'next_in_series')
        context['selected_mm_filter'] = (self.request.GET.get('mm_filter') or '').strip().lower()
        if context['store_avail_shelf_active']:
            context['store_avail_worker'] = get_worker_status_snapshot(auto_ensure=False)
        pub_owned_data = get_dynamic_publisher_owned_shelf()
        context['publisher_owned_counts'] = pub_owned_data.get('counts', {})
        context['missing_owned_total_count'] = len(
            set(amz_data.get('amazon_missing_owned_ids') or [])
            | set(pub_owned_data.get('publisher_missing_owned_ids') or [])
        )

        bm_groups = self._compute_bookmark_progress_groups(
            bm_data, amz_data, shelf=context['selected_shelf']
        )
        context['bookmark_progress_counts'] = {
            'all': len(bm_groups['all_bm_ids']),
            'read': len(bm_groups['read_ids']),
            'unread': len(bm_groups['unread_ids']),
            'reading': len(bm_groups['reading_ids']),
            'unstarted': len(bm_groups['unstarted_ids']),
        }

        page_items = list(context.get('items', []))
        if enrich_on_search and context['search_query'] and page_items:
            enriched_now = 0
            for it in page_items:
                if enriched_now >= 3:
                    break
                f_list = list(it.files.all())
                has_enr = any(is_file_enriched(f.file_path) for f in f_list if f.file_path)
                can_enr = any((f.file_format or '').upper().lstrip('.') in ENRICHABLE_FORMATS for f in f_list)
                if can_enr and not has_enr:
                    try:
                        res = enrich_catalog_item_on_demand(it, force=False)
                        if res.get('ok'):
                            it.refresh_from_db()
                            enriched_now += 1
                    except Exception:
                        pass

        # Attach Moon+ reading progress badge, Amazon ownership/bookmark info, Interesting flag, and Enrichment flags
        from .opds import (
            format_duration_hms,
            get_all_audiobook_bookmarks_map,
            get_user_selected_cover_item_ids,
            is_conference_or_paper_collection_book,
            lookup_audible_ownership_for_item,
            lookup_counterpart_for_item,
        )
        user_custom_cover_ids = get_user_selected_cover_item_ids([it.id for it in page_items]) if page_items else set()
        has_any_audio_on_page = any(
            it.item_type in ('AUDIOBOOK', 'AUDIBLE')
            or any(
                str(f.file_path or '').startswith('/audiobooks/')
                or (f.file_format or '').upper().lstrip('.') in ('M4B', 'MP3', 'M4A', 'OPUS', 'OGG', 'FLAC', 'WAV', 'AAC')
                for f in it.files.all()
            )
            for it in page_items
        ) if page_items else False
        audiobook_bm_map = get_all_audiobook_bookmarks_map() if has_any_audio_on_page else {}
        has_any_video_on_page = any(
            any(
                f.library_name == 'Videos'
                or str(f.file_path or '').startswith('/videos/')
                or (f.file_format or '').upper().lstrip('.') in ('MP4', 'MKV', 'WEBM', 'M4V', 'MOV')
                for f in it.files.all()
            )
            for it in page_items
        ) if page_items else False
        if has_any_video_on_page:
            try:
                from .video_courses import get_all_video_bookmarks_map
                video_bm_map = get_all_video_bookmarks_map()
            except Exception:
                video_bm_map = {}
        else:
            video_bm_map = {}
        if context['selected_shelf'] in ('videos', 'video_courses', 'nas_videos'):
            try:
                from .video_courses import get_video_catalog_index
                context['video_courses_count'] = int(get_video_catalog_index(force_refresh=False, sync_if_empty=True)['shelves'].get('total_count') or 0)
            except Exception:
                context['video_courses_count'] = int(stats.get('videos_count') or 0)
        else:
            context['video_courses_count'] = int(stats.get('videos_count') or 0)
        enr_excl_set = fast_enr.get('excluded_set') or set()
        cold_page_pf_status: dict = {}
        if not enr_cache_warm and page_items:
            page_fps = [
                f.file_path
                for it in page_items
                for f in it.files.all()
                if f.file_path
            ]
            cold_page_pf_status = batch_lookup_processed_status_for_paths(page_fps)
        for it in page_items:
            if it.cover_thumbnail and it.cover_thumbnail.startswith('data:image'):
                it.cover_thumb_sig = f"{len(it.cover_thumbnail)}-{hashlib.md5(it.cover_thumbnail[:128].encode('utf-8', 'ignore')).hexdigest()[:8]}"
            else:
                it.cover_thumb_sig = ''
            it.is_interesting = str(it.id) in interesting_ids_set
            it.is_bad_metadata = str(it.id) in bad_metadata_ids_set
            it.has_custom_cover = str(it.id) in user_custom_cover_ids
            m_info = moon_meta_by_id.get(str(it.id))
            it.moon_bookmark_info = m_info if m_info else None
            amz_info = lookup_amazon_info_for_item(it)
            it.amazon_ownership_info = amz_info if amz_info else None
            ku_info = lookup_ku_info_for_item(it, ku_data=ku_data)
            it.ku_audio_info = ku_info if ku_info else None
            pub_info = lookup_publisher_owned_info_for_item(it)
            it.publisher_ownership_info = pub_info if pub_info else None
            f_list = list(it.files.all())
            it.is_audiobook = (
                it.item_type == 'AUDIOBOOK'
                or any(
                    str(f.file_path or '').startswith('/audiobooks/')
                    or (f.file_format or '').upper().lstrip('.') in ('M4B', 'MP3', 'M4A', 'OPUS', 'OGG', 'FLAC', 'WAV', 'AAC')
                    for f in f_list
                )
            )
            it.is_video = (
                it.item_type == 'VIDEO'
                or any(
                    f.library_name == 'Videos'
                    or str(f.file_path or '').startswith('/videos/')
                    or (f.file_format or '').upper().lstrip('.') in ('MP4', 'MKV', 'WEBM', 'M4V', 'MOV')
                    for f in f_list
                )
            )
            it.has_playable_video_file = any(
                f.library_name == 'Videos'
                or str(f.file_path or '').startswith('/videos/')
                or (f.file_format or '').upper().lstrip('.') in ('MP4', 'MKV', 'WEBM', 'M4V', 'MOV')
                for f in f_list
            )
            vid_bm = video_bm_map.get(str(it.id)) if it.is_video else None
            if vid_bm and (float(vid_bm.get('progress_pct') or 0.0) > 0 or float(vid_bm.get('position_sec') or 0.0) > 0 or (vid_bm.get('bookmarks') or [])):
                vid_bm = dict(vid_bm)
                vid_bm['lesson_number'] = int(vid_bm.get('lesson_index') or 0) + 1
                vid_bm['formatted_position'] = format_duration_hms(float(vid_bm.get('position_sec') or 0.0))
                it.video_bookmark = vid_bm
            else:
                it.video_bookmark = None
            it.counterpart_info = lookup_counterpart_for_item(it, is_audiobook_override=it.is_audiobook)
            it.audible_ownership_info = lookup_audible_ownership_for_item(it)
            ab_bm = audiobook_bm_map.get(str(it.id))
            if ab_bm and (float(ab_bm.get('progress_pct') or 0.0) > 0 or (ab_bm.get('bookmarks') or [])):
                ab_bm = dict(ab_bm)
                ab_bm['chapter_number'] = int(ab_bm.get('chapter_index') or 0) + 1
                ab_bm['formatted_position'] = format_duration_hms(float(ab_bm.get('position_sec') or 0.0))
                it.audiobook_bookmark = ab_bm
            else:
                it.audiobook_bookmark = None
            it.is_toc_eligible = (
                it.item_type == 'MAGAZINE'
                or 'Table of Contents:' in (it.description or '')
                or is_conference_or_paper_collection_book(
                    title=it.title or '',
                    authors=it.authors or '',
                    publisher=it.publisher or '',
                    description=it.description or '',
                    file_path=(f_list[0].file_path if f_list else '') or '',
                )
            )
            if (
                it.item_type == 'BOOK'
                and f_list
                and all(
                    str(f.file_path or '').startswith(('/periodicals/', '/toMags/', '/xAdult/', '/xtoAdult/'))
                    for f in f_list
                )
            ):
                it.item_type = 'MAGAZINE'
                CatalogItem.objects.filter(id=it.id).update(item_type='MAGAZINE')
            if (
                it.item_type == 'BOOK'
                and f_list
                and all(
                    f.library_name == 'Videos'
                    or str(f.file_path or '').startswith('/videos/')
                    or (f.file_format or '').upper().lstrip('.') in ('MP4', 'MKV', 'WEBM', 'M4V', 'MOV')
                    for f in f_list
                )
            ):
                it.item_type = 'VIDEO'
                CatalogItem.objects.filter(id=it.id).update(item_type='VIDEO')
            it.has_tomags_file = any(str(f.file_path or '').startswith('/toMags/') for f in f_list)
            for _f_enr in f_list:
                _f_enr._precomputed_is_enriched = (
                    ((cold_page_pf_status.get(_f_enr.file_path) == 'SUCCESS') if not enr_cache_warm else bool(is_file_enriched(_f_enr.file_path)))
                    if _f_enr.file_path
                    else False
                )
            it.is_enriched = (
                any(getattr(f, '_precomputed_is_enriched', False) for f in f_list)
                or (
                    it.item_type == 'VIDEO'
                    and bool(it.cover_thumbnail or it.cover_image_url)
                    and bool((it.description or '').strip())
                )
                or (
                    it.item_type == 'MAGAZINE'
                    and bool(it.cover_thumbnail or it.cover_image_url)
                    and bool(f_list)
                    and all(str(f.file_path or '').startswith(('/periodicals/', '/xAdult/')) for f in f_list)
                )
                or (
                    it.item_type in ('AUDIOBOOK', 'AUDIBLE')
                    and bool(it.cover_thumbnail or it.cover_image_url)
                    and bool((it.description or '').strip())
                )
                or (
                    it.item_type == 'KINDLE'
                    and bool(it.cover_thumbnail or it.cover_image_url)
                )
            )
            it.cover_issue = nc_issue_map.get(str(it.id), '')
            if (
                it.is_enriched
                or it.item_type in ('MAGAZINE', 'AUDIOBOOK', 'AUDIBLE', 'KINDLE')
            ) and not it.cover_issue and str(it.id) not in (nc_shelf.get('dismissed_set') or set()):
                if not it.cover_thumbnail and not it.cover_image_url:
                    it.cover_issue = 'missing'
            it.has_enrichable_file = (
                it.item_type != 'VIDEO'
                and (
                    any((f.file_format or '').upper().lstrip('.') in ENRICHABLE_FORMATS for f in f_list)
                    or it.item_type in ('AUDIOBOOK', 'AUDIBLE', 'KINDLE')
                    or bool(getattr(it, 'is_audiobook', False))
                )
            )
            it.enrich_diag = None
            it.enrich_diag_json = ''
            if not it.is_enriched and (not enr_excl_set or it.id in enr_excl_set):
                for f in f_list:
                    diag = get_file_enrich_diagnostic(f.file_path) if f.file_path else None
                    if diag:
                        diag_copy = dict(diag)
                        diag_copy.setdefault('item_id', str(it.id))
                        diag_copy.setdefault('file_id', str(f.id))
                        diag_copy.setdefault('file_name', f.file_name or it.title)
                        if not diag_copy.get('orig_title'):
                            diag_copy['orig_title'] = it.title or ''
                        if not diag_copy.get('orig_authors'):
                            diag_copy['orig_authors'] = it.authors or ''
                        if not diag_copy.get('orig_publisher'):
                            diag_copy['orig_publisher'] = it.publisher or ''
                        if not diag_copy.get('orig_pub_date') and it.pub_date:
                            diag_copy['orig_pub_date'] = it.pub_date.strftime('%Y-%m-%d')
                        if not diag_copy.get('orig_isbn'):
                            diag_copy['orig_isbn'] = it.isbn or ''
                        if not diag_copy.get('orig_description'):
                            diag_copy['orig_description'] = it.description or ''
                        if not diag_copy.get('orig_cover'):
                            diag_copy['orig_cover'] = it.cover_thumbnail or it.cover_image_url or ''
                        it.enrich_diag = diag_copy
                        it.enrich_diag_json = json.dumps(diag_copy)
                        break

        # Batch-load Amazon Kindle+ / Audible store availability flags for eligible BOOK items on this page
        store_avail_map = get_availability_map_for_items(page_items) if page_items else {}
        store_excl_sets = get_already_ku_or_audio_exclusion_sets() if page_items else {'all_excluded_ids': set()}
        store_all_excl = store_excl_sets.get('all_excluded_ids') or set()
        for it in page_items:
            cid_s = str(it.id)
            it.store_availability = store_avail_map.get(cid_s)
            has_ebook_f = any(
                not str(f.file_path or '').startswith(('/audiobooks/', '/videos/'))
                and f.library_name != 'Videos'
                and (f.file_format or '').upper().lstrip('.') not in ('DIR', 'M4B', 'MP3', 'M4A', 'OPUS', 'OGG', 'FLAC', 'WAV', 'AAC', 'MP4', 'MKV', 'WEBM', 'M4V', 'MOV')
                for f in it.files.all()
            )
            it.store_avail_eligible = (
                it.item_type == 'BOOK'
                and not getattr(it, 'is_video', False)
                and (has_ebook_f or not getattr(it, 'is_audiobook', False))
                and cid_s not in store_all_excl
            )

        from .opds import (
            attach_latest_edition_info_to_items,
            get_periodical_series_summary,
            get_quarantined_missing_shelf,
            get_virtual_folders_summary,
        )
        quar_shelves = ('quarantined_missing', 'quarantined_covered', 'quarantined_dismissed', 'quarantined_all')
        context['quarantined_shelf_active'] = context['selected_shelf'] in quar_shelves
        quar_shelf_data = get_quarantined_missing_shelf(
            vx_unlocked=vx_unlocked,
            allow_blocking=bool(context['quarantined_shelf_active']),
        )
        context['quarantined_missing_counts'] = quar_shelf_data.get('counts', {})
        if context['quarantined_shelf_active']:
            from django.core.paginator import Paginator as _QuarPaginator
            if context['selected_shelf'] == 'quarantined_covered':
                quar_list = list(quar_shelf_data.get('covered_items') or [])
            elif context['selected_shelf'] == 'quarantined_dismissed':
                quar_list = list(quar_shelf_data.get('dismissed_items') or [])
            elif context['selected_shelf'] == 'quarantined_all':
                quar_list = list(quar_shelf_data.get('all_items') or [])
            else:
                quar_list = list(quar_shelf_data.get('missing_items') or [])

            # Filter quarantined entries by search terms, folder tags, formats, and author
            q_terms = [
                t.lower() for t in (parsed_q.get('free_terms') or []) + (parsed_q.get('whole_word_terms') or [])
                if t and str(t).strip()
            ]
            for fld_k, fld_v, fld_neg in (parsed_q.get('field_filters') or []):
                if not fld_neg and fld_v:
                    q_terms.append(str(fld_v).lower())
            if q_terms:
                quar_list = [
                    qe for qe in quar_list
                    if all(
                        qt in f"{qe.get('title', '')} {qe.get('authors', '')} {qe.get('publisher_hint', '')} {qe.get('isbn', '')} {qe.get('file_name', '')}".lower()
                        for qt in q_terms
                    )
                ]
            if selected_folders:
                fld_set_low = {f.lower() for f in selected_folders}
                quar_list = [qe for qe in quar_list if (qe.get('top_folder') or '').lower() in fld_set_low]
            if context['selected_formats']:
                fmt_set_up = {f.upper() for f in context['selected_formats']}
                quar_list = [qe for qe in quar_list if (qe.get('file_format') or '').upper() in fmt_set_up]
            if context['selected_author']:
                auth_low = context['selected_author'].lower()
                quar_list = [
                    qe for qe in quar_list
                    if auth_low in f"{qe.get('authors', '')} {qe.get('publisher_hint', '')}".lower()
                ]

            if raw_sort == 'title_asc':
                quar_list.sort(key=lambda x: (x.get('title') or '').lower())
            elif raw_sort == 'title_desc':
                quar_list.sort(key=lambda x: (x.get('title') or '').lower(), reverse=True)
            elif raw_sort == 'author_asc':
                quar_list.sort(key=lambda x: ((x.get('authors') or x.get('publisher_hint') or 'zzz').lower(), (x.get('title') or '').lower()))
            elif raw_sort == 'author_desc':
                quar_list.sort(key=lambda x: ((x.get('authors') or x.get('publisher_hint') or '').lower(), (x.get('title') or '').lower()), reverse=True)
            elif raw_sort in ('filedate_asc', 'added_asc'):
                quar_list.reverse()

            q_paginator = _QuarPaginator(quar_list, self.paginate_by)
            try:
                q_page_num = int(self.request.GET.get('page') or 1)
            except ValueError:
                q_page_num = 1
            q_page_obj = q_paginator.get_page(q_page_num)
            context['quarantined_items'] = list(q_page_obj.object_list)
            context['items'] = context['quarantined_items']
            context['paginator'] = q_paginator
            context['page_obj'] = q_page_obj
            context['is_paginated'] = q_page_obj.has_other_pages()

        try:
            if page_items:
                attach_latest_edition_info_to_items(page_items)
        except Exception:
            pass
        if page_items:
            has_rtm_ab_on_page = any(
                getattr(_it, 'item_type', '') == 'AUDIOBOOK'
                and (
                    'read-to-me' in str(getattr(_it, 'publisher', '') or '').lower()
                    or any('[read-to-me]' in str(_f.file_path or '').lower() for _f in _it.files.all())
                )
                for _it in page_items
            )
            _sup_map = {}
            if has_rtm_ab_on_page and context.get('app_options', {}).get('rtm_superseded_banner_enabled', True):
                try:
                    from .read_to_me import find_superseded_read_to_me_audiobooks
                    _sup_map = find_superseded_read_to_me_audiobooks()
                except Exception:
                    _sup_map = {}
            _illus_idx = {}
            if context.get('app_options', {}).get('scene_illustrations_enabled', True):
                try:
                    from .illustrations import get_illustrated_books_index, resolve_illustration_badge_for_item
                    _illus_idx = get_illustrated_books_index()
                except Exception:
                    _illus_idx = {}
            for _it in page_items:
                _d = getattr(_it, 'description', None)
                if _d and ('<' in _d or '&' in _d):
                    _it.description = clean_html_description(_d, preserve_newlines=True)
                if _sup_map and getattr(_it, 'item_type', '') == 'AUDIOBOOK':
                    _sup_info = _sup_map.get(str(_it.id))
                    if _sup_info:
                        _it.superseded_by_real_audio = _sup_info
                if _illus_idx:
                    try:
                        _it.illustration_info = resolve_illustration_badge_for_item(_it, _illus_idx)
                    except Exception:
                        _it.illustration_info = None
        tags_idx = get_enriched_tags_and_folders_index()
        context['enriched_tags'] = tags_idx.get('tag_counts', [])[:60]
        context['enriched_folders'] = get_virtual_folders_summary(vx_unlocked=vx_unlocked)
        series_sublist = []
        if 'Periodicals' in selected_folders:
            series_sublist = get_periodical_series_summary('Periodicals', vx_unlocked=vx_unlocked)
        elif vx_unlocked and 'Archive-X' in selected_folders:
            series_sublist = get_periodical_series_summary('Archive-X', vx_unlocked=True)
        context['periodical_series_list'] = series_sublist
        if context.get('is_periodical_scope') or 'Periodicals' in selected_folders or (vx_unlocked and 'Archive-X' in selected_folders):
            try:
                from .opds import get_periodical_toc_counts
                active_per_folder = 'Archive-X' if (vx_unlocked and 'Archive-X' in selected_folders) else ('Periodicals' if 'Periodicals' in selected_folders else '')
                context['periodical_toc_counts'] = get_periodical_toc_counts(
                    folder_filter=active_per_folder,
                    series_filter=context.get('selected_series') or '',
                )
            except Exception:
                context['periodical_toc_counts'] = {'items_with_toc': 0, 'total_articles': 0}
        else:
            context['periodical_toc_counts'] = {'items_with_toc': 0, 'total_articles': 0}

        if not context.get('items') and (
            context.get('selected_enrich_status') == 'needs_enriching'
            or context.get('selected_shelf') == 'needs_enriching'
        ):
            q_str = (self.request.GET.get('q') or '').strip()
            fmt_list = [f for f in self.request.GET.getlist('format') if f]
            has_other_filters = bool(
                context.get('selected_author')
                or context.get('selected_folders')
                or context.get('selected_tags')
                or context.get('selected_series')
                or context.get('selected_read_status')
                or (context.get('selected_types') and context.get('selected_types') != ['BOOK'])
            )
            if not q_str and not fmt_list and not has_other_filters:
                # Top-level unfiltered Needs Enriching shelf is completely empty (0 books left!):
                # immediately sync cached waterfall totals to 0 and refresh disk cache in background.
                wf_cached = _UNENRICHED_WATERFALL_CACHE.get('data')
                prev_tot = int(((wf_cached or {}).get('totals') or {}).get('total') or 0) if isinstance(wf_cached, dict) else 0
                if isinstance(wf_cached, dict) and isinstance(wf_cached.get('totals'), dict) and prev_tot > 0:
                    for _k in ('total', 'epub', 'pdf', 'mobi', 'azw3', 'other'):
                        wf_cached['totals'][_k] = 0
                    if isinstance(wf_cached.get('reconciliation'), dict):
                        wf_cached['reconciliation']['left_to_enrich'] = 0
                        wf_cached['reconciliation']['left_to_enrich_pct'] = 0.0
                if not _UNENRICHED_WATERFALL_CACHE.get('refreshing'):
                    import threading as _wf_thr0
                    from .pg_scanner_db import close_thread_scanner_db as _close_wf_db0
                    def _run_wf0():
                        try:
                            get_unenriched_books_waterfall_status(force_refresh=True)
                        finally:
                            _close_wf_db0()
                    _wf_thr0.Thread(target=_run_wf0, daemon=True).start()
            elif q_str and _is_waterfall_queue_query(q_str):
                context['needs_enriching_slice_complete'] = True
                wf_prev_cnt = _lookup_waterfall_cached_count(q_str, fmt_list, top_level_only=False)
                context['waterfall_prev_slice_count'] = wf_prev_cnt or 0
                if wf_prev_cnt and wf_prev_cnt > 0 and not _UNENRICHED_WATERFALL_CACHE.get('refreshing'):
                    import threading as _wf_thr
                    from .pg_scanner_db import close_thread_scanner_db as _close_wf_db1
                    def _run_wf1():
                        try:
                            get_unenriched_books_waterfall_status(force_refresh=True)
                        finally:
                            _close_wf_db1()
                    _wf_thr.Thread(target=_run_wf1, daemon=True).start()
                try:
                    parsed_empty = parse_search_query(q_str)
                    fletter_val = next(
                        (str(v).strip() for cf, v, neg in (parsed_empty.get('field_filters') or ()) if cf == 'fletter' and not neg and v),
                        '',
                    )
                    if fletter_val:
                        from urllib.parse import quote_plus as _qp
                        context['enriched_bucket_url'] = f"?enrich_status=enriched&q={_qp('fletter:' + fletter_val)}"
                    if is_postgres_scanner_enabled() and fletter_val:
                        from django.db import connection as _dj_conn
                        from django.utils import timezone as _dj_tz
                        from .search import _build_char_bucket_predicate
                        built_pred = _build_char_bucket_predicate("regexp_replace(pf.file_path, '^.*/', '')", fletter_val)
                        if built_pred:
                            pred_sql, pred_params = built_pred
                            since_iso = (_dj_tz.now() - timedelta(hours=6)).isoformat()
                            with _dj_conn.cursor() as _cur:
                                _cur.execute(
                                    f"""
                                    SELECT pf.file_path, pf.status, pf.updated_at, COALESCE(ci.title, ''), COALESCE(ci.authors, '')
                                    FROM public.processed_files pf
                                    LEFT JOIN public.catalog_filelocation fl ON fl.file_path = pf.file_path
                                    LEFT JOIN public.catalog_catalogitem ci ON ci.id = fl.catalog_item_id
                                    WHERE pf.updated_at >= %s
                                      AND ({pred_sql})
                                    ORDER BY pf.updated_at DESC
                                    LIMIT 8
                                    """,
                                    [since_iso, *pred_params],
                                )
                                rec_books = []
                                for fp_r, st_r, ts_r, tit_r, auth_r in _cur.fetchall():
                                    fname_r = str(fp_r or '').rsplit('/', 1)[-1]
                                    rec_books.append({
                                        'title': tit_r or fname_r,
                                        'authors': auth_r or '',
                                        'file_name': fname_r,
                                        'status': st_r or 'SUCCESS',
                                        'updated_at': str(ts_r or '')[:19].replace('T', ' ') + ' UTC',
                                    })
                                context['recently_completed_bucket_books'] = rec_books
                except Exception:
                    pass

        return context


class SuggestAPIView(APIView):
    """
    API endpoint to provide autocomplete search suggestions
    for titles and authors as the user types, ranked by relevance
    (exact title match > title prefix > whole-word match > author match > substring).
    """
    def get(self, request):
        def _is_admin_lan_ok() -> bool:
            from .security import get_client_ip, is_lan_or_trusted_ip
            return is_lan_or_trusted_ip(get_client_ip(request))

        if request.GET.get('reload_workers') == '1':
            if not _is_admin_lan_ok():
                return Response({'reloaded': False, 'error': 'Forbidden outside trusted LAN'}, status=403)
            import os, py_compile, signal
            from pathlib import Path
            base_d = Path(getattr(settings, 'BASE_DIR', '.'))
            for sub_d in ('catalog', 'core'):
                for py_f in (base_d / sub_d).glob('*.py'):
                    try:
                        py_compile.compile(str(py_f), doraise=True)
                    except Exception as comp_err:
                        return Response({'reloaded': False, 'error': str(comp_err)}, status=400)
            try:
                from django.db import connection
                with connection.cursor() as cur:
                    cur.execute(
                        """
                        SELECT pg_terminate_backend(pid)
                        FROM pg_stat_activity
                        WHERE datname = current_database()
                          AND pid <> pg_backend_pid()
                          AND (query ILIKE '%%ALTER TABLE%%' OR state = 'idle in transaction')
                        """
                    )
            except Exception:
                pass
            try:
                os.kill(os.getppid(), signal.SIGHUP)
            except Exception:
                pass
            return Response({'reloaded': True})
        if request.GET.get('repair_covers') in ('start', 'status'):
            if request.GET.get('repair_covers') == 'start' and not _is_admin_lan_ok():
                return Response({'ok': False, 'error': 'Forbidden outside trusted LAN'}, status=403)
            from .opds import start_or_get_cover_repair_status
            return Response(start_or_get_cover_repair_status(start=(request.GET.get('repair_covers') == 'start')))
        if request.GET.get('fix_switched') in ('start', 'status', 'stop', 'dry_run'):
            if request.GET.get('fix_switched') in ('start', 'stop') and not _is_admin_lan_ok():
                return Response({'ok': False, 'error': 'Forbidden outside trusted LAN'}, status=403)
            from .opds import start_or_get_switched_no_match_batch
            sw_act = str(request.GET.get('fix_switched') or 'status').strip()
            try:
                sw_lim = max(0, int(request.GET.get('limit') or 0))
            except (ValueError, TypeError):
                sw_lim = 0
            sw_likely = str(request.GET.get('only_likely') or '').lower() in ('1', 'true', 'yes')
            return Response(start_or_get_switched_no_match_batch(action=sw_act, limit=sw_lim, only_likely=sw_likely))
        if request.GET.get('split_bundles') == 'run':
            if not _is_admin_lan_ok():
                return Response({'ok': False, 'error': 'Forbidden outside trusted LAN'}, status=403)
            import threading
            from .opds import split_all_multi_book_catalog_items
            threading.Thread(target=split_all_multi_book_catalog_items, daemon=True).start()
            return Response({'ok': True, 'started_background_split': True})
        if request.GET.get('purge_orphans') == '1':
            if not _is_admin_lan_ok():
                return Response({'ok': False, 'error': 'Forbidden outside trusted LAN'}, status=403)
            from .opds import get_dynamic_publisher_owned_shelf
            _pub_d = get_dynamic_publisher_owned_shelf()
            _pub_protected_ids = list((_pub_d.get('all_ids') or [])) + list((_pub_d.get('publisher_missing_owned_ids') or []))
            deleted_cnt, _ = CatalogItem.objects.filter(item_type__in=['BOOK', 'MAGAZINE'], files__isnull=True).exclude(id__in=_pub_protected_ids).delete()
            if deleted_cnt:
                adjust_cached_books_count(-deleted_cnt)
            return Response({'ok': True, 'orphans_deleted': deleted_cnt})
        from django.db.models import Case, IntegerField, Value, When

        raw_query = request.GET.get('q', '')
        query = raw_query.strip()
        if not query or len(query) < 2:
            return Response([])

        results = []
        # 1. Include contextual keyword operator hints when typing a keyword prefix or value
        kw_hints = get_keyword_autocomplete_suggestions(raw_query)
        results.extend(kw_hints[:5])

        # 2. Include live book/author suggestions matching the query (including any active keyword filters!)
        parsed = parse_search_query(query)
        has_search_criteria = bool(
            parsed['free_terms']
            or parsed['field_filters']
            or parsed['year_filters']
            or parsed['status_flags']
        )
        if has_search_criteria:
            try:
                vx_unl = bool(request.session.get('vx_unlocked', False))
                is_simple_free = bool(
                    parsed['free_terms']
                    and not parsed['field_filters']
                    and not parsed['year_filters']
                    and not parsed['status_flags']
                    and not parsed.get('neg_free_terms')
                    and not parsed.get('whole_word_terms')
                    and not parsed.get('neg_whole_word_terms')
                )
                if is_simple_free:
                    # Fast GIN trigram lookup (<25ms) without cross-table TOC OR-subquery or full-table CASE sort
                    base_vx_qs = exclude_vx_restricted_queryset(CatalogItem.objects.all(), vx_unlocked=vx_unl)
                    q_raw = ' '.join(parsed['free_terms']).strip()
                    prefix_cands = list(
                        base_vx_qs.filter(title__istartswith=q_raw)
                        .order_by('title')
                        .values('id', 'title', 'authors', 'item_type')[:25]
                    )
                    fast_qs = base_vx_qs
                    for term in parsed['free_terms']:
                        fast_qs = fast_qs.filter(Q(title__icontains=term) | Q(authors__icontains=term))
                    raw_cands = list(fast_qs.order_by().values('id', 'title', 'authors', 'item_type')[:120])
                    merged_cands = []
                    seen_ids = set()
                    for cand in prefix_cands + raw_cands:
                        cid = cand.get('id')
                        if cid not in seen_ids:
                            seen_ids.add(cid)
                            merged_cands.append(cand)
                    q_low = q_raw.lower()
                    merged_cands.sort(key=lambda r: (
                        0 if (r['title'] or '').lower() == q_low else
                        1 if (r['title'] or '').lower().startswith(q_low) else
                        2 if (r['authors'] or '').lower().startswith(q_low) else 3,
                        (r['title'] or ''),
                    ))
                    excl_set = None
                    suggestions = merged_cands
                else:
                    qs = perform_search(query, filters={'vx_unlocked': vx_unl})
                    excl_set = getattr(qs, '_fast_exclude_ids_set', None)
                    suggestions = qs.values('id', 'title', 'authors', 'item_type')[:60 if excl_set else 15]
                seen = set()
                for item in suggestions:
                    if excl_set and (item['id'] in excl_set or str(item['id']) in excl_set):
                        continue
                    key = (item['title'], item['authors'], item['item_type'])
                    if key in seen:
                        continue
                    seen.add(key)
                    results.append({
                        'kind': 'book',
                        'id': str(item['id']),
                        'title': item['title'],
                        'authors': item['authors'],
                        'type': item['item_type'],
                    })
                    if len(results) >= 10:
                        break
            except Exception:
                pass

        return Response(results)


from zoneinfo import ZoneInfo

_EST_TZ = ZoneInfo('America/New_York')


def _format_est_timestamp(val, include_tz: bool = True) -> str:
    """Convert a datetime or UTC timestamp string to America/New_York (EST/EDT)."""
    if not val:
        return ''
    try:
        if isinstance(val, datetime):
            dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
            dt_est = dt.astimezone(_EST_TZ)
            return dt_est.strftime('%Y-%m-%d %H:%M:%S %Z' if include_tz else '%Y-%m-%d %H:%M:%S')
        s = str(val).strip()
        if not s:
            return ''
        if s.endswith((' EST', ' EDT')):
            return s if include_tz else s[:-4]
        if s.endswith(' UTC'):
            s = s[:-4].strip()
        s_iso = s.replace('Z', '+00:00')
        if len(s_iso) >= 19 and s_iso[10] == ' ':
            s_iso = s_iso[:10] + 'T' + s_iso[11:]
        dt = datetime.fromisoformat(s_iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_est = dt.astimezone(_EST_TZ)
        return dt_est.strftime('%Y-%m-%d %H:%M:%S %Z' if include_tz else '%Y-%m-%d %H:%M:%S')
    except Exception:
        return str(val)[:19].replace('T', ' ')


def _convert_utc_bucket_to_est(bucket_str: str, granularity: str = 'hour') -> str:
    """Convert a 'YYYY-MM-DD HH:00' or 'YYYY-MM-DD' UTC bucket string to America/New_York."""
    b = (bucket_str or '').strip().replace('T', ' ')
    if not b:
        return ''
    try:
        if len(b) == 13:
            b = f"{b}:00"
        if len(b) >= 16:
            dt_utc = datetime.strptime(b[:16], '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
            dt_est = dt_utc.astimezone(_EST_TZ)
            return dt_est.strftime('%Y-%m-%d' if granularity == 'day' else '%Y-%m-%d %H:00')
    except Exception:
        pass
    return b


_LOG_TS_RE = re.compile(r'^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}),(\d{3})(?!\s+(?:EST|EDT))\b(.*)$')
_LOG_START_RE = re.compile(r'^(.*?\bStarting\s+\S+\s+at\s+)(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})(?!\s+(?:EST|EDT))(.*)$')


def _convert_log_line_to_est(line: str) -> str:
    """Convert leading UTC timestamps in scanner/epubmeta log lines to America/New_York (EST/EDT)."""
    m = _LOG_TS_RE.match(line)
    if m:
        ts_part, ms_part, rest = m.group(1), m.group(2), m.group(3)
        est_ts = _format_est_timestamp(ts_part, include_tz=False)
        try:
            dt_utc = datetime.strptime(ts_part, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
            tz_abbr = dt_utc.astimezone(_EST_TZ).strftime('%Z')
        except Exception:
            tz_abbr = 'EST'
        line = f"{est_ts},{ms_part} {tz_abbr}{rest}"
    m2 = _LOG_START_RE.match(line)
    if m2:
        prefix, ts2, suffix = m2.group(1), m2.group(2), m2.group(3)
        line = f"{prefix}{_format_est_timestamp(ts2, include_tz=True)}{suffix}"
    return line


def _tail_log_file(log_path: Path, max_lines: int = 45) -> list[str]:
    """Read the last `max_lines` from a log file safely without loading the whole file."""
    if not log_path.exists():
        return []
    try:
        with open(log_path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            file_size = f.tell()
            block_size = min(file_size, 32768)
            f.seek(max(0, file_size - block_size))
            data = f.read().decode('utf-8', errors='replace')
            lines = [_convert_log_line_to_est(line.rstrip()) for line in data.splitlines() if line.strip()]
            return lines[-max_lines:]
    except Exception:
        return []


def _pct(part: int, whole: int) -> float:
    if not whole:
        return 0.0
    return round((part / whole) * 100.0, 1)


def _strip_html(text: str | None, preserve_newlines: bool = False) -> str:
    return clean_html_description(text, preserve_newlines=preserve_newlines)


def _serialize_conversion_rows(rows) -> list[dict]:
    """
    Serialize rows from `processed_files` including Before/After descriptions and cover images
    using fast B-tree indexed lookups (`file_hash`, `isbn`, `title`) against BookDB.
    """
    import json as _json

    if not rows:
        return []

    sha_set = set()
    path_set = set()
    isbn_set = set()
    for r in rows:
        rk = r.keys()
        if 'file_path' in rk and r['file_path']:
            fp_val = r['file_path']
            path_set.add(fp_val)
            if fp_val.startswith('/volume1/common/Media/Books/'):
                path_set.add('/books/' + fp_val[len('/volume1/common/Media/Books/'):])
            elif fp_val.startswith('/books/'):
                path_set.add('/volume1/common/Media/Books/' + fp_val[len('/books/'):])
        if 'file_sha256' in rk and r['file_sha256']:
            sha_set.add(r['file_sha256'])
        if 'orig_sha256' in rk and r['orig_sha256']:
            sha_set.add(r['orig_sha256'])
        if r['isbn']:
            isbn_set.add(r['isbn'])
        if r['orig_isbn']:
            isbn_set.add(r['orig_isbn'])

    by_sha = {}
    by_path = {}
    by_isbn = {}
    by_title = {}
    try:
        if path_set or sha_set:
            loc_q = Q()
            if path_set:
                loc_q |= Q(file_path__in=path_set)
            if sha_set:
                loc_q |= Q(file_hash__in=sha_set)
            for loc in FileLocation.objects.select_related('catalog_item').filter(loc_q):
                if loc.catalog_item:
                    if loc.file_hash:
                        by_sha[loc.file_hash] = loc.catalog_item
                    if loc.file_path:
                        by_path[loc.file_path] = loc.catalog_item
        if isbn_set:
            for ci in CatalogItem.objects.filter(isbn__in=isbn_set):
                if ci.isbn:
                    by_isbn[ci.isbn] = ci
    except Exception:
        pass

    items = []
    for r in rows:
        rk = r.keys()
        conf = r['match_confidence']
        orig_meta = {}
        cand_meta = {}
        if 'original_metadata_json' in rk and r['original_metadata_json']:
            try:
                orig_meta = _json.loads(r['original_metadata_json']) or {}
            except Exception:
                orig_meta = {}
        if 'updated_metadata_json' in rk and r['updated_metadata_json']:
            try:
                cand_meta = _json.loads(r['updated_metadata_json']) or {}
            except Exception:
                cand_meta = {}

        cand_authors = cand_meta.get('authors') or []
        cand_author_str = ", ".join(cand_authors) if isinstance(cand_authors, list) else str(cand_authors or '')
        raw_status = r['status'] or 'UNKNOWN'
        if raw_status == 'NOT_FOUND':
            raw_status = 'NO_ISBN'

        fp = r['file_path'] or ''
        f_sha = r['file_sha256'] if 'file_sha256' in rk else None
        o_sha = r['orig_sha256'] if 'orig_sha256' in rk else None
        orig_isbn = r['orig_isbn'] or orig_meta.get('isbn13') or orig_meta.get('isbn10') or ''
        new_isbn = r['isbn'] or cand_meta.get('isbn13') or cand_meta.get('isbn10') or ''
        orig_title = r['orig_title'] or orig_meta.get('title') or ''
        new_title = r['title'] or cand_meta.get('title') or ''

        alt_fp = (
            '/books/' + fp[len('/volume1/common/Media/Books/'):]
            if fp.startswith('/volume1/common/Media/Books/')
            else ('/volume1/common/Media/Books/' + fp[len('/books/'):] if fp.startswith('/books/') else fp)
        )
        cat_item = (
            by_path.get(fp)
            or by_path.get(alt_fp)
            or (by_sha.get(f_sha) if f_sha else None)
            or (by_sha.get(o_sha) if o_sha else None)
            or (by_isbn.get(new_isbn) if new_isbn else None)
            or (by_isbn.get(orig_isbn) if orig_isbn else None)
        )
        cat_has_cover = bool(cat_item and (cat_item.cover_thumbnail or cat_item.cover_image_url))
        cat_cover = f"/mylibrary/opds/cover/{cat_item.id}.jpg" if cat_has_cover else ''
        cat_desc = (cat_item.description or '') if cat_item else ''

        orig_desc = _strip_html(orig_meta.get('description'))
        if not orig_desc and raw_status != 'SUCCESS' and cat_desc:
            orig_desc = _strip_html(cat_desc)

        new_desc = _strip_html(cand_meta.get('description'))
        if not new_desc and raw_status == 'SUCCESS' and cat_desc:
            new_desc = _strip_html(cat_desc)

        # Before Cover: prefer embedded thumbnail from BookDB or original cover_url / orig_isbn
        raw_orig_cov = orig_meta.get('cover_url') or ''
        orig_cover = raw_orig_cov if not raw_orig_cov.startswith('data:') else (cat_cover or raw_orig_cov)
        if not orig_cover and cat_cover:
            orig_cover = cat_cover
        elif not orig_cover and orig_isbn:
            orig_cover = f"https://covers.openlibrary.org/b/isbn/{orig_isbn}-M.jpg?default=false"

        # After Cover: prefer enriched cover_url from provider, then BookDB thumbnail (if SUCCESS), then OpenLibrary by new_isbn
        raw_new_cov = cand_meta.get('cover_url') or ''
        new_cover = raw_new_cov if not raw_new_cov.startswith('data:') else (cat_cover or raw_new_cov)
        if not new_cover and raw_status == 'SUCCESS' and cat_cover:
            new_cover = cat_cover
        elif not new_cover and new_isbn:
            new_cover = f"https://covers.openlibrary.org/b/isbn/{new_isbn}-L.jpg?default=false"

        items.append({
            'file_name': r['file_name'] or os.path.basename(fp),
            'file_path': fp,
            'file_ext': (r['file_ext'] or '').upper().lstrip('.'),
            'status': raw_status,
            'isbn': new_isbn,
            'title': new_title,
            'author': r['author'] or cand_author_str or '',
            'publisher': cand_meta.get('publisher') or '',
            'description': new_desc,
            'new_cover': new_cover,
            'orig_title': orig_title,
            'orig_author': r['orig_author'] or '',
            'orig_isbn': orig_isbn,
            'orig_publisher': orig_meta.get('publisher') or '',
            'orig_description': orig_desc,
            'orig_cover': orig_cover,
            'match_confidence': round(float(conf) * 100) if conf is not None else None,
            'error_message': r['error_message'] or '',
            'updated_at': _format_est_timestamp(r['updated_at'], include_tz=True),
            'file_size_mb': round((r['file_size'] or 0) / (1024 * 1024), 2),
        })
    return items


_DASHBOARD_HEAVY_CACHE: dict = {
    'expires_at': 0.0,
    'catalog_summary': None,
    'sqlite_heavy': None,
}
_LAST_SCANNER_AUTO_LAUNCH_TS: float = 0.0


def _is_posix_lock_held(lock_path: Path) -> bool:
    """Return True if a POSIX fcntl flock is currently held on `lock_path`."""
    if not lock_path.exists() or os.name == 'nt':
        return False
    fd = None
    try:
        import fcntl
        fd = os.open(str(lock_path), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (IOError, OSError):
            return True
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except Exception:
                pass
            return False
    except Exception:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass


def _ensure_scanner_daemon_or_trigger(scanner_dir: Path, force_trigger: bool = False) -> dict:
    """
    Ensure the NAS scanner loop is actively running (or trigger an immediate scan pass).
    If `nas_scanner_loop.lock` is held, writes `logs/trigger_scan.flag` to wake a sleeping loop.
    If `nas_scanner_loop.lock` is not held, spawns a detached `docker_scanner_loop.py` daemon.
    """
    global _LAST_SCANNER_AUTO_LAUNCH_TS
    import subprocess
    import sys
    import time as _time

    loop_script = scanner_dir / 'docker_scanner_loop.py'
    if not loop_script.exists():
        return {'ok': False, 'error': f'{loop_script} not found'}

    logs_dir = scanner_dir / 'logs'
    logs_dir.mkdir(parents=True, exist_ok=True)
    loop_lock = logs_dir / 'nas_scanner_loop.lock'
    if not loop_lock.exists() and (scanner_dir / 'nas_scanner_loop.lock').exists():
        loop_lock = scanner_dir / 'nas_scanner_loop.lock'
    scan_lock = logs_dir / 'nas_scanner.lock'
    if not scan_lock.exists() and (scanner_dir / 'nas_scanner.lock').exists():
        scan_lock = scanner_dir / 'nas_scanner.lock'
    trigger_flag = logs_dir / 'trigger_scan.flag'

    loop_held = _is_posix_lock_held(loop_lock)
    scan_held = _is_posix_lock_held(scan_lock)

    if loop_held or scan_held:
        if force_trigger and not scan_held:
            try:
                trigger_flag.write_text(str(_time.time()), encoding='utf-8')
                _time.sleep(0.6)
            except Exception as e:
                return {'ok': False, 'error': str(e)}
            return {'ok': True, 'mode': 'woke_sleeping_loop'}
        return {'ok': True, 'mode': 'already_running'}

    now_mono = _time.monotonic()
    if not force_trigger and (now_mono - _LAST_SCANNER_AUTO_LAUNCH_TS) < 60.0:
        return {'ok': False, 'mode': 'cooldown'}
    _LAST_SCANNER_AUTO_LAUNCH_TS = now_mono

    # Clean up any unlocked stale lockfiles before spawning
    for stale_lk in (loop_lock, scan_lock):
        if stale_lk.exists() and not _is_posix_lock_held(stale_lk):
            try:
                stale_lk.unlink()
            except Exception:
                pass

    try:
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        popen_kwargs = {
            'cwd': str(scanner_dir),
            'stdout': subprocess.DEVNULL,
            'stderr': subprocess.DEVNULL,
            'env': env,
            'close_fds': True,
        }
        if os.name != 'nt':
            popen_kwargs['start_new_session'] = True
        proc = subprocess.Popen(
            [sys.executable, '-u', str(loop_script)],
            **popen_kwargs,
        )
        _time.sleep(1.2)
        return {'ok': True, 'mode': 'spawned_daemon', 'pid': proc.pid}
    except Exception as e:
        return {'ok': False, 'error': str(e)}


_VX_LOG_MENTION_RE = re.compile(r'(?i)(/xadult|/xtoadult|\bxadult\b|\bxtoadult\b|archive-x)')
_VX_BLOCK_START_RE = re.compile(
    r'(?i)(scanning(?:\s+library)?:\s*[^\n]*xadult|'
    r'organizing\s+[^\n]*from\s+[^\n]*xtoadult|'
    r'periodicals\s+non-ai\s+enricher[^\n]*xadult|'
    r'walking\s+directory:\s*/xadult)'
)
_VX_BLOCK_END_RE = re.compile(
    r'(?i)(scanning(?:\s+library)?:\s*/(?:books|audiobooks|periodicals)\b|'
    r'organizing\s+[^\n]*from\s+/tomags\b|'
    r'periodicals\s+non-ai\s+enricher[^\n]*/periodicals\b|'
    r'global\s+(?:audiobooks\s+)?sync\s+summary|'
    r'all\s+scans\s+finished|'
    r'sleeping\s+\d|'
    r'next\s+scan\s+in\b|'
    r'starting\s+(?:sync_files\.py|mylibrary))'
)


def _filter_vx_log_lines(lines: list[str], vx_unlocked: bool) -> tuple[list[str], bool]:
    """
    When `vx_unlocked` is False, strip all log lines and multi-line scan sections
    belonging to `/xAdult`, `/xtoAdult`, or `Archive-X`.
    Returns `(clean_lines, ended_inside_adult_block)`.
    """
    if vx_unlocked or not lines:
        return list(lines), False
    out: list[str] = []
    in_adult = False
    for ln in lines:
        if _VX_BLOCK_START_RE.search(ln):
            in_adult = True
            continue
        if in_adult:
            if _VX_BLOCK_END_RE.search(ln) and not _VX_LOG_MENTION_RE.search(ln):
                in_adult = False
            else:
                continue
        if _VX_LOG_MENTION_RE.search(ln):
            continue
        out.append(ln)
    return out, in_adult


def _get_status_mutation_marker_paths() -> list[Path]:
    paths: list[Path] = []
    for _d in (Path('/books_bad'), Path('/volume1/common/Media/Books_bad'), Path(r'U:\Media\Books_bad')):
        try:
            if _d.exists() and _d.is_dir():
                paths.append(_d / '.last_enrich_mutation_ts')
                break
        except Exception:
            continue
    paths.append(Path('/tmp/mylibrary_last_enrich_mutation_ts'))
    return paths


def _get_latest_status_mutation_ts() -> float:
    latest = 0.0
    for p in _get_status_mutation_marker_paths():
        try:
            if p.exists():
                latest = max(latest, p.stat().st_mtime)
        except Exception:
            continue
    return latest


def _mark_status_cache_dirty() -> None:
    import time as _time
    _DASHBOARD_HEAVY_CACHE['expires_at'] = 0.0
    _DASHBOARD_HEAVY_CACHE['sqlite_expires_at'] = 0.0
    _MAIN_DASHBOARD_CACHE['expires_at'] = 0.0
    ts_str = str(_time.time())
    for p in _get_status_mutation_marker_paths():
        try:
            p.write_text(ts_str, encoding='utf-8')
        except Exception:
            continue


def get_conversion_and_import_status(vx_unlocked: bool = False, force_refresh: bool = False) -> dict:
    """
    Gather comprehensive metrics for the Conversion (epubmeta) & Import (MyLibrary Scanner / BookDB)
    Status Dashboard from PostgreSQL BookDB, unified SQLite scanner_state.db, and live scanner logs.
    """
    import time as _time
    now_mono = _time.monotonic()

    base_dir = Path(settings.BASE_DIR)
    nas_scanner_dir = base_dir / 'nas_scanner'
    if not (nas_scanner_dir / 'scanner_state.db').exists() and (base_dir / 'scanner' / 'scanner_state.db').exists():
        scanner_dir = base_dir / 'scanner'
    else:
        scanner_dir = nas_scanner_dir

    db_path = scanner_dir / 'scanner_state.db'
    scanner_log_path = scanner_dir / 'logs' / 'scanner.log'
    epubmeta_log_path = scanner_dir / 'logs' / 'epubmeta.log'

    # 1. PostgreSQL BookDB Catalog & File Import Metrics (cached 300s across workers; synchronous refresh if >300s old or dirty)
    status_cache_paths = [Path('/tmp/mylibrary_status_heavy_cache_v3.json')]
    for _d in (Path('/books_bad'), Path('/volume1/common/Media/Books_bad'), Path(r'U:\Media\Books_bad')):
        try:
            if _d.exists() and _d.is_dir():
                status_cache_paths.insert(0, _d / '.status_heavy_cache_v3.json')
                break
        except Exception:
            continue

    now_wall = _time.time()
    last_mut_ts = _get_latest_status_mutation_ts()
    cat_summary_age_s = 999999.0
    if isinstance(_DASHBOARD_HEAVY_CACHE.get('catalog_summary'), dict):
        _mem_gen = float((_DASHBOARD_HEAVY_CACHE['catalog_summary'] or {}).get('generated_epoch') or 0.0)
        if _mem_gen > 0.0:
            cat_summary_age_s = max(0.0, now_wall - _mem_gen)
    for _scp in status_cache_paths:
        try:
            if _scp.exists():
                disk_cache_mtime = _scp.stat().st_mtime
                if _DASHBOARD_HEAVY_CACHE['catalog_summary'] is None or _DASHBOARD_HEAVY_CACHE.get('sqlite_heavy') is None or disk_cache_mtime > float(_DASHBOARD_HEAVY_CACHE.get('loaded_mtime') or 0.0):
                    disk_d = json.loads(_scp.read_text(encoding='utf-8'))
                    cs_cand = disk_d.get('catalog_summary')
                    if (
                        isinstance(cs_cand, dict)
                        and isinstance(cs_cand.get('catalog_agg'), dict)
                        and 'pure_mags_needs_enriching' in cs_cand['catalog_agg']
                        and isinstance(disk_d.get('sqlite_heavy'), dict)
                    ):
                        _DASHBOARD_HEAVY_CACHE['sqlite_heavy'] = disk_d['sqlite_heavy']
                        _DASHBOARD_HEAVY_CACHE['loaded_mtime'] = disk_cache_mtime
                        cand_gen = float(cs_cand.get('generated_epoch') or 0.0)
                        cur_gen = float((_DASHBOARD_HEAVY_CACHE.get('catalog_summary') or {}).get('generated_epoch') or 0.0)
                        if _DASHBOARD_HEAVY_CACHE['catalog_summary'] is None or cand_gen > cur_gen:
                            _DASHBOARD_HEAVY_CACHE['catalog_summary'] = cs_cand
                            eff_gen = cand_gen if cand_gen > 0.0 else disk_cache_mtime
                            cat_summary_age_s = max(0.0, now_wall - eff_gen)
                            rem_ttl = max(0.0, 120.0 - cat_summary_age_s)
                            if last_mut_ts > eff_gen:
                                rem_ttl = 0.0
                            _DASHBOARD_HEAVY_CACHE['expires_at'] = now_mono + rem_ttl
                break
        except Exception:
            continue

    def _compute_and_save_status_heavy_cache():
        _lock_fh = None
        try:
            try:
                import fcntl as _fcntl
                _lock_fh = open('/tmp/mylibrary_status_heavy_v3.lock', 'w')
                _fcntl.flock(_lock_fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            except BlockingIOError:
                if _lock_fh is not None:
                    _lock_fh.close()
                    _lock_fh = None
                return
            except Exception:
                _lock_fh = None

            _ensure_periodical_checked_table()
            _has_cov_q = (
                (Q(cover_thumbnail__isnull=False) & ~Q(cover_thumbnail=''))
                | (Q(cover_image_url__isnull=False) & ~Q(cover_image_url=''))
            )
            _has_id_q = (
                (Q(isbn__isnull=False) & ~Q(isbn=''))
                | (Q(asin__isnull=False) & ~Q(asin=''))
            )
            _has_desc_q = Q(description__isnull=False) & ~Q(description='')
            _has_auth_q = Q(authors__isnull=False) & ~Q(authors='') & ~Q(authors='Unknown Author')

            _cat_agg = CatalogItem.objects.aggregate(
                total_items=Count('id'),
                books_count=Count('id', filter=Q(item_type='BOOK')),
                magazines_count=Count('id', filter=Q(item_type='MAGAZINE')),
                kindle_count=Count('id', filter=Q(item_type='KINDLE')),
                audible_count=Count('id', filter=Q(item_type='AUDIBLE')),
                audiobook_count=Count('id', filter=Q(item_type='AUDIOBOOK')),
                with_isbn=Count('id', filter=Q(isbn__isnull=False) & ~Q(isbn='')),
                with_asin=Count('id', filter=Q(asin__isnull=False) & ~Q(asin='')),
                with_description=Count('id', filter=_has_desc_q),
                with_publisher=Count('id', filter=Q(publisher__isnull=False) & ~Q(publisher='')),
                with_cover=Count('id', filter=_has_cov_q),
                known_author=Count('id', filter=_has_auth_q),
                complete_metadata=Count(
                    'id',
                    filter=Q(isbn__isnull=False)
                    & ~Q(isbn='')
                    & _has_desc_q
                    & _has_auth_q,
                ),
                books_with_cover=Count('id', filter=Q(item_type='BOOK') & _has_cov_q),
                books_with_id=Count('id', filter=Q(item_type='BOOK') & _has_id_q),
                books_with_desc=Count('id', filter=Q(item_type='BOOK') & _has_desc_q),
                books_known_author=Count('id', filter=Q(item_type='BOOK') & _has_auth_q),
                books_complete=Count('id', filter=Q(item_type='BOOK') & _has_id_q & _has_desc_q & _has_auth_q),
                mags_with_cover=Count('id', filter=Q(item_type='MAGAZINE') & _has_cov_q),
                mags_with_id=Count('id', filter=Q(item_type='MAGAZINE') & _has_id_q),
                mags_with_desc=Count('id', filter=Q(item_type='MAGAZINE') & _has_desc_q),
                mags_organized=Count('id', filter=Q(item_type='MAGAZINE') & _has_auth_q & ~Q(authors='Unorganized')),
                kindle_with_cover=Count('id', filter=Q(item_type='KINDLE') & _has_cov_q),
                kindle_with_id=Count('id', filter=Q(item_type='KINDLE') & _has_id_q),
                kindle_with_desc=Count('id', filter=Q(item_type='KINDLE') & _has_desc_q),
                audio_with_cover=Count('id', filter=Q(item_type__in=['AUDIBLE', 'AUDIOBOOK']) & _has_cov_q),
                audio_with_id=Count('id', filter=Q(item_type__in=['AUDIBLE', 'AUDIOBOOK']) & _has_id_q),
                audio_with_desc=Count('id', filter=Q(item_type__in=['AUDIBLE', 'AUDIOBOOK']) & _has_desc_q),
                audio_enriched=Count('id', filter=Q(item_type__in=['AUDIBLE', 'AUDIOBOOK']) & _has_cov_q & _has_desc_q),
            )
            _audio_tot = int(_cat_agg.get('audible_count') or 0) + int(_cat_agg.get('audiobook_count') or 0)
            _cat_agg['audio_needs_enriching'] = max(0, _audio_tot - int(_cat_agg.get('audio_enriched') or 0))

            # Single-pass SQL reconciliation of Periodicals vs Archive-X matching _periodical_has_cover_q,
            # _periodical_missing_cover_q, and _periodical_unorganized_q 1-for-1, plus live PENDING_AI_BATCH books.
            from django.db import connection as _dj_conn
            with _dj_conn.cursor() as _cur:
                _cur.execute(
                    """
                    WITH mag_items AS (
                        SELECT
                            ci.id,
                            ((ci.cover_thumbnail IS NOT NULL AND ci.cover_thumbnail <> '') OR (ci.cover_image_url IS NOT NULL AND ci.cover_image_url <> '')) AS has_cov,
                            (ci.description IS NOT NULL AND ci.description <> '') AS has_desc,
                            (ci.publisher IS NOT NULL AND ci.publisher <> '') AS has_pub,
                            ((ci.isbn IS NOT NULL AND ci.isbn <> '') OR (ci.asin IS NOT NULL AND ci.asin <> '')) AS has_id,
                            (ci.authors IS NOT NULL AND ci.authors <> '' AND ci.authors <> 'Unknown Author') AS has_auth,
                            (ci.authors IS NOT NULL AND ci.authors <> '' AND ci.authors NOT IN ('Unknown Author', 'Unorganized')) AS is_org,
                            BOOL_OR(fl.id IS NOT NULL) AS has_file,
                            BOOL_OR(
                                fl.library_name IN ('Archive-X', 'NAS Archive-X')
                                OR left(COALESCE(fl.file_path, ''), 8) = '/xAdult/'
                                OR left(COALESCE(fl.file_path, ''), 10) = '/xtoAdult/'
                            ) AS is_vx,
                            BOOL_OR(COALESCE(fl.is_invalid, FALSE) = TRUE) AS has_invalid,
                            EXISTS (SELECT 1 FROM periodical_non_ai_checked pnc WHERE pnc.catalog_item_id = ci.id) AS in_pnc,
                            BOOL_OR(pf.file_path IS NOT NULL) AS in_pf,
                            BOOL_OR(pf.status = 'SUCCESS') AS pf_succ
                        FROM catalog_catalogitem ci
                        LEFT JOIN catalog_filelocation fl ON fl.catalog_item_id = ci.id
                        LEFT JOIN processed_files pf ON pf.file_path = fl.file_path
                        WHERE ci.item_type = 'MAGAZINE'
                        GROUP BY ci.id
                    )
                    SELECT
                        CASE WHEN is_vx THEN 'VX' ELSE 'PURE' END AS scope,
                        COUNT(*) AS total_items,
                        COUNT(*) FILTER (WHERE has_cov) AS with_cov,
                        COUNT(*) FILTER (WHERE has_cov OR pf_succ) AS enriched_cnt,
                        COUNT(*) FILTER (WHERE NOT has_cov AND NOT in_pnc AND NOT in_pf AND NOT has_invalid) AS needs_enr_cnt,
                        COUNT(*) FILTER (WHERE NOT has_cov AND (in_pnc OR in_pf OR has_invalid)) AS quar_cnt,
                        COUNT(*) FILTER (WHERE NOT is_org) AS nomatch_cnt,
                        COUNT(*) FILTER (WHERE is_org) AS org_cnt,
                        COUNT(*) FILTER (WHERE has_desc) AS desc_cnt,
                        COUNT(*) FILTER (WHERE has_pub) AS pub_cnt,
                        COUNT(*) FILTER (WHERE has_auth) AS auth_cnt,
                        COUNT(*) FILTER (WHERE has_id) AS id_cnt
                    FROM mag_items
                    WHERE has_file
                    GROUP BY 1
                    """
                )
                _mag_scope_map = {}
                for _mr in _cur.fetchall():
                    _mag_scope_map[_mr[0]] = {
                        'total': int(_mr[1] or 0),
                        'with_cov': int(_mr[2] or 0),
                        'enriched': int(_mr[3] or 0),
                        'needs_enr': int(_mr[4] or 0),
                        'quar': int(_mr[5] or 0),
                        'nomatch': int(_mr[6] or 0),
                        'org': int(_mr[7] or 0),
                        'desc': int(_mr[8] or 0),
                        'pub': int(_mr[9] or 0),
                        'auth': int(_mr[10] or 0),
                        'id': int(_mr[11] or 0),
                    }
                _vx_m = _mag_scope_map.get('VX') or {}
                _pm_m = _mag_scope_map.get('PURE') or {}
                _cat_agg.update({
                    'vx_items': int(_vx_m.get('total') or 0),
                    'vx_with_cover': int(_vx_m.get('with_cov') or 0),
                    'vx_enriched': int(_vx_m.get('enriched') or 0),
                    'vx_needs_enriching': int(_vx_m.get('needs_enr') or 0),
                    'vx_quarantined': int(_vx_m.get('quar') or 0),
                    'vx_no_match': int(_vx_m.get('nomatch') or 0),
                    'vx_with_description': int(_vx_m.get('desc') or 0),
                    'vx_with_publisher': int(_vx_m.get('pub') or 0),
                    'vx_known_author': int(_vx_m.get('auth') or 0),
                    'pure_mags_items': int(_pm_m.get('total') or 0),
                    'pure_mags_with_cover': int(_pm_m.get('with_cov') or 0),
                    'pure_mags_enriched': int(_pm_m.get('enriched') or 0),
                    'pure_mags_needs_enriching': int(_pm_m.get('needs_enr') or 0),
                    'pure_mags_quarantined': int(_pm_m.get('quar') or 0),
                    'pure_mags_no_match': int(_pm_m.get('nomatch') or 0),
                    'pure_mags_organized': int(_pm_m.get('org') or 0),
                    'pure_mags_with_desc': int(_pm_m.get('desc') or 0),
                    'pure_mags_with_id': int(_pm_m.get('id') or 0),
                })

                _cur.execute(
                    """
                    SELECT COUNT(DISTINCT fl.catalog_item_id)
                    FROM processed_files pf
                    JOIN catalog_filelocation fl ON fl.file_path = pf.file_path
                    JOIN catalog_catalogitem ci ON ci.id = fl.catalog_item_id
                    WHERE pf.status = 'PENDING_AI_BATCH'
                      AND ci.item_type = 'BOOK'
                    """
                )
                _pai_row = _cur.fetchone()
                _cat_agg['books_pending_ai_live'] = int((_pai_row or [0])[0] or 0)

            _vx_file_q = (
                Q(library_name__in=['Archive-X', 'NAS Archive-X'])
                | Q(file_path__startswith='/xAdult/')
                | Q(file_path__startswith='/xtoAdult/')
            )
            _per_file_q = (
                (
                    Q(library_name__in=['Periodicals', 'NAS Periodicals'])
                    | Q(file_path__startswith='/periodicals/')
                    | Q(file_path__startswith='/toMags/')
                )
                & ~_vx_file_q
            )
            _aud_file_q = (
                Q(catalog_item__item_type__in=['AUDIBLE', 'AUDIOBOOK'])
                | Q(library_name='Audiobooks')
                | Q(file_path__startswith='/audiobooks/')
                | Q(file_path__startswith='/toAudio/')
            )
            _vid_file_q = Q(library_name='Videos') | Q(file_path__startswith='/videos/')
            _tot_files_agg = FileLocation.objects.aggregate(
                total_files=Count('id'),
                valid_files=Count('id', filter=Q(is_invalid=False, has_drm=False)),
                drm_files=Count('id', filter=Q(has_drm=True)),
                invalid_files=Count('id', filter=Q(is_invalid=True)),
                periodicals_files=Count('id', filter=_per_file_q),
                vx_files=Count('id', filter=_vx_file_q),
                vx_valid_files=Count('id', filter=_vx_file_q & Q(is_invalid=False, has_drm=False)),
                kindle_files=Count('id', filter=Q(catalog_item__item_type='KINDLE')),
                audio_files=Count('id', filter=_aud_file_q),
                video_files=Count('id', filter=_vid_file_q),
            )
            _tf = _tot_files_agg['total_files'] or 0
            _fmt_rows = list(
                FileLocation.objects.values('file_format')
                .annotate(count=Count('id'))
                .order_by('-count')[:8]
            )
            for _r in _fmt_rows:
                _r['file_format'] = _r['file_format'] or 'UNKNOWN'
                _r['pct'] = _pct(_r['count'], _tf)
            _merged_libs = {
                'NAS Books': max(
                    0,
                    _tf
                    - int(_tot_files_agg.get('periodicals_files') or 0)
                    - int(_tot_files_agg.get('vx_files') or 0)
                    - int(_tot_files_agg.get('audio_files') or 0)
                    - int(_tot_files_agg.get('video_files') or 0),
                ),
                'Periodicals': int(_tot_files_agg.get('periodicals_files') or 0),
                'Audiobooks': int(_tot_files_agg.get('audio_files') or 0),
                'Archive-X': int(_tot_files_agg.get('vx_files') or 0),
            }
            _lib_rows = [
                {'library_name': k, 'count': v, 'pct': _pct(v, _tf)}
                for k, v in _merged_libs.items()
                if v > 0
            ]
            _rec_imports = []
            for _it in CatalogItem.objects.prefetch_related('files').order_by('-created_at')[:60]:
                _fl = list(_it.files.all())
                _loc = _fl[0] if _fl else None
                if not _loc:
                    continue
                _ln_val = _loc.library_name or 'NAS Books'
                _fp_val = _loc.file_path or ''
                _it_val = (_it.item_type or 'BOOK').upper()
                if _ln_val in ('Archive-X', 'NAS Archive-X') or is_vx_restricted_path(_fp_val):
                    _disp_type = 'ARCHIVE_X'
                elif _it_val in ('AUDIBLE', 'AUDIOBOOK'):
                    _disp_type = 'AUDIBLE'
                else:
                    _disp_type = _it_val
                _rec_imports.append({
                    'file_name': _loc.file_name,
                    'file_path': _fp_val,
                    'file_format': _loc.file_format,
                    'file_size_mb': round((_loc.file_size or 0) / (1024 * 1024), 2),
                    'library_name': _ln_val,
                    'is_invalid': _loc.is_invalid,
                    'has_drm': _loc.has_drm,
                    'scanned_at': _format_est_timestamp(_loc.scanned_at, include_tz=True) if _loc.scanned_at else '',
                    'title': _it.title or _loc.file_name,
                    'authors': _it.authors or 'Unknown Author',
                    'isbn': _it.isbn or _it.asin or '',
                    'item_type': _it_val,
                    'display_type': _disp_type,
                    'has_cover': bool(_it.cover_thumbnail or _it.cover_image_url),
                })
            _DASHBOARD_HEAVY_CACHE['catalog_summary'] = {
                'generated_epoch': _time.time(),
                'catalog_agg': _cat_agg,
                'file_agg': _tot_files_agg,
                'format_rows': _fmt_rows,
                'library_rows': _lib_rows,
                'recent_imports': _rec_imports,
            }
            _DASHBOARD_HEAVY_CACHE['expires_at'] = _time.monotonic() + 120.0
            if _DASHBOARD_HEAVY_CACHE.get('sqlite_heavy'):
                raw_disk = json.dumps({
                    'catalog_summary': _DASHBOARD_HEAVY_CACHE['catalog_summary'],
                    'sqlite_heavy': _DASHBOARD_HEAVY_CACHE['sqlite_heavy'],
                })
                for _scp in status_cache_paths:
                    try:
                        _tmp_scp = _scp.with_suffix(f'.tmp.{os.getpid()}')
                        _tmp_scp.write_text(raw_disk, encoding='utf-8')
                        os.replace(_tmp_scp, _scp)
                        _DASHBOARD_HEAVY_CACHE['loaded_mtime'] = _scp.stat().st_mtime
                    except Exception:
                        continue
        except Exception:
            pass
        finally:
            _DASHBOARD_HEAVY_CACHE['_cat_refreshing'] = False
            if _lock_fh is not None:
                try:
                    import fcntl as _fcntl
                    _fcntl.flock(_lock_fh.fileno(), _fcntl.LOCK_UN)
                    _lock_fh.close()
                except Exception:
                    pass

    _cur_cat_gen = float(((_DASHBOARD_HEAVY_CACHE.get('catalog_summary') or {}).get('generated_epoch')) or 0.0)
    if _cur_cat_gen > 0.0:
        cat_summary_age_s = max(0.0, _time.time() - _cur_cat_gen)
    has_valid_cat_cache = (
        _DASHBOARD_HEAVY_CACHE['catalog_summary'] is not None
        and 'pure_mags_needs_enriching' in ((_DASHBOARD_HEAVY_CACHE.get('catalog_summary') or {}).get('catalog_agg') or {})
    )
    need_sync_cat = (force_refresh or not has_valid_cat_cache)
    need_bg_cat = (
        not need_sync_cat
        and (
            _cur_cat_gen <= 0.0
            or cat_summary_age_s > 60.0
            or last_mut_ts > _cur_cat_gen
            or now_mono >= _DASHBOARD_HEAVY_CACHE['expires_at']
        )
    )
    if need_sync_cat:
        _compute_and_save_status_heavy_cache()
    elif need_bg_cat and not _DASHBOARD_HEAVY_CACHE.get('_cat_refreshing'):
        _DASHBOARD_HEAVY_CACHE['_cat_refreshing'] = True
        _DASHBOARD_HEAVY_CACHE['expires_at'] = now_mono + 60.0
        import threading
        threading.Thread(target=_compute_and_save_status_heavy_cache, daemon=True).start()

    cached_cat = _DASHBOARD_HEAVY_CACHE['catalog_summary']
    catalog_agg = cached_cat['catalog_agg']
    file_agg = cached_cat['file_agg']
    format_rows = cached_cat['format_rows']
    library_rows = cached_cat['library_rows']
    recent_imports = cached_cat.get('recent_imports') or []
    total_items = catalog_agg['total_items'] or 0
    total_files = file_agg['total_files'] or 0

    # 2. Unified State Database (PostgreSQL BookDB / scanner_state.db)
    pg_enabled = is_postgres_scanner_enabled()

    def _compute_sqlite_heavy_stats():
        _sq = {
            'db_exists': pg_enabled or db_path.exists(),
            'db_path': 'PostgreSQL BookDB (postgres:5432/BookDB)' if pg_enabled else str(db_path),
            'tracked_files_count': 0,
            'last_synced_at': '',
            'metadata_cache_count': 0,
            'total_processed': 0,
            'status_counts': {
                'SUCCESS': 0,
                'NO_ISBN': 0,
                'NOT_FOUND': 0,
                'NEEDS_REVIEW': 0,
                'QUARANTINED': 0,
                'HAS_DRM': 0,
                'FAILED': 0,
                'IGNORED': 0,
            },
            'status_pcts': {
                'SUCCESS': 0.0,
                'NO_ISBN': 0.0,
                'NOT_FOUND': 0.0,
                'NEEDS_REVIEW': 0.0,
                'QUARANTINED': 0.0,
                'HAS_DRM': 0.0,
                'FAILED': 0.0,
                'IGNORED': 0.0,
            },
            'success_rate': 0.0,
            'recent_conversions': [],
            'attention_items': [],
        }
        if pg_enabled or db_path.exists():
            conn = None
            try:
                conn = connect_scanner_db(db_path, timeout=5.0)
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                tables = {
                    r['name']
                    for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if 'file_states' in tables:
                    if pg_enabled:
                        r_est = cur.execute(
                            "SELECT reltuples::bigint AS cnt FROM pg_class WHERE relname = 'file_states'"
                        ).fetchone()
                        est_cnt = int(r_est['cnt'] or 0) if r_est else 0
                        if est_cnt <= 0:
                            r_c = cur.execute("SELECT COUNT(*) AS cnt FROM file_states").fetchone()
                            est_cnt = int(r_c['cnt'] or 0) if r_c else 0
                        _sq['tracked_files_count'] = est_cnt
                        r_sync = cur.execute(
                            "SELECT synced_at FROM file_states WHERE synced_at IS NOT NULL ORDER BY synced_at DESC LIMIT 1"
                        ).fetchone()
                        if r_sync and r_sync['synced_at']:
                            _sq['last_synced_at'] = _format_est_timestamp(r_sync['synced_at'], include_tz=True)
                    else:
                        row = cur.execute(
                            "SELECT COUNT(*) AS cnt, MAX(synced_at) AS last_sync FROM file_states"
                        ).fetchone()
                        if row:
                            _sq['tracked_files_count'] = row['cnt'] or 0
                            _sq['last_synced_at'] = _format_est_timestamp(row['last_sync'], include_tz=True)
                if 'metadata_cache' in tables:
                    if pg_enabled:
                        r_mc = cur.execute(
                            "SELECT reltuples::bigint AS cnt FROM pg_class WHERE relname = 'metadata_cache'"
                        ).fetchone()
                        mc_cnt = int(r_mc['cnt'] or 0) if r_mc else 0
                        if mc_cnt <= 0:
                            row = cur.execute("SELECT COUNT(*) AS cnt FROM metadata_cache").fetchone()
                            mc_cnt = int(row['cnt'] or 0) if row else 0
                        _sq['metadata_cache_count'] = mc_cnt
                    else:
                        row = cur.execute("SELECT COUNT(*) AS cnt FROM metadata_cache").fetchone()
                        if row:
                            _sq['metadata_cache_count'] = row['cnt'] or 0
                if 'processed_files' in tables:
                    for row in cur.execute(
                        "SELECT status, COUNT(*) AS cnt FROM processed_files GROUP BY status"
                    ).fetchall():
                        st = (row['status'] or 'UNKNOWN').upper()
                        if st == 'NOT_FOUND':
                            st = 'NO_ISBN'
                        cnt = row['cnt'] or 0
                        _sq['status_counts'][st] = _sq['status_counts'].get(st, 0) + cnt
                        _sq['total_processed'] += cnt
                    _sq['enriched_files_count'] = _sq['status_counts'].get('SUCCESS', 0)
                    try:
                        from .opds import get_enriched_item_ids_index
                        _enr_idx = get_enriched_item_ids_index()
                        _enr_books_cnt = len(_enr_idx.get('enriched_ids') or [])
                        _rev_total_cnt = len(_enr_idx.get('needs_review_ids') or [])
                        _strict_rev_cnt = len(_enr_idx.get('strict_in_review_ids') or [])
                        _no_isbn_cnt = max(0, _rev_total_cnt - _strict_rev_cnt)
                        if _enr_books_cnt > 0:
                            _sq['status_counts']['SUCCESS'] = _enr_books_cnt
                            _sq['status_counts']['NEEDS_REVIEW'] = _strict_rev_cnt
                            _sq['status_counts']['NO_ISBN'] = _no_isbn_cnt
                            _sq['status_counts']['FAILED'] = 0
                            _sq['total_processed'] = (
                                _enr_books_cnt
                                + _strict_rev_cnt
                                + _no_isbn_cnt
                                + _sq['status_counts'].get('QUARANTINED', 0)
                                + _sq['status_counts'].get('HAS_DRM', 0)
                                + _sq['status_counts'].get('IGNORED', 0)
                            )
                    except Exception:
                        pass
                    _sq['status_counts']['NOT_FOUND'] = _sq['status_counts']['NO_ISBN']
                    tot_proc = _sq['total_processed']
                    for st, cnt in _sq['status_counts'].items():
                        _sq['status_pcts'][st] = _pct(cnt, tot_proc)
                    _sq['success_rate'] = _pct(
                        _sq['status_counts'].get('SUCCESS', 0), tot_proc
                    )
                    recent_rows = cur.execute(
                        """
                        SELECT file_name, file_path, file_ext, status, isbn, title, author,
                               orig_title, orig_author, orig_isbn, match_confidence,
                               error_message, updated_at, file_size,
                               orig_sha256, file_sha256,
                               original_metadata_json, updated_metadata_json
                        FROM processed_files
                        ORDER BY updated_at DESC
                        LIMIT 25
                        """
                    ).fetchall()
                    _sq['recent_conversions'] = _serialize_conversion_rows(recent_rows)
                    attn_rows = cur.execute(
                        """
                        SELECT file_name, file_path, file_ext, status, isbn, title, author,
                               orig_title, orig_author, match_confidence, error_message, updated_at
                        FROM processed_files
                        WHERE status IN ('NEEDS_REVIEW', 'QUARANTINED', 'FAILED', 'HAS_DRM', 'NOT_FOUND')
                        ORDER BY updated_at DESC
                        LIMIT 20
                        """
                    ).fetchall()
                    for r in attn_rows:
                        conf = r['match_confidence']
                        _sq['attention_items'].append({
                            'file_name': r['file_name'] or os.path.basename(r['file_path'] or ''),
                            'file_path': r['file_path'] or '',
                            'file_ext': (r['file_ext'] or '').upper().lstrip('.'),
                            'status': r['status'] or 'UNKNOWN',
                            'isbn': r['isbn'] or '',
                            'title': r['title'] or r['orig_title'] or '',
                            'author': r['author'] or r['orig_author'] or '',
                            'match_confidence': round(float(conf) * 100) if conf is not None else None,
                            'error_message': r['error_message'] or '',
                            'updated_at': _format_est_timestamp(r['updated_at'], include_tz=True),
                        })
                import copy as _copy
                _DASHBOARD_HEAVY_CACHE['sqlite_heavy'] = _copy.deepcopy(_sq)
                _DASHBOARD_HEAVY_CACHE['sqlite_expires_at'] = _time.monotonic() + 60.0
                if _DASHBOARD_HEAVY_CACHE.get('catalog_summary'):
                    raw_disk = json.dumps({
                        'catalog_summary': _DASHBOARD_HEAVY_CACHE['catalog_summary'],
                        'sqlite_heavy': _DASHBOARD_HEAVY_CACHE['sqlite_heavy'],
                    })
                    for _scp in status_cache_paths:
                        try:
                            _tmp_scp = _scp.with_suffix(f'.tmp.{os.getpid()}')
                            _tmp_scp.write_text(raw_disk, encoding='utf-8')
                            os.replace(_tmp_scp, _scp)
                            _DASHBOARD_HEAVY_CACHE['loaded_mtime'] = _scp.stat().st_mtime
                        except Exception:
                            continue
            except Exception as e:
                _sq['error'] = str(e)
            finally:
                if conn is not None:
                    conn.close()
                _DASHBOARD_HEAVY_CACHE['_sq_refreshing'] = False
        return _sq

    import copy as _copy
    if _DASHBOARD_HEAVY_CACHE.get('sqlite_heavy') is not None:
        sqlite_stats = _copy.deepcopy(_DASHBOARD_HEAVY_CACHE['sqlite_heavy'])
        if now_mono >= _DASHBOARD_HEAVY_CACHE.get('sqlite_expires_at', 0.0) and not _DASHBOARD_HEAVY_CACHE.get('_sq_refreshing'):
            _DASHBOARD_HEAVY_CACHE['_sq_refreshing'] = True
            _DASHBOARD_HEAVY_CACHE['sqlite_expires_at'] = now_mono + 60.0
            import threading
            threading.Thread(target=_compute_sqlite_heavy_stats, daemon=True).start()
    else:
        sqlite_stats = _compute_sqlite_heavy_stats()

    # Always overlay live in-memory book counts from `get_enriched_item_ids_index()` so
    # Status Dashboard (`Enriched`, `Review`, `No ISBN`) and Catalog Sidebar match 100% in real time.
    try:
        from .opds import get_enriched_item_ids_index
        _live_idx = get_enriched_item_ids_index()
        _live_enr = len(_live_idx.get('enriched_ids') or [])
        _live_rev_all = len(_live_idx.get('needs_review_ids') or [])
        _live_strict_rev = len(_live_idx.get('strict_in_review_ids') or [])
        _live_no_isbn = max(0, _live_rev_all - _live_strict_rev)
        if _live_enr > 0:
            if not sqlite_stats.get('enriched_files_count'):
                sqlite_stats['enriched_files_count'] = sqlite_stats['status_counts'].get('SUCCESS', _live_enr)
            sqlite_stats['status_counts']['SUCCESS'] = _live_enr
            sqlite_stats['status_counts']['NEEDS_REVIEW'] = _live_strict_rev
            sqlite_stats['status_counts']['NO_ISBN'] = _live_no_isbn
            sqlite_stats['status_counts']['NOT_FOUND'] = _live_no_isbn
            sqlite_stats['status_counts']['FAILED'] = 0
            sqlite_stats['total_processed'] = (
                _live_enr
                + _live_strict_rev
                + _live_no_isbn
                + sqlite_stats['status_counts'].get('QUARANTINED', 0)
                + sqlite_stats['status_counts'].get('HAS_DRM', 0)
                + sqlite_stats['status_counts'].get('IGNORED', 0)
            )
            _tp = sqlite_stats['total_processed']
            for _st_k, _cnt_v in sqlite_stats['status_counts'].items():
                sqlite_stats['status_pcts'][_st_k] = _pct(_cnt_v, _tp)
            sqlite_stats['success_rate'] = _pct(_live_enr, _tp)
    except Exception:
        pass

    # 3. Scanner Live Activity & Log Tail (sanitized for locked sessions)
    scanner_raw_lines = _tail_log_file(scanner_log_path, max_lines=40 if vx_unlocked else 200)
    epubmeta_raw_lines = _tail_log_file(epubmeta_log_path, max_lines=30 if vx_unlocked else 100)
    scanner_lines, scanner_in_vx_block = _filter_vx_log_lines(scanner_raw_lines, vx_unlocked)
    scanner_lines = scanner_lines[-40:]
    epubmeta_lines, _ = _filter_vx_log_lines(epubmeta_raw_lines, vx_unlocked)
    epubmeta_lines = epubmeta_lines[-30:]

    lock_exists = (
        (scanner_dir / 'logs' / 'nas_scanner.lock').exists()
        or (scanner_dir / 'nas_scanner.lock').exists()
        or (scanner_dir / 'scanner.lock').exists()
    )
    loop_lock_exists = (
        (scanner_dir / 'logs' / 'nas_scanner_loop.lock').exists()
        or (scanner_dir / 'nas_scanner_loop.lock').exists()
    )

    # Read configured scan interval from config.json (default 4.0 hours)
    scan_interval_hours = 4.0
    config_file = scanner_dir / 'config.json'
    if config_file.exists():
        try:
            with open(config_file, 'r', encoding='utf-8') as cf:
                cfg_data = json.load(cf)
                if cfg_data.get('scan_interval_hours'):
                    scan_interval_hours = float(cfg_data['scan_interval_hours'])
        except Exception:
            pass

    log_mtime_str = ''
    log_dt = None
    now_dt = datetime.now(tz=_EST_TZ)
    seconds_since_log = None
    latest_mtime = None
    for _lp in (scanner_log_path, epubmeta_log_path):
        if _lp.exists():
            try:
                _mt = _lp.stat().st_mtime
                if latest_mtime is None or _mt > latest_mtime:
                    latest_mtime = _mt
            except Exception:
                pass
    if latest_mtime is not None:
        try:
            log_dt = datetime.fromtimestamp(latest_mtime, tz=_EST_TZ)
            seconds_since_log = max(0, int((now_dt - log_dt).total_seconds()))
            log_mtime_str = log_dt.strftime('%Y-%m-%d %H:%M:%S %Z')
        except Exception:
            pass

    # If a lockfile exists on disk but neither scanner.log nor epubmeta.log has been modified in >30 minutes,
    # the scanner process died or wedged — clear the stale lockfile so automatic self-healing can recover.
    stale_lock = bool(lock_exists and seconds_since_log is not None and seconds_since_log > 1800)
    if stale_lock:
        lock_exists = False
        loop_lock_exists = False
        for _stale_p in (
            scanner_dir / 'logs' / 'nas_scanner.lock',
            scanner_dir / 'nas_scanner.lock',
            scanner_dir / 'scanner.lock',
            scanner_dir / 'logs' / 'nas_scanner_loop.lock',
            scanner_dir / 'nas_scanner_loop.lock',
        ):
            try:
                if _stale_p.exists():
                    _stale_p.unlink()
            except Exception:
                pass

    current_activity = 'Idle — Waiting for next scan cycle'
    current_library = ''
    is_scanning = False
    is_sleeping = False

    if scanner_raw_lines:
        raw_last_line = scanner_raw_lines[-1]
        for line in reversed(scanner_raw_lines[-10:]):
            m_int = re.search(r'\((?:Interval:\s*|every\s*)([\d.]+)\s*h', line, re.IGNORECASE)
            if m_int:
                try:
                    scan_interval_hours = float(m_int.group(1))
                except Exception:
                    pass
                break

        if any(k in raw_last_line for k in ('Sleeping', 'All scans finished', 'Next scan in')):
            is_scanning = False
            is_sleeping = True
            current_activity = (
                raw_last_line
                if (vx_unlocked or not _VX_LOG_MENTION_RE.search(raw_last_line))
                else 'All scans finished — waiting for next scheduled scan'
            )
        elif (lock_exists and not stale_lock) or (seconds_since_log is not None and seconds_since_log < 600):
            is_scanning = True
            if not vx_unlocked and (scanner_in_vx_block or _VX_LOG_MENTION_RE.search(raw_last_line)):
                current_activity = 'Scanner active — running background library sync...'
            elif scanner_lines:
                meaningful_line = scanner_lines[-1]
                for cand_line in reversed(scanner_lines):
                    if cand_line.strip() and 'Error generating thumbnail:' not in cand_line:
                        meaningful_line = cand_line
                        break
                current_activity = meaningful_line
            else:
                current_activity = 'Scanner active — running background library sync...'

        for line in reversed(scanner_lines):
            if 'Scanning library:' in line:
                cand_lib = line.split('Scanning library:', 1)[1].strip()
                if vx_unlocked or not _VX_LOG_MENTION_RE.search(cand_lib):
                    current_library = cand_lib
                    break
            if 'Scanning:' in line:
                cand_lib = line.split('Scanning:', 1)[1].strip()
                if vx_unlocked or not _VX_LOG_MENTION_RE.search(cand_lib):
                    current_library = cand_lib
                    break

    # Resolve start timestamp of the latest scan cycle (start-to-start 4h scheduling)
    cycle_start_dt = None
    next_scan_dt = None
    schedule_file = scanner_dir / 'logs' / 'scan_schedule.json'
    if schedule_file.exists():
        try:
            sched_data = json.loads(schedule_file.read_text(encoding='utf-8')) or {}
            if sched_data.get('interval_hours'):
                scan_interval_hours = float(sched_data['interval_hours'])
            if sched_data.get('cycle_started_at'):
                cycle_start_dt = datetime.fromisoformat(sched_data['cycle_started_at']).astimezone(_EST_TZ)
            if sched_data.get('next_scan_at'):
                next_scan_dt = datetime.fromisoformat(sched_data['next_scan_at']).astimezone(_EST_TZ)
        except Exception:
            pass

    # Also verify against the latest "Starting sync_files.py at YYYY-MM-DD HH:MM:SS" in scanner.log
    if scanner_log_path.exists():
        try:
            with open(scanner_log_path, 'rb') as lf:
                lf.seek(0, os.SEEK_END)
                fsize = lf.tell()
                read_bytes = min(fsize, 512 * 1024)
                lf.seek(max(0, fsize - read_bytes))
                tail_chunk = lf.read().decode('utf-8', errors='replace')
            m_starts = list(
                re.finditer(
                    r'Starting sync_files\.py at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\s+(EST|EDT|UTC))?',
                    tail_chunk,
                )
            )
            if m_starts:
                raw_ts_s = m_starts[-1].group(1)
                raw_tz_s = (m_starts[-1].group(2) or '').upper()
                naive_dt = datetime.strptime(raw_ts_s, '%Y-%m-%d %H:%M:%S')
                if raw_tz_s in ('EST', 'EDT'):
                    parsed_start = naive_dt.replace(tzinfo=_EST_TZ)
                else:
                    parsed_start = naive_dt.replace(tzinfo=timezone.utc).astimezone(_EST_TZ)
                if cycle_start_dt is None or parsed_start > cycle_start_dt:
                    cycle_start_dt = parsed_start
                    next_scan_dt = cycle_start_dt + timedelta(hours=scan_interval_hours)
        except Exception:
            pass

    if next_scan_dt is None and cycle_start_dt is not None:
        next_scan_dt = cycle_start_dt + timedelta(hours=scan_interval_hours)
    elif next_scan_dt is None and log_dt is not None:
        next_scan_dt = log_dt + timedelta(hours=scan_interval_hours)

    # Compute Next Scan timestamp & countdown (measured start-to-start; deferred if overlapping)
    next_scan_at = ''
    next_scan_iso = ''
    next_scan_in_seconds = None
    next_scan_countdown = ''

    if is_scanning:
        if next_scan_dt is not None:
            rem_sec = int((next_scan_dt - now_dt).total_seconds())
            if rem_sec > 0:
                next_scan_at = next_scan_dt.strftime('%Y-%m-%d %H:%M:%S %Z')
                next_scan_iso = next_scan_dt.isoformat()
                next_scan_in_seconds = rem_sec
                hrs, rem = divmod(rem_sec, 3600)
                mins, secs = divmod(rem, 60)
                cd_str = f'in {hrs}h {mins}m {secs}s' if hrs > 0 else (f'in {mins}m {secs}s' if mins > 0 else f'in {secs}s')
                next_scan_countdown = f'Scanning now — next {cd_str}'
            else:
                next_scan_at = 'Deferred (overlap)'
                next_scan_iso = ''
                next_scan_in_seconds = 0
                next_scan_countdown = 'Scanning now — next scan deferred until current finishes'
        else:
            next_scan_at = f'Every {scan_interval_hours:g}h (from start)'
            next_scan_countdown = 'Scanning now'
    elif next_scan_dt is not None:
        next_scan_at = next_scan_dt.strftime('%Y-%m-%d %H:%M:%S %Z')
        next_scan_iso = next_scan_dt.isoformat()
        rem_sec = int((next_scan_dt - now_dt).total_seconds())
        next_scan_in_seconds = max(0, rem_sec)
        if rem_sec <= 0:
            next_scan_countdown = 'Due now (starting momentarily)'
        else:
            hrs, rem = divmod(rem_sec, 3600)
            mins, secs = divmod(rem, 60)
            if hrs > 0:
                next_scan_countdown = f'in {hrs}h {mins}m {secs}s'
            elif mins > 0:
                next_scan_countdown = f'in {mins}m {secs}s'
            else:
                next_scan_countdown = f'in {secs}s'
        if is_sleeping:
            current_activity = f'All scans finished — Next scan {next_scan_countdown} (every {scan_interval_hours:g}h from start)'

    max_standby_age = int(scan_interval_hours * 3600 + 1800)
    daemon_active = (
        loop_lock_exists
        or lock_exists
        or is_sleeping
        or (seconds_since_log is not None and seconds_since_log < max_standby_age)
    )

    # Automatic self-healing & start-to-start enforcement: if next_scan_dt has arrived and no scan is currently running, trigger immediately
    is_overdue = (
        (next_scan_dt is not None and (now_dt - next_scan_dt).total_seconds() > 30)
        or (seconds_since_log is not None and seconds_since_log > int(scan_interval_hours * 3600 + 180))
    )
    if not is_scanning and is_overdue:
        launch_res = _ensure_scanner_daemon_or_trigger(scanner_dir, force_trigger=True)
        if launch_res.get('ok') and launch_res.get('mode') in ('spawned_daemon', 'woke_sleeping_loop', 'queued_trigger'):
            _raw_launch_lines = _tail_log_file(scanner_log_path, max_lines=40 if vx_unlocked else 160)
            scanner_lines, _ = _filter_vx_log_lines(_raw_launch_lines, vx_unlocked)
            scanner_lines = scanner_lines[-40:]
            lock_exists = (scanner_dir / 'nas_scanner.lock').exists() or (scanner_dir / 'scanner.lock').exists()
            loop_lock_exists = (scanner_dir / 'nas_scanner_loop.lock').exists()
            is_scanning = True
            is_sleeping = False
            daemon_active = True
            cycle_start_dt = now_dt
            current_activity = scanner_lines[-1] if scanner_lines else 'Starting MyLibrary Scanner Loop...'
            new_next_dt = now_dt + timedelta(hours=scan_interval_hours)
            next_scan_at = new_next_dt.strftime('%Y-%m-%d %H:%M:%S %Z')
            next_scan_iso = new_next_dt.isoformat()
            next_scan_in_seconds = int(scan_interval_hours * 3600)
            next_scan_countdown = 'Scanning now'
            if scanner_log_path.exists():
                try:
                    mtime = scanner_log_path.stat().st_mtime
                    log_dt = datetime.fromtimestamp(mtime, tz=_EST_TZ)
                    seconds_since_log = max(0, int((now_dt - log_dt).total_seconds()))
                    log_mtime_str = log_dt.strftime('%Y-%m-%d %H:%M:%S %Z')
                except Exception:
                    pass

    # 4. Remaining to Catalog & Remaining to Enrich Queue Metrics (unified with Catalog Sidebar)
    vx_items_cnt = int(catalog_agg.get('vx_items') or 0)
    vx_files_cnt = int(file_agg.get('vx_files') or 0)
    vx_valid_files_cnt = int(file_agg.get('vx_valid_files') or vx_files_cnt)
    periodicals_files_cnt = int(file_agg.get('periodicals_files') or 0)
    audio_files_cnt_raw = int(file_agg.get('audio_files') or 0)
    video_files_cnt_raw = int(file_agg.get('video_files') or 0)
    raw_total_items = int(catalog_agg.get('total_items') or 0)
    raw_total_files = int(file_agg.get('total_files') or 0)
    raw_mags_items = int(catalog_agg.get('magazines_count') or 0)
    pure_mags_items = int(catalog_agg['pure_mags_items']) if 'pure_mags_items' in catalog_agg else max(0, raw_mags_items - vx_items_cnt)
    books_files_cnt = max(0, raw_total_files - periodicals_files_cnt - vx_files_cnt - audio_files_cnt_raw - video_files_cnt_raw)

    def _norm_recent_import(r: dict) -> dict:
        out_r = dict(r)
        if not out_r.get('display_type'):
            _ln_c = str(out_r.get('library_name') or '')
            _fp_c = str(out_r.get('file_path') or '')
            _it_c = str(out_r.get('item_type') or 'BOOK').upper()
            if _ln_c in ('Archive-X', 'NAS Archive-X') or is_vx_restricted_path(_fp_c):
                out_r['display_type'] = 'ARCHIVE_X'
            elif _it_c in ('AUDIBLE', 'AUDIOBOOK'):
                out_r['display_type'] = 'AUDIBLE'
            else:
                out_r['display_type'] = _it_c
        return out_r

    if vx_unlocked:
        eff_total_items = raw_total_items
        eff_total_files = raw_total_files
        eff_valid_files = int(file_agg.get('valid_files') or 0)
        eff_with_cover = int(catalog_agg.get('with_cover') or 0)
        eff_with_desc = int(catalog_agg.get('with_description') or 0)
        eff_with_pub = int(catalog_agg.get('with_publisher') or 0)
        eff_known_author = int(catalog_agg.get('known_author') or 0)
        eff_libraries = [dict(r) for r in library_rows]
        eff_recent_imports = [_norm_recent_import(r) for r in list(recent_imports)[:40]]
    else:
        eff_total_items = max(0, raw_total_items - vx_items_cnt)
        eff_total_files = max(0, raw_total_files - vx_files_cnt)
        eff_valid_files = max(0, int(file_agg.get('valid_files') or 0) - vx_valid_files_cnt)
        eff_with_cover = max(0, int(catalog_agg.get('with_cover') or 0) - int(catalog_agg.get('vx_with_cover') or 0))
        eff_with_desc = max(0, int(catalog_agg.get('with_description') or 0) - int(catalog_agg.get('vx_with_description') or 0))
        eff_with_pub = max(0, int(catalog_agg.get('with_publisher') or 0) - int(catalog_agg.get('vx_with_publisher') or 0))
        eff_known_author = max(0, int(catalog_agg.get('known_author') or 0) - int(catalog_agg.get('vx_known_author') or 0))
        eff_libraries = [
            {'library_name': r['library_name'], 'count': r['count'], 'pct': _pct(r['count'], eff_total_files)}
            for r in library_rows
            if r.get('library_name') not in ('Archive-X', 'NAS Archive-X')
        ]
        eff_recent_imports = [
            _norm_recent_import(r)
            for r in recent_imports
            if r.get('library_name') not in ('Archive-X', 'NAS Archive-X')
            and r.get('display_type') != 'ARCHIVE_X'
            and not is_vx_restricted_path(str(r.get('file_path') or ''))
        ][:40]

    est_epubs = next(
        (r['count'] for r in format_rows if (r.get('file_format') or '').upper() == 'EPUB'),
        eff_total_files,
    )
    cyc_metrics = _get_scanner_cycle_metrics(
        fallback_total_files=est_epubs,
        fallback_complete_bookdb=catalog_agg['complete_metadata'] or 0,
        fallback_total_processed=sqlite_stats['total_processed'],
        is_scanning=is_scanning,
    )
    remaining_to_catalog = cyc_metrics['remaining_to_catalog']
    catalog_sync_chunk_info = cyc_metrics['catalog_sync_chunk_info']
    raw_tracked_all = int(sqlite_stats.get('tracked_files_count') or 0)
    if raw_tracked_all >= books_files_cnt + periodicals_files_cnt:
        # `file_states` in PostgreSQL BookDB already tracks `/books`, `/periodicals`, and `/xAdult` together
        raw_tracked_books = max(books_files_cnt, raw_tracked_all - periodicals_files_cnt - vx_files_cnt)
    else:
        raw_tracked_books = raw_tracked_all
    eff_tracked_total = raw_tracked_books + periodicals_files_cnt + (vx_files_cnt if vx_unlocked else 0)
    discovered_files_total = max(
        eff_tracked_total,
        eff_total_files,
    )
    unr_summary = _get_cached_unenriched_summary(allow_sync=False)
    unr_totals = (unr_summary or {}).get('totals') or {}
    unr_reconcil = (unr_summary or {}).get('reconciliation') or {}

    if unr_totals and int(unr_totals.get('total') or 0) >= 0:
        remaining_to_enrich = int(unr_totals.get('total') or 0)
        remaining_epubs_to_enrich = int(unr_totals.get('epub') or 0)
    else:
        remaining_to_enrich = cyc_metrics['remaining_to_enrich']
        remaining_epubs_to_enrich = 0

    if unr_reconcil and int(unr_reconcil.get('pre_complete_books') or 0) > 0:
        skipped_complete_bookdb = int(unr_reconcil.get('pre_complete_books') or 0)
    else:
        skipped_complete_bookdb = cyc_metrics['skipped_complete_bookdb']

    cycle_inspected = cyc_metrics['cycle_inspected']
    cycle_net_used = cyc_metrics['cycle_net_used']
    cycle_net_cap = cyc_metrics['cycle_net_cap']

    cycle_net_remaining = max(0, cycle_net_cap - cycle_net_used)
    enrich_total_scope = remaining_to_enrich + sqlite_stats['total_processed']
    enrich_progress_pct = _pct(sqlite_stats['total_processed'], enrich_total_scope) if enrich_total_scope > 0 else 0.0

    # Compute live scan cycle counts (# Added/Synced, # Enriched, # In Review, # No Match, # Skipped, # Failed)
    cycle_start_eff = cycle_start_dt or (now_dt - timedelta(hours=scan_interval_hours))
    cycle_start_utc_str = cycle_start_eff.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    cycle_start_space_str = cycle_start_utc_str.replace('T', ' ')
    _cyc_db_cache = _DASHBOARD_HEAVY_CACHE.get('cycle_db_counts')

    def _refresh_cycle_db_counts() -> dict:
        _c_added_db = 0
        _c_enr_db = 0
        _c_rev_db = 0
        _c_nomatch_db = 0
        _c_fail_db = 0
        _c_pnc_mag_checked = 0
        _c_pnc_mag_enr = 0
        _c_pnc_vx_checked = 0
        _c_pnc_vx_enr = 0
        try:
            _c_added_db = FileLocation.objects.filter(scanned_at__gte=cycle_start_eff).count()
        except Exception:
            pass
        try:
            _c_conn = connect_scanner_db(db_path, timeout=3.0)
            _c_conn.row_factory = sqlite3.Row
            _c_cur = _c_conn.cursor()
            for _cr in _c_cur.execute(
                "SELECT status, COUNT(*) AS cnt FROM processed_files "
                "WHERE REPLACE(COALESCE(updated_at, ''), ' ', 'T') >= ? "
                "GROUP BY status",
                (cycle_start_utc_str,),
            ).fetchall():
                _cst = (_cr['status'] or '').upper()
                _ccnt = int(_cr['cnt'] or 0)
                if _cst == 'SUCCESS':
                    _c_enr_db += _ccnt
                elif _cst == 'NEEDS_REVIEW':
                    _c_rev_db += _ccnt
                elif _cst in ('NO_ISBN', 'NOT_FOUND'):
                    _c_nomatch_db += _ccnt
                elif _cst in ('QUARANTINED', 'HAS_DRM', 'FAILED'):
                    _c_fail_db += _ccnt
            _c_conn.close()
        except Exception:
            pass
        try:
            from django.db import connection as _dj_c_conn
            with _dj_c_conn.cursor() as _pcur:
                _pcur.execute(
                    """
                    SELECT
                        CASE
                            WHEN EXISTS (
                                SELECT 1 FROM catalog_filelocation fl
                                WHERE fl.catalog_item_id = pnc.catalog_item_id
                                  AND (fl.library_name IN ('Archive-X', 'NAS Archive-X') OR left(COALESCE(fl.file_path, ''), 8) = '/xAdult/')
                            ) THEN 'VX'
                            ELSE 'MAG'
                        END AS scope,
                        COUNT(*) AS checked_cnt,
                        COUNT(*) FILTER (WHERE pnc.cover_added OR pnc.toc_entries_added > 0 OR pnc.metadata_updated) AS enr_cnt
                    FROM periodical_non_ai_checked pnc
                    WHERE pnc.checked_at >= %s
                    GROUP BY 1
                    """,
                    [cycle_start_eff],
                )
                for _sc, _chk_c, _enr_c in _pcur.fetchall():
                    if _sc == 'VX':
                        _c_pnc_vx_checked = int(_chk_c or 0)
                        _c_pnc_vx_enr = int(_enr_c or 0)
                    else:
                        _c_pnc_mag_checked = int(_chk_c or 0)
                        _c_pnc_mag_enr = int(_enr_c or 0)
        except Exception:
            pass
        res_c = {
            'since': cycle_start_utc_str,
            'added_db': _c_added_db,
            'enriched_db': _c_enr_db,
            'in_review_db': _c_rev_db,
            'no_match_db': _c_nomatch_db,
            'failed_db': _c_fail_db,
            'pnc_mag_checked': _c_pnc_mag_checked,
            'pnc_mag_enr': _c_pnc_mag_enr,
            'pnc_vx_checked': _c_pnc_vx_checked,
            'pnc_vx_enr': _c_pnc_vx_enr,
        }
        _DASHBOARD_HEAVY_CACHE['cycle_db_counts'] = res_c
        _DASHBOARD_HEAVY_CACHE['cycle_db_expires_at'] = _time.monotonic() + 20.0
        _DASHBOARD_HEAVY_CACHE['_cyc_db_refreshing'] = False
        return res_c

    if not isinstance(_cyc_db_cache, dict) or 'pnc_mag_enr' not in _cyc_db_cache:
        _cyc_db_cache = _refresh_cycle_db_counts()
    elif now_mono >= _DASHBOARD_HEAVY_CACHE.get('cycle_db_expires_at', 0.0) or _cyc_db_cache.get('since') != cycle_start_utc_str:
        if not _DASHBOARD_HEAVY_CACHE.get('_cyc_db_refreshing'):
            _DASHBOARD_HEAVY_CACHE['_cyc_db_refreshing'] = True
            _DASHBOARD_HEAVY_CACHE['cycle_db_expires_at'] = now_mono + 20.0
            import threading as _cyc_thr
            _cyc_thr.Thread(target=_refresh_cycle_db_counts, daemon=True).start()

    _pnc_chk_eff = int(_cyc_db_cache.get('pnc_mag_checked') or 0) + (int(_cyc_db_cache.get('pnc_vx_checked') or 0) if vx_unlocked else 0)
    _pnc_enr_eff = int(_cyc_db_cache.get('pnc_mag_enr') or 0) + (int(_cyc_db_cache.get('pnc_vx_enr') or 0) if vx_unlocked else 0)
    _tot_db_proc = (
        int(_cyc_db_cache.get('enriched_db') or 0)
        + _pnc_chk_eff
        + int(_cyc_db_cache.get('in_review_db') or 0)
        + int(_cyc_db_cache.get('no_match_db') or 0)
        + int(_cyc_db_cache.get('failed_db') or 0)
    )
    cycle_counts = {
        'cycle_started_at': cycle_start_eff.strftime('%H:%M:%S %Z') if cycle_start_dt else 'Current Window',
        'dirs_walked': int(cyc_metrics.get('dirs_walked') or 0),
        'new_changed': int(cyc_metrics.get('new_changed_in_walk') or 0),
        'added_synced': max(int(cyc_metrics.get('cycle_synced_log') or 0), int(_cyc_db_cache.get('added_db') or 0)),
        'inspected': max(int(cycle_inspected or 0) + _pnc_chk_eff, _tot_db_proc),
        'enriched': int(_cyc_db_cache.get('enriched_db') or 0) + _pnc_enr_eff,
        'in_review': int(_cyc_db_cache.get('in_review_db') or 0),
        'no_match': int(_cyc_db_cache.get('no_match_db') or 0),
        'skipped': int(cyc_metrics.get('cycle_skipped_log') or 0),
        'failed': max(int(cyc_metrics.get('cycle_failed_log') or 0), int(_cyc_db_cache.get('failed_db') or 0)),
        'net_used': int(cycle_net_used or 0),
        'net_cap': int(cycle_net_cap or 4000),
    }

    sqlite_stats['tracked_books_count'] = raw_tracked_books
    sqlite_stats['tracked_mags_count'] = periodicals_files_cnt
    if vx_unlocked:
        sqlite_stats['tracked_archive_x_count'] = vx_files_cnt
    else:
        sqlite_stats.pop('tracked_archive_x_count', None)
    sqlite_stats['tracked_files_count'] = eff_tracked_total
    sqlite_stats['remaining_to_catalog'] = remaining_to_catalog
    sqlite_stats['catalog_sync_chunk_info'] = catalog_sync_chunk_info
    sqlite_stats['discovered_files_total'] = discovered_files_total
    sqlite_stats['remaining_to_enrich'] = remaining_to_enrich
    sqlite_stats['remaining_epubs_to_enrich'] = remaining_epubs_to_enrich
    sqlite_stats['skipped_complete_bookdb'] = skipped_complete_bookdb
    live_pending_ai_books = max(
        int(catalog_agg.get('books_pending_ai_live') or 0),
        int(unr_reconcil.get('pending_ai_books') or 0),
    )
    sqlite_stats['pending_ai_batch_count'] = live_pending_ai_books or int(sqlite_stats.get('status_counts', {}).get('PENDING_AI_BATCH') or 0)
    sqlite_stats['cycle_inspected'] = cycle_inspected
    sqlite_stats['cycle_net_used'] = cycle_net_used
    sqlite_stats['cycle_net_cap'] = cycle_net_cap
    sqlite_stats['cycle_net_remaining'] = cycle_net_remaining
    sqlite_stats['enrich_progress_pct'] = enrich_progress_pct

    if not vx_unlocked:
        sqlite_stats['recent_conversions'] = [
            rc for rc in (sqlite_stats.get('recent_conversions') or [])
            if not is_vx_restricted_path(str(rc.get('file_path') or ''))
        ]
        sqlite_stats['attention_items'] = [
            ai for ai in (sqlite_stats.get('attention_items') or [])
            if not is_vx_restricted_path(str(ai.get('file_path') or ''))
        ]

    if sqlite_stats.get('last_synced_at'):
        sqlite_stats['last_synced_at'] = _format_est_timestamp(sqlite_stats['last_synced_at'], include_tz=True)
    for _rc in sqlite_stats.get('recent_conversions') or []:
        if _rc.get('updated_at'):
            _rc['updated_at'] = _format_est_timestamp(_rc['updated_at'], include_tz=True)
    for _ai in sqlite_stats.get('attention_items') or []:
        if _ai.get('updated_at'):
            _ai['updated_at'] = _format_est_timestamp(_ai['updated_at'], include_tz=True)
    for _ri in eff_recent_imports:
        if _ri.get('scanned_at'):
            _ri['scanned_at'] = _format_est_timestamp(_ri['scanned_at'], include_tz=True)

    # 5. Enrichment Breakdown by Catalog Type (Books, Periodicals, Archive-X, Kindle, Audible/Audiobooks)
    try:
        from .opds import get_enriched_item_ids_index as _get_live_enr_idx
        _live_enr_idx = _get_live_enr_idx() or {}
    except Exception:
        _live_enr_idx = {}

    books_items_cnt = int(catalog_agg.get('books_count') or unr_reconcil.get('total_books') or 0)
    books_epubmeta_cnt = int(
        len(_live_enr_idx.get('enriched_ids') or ())
        or unr_reconcil.get('epubmeta_enriched_books')
        or sqlite_stats.get('status_counts', {}).get('SUCCESS')
        or 0
    )
    books_complete_cnt = int(catalog_agg.get('books_complete') or catalog_agg.get('complete_metadata') or 0)
    books_pre_complete_cnt = int(
        unr_reconcil['pre_complete_books']
        if 'pre_complete_books' in unr_reconcil
        else max(0, books_complete_cnt - books_epubmeta_cnt)
    )
    books_pending_ai_cnt = live_pending_ai_books
    books_enr_cnt = min(
        books_items_cnt,
        int(unr_reconcil.get('verified_complete_books') or (books_epubmeta_cnt + books_pre_complete_cnt) or books_epubmeta_cnt),
    )
    books_enr_files_cnt = int(sqlite_stats.get('enriched_files_count') or books_epubmeta_cnt)
    if not books_complete_cnt:
        books_complete_cnt = books_enr_cnt
    books_cover_cnt = int(catalog_agg.get('books_with_cover') or 0)
    books_id_cnt = int(catalog_agg.get('books_with_id') or catalog_agg.get('with_isbn') or 0)
    books_desc_cnt = int(catalog_agg.get('books_with_desc') or 0)
    # Match DashboardView.get_queryset() In Review / No Match 1-for-1 so clicking never shows 0 items
    books_review_cnt = len(_live_enr_idx.get('strict_in_review_ids') or ())
    books_no_isbn_cnt = len(_live_enr_idx.get('no_match_ids') or ())
    books_quar_drm_cnt = (
        int(sqlite_stats.get('status_counts', {}).get('QUARANTINED') or 0)
        + int(sqlite_stats.get('status_counts', {}).get('HAS_DRM') or 0)
    )

    vx_cov_cnt = int(catalog_agg.get('vx_with_cover') or 0)
    vx_enr_cnt = int(catalog_agg.get('vx_enriched') if 'vx_enriched' in catalog_agg else vx_cov_cnt)
    vx_dsc_cnt = int(catalog_agg.get('vx_with_description') or 0)
    vx_rem_cnt = int(catalog_agg['vx_needs_enriching']) if 'vx_needs_enriching' in catalog_agg else max(0, vx_items_cnt - vx_cov_cnt)
    vx_nomatch_cnt = int(catalog_agg.get('vx_no_match') or 0)
    vx_quar_cnt = int(catalog_agg.get('vx_quarantined') or 0)

    pure_mags_cover = int(catalog_agg['pure_mags_with_cover']) if 'pure_mags_with_cover' in catalog_agg else max(0, int(catalog_agg.get('mags_with_cover') or 0) - vx_cov_cnt)
    pure_mags_enr = int(catalog_agg['pure_mags_enriched']) if 'pure_mags_enriched' in catalog_agg else pure_mags_cover
    pure_mags_desc = int(catalog_agg['pure_mags_with_desc']) if 'pure_mags_with_desc' in catalog_agg else max(0, int(catalog_agg.get('mags_with_desc') or 0) - vx_dsc_cnt)
    pure_mags_org = int(catalog_agg['pure_mags_organized']) if 'pure_mags_organized' in catalog_agg else max(0, int(catalog_agg.get('mags_organized') or pure_mags_desc) - vx_items_cnt)
    pure_mags_id = int(catalog_agg['pure_mags_with_id']) if 'pure_mags_with_id' in catalog_agg else int(catalog_agg.get('mags_with_id') or 0)
    pure_mags_rem = int(catalog_agg['pure_mags_needs_enriching']) if 'pure_mags_needs_enriching' in catalog_agg else max(0, pure_mags_items - pure_mags_cover)
    pure_mags_nomatch = int(catalog_agg['pure_mags_no_match']) if 'pure_mags_no_match' in catalog_agg else max(0, pure_mags_items - pure_mags_org)
    pure_mags_quar = int(catalog_agg.get('pure_mags_quarantined') or 0)

    kindle_items_cnt = int(catalog_agg.get('kindle_count') or 0)
    kindle_files_cnt = int(file_agg.get('kindle_files') or 0)
    kindle_cover_cnt = int(catalog_agg.get('kindle_with_cover') if 'kindle_with_cover' in catalog_agg else kindle_items_cnt)
    kindle_id_cnt = int(catalog_agg.get('kindle_with_id') if 'kindle_with_id' in catalog_agg else kindle_items_cnt)
    kindle_desc_cnt = int(catalog_agg.get('kindle_with_desc') or 0)
    kindle_rem_cnt = max(0, kindle_items_cnt - kindle_cover_cnt)

    audio_items_cnt = int(catalog_agg.get('audible_count') or 0) + int(catalog_agg.get('audiobook_count') or 0)
    audio_files_cnt = int(file_agg.get('audio_files') or 0)
    audio_cover_cnt = int(catalog_agg.get('audio_with_cover') if 'audio_with_cover' in catalog_agg else audio_items_cnt)
    audio_id_cnt = int(catalog_agg.get('audio_with_id') if 'audio_with_id' in catalog_agg else audio_items_cnt)
    audio_desc_cnt = int(catalog_agg.get('audio_with_desc') or 0)
    audio_enr_cnt = int(catalog_agg.get('audio_enriched') if 'audio_enriched' in catalog_agg else min(audio_cover_cnt, audio_desc_cnt))
    audio_rem_cnt = int(catalog_agg['audio_needs_enriching']) if 'audio_needs_enriching' in catalog_agg else max(0, audio_items_cnt - audio_enr_cnt)

    # 6. Table of Contents (catalog_periodical_toc) & New Feature Counts (cached 300s with stale-while-revalidate)
    _toc_cache_file = Path('/tmp/mylibrary_toc_counts_cache.json')
    _toc_cached = _DASHBOARD_HEAVY_CACHE.get('toc_counts')
    if not isinstance(_toc_cached, dict) and _toc_cache_file.exists():
        try:
            _td = json.loads(_toc_cache_file.read_text(encoding='utf-8'))
            if isinstance(_td, dict) and 'toc_book_entries' in _td and 'mag_enriched_24h' in _td:
                _toc_cached = _td
                _DASHBOARD_HEAVY_CACHE['toc_counts'] = _td
                _DASHBOARD_HEAVY_CACHE['toc_expires_at'] = now_mono + max(0.0, 300.0 - max(0.0, _time.time() - _toc_cache_file.stat().st_mtime))
        except Exception:
            pass

    def _refresh_toc_counts() -> dict:
        res_t = {
            'toc_book_entries': 0,
            'toc_book_items': 0,
            'toc_mag_entries': 0,
            'toc_mag_items': 0,
            'toc_vx_entries': 0,
            'toc_vx_items': 0,
            'toc_distinct_authors': 0,
            'toc_distinct_series': 0,
            'mag_enriched_24h': 0,
            'vx_enriched_24h': 0,
        }
        try:
            from django.db import connection as _dj_conn
            with _dj_conn.cursor() as _cur:
                _cur.execute(
                    """
                    SELECT
                        COUNT(CASE WHEN file_path LIKE '/books/%%' OR (file_path NOT LIKE '/periodicals/%%' AND file_path NOT LIKE '/xAdult/%%') THEN 1 END),
                        COUNT(DISTINCT CASE WHEN file_path LIKE '/books/%%' OR (file_path NOT LIKE '/periodicals/%%' AND file_path NOT LIKE '/xAdult/%%') THEN catalog_item_id END),
                        COUNT(CASE WHEN file_path LIKE '/periodicals/%%' THEN 1 END),
                        COUNT(DISTINCT CASE WHEN file_path LIKE '/periodicals/%%' THEN catalog_item_id END),
                        COUNT(CASE WHEN file_path LIKE '/xAdult/%%' THEN 1 END),
                        COUNT(DISTINCT CASE WHEN file_path LIKE '/xAdult/%%' THEN catalog_item_id END),
                        COUNT(DISTINCT CASE WHEN TRIM(COALESCE(article_authors, '')) <> '' THEN TRIM(article_authors) END),
                        COUNT(DISTINCT CASE WHEN TRIM(COALESCE(series_title, '')) <> '' THEN TRIM(series_title) END)
                    FROM catalog_periodical_toc
                    """
                )
                _trow = _cur.fetchone()
                if _trow:
                    res_t = {
                        'toc_book_entries': int(_trow[0] or 0),
                        'toc_book_items': int(_trow[1] or 0),
                        'toc_mag_entries': int(_trow[2] or 0),
                        'toc_mag_items': int(_trow[3] or 0),
                        'toc_vx_entries': int(_trow[4] or 0),
                        'toc_vx_items': int(_trow[5] or 0),
                        'toc_distinct_authors': int(_trow[6] or 0),
                        'toc_distinct_series': int(_trow[7] or 0),
                        'mag_enriched_24h': 0,
                        'vx_enriched_24h': 0,
                    }
                    try:
                        _cur.execute(
                            """
                            SELECT
                                COUNT(*) FILTER (
                                    WHERE id NOT IN (SELECT catalog_item_id FROM catalog_filelocation WHERE file_path LIKE %s)
                                ),
                                COUNT(*) FILTER (
                                    WHERE id IN (SELECT catalog_item_id FROM catalog_filelocation WHERE file_path LIKE %s)
                                )
                            FROM catalog_catalogitem
                            WHERE item_type = 'MAGAZINE'
                              AND (COALESCE(cover_thumbnail, '') <> '' OR COALESCE(cover_image_url, '') <> '')
                              AND updated_at >= NOW() - INTERVAL '24 hours'
                            """,
                            ['/xAdult/%', '/xAdult/%'],
                        )
                        _m24 = _cur.fetchone()
                        if _m24:
                            res_t['mag_enriched_24h'] = int(_m24[0] or 0)
                            res_t['vx_enriched_24h'] = int(_m24[1] or 0)
                    except Exception:
                        pass
                    try:
                        _toc_cache_file.write_text(json.dumps(res_t), encoding='utf-8')
                    except Exception:
                        pass
        except Exception:
            pass
        _DASHBOARD_HEAVY_CACHE['toc_counts'] = res_t
        _DASHBOARD_HEAVY_CACHE['toc_expires_at'] = _time.monotonic() + 300.0
        _DASHBOARD_HEAVY_CACHE['_toc_refreshing'] = False
        return res_t

    if not isinstance(_toc_cached, dict):
        if not _DASHBOARD_HEAVY_CACHE.get('_toc_refreshing'):
            _DASHBOARD_HEAVY_CACHE['_toc_refreshing'] = True
            import threading as _toc_thr
            _toc_thr.Thread(target=_refresh_toc_counts, daemon=True).start()
        _toc_cached = {}
    elif now_mono >= _DASHBOARD_HEAVY_CACHE.get('toc_expires_at', 0.0) and not _DASHBOARD_HEAVY_CACHE.get('_toc_refreshing'):
        _DASHBOARD_HEAVY_CACHE['_toc_refreshing'] = True
        _DASHBOARD_HEAVY_CACHE['toc_expires_at'] = now_mono + 300.0
        import threading as _toc_thr
        _toc_thr.Thread(target=_refresh_toc_counts, daemon=True).start()

    toc_book_entries = int(_toc_cached.get('toc_book_entries') or 0)
    toc_book_items = int(_toc_cached.get('toc_book_items') or 0)
    toc_mag_entries = int(_toc_cached.get('toc_mag_entries') or 0)
    toc_mag_items = int(_toc_cached.get('toc_mag_items') or 0)
    toc_vx_entries = int(_toc_cached.get('toc_vx_entries') or 0)
    toc_vx_items = int(_toc_cached.get('toc_vx_items') or 0)
    toc_distinct_authors = int(_toc_cached.get('toc_distinct_authors') or 0)
    toc_distinct_series = int(_toc_cached.get('toc_distinct_series') or 0)
    mag_enriched_24h = int(_toc_cached.get('mag_enriched_24h') or 0)
    vx_enriched_24h = int(_toc_cached.get('vx_enriched_24h') or 0)

    toc_total_entries = toc_book_entries + toc_mag_entries + (toc_vx_entries if vx_unlocked else 0)
    toc_total_items = toc_book_items + toc_mag_items + (toc_vx_items if vx_unlocked else 0)

    feat_missing_covers = 0
    feat_removed_drm = 0
    feat_interesting = 0
    feat_bad_metadata = 0
    feat_packt_books = 0
    feat_tomags = 0
    feat_bookmarked = 0
    feat_highlights = 0
    try:
        from .opds import (
            get_bad_metadata_item_ids,
            get_dynamic_bookmarked_shelf,
            get_interesting_item_ids,
            get_needs_cover_enriched_shelf,
            get_packt_books_shelf_ids,
            get_removed_protection_item_ids,
            get_tomags_item_ids,
        )
        feat_missing_covers = len((get_needs_cover_enriched_shelf() or {}).get('item_ids') or ())
        feat_removed_drm = len(get_removed_protection_item_ids() or ())
        feat_interesting = len(get_interesting_item_ids() or ())
        feat_bad_metadata = len(get_bad_metadata_item_ids() or ())
        feat_packt_books = len(get_packt_books_shelf_ids() or ())
        feat_tomags = len(get_tomags_item_ids(sync_disk=False) or ())
        _bm_d = get_dynamic_bookmarked_shelf() or {}
        feat_bookmarked = len(_bm_d.get('item_ids') or ())
        feat_highlights = len(_bm_d.get('highlight_item_ids') or ())
    except Exception:
        pass

    features_summary = {
        'toc_total_entries': toc_total_entries,
        'toc_total_items': toc_total_items,
        'toc_book_entries': toc_book_entries,
        'toc_book_items': toc_book_items,
        'toc_mag_entries': toc_mag_entries,
        'toc_mag_items': toc_mag_items,
        **({'toc_vx_entries': toc_vx_entries, 'toc_vx_items': toc_vx_items} if vx_unlocked else {}),
        'toc_distinct_authors': toc_distinct_authors,
        'toc_distinct_series': toc_distinct_series,
        'missing_covers_count': feat_missing_covers,
        'removed_protection_count': feat_removed_drm,
        'interesting_count': feat_interesting,
        'bad_metadata_count': feat_bad_metadata,
        'packt_books_count': feat_packt_books,
        'tomags_count': feat_tomags,
        'bookmarked_count': feat_bookmarked,
        'highlights_count': feat_highlights,
    }

    enrichment_by_type = [
        {
            'item_type': 'BOOK',
            'label': 'Books',
            'icon': 'fa-book',
            'accent': 'purple',
            'pipeline': 'epubmeta + ISBN / Cover / AI + Proceedings TOC',
            'total_items': books_items_cnt,
            'total_files': books_files_cnt,
            'enriched_items': books_enr_cnt,
            'epubmeta_enriched_items': books_epubmeta_cnt,
            'pre_complete_items': books_pre_complete_cnt,
            'pending_ai_items': books_pending_ai_cnt,
            'enriched_files': books_enr_files_cnt,
            'enriched_pct': _pct(books_enr_cnt, books_items_cnt),
            'complete_metadata': books_complete_cnt,
            'complete_pct': _pct(books_complete_cnt, books_items_cnt),
            'with_cover': books_cover_cnt,
            'with_cover_pct': _pct(books_cover_cnt, books_items_cnt),
            'with_id': books_id_cnt,
            'with_id_pct': _pct(books_id_cnt, books_items_cnt),
            'with_description': books_desc_cnt,
            'with_description_pct': _pct(books_desc_cnt, books_items_cnt),
            'toc_items': toc_book_items,
            'toc_entries': toc_book_entries,
            'in_review': books_review_cnt,
            'no_match': books_no_isbn_cnt,
            'quarantined_or_drm': books_quar_drm_cnt,
            'remaining_to_enrich': remaining_to_enrich,
            'remaining_epubs': remaining_epubs_to_enrich,
            'catalog_url': '/mylibrary/?type=BOOK',
            'enriched_url': '/mylibrary/?type=BOOK&enrich_status=enriched',
            'in_review_url': '/mylibrary/?type=BOOK&enrich_status=in_review',
            'no_match_url': '/mylibrary/?type=BOOK&enrich_status=no_match',
            'remaining_url': '/mylibrary/?type=BOOK&enrich_status=needs_enriching',
            'waterfall_url': '/mylibrary/unenrichedstatus/',
        },
        {
            'item_type': 'MAGAZINE',
            'label': 'Periodicals / Magazines',
            'icon': 'fa-newspaper',
            'accent': 'cyan',
            'pipeline': 'OrgPeriodicals + Non-AI Cover & TOC',
            'total_items': pure_mags_items,
            'total_files': periodicals_files_cnt,
            'enriched_items': pure_mags_enr,
            'enriched_files': pure_mags_enr,
            'enriched_pct': _pct(pure_mags_enr, pure_mags_items),
            'complete_metadata': pure_mags_org,
            'complete_pct': _pct(pure_mags_org, pure_mags_items),
            'with_cover': pure_mags_cover,
            'with_cover_pct': _pct(pure_mags_cover, pure_mags_items),
            'with_id': pure_mags_id,
            'with_id_pct': _pct(pure_mags_id, pure_mags_items),
            'with_description': pure_mags_desc,
            'with_description_pct': _pct(pure_mags_desc, pure_mags_items),
            'toc_items': toc_mag_items,
            'toc_entries': toc_mag_entries,
            'in_review': 0,
            'no_match': pure_mags_nomatch,
            'quarantined_or_drm': pure_mags_quar,
            'remaining_to_enrich': pure_mags_rem,
            'recent_24h_enriched': mag_enriched_24h,
            'eta_days': round(pure_mags_rem / mag_enriched_24h, 1) if (mag_enriched_24h > 0 and pure_mags_rem > 0) else None,
            'recent_enriched_url': '/mylibrary/?folder=Periodicals&sort=updated_desc',
            'catalog_url': '/mylibrary/?folder=Periodicals',
            'enriched_url': '/mylibrary/?folder=Periodicals&enrich_status=enriched',
            'in_review_url': '/mylibrary/?folder=Periodicals&enrich_status=in_review',
            'no_match_url': '/mylibrary/?folder=Periodicals&enrich_status=no_match',
            'remaining_url': '/mylibrary/?folder=Periodicals&enrich_status=needs_enriching',
        },
    ]
    if vx_unlocked and vx_items_cnt > 0:
        enrichment_by_type.append({
            'item_type': 'ARCHIVE_X',
            'label': 'Archive-X Periodicals',
            'icon': 'fa-box-archive',
            'accent': 'pink',
            'pipeline': 'OrgPeriodicals (Archive-X) + Non-AI Cover & TOC',
            'total_items': vx_items_cnt,
            'total_files': vx_files_cnt,
            'enriched_items': vx_enr_cnt,
            'enriched_files': vx_enr_cnt,
            'enriched_pct': _pct(vx_enr_cnt, vx_items_cnt),
            'complete_metadata': vx_dsc_cnt,
            'complete_pct': _pct(vx_dsc_cnt, vx_items_cnt),
            'with_cover': vx_cov_cnt,
            'with_cover_pct': _pct(vx_cov_cnt, vx_items_cnt),
            'with_id': 0,
            'with_id_pct': 0.0,
            'with_description': vx_dsc_cnt,
            'with_description_pct': _pct(vx_dsc_cnt, vx_items_cnt),
            'toc_items': toc_vx_items,
            'toc_entries': toc_vx_entries,
            'in_review': 0,
            'no_match': vx_nomatch_cnt,
            'quarantined_or_drm': vx_quar_cnt,
            'remaining_to_enrich': vx_rem_cnt,
            'recent_24h_enriched': vx_enriched_24h,
            'eta_days': round(vx_rem_cnt / vx_enriched_24h, 1) if (vx_enriched_24h > 0 and vx_rem_cnt > 0) else None,
            'recent_enriched_url': '/mylibrary/?folder=Archive-X&sort=updated_desc',
            'catalog_url': '/mylibrary/?folder=Archive-X',
            'enriched_url': '/mylibrary/?folder=Archive-X&enrich_status=enriched',
            'in_review_url': '/mylibrary/?folder=Archive-X&enrich_status=in_review',
            'no_match_url': '/mylibrary/?folder=Archive-X&enrich_status=no_match',
            'remaining_url': '/mylibrary/?folder=Archive-X&enrich_status=needs_enriching',
        })
    enrichment_by_type.extend([
        {
            'item_type': 'KINDLE',
            'label': 'Amazon Kindle',
            'icon': 'fa-tablet-screen-button',
            'accent': 'amber',
            'pipeline': 'Amazon Sync + ASIN / Cover',
            'total_items': kindle_items_cnt,
            'total_files': kindle_files_cnt,
            'enriched_items': kindle_cover_cnt,
            'enriched_files': kindle_files_cnt,
            'enriched_pct': _pct(kindle_cover_cnt, kindle_items_cnt),
            'complete_metadata': kindle_desc_cnt,
            'complete_pct': _pct(kindle_desc_cnt, kindle_items_cnt),
            'with_cover': kindle_cover_cnt,
            'with_cover_pct': _pct(kindle_cover_cnt, kindle_items_cnt),
            'with_id': kindle_id_cnt,
            'with_id_pct': _pct(kindle_id_cnt, kindle_items_cnt),
            'with_description': kindle_desc_cnt,
            'with_description_pct': _pct(kindle_desc_cnt, kindle_items_cnt),
            'toc_items': 0,
            'toc_entries': 0,
            'in_review': 0,
            'no_match': 0,
            'quarantined_or_drm': 0,
            'remaining_to_enrich': kindle_rem_cnt,
            'catalog_url': '/mylibrary/?type=KINDLE',
            'enriched_url': '/mylibrary/?type=KINDLE&enrich_status=enriched',
            'in_review_url': '/mylibrary/?type=KINDLE&enrich_status=in_review',
            'no_match_url': '/mylibrary/?type=KINDLE&enrich_status=no_match',
            'remaining_url': '/mylibrary/?type=KINDLE&enrich_status=needs_enriching',
        },
        {
            'item_type': 'AUDIBLE',
            'label': 'Audible & Audiobooks',
            'icon': 'fa-headphones',
            'accent': 'green',
            'pipeline': 'Audible / Audiobook Sync',
            'total_items': audio_items_cnt,
            'total_files': audio_files_cnt,
            'enriched_items': audio_enr_cnt,
            'enriched_files': audio_files_cnt,
            'enriched_pct': _pct(audio_enr_cnt, audio_items_cnt),
            'complete_metadata': audio_desc_cnt,
            'complete_pct': _pct(audio_desc_cnt, audio_items_cnt),
            'with_cover': audio_cover_cnt,
            'with_cover_pct': _pct(audio_cover_cnt, audio_items_cnt),
            'with_id': audio_id_cnt,
            'with_id_pct': _pct(audio_id_cnt, audio_items_cnt),
            'with_description': audio_desc_cnt,
            'with_description_pct': _pct(audio_desc_cnt, audio_items_cnt),
            'toc_items': 0,
            'toc_entries': 0,
            'in_review': 0,
            'no_match': 0,
            'quarantined_or_drm': 0,
            'remaining_to_enrich': audio_rem_cnt,
            'catalog_url': '/mylibrary/?type=AUDIBLE',
            'enriched_url': '/mylibrary/?type=AUDIBLE&enrich_status=enriched',
            'in_review_url': '/mylibrary/?type=AUDIBLE&enrich_status=in_review',
            'no_match_url': '/mylibrary/?type=AUDIBLE&enrich_status=no_match',
            'remaining_url': '/mylibrary/?type=AUDIBLE&enrich_status=needs_enriching',
        },
    ])

    backup_fast = _get_backup_summary_pill()
    try:
        from .store_availability import get_worker_status_snapshot
        store_avail_fast = get_worker_status_snapshot(auto_ensure=True)
    except Exception:
        store_avail_fast = {}

    return {
        'generated_at': now_dt.strftime('%Y-%m-%d %H:%M:%S %Z'),
        'vx_unlocked': bool(vx_unlocked),
        'backup': backup_fast,
        'store_availability': store_avail_fast,
        'features': features_summary,
        'scanner': {
            'is_scanning': is_scanning,
            'daemon_active': daemon_active,
            'current_activity': current_activity,
            'current_library': current_library,
            'last_log_update': log_mtime_str,
            'seconds_since_log': seconds_since_log,
            'scan_interval_hours': scan_interval_hours,
            'next_scan_at': next_scan_at,
            'next_scan_iso': next_scan_iso,
            'next_scan_in_seconds': next_scan_in_seconds,
            'next_scan_countdown': next_scan_countdown,
            'cycle_counts': cycle_counts,
            'scanner_log_lines': scanner_lines,
            'epubmeta_log_lines': epubmeta_lines,
        },
        'catalog': {
            'total_items': eff_total_items,
            'total_files': eff_total_files,
            'books_count': catalog_agg['books_count'] or 0,
            'magazines_count': pure_mags_items,
            **({'archive_x_count': vx_items_cnt} if vx_unlocked else {}),
            'kindle_count': catalog_agg['kindle_count'] or 0,
            'audible_count': catalog_agg['audible_count'] or 0,
            'audiobook_count': catalog_agg['audiobook_count'] or 0,
            'books_files_count': books_files_cnt,
            'periodicals_files_count': periodicals_files_cnt,
            **({'archive_x_files_count': vx_files_cnt} if vx_unlocked else {}),
            'valid_files': eff_valid_files,
            'drm_files': file_agg['drm_files'] or 0,
            'invalid_files': file_agg['invalid_files'] or 0,
            'valid_files_pct': _pct(eff_valid_files, eff_total_files),
            'with_isbn': catalog_agg['with_isbn'] or 0,
            'with_isbn_pct': _pct(catalog_agg['with_isbn'] or 0, eff_total_items),
            'with_description': eff_with_desc,
            'with_description_pct': _pct(eff_with_desc, eff_total_items),
            'with_publisher': eff_with_pub,
            'with_publisher_pct': _pct(eff_with_pub, eff_total_items),
            'with_cover': eff_with_cover,
            'with_cover_pct': _pct(eff_with_cover, eff_total_items),
            'known_author': eff_known_author,
            'known_author_pct': _pct(eff_known_author, eff_total_items),
            'complete_metadata': catalog_agg['complete_metadata'] or 0,
            'complete_metadata_pct': _pct(catalog_agg['complete_metadata'] or 0, eff_total_items),
            'formats': format_rows,
            'libraries': eff_libraries,
            'recent_imports': eff_recent_imports,
            'enrichment_by_type': enrichment_by_type,
        },
        'enrichment_by_type': enrichment_by_type,
        'conversion': sqlite_stats,
    }


class _VxSessionDispatchMixin:
    """Support disguised `?v=x` / `?v=0` session unlock/lock toggle on any web dashboard screen."""

    def dispatch(self, request, *args, **kwargs):
        v_flag = (request.GET.get('v') or '').strip().lower()
        if v_flag == 'x':
            request.session['vx_unlocked'] = True
            request.session.set_expiry(0)
        elif v_flag in ('0', 'off', 'false', 'lock'):
            request.session['vx_unlocked'] = False
        return super().dispatch(request, *args, **kwargs)


class StatusDashboardView(_VxSessionDispatchMixin, TemplateView):
    """
    Dashboard page displaying live Conversion (epubmeta) & Import (MyLibrary Scanner) status.
    """
    template_name = 'catalog/status_dashboard.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        vx_unlocked = bool(self.request.session.get('vx_unlocked', False))
        force_ref = str(self.request.GET.get('refresh') or '').strip().lower() in ('1', 'true', 'yes')
        context['vx_unlocked'] = vx_unlocked
        from .app_options import get_app_options
        app_options = get_app_options()
        context['app_options'] = app_options
        context['app_options_json'] = json.dumps(app_options)
        context['dashboard'] = get_conversion_and_import_status(vx_unlocked=vx_unlocked, force_refresh=force_ref)
        return context


class StatusDashboardAPIView(APIView):
    """
    JSON API endpoint for live auto-refresh and manual scan triggering on the Conversion & Import Status Dashboard.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        if request.GET.get('ai_usage') == '1':
            from django.db import connection
            report = {}
            with connection.cursor() as cur:
                cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name")
                tables = [r[0] for r in cur.fetchall()]
                report['tables'] = [t for t in tables if any(k in t for k in ('ai', 'usage', 'cover', 'toc', 'processed', 'telemetry', 'batch', 'enrich'))]

                if 'ai_usage_daily' in tables:
                    cur.execute("SELECT * FROM ai_usage_daily ORDER BY 1 DESC LIMIT 20")
                    cols = [d[0] for d in cur.description]
                    report['ai_usage_daily'] = [dict(zip(cols, [str(x) if x is not None else None for x in r])) for r in cur.fetchall()]

                if 'catalog_generated_covers' in tables:
                    cur.execute("""
                        SELECT (created_at AT TIME ZONE 'America/New_York')::date::text AS day_et,
                               CASE WHEN style_label LIKE '%AI Illustration%' THEN 'ai_image' ELSE 'procedural' END AS kind,
                               COUNT(*)
                        FROM catalog_generated_covers
                        WHERE created_at >= NOW() - INTERVAL '12 days'
                        GROUP BY 1, 2
                        ORDER BY 1 DESC, 2
                    """)
                    report['generated_covers_by_day'] = [
                        {'day': r[0], 'kind': r[1], 'count': int(r[2])} for r in cur.fetchall()
                    ]

                for toc_tbl in [t for t in tables if 'toc' in t]:
                    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name=%s", [toc_tbl])
                    tcols = [r[0] for r in cur.fetchall()]
                    ts_c = next((c for c in ('extracted_at', 'updated_at', 'created_at') if c in tcols), None)
                    m_c = next((c for c in ('extract_method', 'extraction_method', 'method', 'source') if c in tcols), None)
                    if ts_c:
                        sel_m = m_c if m_c else "'all'"
                        grp_m = f", {m_c}" if m_c else ""
                        cur.execute(f"""
                            SELECT ({ts_c}::timestamptz AT TIME ZONE 'America/New_York')::date::text AS day_et,
                                   {sel_m} AS method,
                                   COUNT(*)
                            FROM {toc_tbl}
                            WHERE {ts_c} IS NOT NULL AND {ts_c}::timestamptz >= NOW() - INTERVAL '12 days'
                            GROUP BY 1{grp_m}
                            ORDER BY 1 DESC, 3 DESC
                        """)
                        report[toc_tbl] = [{'day': r[0], 'method': str(r[1]), 'count': int(r[2])} for r in cur.fetchall()]

                if 'processed_files' in tables:
                    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='processed_files'")
                    pcols = [r[0] for r in cur.fetchall()]
                    ts_c = next((c for c in ('processed_at', 'updated_at', 'last_attempt_at', 'timestamp') if c in pcols), None)
                    report['processed_files_cols'] = pcols
                    if ts_c:
                        cur.execute(f"""
                            SELECT ({ts_c}::timestamptz AT TIME ZONE 'America/New_York')::date::text AS day_et,
                                   status,
                                   COUNT(*)
                            FROM processed_files
                            WHERE {ts_c} IS NOT NULL AND {ts_c}::timestamptz >= NOW() - INTERVAL '12 days'
                            GROUP BY 1, 2
                            ORDER BY 1 DESC, 3 DESC
                        """)
                        report['processed_files_by_day'] = [
                            {'day': r[0], 'status': str(r[1]), 'count': int(r[2])} for r in cur.fetchall()
                        ]

                cur.execute("""
                    SELECT (updated_at AT TIME ZONE 'America/New_York')::date::text AS day_et,
                           item_type,
                           COUNT(*) FILTER (WHERE description IS NOT NULL AND length(btrim(description)) > 30) AS with_desc,
                           COUNT(*)
                    FROM catalog_catalogitem
                    WHERE updated_at >= NOW() - INTERVAL '12 days'
                    GROUP BY 1, 2
                    ORDER BY 1 DESC, 4 DESC
                """)
                report['catalog_items_updated_by_day'] = [
                    {'day': r[0], 'item_type': r[1], 'with_desc': int(r[2]), 'total': int(r[3])}
                    for r in cur.fetchall()
                ]
            return Response({'ok': True, 'ai_audit': report})

        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        return Response(get_conversion_and_import_status(vx_unlocked=vx_unlocked))

    def post(self, request):
        action = (request.data.get('action') or 'start_scan').strip().lower()
        if action not in ('start_scan', 'trigger_scan'):
            return Response({'ok': False, 'error': f'Unsupported action: {action}'}, status=400)
        base_dir = Path(settings.BASE_DIR)
        nas_scanner_dir = base_dir / 'nas_scanner'
        scanner_dir = (
            base_dir / 'scanner'
            if not (nas_scanner_dir / 'scanner_state.db').exists() and (base_dir / 'scanner' / 'scanner_state.db').exists()
            else nas_scanner_dir
        )
        res = _ensure_scanner_daemon_or_trigger(scanner_dir, force_trigger=True)
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        status_payload = get_conversion_and_import_status(vx_unlocked=vx_unlocked)
        return Response({
            'ok': bool(res.get('ok', True)),
            'trigger': res,
            'dashboard': status_payload,
        })


_UNENRICHED_WATERFALL_CACHE: dict = {
    'data': None,
    'updated_ts': 0.0,
    'refreshing': False,
}
_UNENRICHED_WATERFALL_LOCK = __import__('threading').Lock()
_UNENRICHED_WATERFALL_FILE = Path('/tmp/mylibrary_unenriched_status_cache.json')


def _compute_unenriched_books_waterfall_from_db() -> dict:
    """
    Execute the indexed PostgreSQL waterfall aggregation over all remaining `Needs Enriching`
    BOOK items in strict mutually-exclusive order:
      1. Unknown Author (`missing:author`)
      2. Known Author + Has Publication Year (`-missing:author @9999..0000@`, broken out by year)
      3. Known Author + No Publication Year (`-missing:author missing:year`, broken out by 1st char of filename)
    """
    import time as _time
    from urllib.parse import quote_plus
    from django.db import connection as _dj_conn
    from django.utils import timezone as _dj_tz

    t0 = _time.perf_counter()
    sql = """
    WITH cand_items AS (
        SELECT
            ci.id,
            (ci.authors IS NULL OR btrim(ci.authors) = '' OR lower(btrim(ci.authors)) IN ('unknown', 'unknown author')) AS is_unk_auth,
            EXTRACT(YEAR FROM ci.pub_date)::int AS pub_year
        FROM public.catalog_catalogitem ci
        WHERE ci.item_type = 'BOOK'
          AND NOT (
              (
                  (ci.isbn IS NOT NULL AND btrim(ci.isbn) <> '')
                  OR (ci.asin IS NOT NULL AND btrim(asin) <> '')
                  OR ci.pub_date IS NOT NULL
              )
              AND ci.description IS NOT NULL AND btrim(description) <> ''
              AND ci.authors IS NOT NULL AND btrim(ci.authors) <> ''
              AND lower(btrim(ci.authors)) NOT IN ('unknown', 'unknown author')
          )
    ),
    pf_norm AS (
        SELECT DISTINCT ON (norm_path)
            CASE
                WHEN left(pf.file_path, 28) = '/volume1/common/Media/Books/' THEN '/books/' || substr(pf.file_path, 29)
                ELSE pf.file_path
            END AS norm_path,
            UPPER(COALESCE(pf.status, '')) AS pf_status
        FROM public.processed_files pf
        ORDER BY 1, (UPPER(COALESCE(pf.status, '')) = 'SUCCESS') DESC
    ),
    cand_files AS (
        SELECT
            ci.id,
            ci.is_unk_auth,
            ci.pub_year,
            fl.file_path,
            fl.file_name,
            fl.file_format,
            (pf.norm_path IS NOT NULL) AS is_proc,
            COALESCE(pf.pf_status, '') AS pf_status,
            UPPER(COALESCE(fl.file_format, '')) IN (
                'EPUB','PDF','MOBI','AZW','AZW3','DJVU','FB2',
                'CBZ','CBR','TXT','DOC','DOCX','RTF','CHM','HTML','HTM'
            ) AS is_ebook_fmt,
            (
                left(COALESCE(fl.file_path, ''), 13) = '/periodicals/'
                OR left(COALESCE(fl.file_path, ''), 8) IN ('/toMags/', '/xAdult/')
                OR left(COALESCE(fl.file_path, ''), 10) = '/xtoAdult/'
            ) AS is_non_book_dir
        FROM cand_items ci
        LEFT JOIN public.catalog_filelocation fl ON fl.catalog_item_id = ci.id
        LEFT JOIN pf_norm pf ON pf.norm_path = fl.file_path
    ),
    per_item AS (
        SELECT
            id,
            BOOL_OR(is_unk_auth) AS is_unk_auth,
            MAX(pub_year) AS pub_year,
            COUNT(file_path) AS file_cnt,
            BOOL_OR(COALESCE(is_ebook_fmt, false)) AS has_ebook_fmt,
            BOOL_AND(COALESCE(is_non_book_dir, false)) AS all_non_book_dir,
            BOOL_OR(COALESCE(is_proc, false)) AS any_proc,
            BOOL_OR(pf_status = 'SUCCESS') AS has_succ,
            BOOL_OR(pf_status = 'PENDING_AI_BATCH') AS has_pend_ai,
            BOOL_OR(pf_status = 'NEEDS_REVIEW') AS has_rev,
            BOOL_OR(pf_status IN ('NO_ISBN', 'NOT_FOUND')) AS has_nomatch,
            MIN(file_path || E'\\t' || COALESCE(file_name, '') || E'\\t' || UPPER(COALESCE(file_format, ''))) AS first_packed
        FROM cand_files
        GROUP BY id
    ),
    classified AS (
        SELECT
            id,
            is_unk_auth,
            pub_year,
            file_cnt,
            has_ebook_fmt,
            all_non_book_dir,
            any_proc,
            has_succ,
            has_pend_ai,
            has_rev,
            has_nomatch,
            split_part(COALESCE(first_packed, ''), E'\\t', 2) AS fname,
            split_part(COALESCE(first_packed, ''), E'\\t', 3) AS fmt
        FROM per_item
    )
    SELECT
        CASE
            WHEN any_proc = false AND file_cnt > 0 AND has_ebook_fmt = true AND all_non_book_dir = false THEN
                CASE
                    WHEN is_unk_auth THEN '1_UNK_AUTH'
                    WHEN pub_year IS NOT NULL THEN '2_YEAR_' || pub_year::text
                    ELSE '3_NOYEAR_' || CASE
                        WHEN btrim(fname) = '' THEN 'NOFILE'
                        WHEN ASCII(UPPER(LEFT(btrim(fname), 1))) BETWEEN 65 AND 90 THEN UPPER(LEFT(btrim(fname), 1))
                        WHEN ASCII(LEFT(btrim(fname), 1)) BETWEEN 48 AND 57 THEN 'DIGIT_' || LEFT(btrim(fname), 1)
                        ELSE 'SYM'
                    END
                END
            WHEN has_succ THEN '0_STAT_SUCCESS_INCOMP'
            WHEN has_pend_ai THEN '0_STAT_PENDING_AI'
            WHEN has_rev THEN '0_STAT_IN_REVIEW'
            WHEN has_nomatch THEN '0_STAT_NO_MATCH'
            ELSE '0_STAT_OTHER_EXCL'
        END AS bucket,
        COUNT(*) AS total,
        COUNT(*) FILTER (WHERE fmt = 'EPUB') AS epub_cnt,
        COUNT(*) FILTER (WHERE fmt = 'PDF') AS pdf_cnt,
        COUNT(*) FILTER (WHERE fmt = 'MOBI') AS mobi_cnt,
        COUNT(*) FILTER (WHERE fmt = 'AZW3') AS azw3_cnt,
        COUNT(*) FILTER (WHERE fmt NOT IN ('EPUB', 'PDF', 'MOBI', 'AZW3')) AS other_cnt
    FROM classified
    GROUP BY 1
    ORDER BY 1;
    """

    from datetime import datetime as _dt, timedelta as _td, timezone as _py_tz

    now_utc = _dt.now(_py_tz.utc)
    cut_1h = (now_utc - _td(hours=1)).isoformat()
    cut_6h = (now_utc - _td(hours=6)).isoformat()
    cut_24h = (now_utc - _td(hours=24)).isoformat()

    eta_sql = """
    WITH recent_pf AS (
        SELECT
            CASE
                WHEN left(pf.file_path, 28) = '/volume1/common/Media/Books/' THEN '/books/' || substr(pf.file_path, 29)
                ELSE pf.file_path
            END AS norm_path,
            pf.updated_at
        FROM public.processed_files pf
        WHERE pf.updated_at >= %s
          AND UPPER(COALESCE(pf.status, '')) <> 'PENDING_AI_BATCH'
    )
    SELECT
        COUNT(DISTINCT fl.catalog_item_id) FILTER (WHERE rp.updated_at >= %s) AS books_1h,
        COUNT(DISTINCT fl.catalog_item_id) FILTER (WHERE rp.updated_at >= %s) AS books_6h,
        COUNT(DISTINCT fl.catalog_item_id) AS books_24h,
        COUNT(*) FILTER (WHERE rp.updated_at >= %s) AS files_1h,
        COUNT(*) FILTER (WHERE rp.updated_at >= %s) AS files_6h,
        COUNT(*) AS files_24h
    FROM recent_pf rp
    JOIN public.catalog_filelocation fl ON fl.file_path = rp.norm_path;
    """

    from django.db import transaction as _dj_tx

    books_1h = books_6h = books_24h = 0
    files_1h = files_6h = files_24h = 0
    with _dj_tx.atomic(), _dj_conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_xact_lock(77441122);")
        got_pg_lock = bool((cur.fetchone() or [False])[0])
        if not got_pg_lock:
            raise RuntimeError("Unenriched waterfall query is already active in PostgreSQL")
        cur.execute("SET LOCAL statement_timeout = '90000';")
        cur.execute("SELECT COUNT(*) FROM public.catalog_catalogitem WHERE item_type = 'BOOK';")
        total_books_db = int((cur.fetchone() or [0])[0] or 0)
        cur.execute(sql)
        raw_rows = cur.fetchall()
        try:
            cur.execute(eta_sql, (cut_24h, cut_1h, cut_6h, cut_1h, cut_6h))
            erow = cur.fetchone()
            if erow:
                books_1h = int(erow[0] or 0)
                books_6h = int(erow[1] or 0)
                books_24h = int(erow[2] or 0)
                files_1h = int(erow[3] or 0)
                files_6h = int(erow[4] or 0)
                files_24h = int(erow[5] or 0)
        except Exception:
            pass

    query_ms = round((_time.perf_counter() - t0) * 1000.0, 1)

    script_prefix = (getattr(settings, 'FORCE_SCRIPT_NAME', '') or '/mylibrary').rstrip('/')

    def _mk_urls(q_str: str) -> dict:
        base_q = q_str.strip()
        def _u(extra_fmt: str = '') -> str:
            full_q = f"{base_q} format:{extra_fmt}".strip() if extra_fmt else base_q
            if full_q:
                return f"{script_prefix}/?enrich_status=needs_enriching&q={quote_plus(full_q)}"
            return f"{script_prefix}/?enrich_status=needs_enriching"
        return {
            'query': base_q,
            'url_all': _u(),
            'url_epub': _u('epub'),
            'url_pdf': _u('pdf'),
            'url_mobi': _u('mobi'),
            'url_azw3': _u('azw3'),
        }

    def _empty_counts() -> dict:
        return {'total': 0, 'epub': 0, 'pdf': 0, 'mobi': 0, 'azw3': 0, 'other': 0}

    def _add_counts(dst: dict, src: dict) -> None:
        for k in ('total', 'epub', 'pdf', 'mobi', 'azw3', 'other'):
            dst[k] += int(src.get(k, 0) or 0)

    step1 = _empty_counts()
    year_map: dict[int, dict] = {}
    letter_map: dict[str, dict] = {chr(c): _empty_counts() for c in range(ord('A'), ord('Z') + 1)}
    digits_total = _empty_counts()
    digit_sub_map: dict[str, dict] = {str(d): _empty_counts() for d in range(10)}
    sym_counts = _empty_counts()
    nofile_counts = _empty_counts()
    stat_succ_incomp = 0
    stat_pending_ai = 0
    stat_in_review = 0
    stat_no_match = 0
    stat_other_excl = 0
    cand_total_items = 0

    for bucket, tot, epub, pdf, mobi, azw3, oth in raw_rows:
        tot_i = int(tot or 0)
        cand_total_items += tot_i
        row_c = {
            'total': tot_i,
            'epub': int(epub or 0),
            'pdf': int(pdf or 0),
            'mobi': int(mobi or 0),
            'azw3': int(azw3 or 0),
            'other': int(oth or 0),
        }
        b_str = str(bucket or '')
        if b_str == '0_STAT_SUCCESS_INCOMP':
            stat_succ_incomp += tot_i
            continue
        if b_str == '0_STAT_PENDING_AI':
            stat_pending_ai += tot_i
            continue
        if b_str == '0_STAT_IN_REVIEW':
            stat_in_review += tot_i
            continue
        if b_str == '0_STAT_NO_MATCH':
            stat_no_match += tot_i
            continue
        if b_str == '0_STAT_OTHER_EXCL':
            stat_other_excl += tot_i
            continue
        if b_str == '1_UNK_AUTH':
            _add_counts(step1, row_c)
        elif b_str.startswith('2_YEAR_'):
            try:
                yr = int(b_str.split('2_YEAR_', 1)[1])
            except Exception:
                yr = 0
            if yr not in year_map:
                year_map[yr] = _empty_counts()
            _add_counts(year_map[yr], row_c)
        elif b_str.startswith('3_NOYEAR_'):
            sub = b_str.split('3_NOYEAR_', 1)[1]
            if len(sub) == 1 and 'A' <= sub <= 'Z':
                _add_counts(letter_map[sub], row_c)
            elif sub.startswith('DIGIT_'):
                d_ch = sub.split('DIGIT_', 1)[1][:1]
                _add_counts(digits_total, row_c)
                if d_ch in digit_sub_map:
                    _add_counts(digit_sub_map[d_ch], row_c)
            elif sub == 'NOFILE':
                _add_counts(nofile_counts, row_c)
            else:
                _add_counts(sym_counts, row_c)

    step2 = _empty_counts()
    for yc in year_map.values():
        _add_counts(step2, yc)

    step3 = _empty_counts()
    for lc in letter_map.values():
        _add_counts(step3, lc)
    _add_counts(step3, digits_total)
    _add_counts(step3, sym_counts)
    _add_counts(step3, nofile_counts)

    grand = _empty_counts()
    _add_counts(grand, step1)
    _add_counts(grand, step2)
    _add_counts(grand, step3)

    def _pct(num: int, den: int) -> float:
        return round((num * 100.0) / den, 1) if den > 0 else 0.0

    rem_after_1 = max(0, grand['total'] - step1['total'])
    rem_after_2 = max(0, rem_after_1 - step2['total'])

    year_rows = []
    max_yr_tot = max([v['total'] for v in year_map.values()] or [1])
    for yr in sorted(year_map.keys(), reverse=True):
        yc = year_map[yr]
        year_rows.append({
            'year': yr,
            **yc,
            'pct_of_step2': _pct(yc['total'], step2['total']),
            'bar_pct': round((yc['total'] * 100.0) / max(1, max_yr_tot), 1),
            **_mk_urls(f"has:author @{yr}@"),
        })

    digit_pills = []
    for d_ch in [str(d) for d in range(10)]:
        dc = digit_sub_map[d_ch]
        if dc['total'] > 0:
            digit_pills.append({
                'digit': d_ch,
                'total': dc['total'],
                **_mk_urls(f"has:author missing:year fletter:{d_ch}"),
            })

    letter_rows_raw = []
    for ch in [chr(c) for c in range(ord('A'), ord('Z') + 1)]:
        lc = letter_map[ch]
        letter_rows_raw.append({
            'key': ch,
            'label': ch,
            'sort_group': 0,
            **lc,
            'sub_pills': [],
            **_mk_urls(f"has:author missing:year fletter:{ch}"),
        })
    letter_rows_raw.append({
        'key': '0-9',
        'label': '0–9 (Digits)',
        'sort_group': 1,
        **digits_total,
        'sub_pills': digit_pills,
        **_mk_urls("has:author missing:year fletter:0-9"),
    })
    letter_rows_raw.append({
        'key': 'SYM',
        'label': 'Symbols / Non-ASCII',
        'sort_group': 2,
        **sym_counts,
        'sub_pills': [],
        **_mk_urls("has:author missing:year fletter:sym"),
    })
    if nofile_counts['total'] > 0:
        letter_rows_raw.append({
            'key': 'NOFILE',
            'label': '(No File Attached)',
            'sort_group': 3,
            **nofile_counts,
            'sub_pills': [],
            **_mk_urls("has:author missing:year"),
        })

    max_let_tot = max([r['total'] for r in letter_rows_raw] or [1])
    letter_rows = []
    for r in letter_rows_raw:
        tot_r = max(1, r['total'])
        r['pct_of_step3'] = _pct(r['total'], step3['total'])
        r['bar_pct'] = round((r['total'] * 100.0) / max(1, max_let_tot), 1)
        r['epub_bar_w'] = round((r['epub'] * r['bar_pct']) / tot_r, 2) if r['total'] > 0 else 0.0
        r['pdf_bar_w'] = round((r['pdf'] * r['bar_pct']) / tot_r, 2) if r['total'] > 0 else 0.0
        r['mobi_bar_w'] = round(((r['mobi'] + r['azw3'] + r['other']) * r['bar_pct']) / tot_r, 2) if r['total'] > 0 else 0.0
        letter_rows.append(r)

    complete_in_bookdb_total = max(0, total_books_db - cand_total_items)
    verified_complete_books = complete_in_bookdb_total + stat_succ_incomp
    try:
        from .opds import get_enriched_item_ids_index as _get_enr_idx
        enr_idx_books = len((_get_enr_idx() or {}).get('enriched_ids') or ())
    except Exception:
        enr_idx_books = 0
    epubmeta_enriched_books = min(verified_complete_books, enr_idx_books) if enr_idx_books > 0 else verified_complete_books
    pre_complete_books = max(0, verified_complete_books - epubmeta_enriched_books)

    reconciliation = {
        'total_books': total_books_db,
        'verified_complete_books': verified_complete_books,
        'verified_complete_pct': _pct(verified_complete_books, total_books_db),
        'epubmeta_enriched_books': epubmeta_enriched_books,
        'epubmeta_enriched_pct': _pct(epubmeta_enriched_books, total_books_db),
        'pre_complete_books': pre_complete_books,
        'pre_complete_pct': _pct(pre_complete_books, total_books_db),
        'pending_ai_books': stat_pending_ai,
        'pending_ai_pct': _pct(stat_pending_ai, total_books_db),
        'in_review_books': stat_in_review,
        'no_match_books': stat_no_match,
        'other_excluded_books': stat_other_excl,
        'review_and_other_books': stat_in_review + stat_no_match + stat_other_excl,
        'left_to_enrich': grand['total'],
        'left_to_enrich_pct': _pct(grand['total'], total_books_db),
    }

    now_local = _dj_tz.localtime(_dj_tz.now())
    rate_1h = round(float(books_1h), 1)
    rate_6h = round(books_6h / 6.0, 1)
    rate_24h = round(books_24h / 24.0, 1)

    if rate_6h > 0:
        default_eta_window = '6h'
        active_rate_hr = rate_6h
    elif rate_1h > 0:
        default_eta_window = '1h'
        active_rate_hr = rate_1h
    else:
        default_eta_window = '24h'
        active_rate_hr = rate_24h

    def _calc_eta_fields(item_count: int, rate_hr: float, base_dt=now_local) -> dict:
        cnt = max(0, int(item_count or 0))
        if cnt == 0:
            return {
                'eta_str': 'Done',
                'eta_hours': 0.0,
                'finish_at': base_dt.strftime('%b %d, %Y %I:%M %p %Z'),
                'finish_short': 'Complete',
            }
        if not rate_hr or rate_hr <= 0:
            return {
                'eta_str': 'Paused',
                'eta_hours': None,
                'finish_at': '—',
                'finish_short': 'Paused',
            }
        hrs = cnt / float(rate_hr)
        total_mins = max(1, int(round(hrs * 60.0)))
        days = total_mins // 1440
        rem_h = (total_mins % 1440) // 60
        rem_m = total_mins % 60
        if days > 0:
            dur_str = f"~{days}d {rem_h}h"
        elif rem_h > 0:
            dur_str = f"~{rem_h}h {rem_m}m"
        else:
            dur_str = f"~{rem_m}m"
        fin_dt = base_dt + _td(seconds=hrs * 3600.0)
        return {
            'eta_str': dur_str,
            'eta_hours': round(hrs, 2),
            'finish_at': fin_dt.strftime('%a %b %d, %Y at %I:%M %p %Z'),
            'finish_short': fin_dt.strftime('%a %b %d, %I:%M %p'),
        }

    for yr_row in year_rows:
        yr_row['eta_str'] = _calc_eta_fields(yr_row['total'], active_rate_hr)['eta_str']

    for let_row in letter_rows:
        let_row['eta_str'] = _calc_eta_fields(let_row['total'], active_rate_hr)['eta_str']

    eta_totals = _calc_eta_fields(grand['total'], active_rate_hr)
    total_with_ai_cnt = grand['total'] + stat_pending_ai
    eta_with_ai = _calc_eta_fields(total_with_ai_cnt, active_rate_hr)
    eta_pending_ai_only = _calc_eta_fields(stat_pending_ai, active_rate_hr)

    eta_step1 = _calc_eta_fields(step1['total'], active_rate_hr)
    eta_step2 = _calc_eta_fields(step2['total'], active_rate_hr)
    eta_step2_cum = _calc_eta_fields(step1['total'] + step2['total'], active_rate_hr)
    eta_step3 = _calc_eta_fields(step3['total'], active_rate_hr)

    def _window_summary(label: str, win_key: str, b_cnt: int, f_cnt: int, hrs_span: float) -> dict:
        r_hr = round(b_cnt / hrs_span, 1)
        r_day = int(round(r_hr * 24.0))
        t_est = _calc_eta_fields(grand['total'], r_hr)
        all_est = _calc_eta_fields(total_with_ai_cnt, r_hr)
        return {
            'key': win_key,
            'label': label,
            'books_processed': b_cnt,
            'files_processed': f_cnt,
            'books_per_hour': r_hr,
            'books_per_day': r_day,
            'left_eta_str': t_est['eta_str'],
            'left_finish_at': t_est['finish_at'],
            'left_finish_short': t_est['finish_short'],
            'with_ai_eta_str': all_est['eta_str'],
            'with_ai_finish_at': all_est['finish_at'],
            'with_ai_finish_short': all_est['finish_short'],
        }

    eta_summary = {
        'default_window': default_eta_window,
        'active_books_per_hour': active_rate_hr,
        'active_books_per_day': int(round(active_rate_hr * 24.0)),
        'left_to_enrich_count': grand['total'],
        **eta_totals,
        'total_with_pending_ai_count': total_with_ai_cnt,
        'with_ai_eta_str': eta_with_ai['eta_str'],
        'with_ai_finish_at': eta_with_ai['finish_at'],
        'with_ai_finish_short': eta_with_ai['finish_short'],
        'pending_ai_eta_str': eta_pending_ai_only['eta_str'],
        'windows': {
            '1h': _window_summary('1h Live Pace', '1h', books_1h, files_1h, 1.0),
            '6h': _window_summary('6h Sustained', '6h', books_6h, files_6h, 6.0),
            '24h': _window_summary('24h Rolling Avg', '24h', books_24h, files_24h, 24.0),
        },
    }

    payload = {
        'ok': True,
        'generated_at': now_local.strftime('%Y-%m-%d %H:%M:%S %Z'),
        'generated_epoch': _time.time(),
        'query_ms': query_ms,
        'reconciliation': reconciliation,
        'eta': eta_summary,
        'totals': {
            **grand,
            **eta_totals,
            **_mk_urls(''),
        },
        'step1_unknown_author': {
            **step1,
            **eta_step1,
            'cum_finish_short': eta_step1['finish_short'],
            'pct_of_total': _pct(step1['total'], grand['total']),
            'remaining_after': rem_after_1,
            **_mk_urls('missing:author'),
        },
        'step2_has_year': {
            **step2,
            **eta_step2,
            'cum_finish_short': eta_step2_cum['finish_short'],
            'pct_of_total': _pct(step2['total'], grand['total']),
            'remaining_after': rem_after_2,
            'years': year_rows,
            **_mk_urls('has:author @9999..0000@'),
        },
        'step3_no_year': {
            **step3,
            **eta_step3,
            'cum_finish_short': eta_totals['finish_short'],
            'pct_of_total': _pct(step3['total'], grand['total']),
            'remaining_after': 0,
            'letters': letter_rows,
            **_mk_urls('has:author missing:year'),
        },
    }
    return payload


def _get_unenriched_waterfall_disk_paths() -> list[Path]:
    paths: list[Path] = [_UNENRICHED_WATERFALL_FILE]
    for _d in (Path('/books_bad'), Path('/volume1/common/Media/Books_bad'), Path(r'U:\Media\Books_bad')):
        try:
            if _d.exists() and _d.is_dir():
                paths.append(_d / '.unenriched_waterfall_cache.json')
                break
        except Exception:
            continue
    return paths


def get_unenriched_books_waterfall_status(force_refresh: bool = False) -> dict:
    """
    Return the Unenriched Books Waterfall breakdown using a fast shared `/tmp` + `/books_bad` + memory cache
    with background stale-while-revalidate so page loads are instant (<20ms) and live refreshes
    never block multiple workers simultaneously—even during NAS Btrfs defragment / data scrub.
    """
    import json as _json
    import os as _os
    import threading as _threading
    import time as _time

    _TTL_FRESH = 600.0    # 10m fresh; after 10m serve cached snapshot immediately (<5ms) & refresh in background
    _TTL_STALE = 86400.0  # Serve stale up to 24h while at most 1 worker refreshes in background
    _LOCK_PATH = Path('/tmp/mylibrary_unenriched_waterfall.lock')

    now_ts = _time.time()
    cached = _UNENRICHED_WATERFALL_CACHE.get('data')

    if not force_refresh:
        if cached and (now_ts - float(cached.get('generated_epoch') or 0.0)) < _TTL_FRESH:
            out = dict(cached)
            out['from_cache'] = True
            return out
        for wf_path in _get_unenriched_waterfall_disk_paths():
            try:
                if wf_path.exists():
                    disk_data = _json.loads(wf_path.read_text(encoding='utf-8'))
                    if isinstance(disk_data, dict) and disk_data.get('totals'):
                        _UNENRICHED_WATERFALL_CACHE['data'] = disk_data
                        cached = disk_data
                        age_s = now_ts - float(disk_data.get('generated_epoch') or 0.0)
                        if age_s < _TTL_FRESH:
                            out = dict(disk_data)
                            out['from_cache'] = True
                            return out
                        if age_s < _TTL_STALE:
                            # Serve immediately (<5ms) and refresh asynchronously in background (cross-worker locked)
                            if not _UNENRICHED_WATERFALL_CACHE.get('refreshing'):
                                def _bg_refresh():
                                    try:
                                        get_unenriched_books_waterfall_status(force_refresh=True)
                                    except Exception:
                                        pass
                                _threading.Thread(target=_bg_refresh, daemon=True).start()
                            out = dict(disk_data)
                            out['from_cache'] = True
                            return out
            except Exception:
                continue

    # Cross-worker non-blocking flock so multiple Gunicorn workers NEVER run overlapping Waterfall scans!
    lock_fh = None
    try:
        import fcntl as _fcntl
        lock_fh = open(_LOCK_PATH, 'w')
        try:
            _fcntl.flock(lock_fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except BlockingIOError:
            lock_fh.close()
            lock_fh = None
            if cached:
                out = dict(cached)
                out['from_cache'] = True
                return out
            if _UNENRICHED_WATERFALL_FILE.exists():
                disk_data = _json.loads(_UNENRICHED_WATERFALL_FILE.read_text(encoding='utf-8'))
                if isinstance(disk_data, dict) and disk_data.get('totals'):
                    disk_data['from_cache'] = True
                    return disk_data
    except Exception:
        lock_fh = None

    try:
        with _UNENRICHED_WATERFALL_LOCK:
            if not force_refresh and _UNENRICHED_WATERFALL_CACHE.get('data'):
                cur_d = _UNENRICHED_WATERFALL_CACHE['data']
                if (_time.time() - float(cur_d.get('generated_epoch') or 0.0)) < _TTL_FRESH:
                    out = dict(cur_d)
                    out['from_cache'] = True
                    return out
            _UNENRICHED_WATERFALL_CACHE['refreshing'] = True
            try:
                from django.db import close_old_connections
                close_old_connections()
                try:
                    fresh = _compute_unenriched_books_waterfall_from_db()
                except RuntimeError:
                    if cached:
                        out = dict(cached)
                        out['from_cache'] = True
                        return out
                    for wf_path in _get_unenriched_waterfall_disk_paths():
                        if wf_path.exists():
                            disk_data = _json.loads(wf_path.read_text(encoding='utf-8'))
                            if isinstance(disk_data, dict) and disk_data.get('totals'):
                                disk_data['from_cache'] = True
                                return disk_data
                    raise
                _UNENRICHED_WATERFALL_CACHE['data'] = fresh
                _UNENRICHED_WATERFALL_CACHE['updated_ts'] = _time.time()
                raw_wf_json = _json.dumps(fresh, ensure_ascii=False)
                for wf_path in _get_unenriched_waterfall_disk_paths():
                    try:
                        tmp_p = wf_path.with_name(f'.{wf_path.name}.{_os.getpid()}.tmp')
                        tmp_p.write_text(raw_wf_json, encoding='utf-8')
                        _os.replace(str(tmp_p), str(wf_path))
                        if wf_path == _UNENRICHED_WATERFALL_FILE:
                            _UNENRICHED_WATERFALL_CACHE['disk_mtime'] = wf_path.stat().st_mtime
                    except Exception:
                        continue
                out = dict(fresh)
                out['from_cache'] = False
                return out
            finally:
                _UNENRICHED_WATERFALL_CACHE['refreshing'] = False
    finally:
        if lock_fh is not None:
            try:
                import fcntl as _fcntl
                _fcntl.flock(lock_fh.fileno(), _fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass


def _get_cached_unenriched_summary(allow_sync: bool = False) -> dict | None:
    """
    Fast helper for `DashboardView` and `StatusDashboardView` so all three pages report
    identical `Needs Enriching / Remaining to Enrich` and `Books` reconciliation counts.
    """
    import json as _json
    import threading as _threading
    import time as _time

    now_ts = _time.time()
    cached = _UNENRICHED_WATERFALL_CACHE.get('data')
    disk_mtime = 0.0
    try:
        if _UNENRICHED_WATERFALL_FILE.exists():
            disk_mtime = _UNENRICHED_WATERFALL_FILE.stat().st_mtime
    except Exception:
        disk_mtime = 0.0

    if (
        not isinstance(cached, dict)
        or not cached.get('reconciliation')
        or (disk_mtime > 0.0 and disk_mtime != float(_UNENRICHED_WATERFALL_CACHE.get('disk_mtime') or 0.0))
    ):
        for wf_path in _get_unenriched_waterfall_disk_paths():
            try:
                if wf_path.exists():
                    disk_d = _json.loads(wf_path.read_text(encoding='utf-8'))
                    if isinstance(disk_d, dict) and disk_d.get('totals'):
                        _UNENRICHED_WATERFALL_CACHE['data'] = disk_d
                        if wf_path == _UNENRICHED_WATERFALL_FILE and disk_mtime > 0.0:
                            _UNENRICHED_WATERFALL_CACHE['disk_mtime'] = disk_mtime
                        cached = disk_d
                        break
            except Exception:
                continue

    if isinstance(cached, dict) and cached.get('totals') and cached.get('reconciliation'):
        age_s = now_ts - float(cached.get('generated_epoch') or 0.0)
        cached_rem = int((cached.get('totals') or {}).get('total') or 0)
        # Use a 3-minute TTL when the remaining queue is small (<= 500 books) so completion
        # reflects quickly on Status Dashboard, while keeping 4h during large backlog churn.
        ttl_s = 1800.0 if (0 < cached_rem <= 500) else 14400.0
        if age_s > ttl_s and not _UNENRICHED_WATERFALL_CACHE.get('refreshing'):
            def _bg():
                from .pg_scanner_db import close_thread_scanner_db as _close_wf_db2
                try:
                    get_unenriched_books_waterfall_status(force_refresh=True)
                except Exception:
                    pass
                finally:
                    _close_wf_db2()
            _threading.Thread(target=_bg, daemon=True).start()
        return cached

    if allow_sync:
        try:
            return get_unenriched_books_waterfall_status(force_refresh=True)
        except Exception:
            return cached if isinstance(cached, dict) else None

    if not _UNENRICHED_WATERFALL_CACHE.get('refreshing'):
        def _bg_warm():
            from .pg_scanner_db import close_thread_scanner_db as _close_wf_db3
            try:
                get_unenriched_books_waterfall_status(force_refresh=True)
            except Exception:
                pass
            finally:
                _close_wf_db3()
        _threading.Thread(target=_bg_warm, daemon=True).start()
    return cached if isinstance(cached, dict) else None


def _get_cached_status_catalog_agg() -> dict | None:
    cs = _DASHBOARD_HEAVY_CACHE.get('catalog_summary')
    if isinstance(cs, dict) and isinstance(cs.get('catalog_agg'), dict) and 'pure_mags_needs_enriching' in cs['catalog_agg']:
        return cs['catalog_agg']
    for p in (
        Path('/books_bad/.status_heavy_cache_v3.json'),
        Path('/volume1/common/Media/Books_bad/.status_heavy_cache_v3.json'),
        Path('/tmp/mylibrary_status_heavy_cache_v3.json'),
        Path('/books_bad/.status_heavy_cache_v2.json'),
        Path('/volume1/common/Media/Books_bad/.status_heavy_cache_v2.json'),
        Path('/tmp/mylibrary_status_heavy_cache_v2.json'),
    ):
        try:
            if p.exists():
                d = json.loads(p.read_text(encoding='utf-8')) or {}
                cs_d = d.get('catalog_summary')
                if isinstance(cs_d, dict) and isinstance(cs_d.get('catalog_agg'), dict) and 'mags_with_cover' in cs_d['catalog_agg']:
                    if 'pure_mags_needs_enriching' in cs_d['catalog_agg']:
                        _DASHBOARD_HEAVY_CACHE['catalog_summary'] = cs_d
                    return cs_d['catalog_agg']
        except Exception:
            continue
    return None


def _is_periodical_only_scope(item_types: list[str] | None, selected_folders: list[str] | None) -> bool:
    types_up = [str(t).strip().upper() for t in (item_types or ()) if str(t).strip()]
    folders_low = [str(f).strip().lower() for f in (selected_folders or ()) if str(f).strip()]
    if types_up == ['MAGAZINE']:
        return True
    if not types_up and folders_low and all(f in ('periodicals', 'archive-x') for f in folders_low):
        return True
    return False


def _is_audio_only_scope(item_types: list[str] | None, shelf: str | None = None) -> bool:
    types_up = {str(t).strip().upper() for t in (item_types or ()) if str(t).strip()}
    if types_up and types_up.issubset({'AUDIBLE', 'AUDIOBOOK'}):
        return True
    if not types_up and str(shelf or '').strip().lower() in ('audiobooks', 'nas_audiobooks'):
        return True
    return False


def _is_kindle_only_scope(item_types: list[str] | None) -> bool:
    types_up = [str(t).strip().upper() for t in (item_types or ()) if str(t).strip()]
    return types_up == ['KINDLE']


def _has_any_cover_q() -> Q:
    return (
        (Q(cover_thumbnail__isnull=False) & ~Q(cover_thumbnail=''))
        | (Q(cover_image_url__isnull=False) & ~Q(cover_image_url=''))
    )


def _audio_enriched_q() -> Q:
    return _has_any_cover_q() & Q(description__isnull=False) & ~Q(description='')


def _audio_needs_enriching_q() -> Q:
    return ~_audio_enriched_q()


def _kindle_enriched_q() -> Q:
    return _has_any_cover_q()


def _kindle_needs_enriching_q() -> Q:
    return ~_has_any_cover_q()


_PERIODICAL_CHECKED_TABLE_READY = False


def _ensure_periodical_checked_table() -> None:
    global _PERIODICAL_CHECKED_TABLE_READY
    if _PERIODICAL_CHECKED_TABLE_READY:
        return
    try:
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS periodical_non_ai_checked (
                    catalog_item_id UUID PRIMARY KEY,
                    checked_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                    cover_added BOOLEAN DEFAULT FALSE,
                    toc_entries_added INTEGER DEFAULT 0,
                    metadata_updated BOOLEAN DEFAULT FALSE,
                    extract_method VARCHAR(64) DEFAULT ''
                )
                """
            )
        _PERIODICAL_CHECKED_TABLE_READY = True
    except Exception:
        pass


_PERIODICAL_ALREADY_PROCESSED_SUBSQL = (
    "SELECT pnc.catalog_item_id FROM periodical_non_ai_checked pnc WHERE pnc.catalog_item_id IS NOT NULL "
    "UNION "
    "SELECT fl_pf.catalog_item_id FROM processed_files pf "
    "JOIN catalog_filelocation fl_pf ON fl_pf.file_path = pf.file_path "
    "WHERE fl_pf.catalog_item_id IS NOT NULL AND ("
    "  (pf.file_path >= '/periodicals/' AND pf.file_path < '/periodicals0') "
    "  OR (pf.file_path >= '/xAdult/' AND pf.file_path < '/xAdult0') "
    "  OR (pf.file_path >= '/toMags/' AND pf.file_path < '/toMags0') "
    "  OR (pf.file_path >= '/xtoAdult/' AND pf.file_path < '/xtoAdult0')"
    ") "
    "UNION "
    "SELECT fl_inv.catalog_item_id FROM catalog_filelocation fl_inv "
    "WHERE fl_inv.catalog_item_id IS NOT NULL AND fl_inv.is_invalid = TRUE "
    "AND fl_inv.library_name IN ('Periodicals', 'NAS Periodicals', 'Archive-X', 'NAS Archive-X')"
)


def _periodical_has_cover_q() -> Q:
    _ensure_periodical_checked_table()
    from django.db.models.expressions import RawSQL
    return (
        (Q(cover_thumbnail__isnull=False) & ~Q(cover_thumbnail=''))
        | (Q(cover_image_url__isnull=False) & ~Q(cover_image_url=''))
        | Q(
            id__in=RawSQL(
                "SELECT fl_pf.catalog_item_id FROM processed_files pf "
                "JOIN catalog_filelocation fl_pf ON fl_pf.file_path = pf.file_path "
                "WHERE fl_pf.catalog_item_id IS NOT NULL AND pf.status = 'SUCCESS' AND ("
                "  (pf.file_path >= '/periodicals/' AND pf.file_path < '/periodicals0') "
                "  OR (pf.file_path >= '/xAdult/' AND pf.file_path < '/xAdult0')"
                ")",
                [],
            )
        )
    )


def _periodical_missing_cover_q() -> Q:
    _ensure_periodical_checked_table()
    from django.db.models.expressions import RawSQL
    return (
        (Q(cover_thumbnail__isnull=True) | Q(cover_thumbnail=''))
        & (Q(cover_image_url__isnull=True) | Q(cover_image_url=''))
        & ~Q(id__in=RawSQL(_PERIODICAL_ALREADY_PROCESSED_SUBSQL, []))
    )


def _periodical_unorganized_q() -> Q:
    return Q(authors__isnull=True) | Q(authors='') | Q(authors__in=['Unknown Author', 'Unorganized'])


def _resolve_needs_enriching_books_count(books_count: int, excl_cnt: int, cyc_rem: int) -> int:
    """
    Return the unified `Needs Enriching` book count across Catalog Search, Status Dashboard,
    and Unenriched Waterfall Status.
    """
    unr = _get_cached_unenriched_summary(allow_sync=False)
    if isinstance(unr, dict) and isinstance(unr.get('totals'), dict):
        tot = int(unr['totals'].get('total') or 0)
        if tot >= 0:
            return tot
    actual_remaining = max(0, int(books_count or 0) - int(excl_cnt or 0))
    if actual_remaining > 0 and (cyc_rem <= 0 or cyc_rem > actual_remaining):
        return actual_remaining
    return cyc_rem or actual_remaining


class UnenrichedStatusDashboardView(_VxSessionDispatchMixin, TemplateView):
    """
    Dedicated `/mylibrary/unenrichedstatus/` waterfall breakdown of remaining books to enrich:
    1. Unknown Author -> 2. Known Author + Year -> 3. Known Author + No Year -> 4. First Letter of Filename.
    """
    template_name = 'catalog/unenriched_status.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        force_ref = str(self.request.GET.get('refresh') or '').strip().lower() in ('1', 'true', 'yes')
        context['vx_unlocked'] = bool(self.request.session.get('vx_unlocked', False))
        context['report'] = get_unenriched_books_waterfall_status(force_refresh=force_ref)
        return context


class UnenrichedStatusAPIView(APIView):
    """
    JSON API endpoint (`/mylibrary/api/unenriched-status/`) for live refresh on Unenriched Status Dashboard.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        force_ref = str(request.GET.get('refresh') or '').strip().lower() in ('1', 'true', 'yes')
        return Response(get_unenriched_books_waterfall_status(force_refresh=force_ref))


class AIUsageDashboardView(_VxSessionDispatchMixin, TemplateView):
    """
    Dedicated `/mylibrary/ai-usage/` dashboard showing live Gemini AI spend, token usage,
    batch queue status, all AI integration points, and instant Suspend / Resume controls.
    """
    template_name = 'catalog/ai_usage.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from .opds import get_ai_usage_dashboard_data
        try:
            days = int(self.request.GET.get('days', 30))
        except (ValueError, TypeError):
            days = 30
        vx_unlocked = bool(self.request.session.get('vx_unlocked', False))
        report = get_ai_usage_dashboard_data(days=days, vx_unlocked=vx_unlocked)
        context['vx_unlocked'] = vx_unlocked
        context['report'] = report
        context['report_json'] = json.dumps(report, ensure_ascii=False)
        return context


class AIUsageAPIView(APIView):
    """
    JSON API endpoint (`/mylibrary/api/ai-usage/`) for live AI Usage telemetry and
    instant Suspend / Resume / Budget & Model configuration updates.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .opds import get_ai_usage_dashboard_data
        try:
            days = int(request.GET.get('days', 30))
        except (ValueError, TypeError):
            days = 30
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        return Response(get_ai_usage_dashboard_data(days=days, vx_unlocked=vx_unlocked))

    def post(self, request):
        from .opds import update_ai_control_settings
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        body = request.data if isinstance(request.data, dict) else {}
        action = str(body.get('action') or '').strip().lower()
        max_daily_cost = body.get('max_daily_cost_usd')
        if max_daily_cost is not None and str(max_daily_cost).strip() != '':
            try:
                max_daily_cost = float(max_daily_cost)
            except (ValueError, TypeError):
                return Response({'ok': False, 'error': 'Invalid max_daily_cost_usd value.'}, status=400)
        else:
            max_daily_cost = None
        gemini_model = body.get('gemini_model')
        if gemini_model is not None:
            gemini_model = str(gemini_model).strip() or None
        bypass_days = body.get('bypass_days')
        if bypass_days is not None and str(bypass_days).strip() != '':
            try:
                bypass_days = int(bypass_days)
            except (ValueError, TypeError):
                return Response({'ok': False, 'error': 'Invalid bypass_days value.'}, status=400)
        else:
            bypass_days = None
        clear_bypass = bool(body.get('clear_bypass', False))
        reason = str(body.get('reason') or '').strip()

        res = update_ai_control_settings(
            action=action,
            max_daily_cost_usd=max_daily_cost,
            gemini_model=gemini_model,
            bypass_days=bypass_days,
            clear_bypass=clear_bypass,
            reason=reason,
            vx_unlocked=vx_unlocked,
        )
        status_code = 200 if res.get('ok') else 400
        return Response(res, status=status_code)


def _format_human_bytes(num_bytes: int | float) -> str:
    val = float(num_bytes or 0)
    if val <= 0:
        return '0 B'
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if val < 1024.0 or unit == 'TB':
            return f"{val:.2f} {unit}" if unit in ('GB', 'TB') else (f"{val:.1f} {unit}" if unit == 'MB' else f"{int(round(val))} {unit}")
        val /= 1024.0
    return f"{val:.2f} TB"


def _format_human_duration(seconds: int | float) -> str:
    sec = max(0, int(round(float(seconds or 0))))
    hrs, rem = divmod(sec, 3600)
    mins, s = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h {mins:02d}m {s:02d}s"
    if mins > 0:
        return f"{mins}m {s:02d}s"
    return f"{s}s"


def _resolve_backup_paths() -> dict:
    base_dir = Path(settings.BASE_DIR)
    backup_root = None
    for cand in (Path('/backups'), Path('/volume1/syspool_backup/MyLibrary')):
        try:
            if cand.exists() and cand.is_dir():
                backup_root = cand
                break
        except Exception:
            continue
    app_logs_dir = base_dir / 'nas_scanner' / 'logs'
    status_candidates: list[Path] = []
    log_candidates: list[Path] = []
    if backup_root is not None:
        status_candidates.append(backup_root / 'latest_status.json')
        log_candidates.append(backup_root / 'logs' / 'backup.log')
    status_candidates.append(app_logs_dir / 'backup_status.json')
    log_candidates.append(app_logs_dir / 'backup.log')
    return {
        'backup_root': backup_root,
        'app_logs_dir': app_logs_dir,
        'status_candidates': status_candidates,
        'log_candidates': log_candidates,
        'trigger_flag': app_logs_dir / 'trigger_backup.flag',
    }


def _get_backup_summary_pill() -> dict:
    """Fast summary pill for Status Dashboard showing latest backup verification state."""
    paths = _resolve_backup_paths()
    status_data: dict = {}
    for sp in paths['status_candidates']:
        try:
            if sp.exists():
                status_data = json.loads(sp.read_text(encoding='utf-8')) or {}
                if status_data:
                    break
        except Exception:
            continue

    is_running = False
    backup_root = paths['backup_root']
    if backup_root is not None:
        try:
            stg = backup_root / '.staging'
            if stg.exists():
                now_ep = datetime.now(tz=timezone.utc).timestamp()
                for child in stg.iterdir():
                    if child.is_dir() and (now_ep - child.stat().st_mtime) < 28800:
                        is_running = True
                        break
        except Exception:
            pass
    if not is_running and paths['trigger_flag'].exists():
        is_running = True

    updated_raw = str(status_data.get('updated_at') or '')
    updated_est = _format_est_timestamp(updated_raw, include_tz=True) if updated_raw else ''
    size_bytes = int(status_data.get('latest_size_bytes') or 0)
    daily_snaps = list(status_data.get('daily_snapshots') or [])
    weekly_snaps = list(status_data.get('weekly_snapshots') or [])
    return {
        'configured': bool(status_data or backup_root),
        'ok': bool(status_data.get('ok', False)),
        'is_running': is_running,
        'message': str(status_data.get('message') or ('Backup in progress...' if is_running else 'No backup recorded yet')),
        'updated_at_est': updated_est,
        'size_human': _format_human_bytes(size_bytes),
        'duration_human': _format_human_duration(int(status_data.get('duration_seconds') or 0)),
        'daily_count': len(daily_snaps),
        'daily_target': int(status_data.get('daily_retention_target') or 2),
        'weekly_count': len(weekly_snaps),
        'weekly_target': int(status_data.get('weekly_retention_target') or 2),
        'url': '/mylibrary/backups/',
    }


def _read_snapshot_details(snap_dir: Path, tier: str, is_latest: bool) -> dict:
    manifest: dict = {}
    sha_map: dict[str, str] = {}
    try:
        mf = snap_dir / 'manifest.json'
        if mf.exists():
            manifest = json.loads(mf.read_text(encoding='utf-8')) or {}
    except Exception:
        manifest = {}
    try:
        sf = snap_dir / 'SHA256SUMS'
        if sf.exists():
            for ln in sf.read_text(encoding='utf-8', errors='replace').splitlines():
                parts = ln.strip().split(None, 1)
                if len(parts) == 2:
                    fname = parts[1].lstrip('./').strip()
                    sha_map[fname] = parts[0].strip()
    except Exception:
        pass

    raw_files = manifest.get('files')
    if not isinstance(raw_files, dict) or not raw_files:
        raw_files = {}
        try:
            for f in sorted(snap_dir.iterdir(), key=lambda x: x.name):
                if f.is_file():
                    raw_files[f.name] = f.stat().st_size
        except Exception:
            pass

    file_rows = []
    calc_total = 0
    for fn, sz in sorted(raw_files.items(), key=lambda kv: (-int(kv[1] or 0), kv[0])):
        b_sz = int(sz or 0)
        calc_total += b_sz
        sha_full = sha_map.get(fn, '')
        file_rows.append({
            'name': fn,
            'size_bytes': b_sz,
            'size_human': _format_human_bytes(b_sz),
            'sha256': sha_full,
            'sha256_short': sha_full[:16] if sha_full else '',
        })

    tot_bytes = int(manifest.get('total_size_bytes') or calc_total or 0)
    dur_sec = int(manifest.get('duration_seconds') or 0)
    created_utc = str(manifest.get('created_at_utc') or '')
    if not created_utc:
        try:
            created_utc = datetime.fromtimestamp(snap_dir.stat().st_mtime, tz=timezone.utc).isoformat()
        except Exception:
            created_utc = ''

    bookdb_counts = manifest.get('bookdb_counts') or {}
    host_path = f"/volume1/syspool_backup/MyLibrary/{'daily' if tier == 'DAILY' else 'weekly'}/{snap_dir.name}"
    return {
        'name': snap_dir.name,
        'tier': tier,
        'is_latest': is_latest,
        'host_path': host_path,
        'snapshot_date': str(manifest.get('snapshot_date') or ''),
        'snapshot_timestamp': str(manifest.get('snapshot_timestamp') or ''),
        'iso_week': str(manifest.get('iso_week') or ''),
        'backup_mode': str(manifest.get('backup_mode') or ''),
        'base_snapshot': str(manifest.get('base_snapshot') or ''),
        'created_at_est': _format_est_timestamp(created_utc, include_tz=True),
        'verified': bool(manifest.get('verified', bool(sha_map))),
        'checksum_count': len(sha_map),
        'duration_seconds': dur_sec,
        'duration_human': _format_human_duration(dur_sec),
        'total_size_bytes': tot_bytes,
        'total_size_human': _format_human_bytes(tot_bytes),
        'catalog_items': int(bookdb_counts.get('catalog_catalogitem') or 0),
        'processed_files': int(bookdb_counts.get('processed_files') or 0),
        'files': file_rows,
        'restore_examples': manifest.get('restore_examples') or {
            'verify_bookdb': 'docker exec -i devstack_postgres pg_restore --list < BookDB.dump | head -n 40',
            'restore_bookdb': 'docker exec -i devstack_postgres pg_restore -U admin -d BookDB --clean --if-exists --no-owner < BookDB.dump',
            'restore_app_configs': 'tar -xzf mylibrary_app.tar.gz -C /volume1/common/',
        },
    }


def _parse_backup_log_history(log_lines: list[str]) -> list[dict]:
    runs: list[dict] = []
    cur: dict | None = None
    ts_re = re.compile(r'^\[([^\]]+)\]\s*(.*)$')
    start_re = re.compile(r'Starting MyLibrary NAS Backup \(date=([^,]+),\s*week=([^,]+)')
    step_re = re.compile(r'^\[(\d+/6)\]\s*(.*)$')
    counts_re = re.compile(r'BookDB counts:\s*catalog_items=(\d+),\s*processed_files=(\d+)')
    succ_re = re.compile(r'SUCCESS:\s*Backup finished in (\d+)s\s*\(size=([^\)]+)\)')
    err_re = re.compile(r'ERROR:\s*(.*)$')

    for raw_ln in log_lines:
        m = ts_re.match(raw_ln.strip())
        if not m:
            continue
        raw_ts, body = m.group(1).strip(), m.group(2).strip()
        m_st = start_re.search(body)
        if m_st:
            if cur is not None:
                if cur['status'] == 'RUNNING':
                    cur['status'] = 'INTERRUPTED'
                    cur['summary'] = 'Superseded by newer backup run before completion'
                runs.append(cur)
            cur = {
                'started_at': raw_ts,
                'finished_at': '',
                'date': m_st.group(1).strip(),
                'iso_week': m_st.group(2).strip(),
                'status': 'RUNNING',
                'last_step': 'Initializing',
                'catalog_items': 0,
                'processed_files': 0,
                'duration_seconds': 0,
                'duration_human': '—',
                'size_human': '—',
                'promoted_weekly': False,
                'summary': 'In progress...',
            }
            continue
        if cur is None:
            continue
        m_step = step_re.match(body)
        if m_step:
            cur['last_step'] = f"[{m_step.group(1)}] {m_step.group(2)}"
            continue
        m_cnt = counts_re.search(body)
        if m_cnt:
            cur['catalog_items'] = int(m_cnt.group(1))
            cur['processed_files'] = int(m_cnt.group(2))
            continue
        if 'Promoted verified weekly snapshot' in body:
            cur['promoted_weekly'] = True
            continue
        m_ok = succ_re.search(body)
        if m_ok:
            dur_s = int(m_ok.group(1))
            cur['status'] = 'SUCCESS'
            cur['finished_at'] = raw_ts
            cur['duration_seconds'] = dur_s
            cur['duration_human'] = _format_human_duration(dur_s)
            cur['size_human'] = m_ok.group(2).strip()
            cur['last_step'] = '[6/6] Verified & Promoted'
            cur['summary'] = 'All 6 stages verified (pg_verifybackup + SQLite quick_check + SHA-256)'
            continue
        m_er = err_re.search(body)
        if m_er:
            cur['status'] = 'FAILED'
            cur['finished_at'] = raw_ts
            cur['summary'] = m_er.group(1).strip()

    if cur is not None:
        runs.append(cur)
    runs.reverse()
    return runs[:20]


def get_backup_activity_data() -> dict:
    now_dt = datetime.now(tz=_EST_TZ)
    paths = _resolve_backup_paths()
    backup_root = paths['backup_root']

    status_data: dict = {}
    for sp in paths['status_candidates']:
        try:
            if sp.exists():
                status_data = json.loads(sp.read_text(encoding='utf-8')) or {}
                if status_data:
                    break
        except Exception:
            continue

    log_lines: list[str] = []
    for lp in paths['log_candidates']:
        try:
            if lp.exists():
                with lp.open('rb') as fh:
                    fh.seek(0, os.SEEK_END)
                    fsize = fh.tell()
                    fh.seek(max(0, fsize - 256 * 1024), os.SEEK_SET)
                    txt = fh.read().decode('utf-8', errors='replace')
                log_lines = [ln.rstrip() for ln in txt.splitlines() if ln.strip()]
                if log_lines:
                    break
        except Exception:
            continue

    daily_snapshots: list[dict] = []
    weekly_snapshots: list[dict] = []
    active_stage: dict | None = None

    if backup_root is not None:
        daily_dir = backup_root / 'daily'
        weekly_dir = backup_root / 'weekly'
        latest_daily_name = ''
        latest_weekly_name = ''
        try:
            if (daily_dir / 'latest').is_symlink():
                latest_daily_name = Path(os.readlink(daily_dir / 'latest')).name
        except Exception:
            pass
        try:
            if (weekly_dir / 'latest').is_symlink():
                latest_weekly_name = Path(os.readlink(weekly_dir / 'latest')).name
        except Exception:
            pass

        try:
            if daily_dir.exists():
                d_dirs = sorted(
                    [d for d in daily_dir.iterdir() if d.is_dir() and d.name.startswith('daily_')],
                    key=lambda x: x.name,
                    reverse=True,
                )
                if not latest_daily_name and d_dirs:
                    latest_daily_name = d_dirs[0].name
                for d in d_dirs:
                    daily_snapshots.append(_read_snapshot_details(d, 'DAILY', d.name == latest_daily_name))
        except Exception:
            pass

        try:
            if weekly_dir.exists():
                w_dirs = sorted(
                    [d for d in weekly_dir.iterdir() if d.is_dir() and d.name.startswith('weekly_')],
                    key=lambda x: x.name,
                    reverse=True,
                )
                if not latest_weekly_name and w_dirs:
                    latest_weekly_name = w_dirs[0].name
                for d in w_dirs:
                    weekly_snapshots.append(_read_snapshot_details(d, 'WEEKLY', d.name == latest_weekly_name))
        except Exception:
            pass

        try:
            stg_root = backup_root / '.staging'
            if stg_root.exists():
                stg_dirs = sorted(
                    [d for d in stg_root.iterdir() if d.is_dir()],
                    key=lambda x: x.stat().st_mtime,
                    reverse=True,
                )
                if stg_dirs:
                    newest_stg = stg_dirs[0]
                    age_sec = max(0, int(now_dt.timestamp() - newest_stg.stat().st_mtime))
                    if age_sec < 28800:
                        stg_bytes = 0
                        stg_files = []
                        for f in sorted(newest_stg.iterdir(), key=lambda x: x.name):
                            if f.is_file():
                                fsz = f.stat().st_size
                                stg_bytes += fsz
                                stg_files.append({'name': f.name, 'size_human': _format_human_bytes(fsz)})
                        m_ep = re.search(r'run_(\d{4}-\d{2}-\d{2}_\d{6})_', newest_stg.name)
                        started_est = ''
                        elapsed_sec = age_sec
                        if m_ep:
                            try:
                                sdt = datetime.strptime(m_ep.group(1), '%Y-%m-%d_%H%M%S').replace(tzinfo=_EST_TZ)
                                started_est = sdt.strftime('%Y-%m-%d %H:%M:%S %Z')
                                elapsed_sec = max(0, int((now_dt - sdt).total_seconds()))
                            except Exception:
                                pass
                        active_stage = {
                            'stage_name': newest_stg.name,
                            'started_at_est': started_est,
                            'elapsed_seconds': elapsed_sec,
                            'elapsed_human': _format_human_duration(elapsed_sec),
                            'staged_bytes': stg_bytes,
                            'staged_size_human': _format_human_bytes(stg_bytes),
                            'files': stg_files,
                        }
        except Exception:
            pass

    if not daily_snapshots and status_data.get('daily_snapshots'):
        for idx, sname in enumerate(reversed(list(status_data.get('daily_snapshots') or []))):
            daily_snapshots.append({
                'name': sname,
                'tier': 'DAILY',
                'is_latest': idx == 0,
                'host_path': f'/volume1/syspool_backup/MyLibrary/daily/{sname}',
                'snapshot_date': sname[6:16] if len(sname) >= 16 else '',
                'snapshot_timestamp': sname[6:] if len(sname) > 6 else sname,
                'iso_week': '',
                'created_at_est': _format_est_timestamp(status_data.get('updated_at'), include_tz=True) if idx == 0 else '',
                'verified': bool(status_data.get('ok', True)),
                'checksum_count': 6,
                'duration_seconds': int(status_data.get('duration_seconds') or 0) if idx == 0 else 0,
                'duration_human': _format_human_duration(int(status_data.get('duration_seconds') or 0)) if idx == 0 else '—',
                'total_size_bytes': int(status_data.get('latest_size_bytes') or 0) if idx == 0 else 0,
                'total_size_human': _format_human_bytes(int(status_data.get('latest_size_bytes') or 0)) if idx == 0 else '—',
                'catalog_items': 0,
                'processed_files': 0,
                'files': [],
                'restore_examples': {},
            })

    if not weekly_snapshots and status_data.get('weekly_snapshots'):
        for idx, sname in enumerate(reversed(list(status_data.get('weekly_snapshots') or []))):
            weekly_snapshots.append({
                'name': sname,
                'tier': 'WEEKLY',
                'is_latest': idx == 0,
                'host_path': f'/volume1/syspool_backup/MyLibrary/weekly/{sname}',
                'snapshot_date': sname[-10:] if len(sname) >= 10 else '',
                'snapshot_timestamp': sname,
                'iso_week': sname[7:15] if len(sname) >= 15 else '',
                'created_at_est': _format_est_timestamp(status_data.get('updated_at'), include_tz=True) if idx == 0 else '',
                'verified': bool(status_data.get('ok', True)),
                'checksum_count': 6,
                'duration_seconds': int(status_data.get('duration_seconds') or 0) if idx == 0 else 0,
                'duration_human': _format_human_duration(int(status_data.get('duration_seconds') or 0)) if idx == 0 else '—',
                'total_size_bytes': int(status_data.get('latest_size_bytes') or 0) if idx == 0 else 0,
                'total_size_human': _format_human_bytes(int(status_data.get('latest_size_bytes') or 0)) if idx == 0 else '—',
                'catalog_items': 0,
                'processed_files': 0,
                'files': [],
                'restore_examples': {},
            })

    run_history = _parse_backup_log_history(log_lines)
    trigger_pending = paths['trigger_flag'].exists()
    is_running = bool(active_stage is not None or trigger_pending or (run_history and run_history[0]['status'] == 'RUNNING' and not status_data.get('updated_at')))
    if run_history and run_history[0]['status'] == 'RUNNING' and active_stage is None and not trigger_pending:
        run_history[0]['status'] = 'INTERRUPTED'

    # Schedule: Daily at 03:15 AM EST (Synology Task Scheduler ID 4), Sunday weekly promotion
    next_daily_dt = now_dt.replace(hour=3, minute=15, second=0, microsecond=0)
    if next_daily_dt <= now_dt:
        next_daily_dt += timedelta(days=1)
    next_daily_in_sec = max(0, int((next_daily_dt - now_dt).total_seconds()))

    days_until_sunday = (7 - next_daily_dt.isoweekday()) % 7
    next_weekly_dt = next_daily_dt + timedelta(days=days_until_sunday)

    latest_snap = daily_snapshots[0] if daily_snapshots else (weekly_snapshots[0] if weekly_snapshots else None)
    latest_size_bytes = int((latest_snap or {}).get('total_size_bytes') or status_data.get('latest_size_bytes') or 0)
    latest_dur_sec = int((latest_snap or {}).get('duration_seconds') or status_data.get('duration_seconds') or 0)
    updated_raw = str(status_data.get('updated_at') or '')
    updated_est = _format_est_timestamp(updated_raw, include_tz=True) if updated_raw else str((latest_snap or {}).get('created_at_est') or '—')

    disk_free_human = ''
    disk_total_human = ''
    disk_used_pct = 0.0
    if backup_root is not None:
        try:
            import shutil as _shutil
            du = _shutil.disk_usage(backup_root)
            disk_free_human = _format_human_bytes(du.free)
            disk_total_human = _format_human_bytes(du.total)
            disk_used_pct = round(((du.total - du.free) / du.total) * 100.0, 1) if du.total > 0 else 0.0
        except Exception:
            pass

    return {
        'ok': True,
        'generated_at': now_dt.strftime('%Y-%m-%d %H:%M:%S %Z'),
        'backup_ok': bool(status_data.get('ok', bool(latest_snap))),
        'status_message': (
            'Backup queued — starting within 60s...'
            if trigger_pending and not active_stage
            else (
                f"Backup running ({active_stage['staged_size_human']} staged, {active_stage['elapsed_human']} elapsed)"
                if active_stage
                else str(status_data.get('message') or ('Verified backup available' if latest_snap else 'No backup run found yet'))
            )
        ),
        'is_running': is_running,
        'trigger_pending': trigger_pending,
        'active_stage': active_stage,
        'last_completed_est': updated_est,
        'latest_size_bytes': latest_size_bytes,
        'latest_size_human': _format_human_bytes(latest_size_bytes),
        'latest_duration_seconds': latest_dur_sec,
        'latest_duration_human': _format_human_duration(latest_dur_sec),
        'latest_catalog_items': int((latest_snap or {}).get('catalog_items') or (run_history[0]['catalog_items'] if run_history else 0)),
        'latest_processed_files': int((latest_snap or {}).get('processed_files') or (run_history[0]['processed_files'] if run_history else 0)),
        'daily_retention_target': int(status_data.get('daily_retention_target') or 2),
        'weekly_retention_target': int(status_data.get('weekly_retention_target') or 2),
        'daily_count': len(daily_snapshots),
        'weekly_count': len(weekly_snapshots),
        'daily_snapshots': daily_snapshots,
        'weekly_snapshots': weekly_snapshots,
        'schedule': {
            'task_name': 'MyLibrary Daily & Weekly Backup (Synology Task Scheduler)',
            'daily_time_est': '03:15 AM EST',
            'weekly_policy': 'Every Sunday — PostgreSQL 18 FULL pg_basebackup (throttled 64 MB/s, pg_verifybackup, up to 2 weeks)',
            'daily_policy': 'Mon–Sat — PostgreSQL 18 INCREMENTAL pg_basebackup anchored to weekly full (rotating 2 verified copies)',
            'next_daily_at': next_daily_dt.strftime('%Y-%m-%d %H:%M:%S %Z'),
            'next_daily_iso': next_daily_dt.isoformat(),
            'next_daily_in_seconds': next_daily_in_sec,
            'next_daily_countdown': _format_human_duration(next_daily_in_sec),
            'next_weekly_at': next_weekly_dt.strftime('%Y-%m-%d %H:%M %Z'),
        },
        'storage': {
            'backup_root': '/volume1/syspool_backup/MyLibrary',
            'mounted_in_web': backup_root is not None,
            'disk_free_human': disk_free_human,
            'disk_total_human': disk_total_human,
            'disk_used_pct': disk_used_pct,
        },
        'run_history': run_history,
        'log_lines': log_lines[-120:],
    }


def trigger_backup_run(force_weekly: bool = False) -> dict:
    paths = _resolve_backup_paths()
    flag_path: Path = paths['trigger_flag']
    try:
        flag_path.parent.mkdir(parents=True, exist_ok=True)
        mode_val = 'force_weekly' if force_weekly else 'daily'
        flag_path.write_text(f"{mode_val}\n", encoding='utf-8')
        return {
            'ok': True,
            'mode': mode_val,
            'message': (
                'Queued Daily + Weekly Backup promotion (starts within 60 seconds; existing backups stay untouched until 100% verified).'
                if force_weekly
                else 'Queued Daily Backup run (starts within 60 seconds; existing backups stay untouched until 100% verified).'
            ),
        }
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}


class BackupActivityDashboardView(_VxSessionDispatchMixin, TemplateView):
    """
    Dedicated `/mylibrary/backups/` dashboard displaying Daily & Weekly NAS backup inventory,
    verification checksums, protected BookDB row counts, schedule countdown, run history,
    live backup.log console, and manual Run Backup Now controls.
    """
    template_name = 'catalog/backup_activity.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        vx_unlocked = bool(self.request.session.get('vx_unlocked', False))
        report = get_backup_activity_data()
        context['vx_unlocked'] = vx_unlocked
        context['report'] = report
        context['report_json'] = json.dumps(report, ensure_ascii=False)
        return context


class BackupActivityAPIView(APIView):
    """
    JSON API endpoint (`/mylibrary/api/backups/`) for live Backup Activity polling and manual backup triggering.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return Response(get_backup_activity_data())

    def post(self, request):
        body = request.data if isinstance(request.data, dict) else {}
        action = str(body.get('action') or '').strip().lower()
        if action not in ('run_daily', 'run_weekly', 'trigger_backup'):
            return Response({'ok': False, 'error': f'Unsupported action: {action}'}, status=400)
        res = trigger_backup_run(force_weekly=(action == 'run_weekly'))
        payload = get_backup_activity_data()
        return Response({'ok': res.get('ok', False), 'trigger': res, 'report': payload}, status=200 if res.get('ok') else 500)


def _get_scanner_db_path() -> Path:
    base_dir = Path(settings.BASE_DIR)
    nas_scanner_dir = base_dir / 'nas_scanner'
    if not (nas_scanner_dir / 'scanner_state.db').exists() and (base_dir / 'scanner' / 'scanner_state.db').exists():
        return base_dir / 'scanner' / 'scanner_state.db'
    return nas_scanner_dir / 'scanner_state.db'


class ConversionItemsAPIView(APIView):
    """
    Interactive API endpoint to browse, filter, search, and re-queue epubmeta conversion
    and quarantine records from scanner_state.db (`processed_files`).
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        status_filter = (request.GET.get('status') or 'ALL').strip().upper()
        type_filter = (request.GET.get('type') or 'ALL').strip().upper()
        query = (request.GET.get('q') or '').strip()
        try:
            limit = min(max(int(request.GET.get('limit', 50)), 1), 250)
        except ValueError:
            limit = 50
        try:
            offset = max(int(request.GET.get('offset', 0)), 0)
        except ValueError:
            offset = 0

        if not vx_unlocked and type_filter == 'ARCHIVE_X':
            return Response({
                'total': 0,
                'status': status_filter,
                'type': type_filter,
                'query': query,
                'limit': limit,
                'offset': offset,
                'items': [],
            })

        # Catalog-backed Explorer mode for non-book types (MAGAZINE, ARCHIVE_X, KINDLE, AUDIBLE)
        if type_filter in ('MAGAZINE', 'ARCHIVE_X', 'KINDLE', 'AUDIBLE', 'AUDIOBOOK'):
            try:
                from django.db import connection as _dj_conn
                with _dj_conn.cursor() as _cur:
                    has_pnc = False
                    if type_filter in ('MAGAZINE', 'ARCHIVE_X'):
                        _cur.execute("SELECT to_regclass('public.periodical_non_ai_checked') IS NOT NULL")
                        _r_reg = _cur.fetchone()
                        has_pnc = bool(_r_reg and _r_reg[0])

                    p_where = []
                    p_params = []
                    vx_exists_sql = (
                        "EXISTS (SELECT 1 FROM catalog_filelocation flx "
                        "WHERE flx.catalog_item_id = ci.id "
                        "AND (flx.library_name IN ('Archive-X', 'NAS Archive-X') "
                        "OR flx.file_path LIKE %s OR flx.file_path LIKE %s))"
                    )

                    if type_filter == 'ARCHIVE_X':
                        p_where.append(vx_exists_sql)
                        p_params.extend(['/xAdult/%', '/xtoAdult/%'])
                    elif type_filter == 'MAGAZINE':
                        p_where.append("ci.item_type = 'MAGAZINE'")
                        p_where.append(f"NOT {vx_exists_sql}")
                        p_params.extend(['/xAdult/%', '/xtoAdult/%'])
                    elif type_filter == 'KINDLE':
                        p_where.append("ci.item_type = 'KINDLE'")
                    else:
                        p_where.append("ci.item_type IN ('AUDIBLE', 'AUDIOBOOK')")

                    has_cov_sql = "((ci.cover_thumbnail IS NOT NULL AND ci.cover_thumbnail <> '') OR (ci.cover_image_url IS NOT NULL AND ci.cover_image_url <> ''))"
                    if status_filter == 'SUCCESS':
                        p_where.append(has_cov_sql)
                    elif status_filter in ('NO_ISBN', 'NOT_FOUND'):
                        p_where.append(f"(NOT {has_cov_sql} OR ci.authors = 'Unorganized')")
                    elif status_filter == 'QUARANTINED':
                        p_where.append("EXISTS (SELECT 1 FROM catalog_filelocation flq WHERE flq.catalog_item_id = ci.id AND flq.is_invalid = TRUE)")
                    elif status_filter == 'HAS_DRM':
                        p_where.append("EXISTS (SELECT 1 FROM catalog_filelocation fld WHERE fld.catalog_item_id = ci.id AND fld.has_drm = TRUE)")
                    elif status_filter == 'ATTENTION':
                        p_where.append("EXISTS (SELECT 1 FROM catalog_filelocation fla WHERE fla.catalog_item_id = ci.id AND (fla.is_invalid = TRUE OR fla.has_drm = TRUE))")
                    elif status_filter in ('NEEDS_REVIEW', 'PENDING_AI_BATCH', 'FAILED', 'IGNORED'):
                        return Response({
                            'total': 0,
                            'status': status_filter,
                            'type': type_filter,
                            'query': query,
                            'limit': limit,
                            'offset': offset,
                            'items': [],
                        })

                    if query:
                        lq = f"%{query}%"
                        p_where.append(
                            "(ci.title ILIKE %s OR ci.authors ILIKE %s OR COALESCE(ci.isbn, '') ILIKE %s "
                            "OR COALESCE(ci.asin, '') ILIKE %s OR EXISTS ("
                            "SELECT 1 FROM catalog_filelocation fls WHERE fls.catalog_item_id = ci.id "
                            "AND (fls.file_name ILIKE %s OR fls.file_path ILIKE %s)))"
                        )
                        p_params.extend([lq] * 6)

                    where_sql_cat = "WHERE " + " AND ".join(p_where)

                    # Fast cached total when unfiltered by search query
                    tot_cat = None
                    if not query and status_filter in ('ALL', 'SUCCESS', 'NO_ISBN', 'NOT_FOUND'):
                        c_agg = _get_cached_status_catalog_agg() or {}
                        if c_agg:
                            vx_i = int(c_agg.get('vx_items') or 0)
                            vx_c = int(c_agg.get('vx_with_cover') or 0)
                            if type_filter == 'MAGAZINE':
                                m_tot = max(0, int(c_agg.get('magazines_count') or 0) - vx_i)
                                m_cov = max(0, int(c_agg.get('mags_with_cover') or 0) - vx_c)
                                tot_cat = m_tot if status_filter == 'ALL' else (m_cov if status_filter == 'SUCCESS' else max(0, m_tot - m_cov))
                            elif type_filter == 'ARCHIVE_X':
                                tot_cat = vx_i if status_filter == 'ALL' else (vx_c if status_filter == 'SUCCESS' else max(0, vx_i - vx_c))
                            elif type_filter == 'KINDLE' and status_filter == 'ALL':
                                tot_cat = int(c_agg.get('kindle_count') or 0)
                            elif type_filter in ('AUDIBLE', 'AUDIOBOOK') and status_filter == 'ALL':
                                tot_cat = int(c_agg.get('audible_count') or 0) + int(c_agg.get('audiobook_count') or 0)

                    if tot_cat is None:
                        _cur.execute(f"SELECT COUNT(*) FROM catalog_catalogitem ci {where_sql_cat}", p_params)
                        tot_cat = int((_cur.fetchone() or [0])[0] or 0)

                    # Paginate the 50 candidate item IDs FIRST, then join FileLocation & periodical_non_ai_checked ONLY for those 50 rows!
                    pnc_join = "LEFT JOIN periodical_non_ai_checked pnc ON pnc.catalog_item_id = page_ci.id" if has_pnc else ""
                    pnc_sel = (
                        "pnc.checked_at, COALESCE(pnc.cover_added, FALSE), (COALESCE(pnc.toc_entries, 0) > 0), COALESCE(pnc.toc_entries, 0)"
                        if has_pnc else "NULL::timestamptz, FALSE, FALSE, 0"
                    )

                    if has_pnc and not query and offset == 0 and status_filter in ('ALL', 'SUCCESS'):
                        # Put recently scanner-enriched periodicals at the very top in <5ms without sorting 234k rows on a join
                        _cur.execute(
                            f"""
                            WITH pnc_top AS (
                                SELECT ci.id, 1 AS prio, pnc0.checked_at AS sort_ts
                                FROM periodical_non_ai_checked pnc0
                                JOIN catalog_catalogitem ci ON ci.id = pnc0.catalog_item_id
                                {where_sql_cat}
                                ORDER BY pnc0.checked_at DESC
                                LIMIT %s
                            ),
                            recent_top AS (
                                SELECT ci.id, 2 AS prio, ci.updated_at AS sort_ts
                                FROM catalog_catalogitem ci
                                {where_sql_cat}
                                AND ci.id NOT IN (SELECT id FROM pnc_top)
                                ORDER BY ci.updated_at DESC
                                LIMIT %s
                            ),
                            combined_ids AS (
                                SELECT id, prio, sort_ts FROM pnc_top
                                UNION ALL
                                SELECT id, prio, sort_ts FROM recent_top
                                ORDER BY prio ASC, sort_ts DESC
                                LIMIT %s
                            )
                            SELECT
                                page_ci.id, page_ci.title, page_ci.authors, page_ci.publisher, page_ci.isbn, page_ci.asin,
                                page_ci.description, page_ci.cover_thumbnail, page_ci.cover_image_url,
                                page_ci.updated_at, page_ci.created_at,
                                fl.file_name, fl.file_path, fl.file_format, fl.file_size,
                                fl.is_invalid, fl.has_drm, fl.scanned_at,
                                {pnc_sel}
                            FROM combined_ids cid
                            JOIN catalog_catalogitem page_ci ON page_ci.id = cid.id
                            LEFT JOIN LATERAL (
                                SELECT file_name, file_path, file_format, file_size, library_name, is_invalid, has_drm, scanned_at
                                FROM catalog_filelocation fl_in
                                WHERE fl_in.catalog_item_id = page_ci.id
                                ORDER BY fl_in.id ASC
                                LIMIT 1
                            ) fl ON TRUE
                            {pnc_join}
                            ORDER BY cid.prio ASC, cid.sort_ts DESC
                            """,
                            p_params + [limit] + p_params + [limit, limit],
                        )
                    else:
                        _cur.execute(
                            f"""
                            WITH page_ids AS (
                                SELECT ci.id, ci.updated_at, ci.created_at
                                FROM catalog_catalogitem ci
                                {where_sql_cat}
                                ORDER BY ci.updated_at DESC
                                LIMIT %s OFFSET %s
                            )
                            SELECT
                                page_ci.id, page_ci.title, page_ci.authors, page_ci.publisher, page_ci.isbn, page_ci.asin,
                                page_ci.description, page_ci.cover_thumbnail, page_ci.cover_image_url,
                                page_ci.updated_at, page_ci.created_at,
                                fl.file_name, fl.file_path, fl.file_format, fl.file_size,
                                fl.is_invalid, fl.has_drm, fl.scanned_at,
                                {pnc_sel}
                            FROM page_ids pid
                            JOIN catalog_catalogitem page_ci ON page_ci.id = pid.id
                            LEFT JOIN LATERAL (
                                SELECT file_name, file_path, file_format, file_size, library_name, is_invalid, has_drm, scanned_at
                                FROM catalog_filelocation fl_in
                                WHERE fl_in.catalog_item_id = page_ci.id
                                ORDER BY fl_in.id ASC
                                LIMIT 1
                            ) fl ON TRUE
                            {pnc_join}
                            ORDER BY pid.updated_at DESC
                            """,
                            p_params + [limit, offset],
                        )
                    cat_rows = _cur.fetchall()

                cat_items = []
                for cr in cat_rows:
                    (
                        c_id, c_title, c_authors, c_pub, c_isbn, c_asin,
                        c_desc, c_cov_thumb, c_cov_url, c_upd, c_cre,
                        f_name, f_path, f_fmt, f_size, f_inv, f_drm, f_scan,
                        p_chk_at, p_cov_added, p_toc_added, p_toc_cnt
                    ) = cr
                    fp_str = str(f_path or '')
                    if not vx_unlocked and is_vx_restricted_path(fp_str):
                        continue
                    cov_final = (f"data:image/jpeg;base64,{c_cov_thumb}" if c_cov_thumb and not str(c_cov_thumb).startswith(('data:', 'http', '/')) else (c_cov_thumb or c_cov_url or ''))
                    has_cov_bool = bool(c_cov_thumb or c_cov_url)
                    if f_inv:
                        st_lbl = 'QUARANTINED'
                    elif f_drm:
                        st_lbl = 'HAS_DRM'
                    elif has_cov_bool:
                        st_lbl = 'SUCCESS'
                    else:
                        st_lbl = 'NO_ISBN'

                    notes = []
                    if p_chk_at is not None:
                        if p_cov_added:
                            notes.append('Non-AI Scanner: Page-1 Cover extracted')
                        if p_toc_added or int(p_toc_cnt or 0) > 0:
                            notes.append(f'Non-AI TOC ({int(p_toc_cnt or 0)} articles)')
                        if not notes:
                            notes.append('Non-AI Scanner inspected')
                    elif type_filter in ('MAGAZINE', 'ARCHIVE_X'):
                        notes.append('Organized periodical w/ cover' if has_cov_bool else 'Needs cover / non-AI enrichment pass')
                    elif type_filter == 'KINDLE':
                        notes.append('Amazon Kindle synced item')
                    else:
                        notes.append('Audiobook / Audible synced item')

                    ts_best = p_chk_at or c_upd or f_scan or c_cre
                    cat_items.append({
                        'item_id': str(c_id),
                        'file_name': f_name or os.path.basename(fp_str) or (c_title or 'Item'),
                        'file_path': fp_str,
                        'file_ext': str(f_fmt or type_filter).upper().lstrip('.'),
                        'status': st_lbl,
                        'isbn': c_isbn or c_asin or '',
                        'title': c_title or f_name or '',
                        'author': c_authors or '',
                        'publisher': c_pub or '',
                        'description': _strip_html(c_desc or ''),
                        'new_cover': cov_final,
                        'orig_title': f_name or c_title or '',
                        'orig_author': c_authors or '',
                        'orig_isbn': c_isbn or c_asin or '',
                        'orig_publisher': c_pub or '',
                        'orig_description': '',
                        'orig_cover': cov_final,
                        'match_confidence': 100 if has_cov_bool else None,
                        'error_message': ' · '.join(notes),
                        'updated_at': _format_est_timestamp(ts_best, include_tz=True) if ts_best else '',
                        'file_size_mb': round((int(f_size or 0)) / (1024 * 1024), 2) if f_size else 0,
                    })

                return Response({
                    'total': tot_cat,
                    'status': status_filter,
                    'type': type_filter,
                    'query': query,
                    'limit': limit,
                    'offset': offset,
                    'items': cat_items,
                })
            except Exception as e:
                return Response({'total': 0, 'status': status_filter, 'type': type_filter, 'items': [], 'error': str(e)}, status=500)

        db_path = _get_scanner_db_path()
        if not is_postgres_scanner_enabled() and not db_path.exists():
            return Response({'total': 0, 'status': status_filter, 'type': type_filter, 'items': []})

        conn = None
        try:
            conn = connect_scanner_db(db_path, timeout=5.0)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()

            where_clauses = []
            params = []

            if status_filter == 'ATTENTION':
                where_clauses.append("status IN ('NEEDS_REVIEW', 'QUARANTINED', 'FAILED', 'HAS_DRM')")
            elif status_filter in ('NO_ISBN', 'NOT_FOUND'):
                where_clauses.append("status IN ('NO_ISBN', 'NOT_FOUND')")
            elif status_filter and status_filter != 'ALL':
                where_clauses.append("status = ?")
                params.append(status_filter)

            if query:
                like_q = f"%{query}%"
                where_clauses.append(
                    "(file_name LIKE ? OR file_path LIKE ? OR title LIKE ? OR author LIKE ? "
                    "OR orig_title LIKE ? OR orig_author LIKE ? OR isbn LIKE ? OR error_message LIKE ?)"
                )
                params.extend([like_q] * 8)

            # Fast index-friendly path filters (avoid full-table LOWER(...) scan over 1.27M processed_files rows)
            row_where = list(where_clauses)
            row_params = list(params)
            if not vx_unlocked:
                row_where.append("file_path NOT LIKE ? AND file_path NOT LIKE ?")
                row_params.extend(['/xAdult/%', '/xtoAdult/%'])
            if type_filter == 'BOOK':
                row_where.append("file_path NOT LIKE ? AND file_path NOT LIKE ? AND file_path NOT LIKE ?")
                row_params.extend(['/periodicals/%', '/toMags/%', '/audiobooks/%'])

            count_where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            row_where_sql = ("WHERE " + " AND ".join(row_where)) if row_where else ""

            count_row = cur.execute(
                f"SELECT COUNT(*) AS cnt FROM processed_files {count_where_sql}",
                params,
            ).fetchone()
            total_matching = (count_row['cnt'] or 0) if count_row else 0
            if not query and not vx_unlocked:
                # Subtract any Archive-X entries via sub-millisecond primary-key range scan on file_path
                vx_cnt_row = cur.execute(
                    "SELECT COUNT(*) AS cnt FROM processed_files "
                    "WHERE (file_path >= '/xAdult/' AND file_path < '/xAdult0') "
                    "OR (file_path >= '/xtoAdult/' AND file_path < '/xtoAdult0')"
                ).fetchone()
                total_matching = max(0, total_matching - int((vx_cnt_row['cnt'] or 0) if vx_cnt_row else 0))

            rows = cur.execute(
                f"""
                SELECT file_name, file_path, file_ext, status, isbn, title, author,
                       orig_title, orig_author, orig_isbn, match_confidence,
                       error_message, updated_at, file_size,
                       orig_sha256, file_sha256,
                       original_metadata_json, updated_metadata_json
                FROM processed_files
                {row_where_sql}
                ORDER BY updated_at DESC
                LIMIT ? OFFSET ?
                """,
                row_params + [limit, offset],
            ).fetchall()

            items = _serialize_conversion_rows(rows)
            if not vx_unlocked:
                items = [it for it in items if not is_vx_restricted_path(str(it.get('file_path') or ''))]

            return Response({
                'total': total_matching,
                'status': status_filter,
                'type': type_filter,
                'query': query,
                'limit': limit,
                'offset': offset,
                'items': items,
            })
        except Exception as e:
            return Response({'total': 0, 'status': status_filter, 'type': type_filter, 'items': [], 'error': str(e)}, status=500)
        finally:
            if conn is not None:
                conn.close()

    def post(self, request):
        """
        Perform actions on a processed_files entry:
        - action='requeue': remove from processed_files & file_states so next scanner pass re-evaluates it
        - action='approve': mark a NEEDS_REVIEW item as SUCCESS
        - action='ignore': keep original metadata and permanently skip epubmeta enrichment for this file
        """
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        action = (request.data.get('action') or '').strip().lower()
        file_path = (request.data.get('file_path') or '').strip()
        req_item_id = (request.data.get('item_id') or '').strip()
        if not file_path and req_item_id:
            first_loc = FileLocation.objects.filter(catalog_item_id=req_item_id).first()
            if first_loc and first_loc.file_path:
                file_path = first_loc.file_path
        if not vx_unlocked and file_path and is_vx_restricted_path(file_path):
            return Response({'ok': False, 'error': 'Restricted Archive-X item'}, status=403)
        if not file_path or action not in ('requeue', 'approve', 'ignore'):
            return Response({'ok': False, 'error': 'Invalid action or file_path'}, status=400)

        path_variants = [file_path]
        if file_path.startswith('/books/'):
            path_variants.append('/volume1/common/Media/Books/' + file_path[len('/books/'):])
        elif file_path.startswith('/volume1/common/Media/Books/'):
            path_variants.append('/books/' + file_path[len('/volume1/common/Media/Books/'):])

        db_path = _get_scanner_db_path()
        if not is_postgres_scanner_enabled() and not db_path.exists():
            return Response({'ok': False, 'error': 'scanner_state.db not found'}, status=404)

        conn = None
        try:
            conn = connect_scanner_db(db_path, timeout=30.0)
            conn.execute("PRAGMA busy_timeout = 30000")
            cur = conn.cursor()
            if action == 'requeue':
                for pv in path_variants:
                    cur.execute("DELETE FROM processed_files WHERE file_path = ?", (pv,))
                    cur.execute("DELETE FROM file_states WHERE filepath = ?", (pv,))
                conn.commit()
                return Response({'ok': True, 'action': 'requeue', 'file_path': file_path})
            elif action == 'approve':
                import json as _json
                sel = request.data.get('selected_metadata') or {}
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                row = None
                matched_db_path = file_path
                for pv in path_variants:
                    row = cur.execute(
                        "SELECT title, author, isbn, orig_title, orig_author, orig_isbn, orig_sha256, file_sha256, original_metadata_json, updated_metadata_json FROM processed_files WHERE file_path = ?",
                        (pv,),
                    ).fetchone()
                    if row:
                        matched_db_path = pv
                        break

                orig_meta = {}
                if row and row['original_metadata_json']:
                    try:
                        orig_meta = _json.loads(row['original_metadata_json']) or {}
                    except Exception:
                        orig_meta = {}

                upd_meta = {}
                if row and row['updated_metadata_json']:
                    try:
                        upd_meta = _json.loads(row['updated_metadata_json']) or {}
                    except Exception:
                        upd_meta = {}

                final_title = (sel.get('title') or (row['title'] if row else '') or (row['orig_title'] if row else '') or '').strip()[:512]
                final_author = (sel.get('author') or (row['author'] if row else '') or (row['orig_author'] if row else '') or '').strip()[:512]
                final_pub = (sel.get('publisher') if 'publisher' in sel else (upd_meta.get('publisher') or '')).strip()[:256]
                final_pubdate = (sel.get('pub_date') if 'pub_date' in sel else (upd_meta.get('published_date') or '')).strip()[:32]
                final_isbn = (sel.get('isbn') if 'isbn' in sel else ((row['isbn'] if row else '') or '')).strip()[:32]
                final_desc = (sel.get('description') if 'description' in sel else (upd_meta.get('description') or '')).strip()
                # Preserve original cover unless missing or explicitly overridden in sel['cover']
                if 'cover' in sel and sel.get('cover'):
                    final_cover = str(sel.get('cover')).strip()
                else:
                    final_cover = str(orig_meta.get('cover_url') or upd_meta.get('cover_url') or '').strip()

                upd_meta['title'] = final_title
                upd_meta['authors'] = [a.strip() for a in final_author.split(',') if a.strip()] if final_author else []
                upd_meta['publisher'] = final_pub
                if final_pubdate:
                    upd_meta['published_date'] = final_pubdate
                upd_meta['isbn13'] = final_isbn
                upd_meta['description'] = final_desc
                if final_cover and not final_cover.startswith('data:'):
                    upd_meta['cover_url'] = final_cover
                elif not final_cover:
                    upd_meta['cover_url'] = None

                import datetime as _dt_now
                now_iso = _dt_now.datetime.now(_dt_now.timezone.utc).isoformat()
                cur.execute(
                    """
                    UPDATE processed_files
                    SET status = 'SUCCESS',
                        title = ?,
                        author = ?,
                        isbn = ?,
                        updated_metadata_json = ?,
                        error_message = NULL,
                        updated_at = ?
                    WHERE file_path = ?
                    """,
                    (
                        final_title or None,
                        final_author or None,
                        final_isbn or None,
                        _json.dumps(upd_meta, ensure_ascii=False),
                        now_iso,
                        matched_db_path,
                    ),
                )
                if cur.rowcount == 0:
                    target_insert_path = (
                        '/volume1/common/Media/Books/' + file_path[len('/books/'):]
                        if file_path.startswith('/books/')
                        else file_path
                    )
                    fname = os.path.basename(target_insert_path)
                    fext = os.path.splitext(fname)[1].lower()
                    loc_for_sha = FileLocation.objects.filter(file_path__in=path_variants).first()
                    sha_val = (loc_for_sha.file_hash if loc_for_sha and loc_for_sha.file_hash else None)
                    cur.execute(
                        """
                        INSERT OR REPLACE INTO processed_files
                        (file_path, file_name, file_ext, file_sha256, orig_sha256, status, title, author, isbn, orig_title, orig_author, orig_isbn, updated_metadata_json, updated_at)
                        VALUES (?, ?, ?, ?, ?, 'SUCCESS', ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            target_insert_path,
                            fname,
                            fext,
                            sha_val,
                            sha_val,
                            final_title or None,
                            final_author or None,
                            final_isbn or None,
                            final_title or None,
                            final_author or None,
                            final_isbn or None,
                            _json.dumps(upd_meta, ensure_ascii=False),
                            now_iso,
                        ),
                    )
                conn.commit()

                # Also update the matching CatalogItem in PostgreSQL BookDB
                try:
                    from .opds import _ENRICHED_PATHS_CACHE, _save_enriched_cache_to_disk, get_enriched_paths_set
                    get_enriched_paths_set()
                    if _ENRICHED_PATHS_CACHE.get('paths_set') is not None and file_path:
                        for pv in path_variants:
                            _ENRICHED_PATHS_CACHE['paths_set'].add(str(pv))
                    if isinstance(_ENRICHED_PATHS_CACHE.get('status_by_path'), dict):
                        for pv in path_variants:
                            _ENRICHED_PATHS_CACHE['status_by_path'].pop(str(pv), None)
                    if isinstance(_ENRICHED_PATHS_CACHE.get('diag_by_path'), dict):
                        for pv in path_variants:
                            _ENRICHED_PATHS_CACHE['diag_by_path'].pop(str(pv), None)

                    cat_item = None
                    req_item_id = (request.data.get('item_id') or '').strip()
                    req_file_id = (request.data.get('file_id') or '').strip()
                    from .opds import resolve_catalog_item_by_id_or_fallback
                    cat_item = resolve_catalog_item_by_id_or_fallback(
                        item_or_id=req_item_id,
                        file_id=req_file_id,
                        file_path=file_path,
                        isbn=final_isbn,
                        title=final_title,
                        authors=final_author,
                    )
                    if not cat_item and row:
                        shas = [s for s in (row['file_sha256'], row['orig_sha256']) if s]
                        if shas:
                            loc = FileLocation.objects.select_related('catalog_item').filter(file_hash__in=shas).first()
                            if loc and loc.catalog_item:
                                cat_item = loc.catalog_item
                        if not cat_item and (row['orig_isbn'] or row['isbn']):
                            isbns = [i for i in (row['orig_isbn'], row['isbn']) if i]
                            cat_item = CatalogItem.objects.filter(isbn__in=isbns).first()
                        if not cat_item and (row['orig_title'] or row['title']):
                            titles = [t for t in (row['orig_title'], row['title']) if t]
                            cat_item = CatalogItem.objects.filter(title__in=titles).first()

                    if cat_item:
                        if final_title:
                            cat_item.title = final_title
                        if final_author:
                            final_author = format_normalized_authors_str(final_author) or final_author
                            cat_item.authors = final_author
                        cat_item.publisher = final_pub or cat_item.publisher
                        cat_item.isbn = final_isbn or cat_item.isbn
                        if final_pubdate:
                            import datetime as _dt
                            m_dt = re.match(r'^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?', final_pubdate)
                            if m_dt:
                                try:
                                    cat_item.pub_date = _dt.date(
                                        int(m_dt.group(1)),
                                        min(max(int(m_dt.group(2) or 1), 1), 12),
                                        min(max(int(m_dt.group(3) or 1), 1), 28),
                                    )
                                except Exception:
                                    pass
                        if final_desc:
                            cat_item.description = final_desc
                        if final_cover:
                            if final_cover.startswith('data:'):
                                try:
                                    from .opds import apply_book_cover_to_item
                                    cov_res = apply_book_cover_to_item(cat_item, final_cover)
                                    if cov_res.get('ok') and cov_res.get('cover_url'):
                                        final_cover = cov_res['cover_url']
                                    else:
                                        cat_item.cover_thumbnail = final_cover
                                except Exception:
                                    cat_item.cover_thumbnail = final_cover
                            elif 'cover' in sel or not cat_item.cover_thumbnail:
                                cat_item.cover_image_url = final_cover
                                try:
                                    from .opds import apply_book_cover_to_item
                                    cov_res = apply_book_cover_to_item(cat_item, final_cover)
                                    if cov_res.get('ok') and cov_res.get('cover_url'):
                                        final_cover = cov_res['cover_url']
                                except Exception:
                                    pass
                        cat_item.save()
                        from .opds import clear_book_bad_metadata, evaluate_and_record_item_cover_status, merge_duplicate_catalog_items_for_item
                        clear_book_bad_metadata(cat_item.id)
                        evaluate_and_record_item_cover_status(cat_item)
                        merged_item_ids = merge_duplicate_catalog_items_for_item(cat_item)
                        if isinstance(_ENRICHED_PATHS_CACHE.get('enriched_item_ids_set'), set):
                            if cat_item.id not in _ENRICHED_PATHS_CACHE['enriched_item_ids_set']:
                                _ENRICHED_PATHS_CACHE['enriched_item_ids_set'].add(cat_item.id)
                                if isinstance(_ENRICHED_PATHS_CACHE.get('enriched_item_ids'), list):
                                    _ENRICHED_PATHS_CACHE['enriched_item_ids'].append(cat_item.id)
                        elif isinstance(_ENRICHED_PATHS_CACHE.get('enriched_item_ids'), list):
                            if cat_item.id not in _ENRICHED_PATHS_CACHE['enriched_item_ids']:
                                _ENRICHED_PATHS_CACHE['enriched_item_ids'].append(cat_item.id)
                        if isinstance(_ENRICHED_PATHS_CACHE.get('needs_review_item_ids_set'), set):
                            if cat_item.id in _ENRICHED_PATHS_CACHE['needs_review_item_ids_set']:
                                _ENRICHED_PATHS_CACHE['needs_review_item_ids_set'].discard(cat_item.id)
                                if isinstance(_ENRICHED_PATHS_CACHE.get('needs_review_item_ids'), list):
                                    try:
                                        _ENRICHED_PATHS_CACHE['needs_review_item_ids'].remove(cat_item.id)
                                    except ValueError:
                                        pass
                        if isinstance(_ENRICHED_PATHS_CACHE.get('strict_in_review_ids_set'), set):
                            if cat_item.id in _ENRICHED_PATHS_CACHE['strict_in_review_ids_set']:
                                _ENRICHED_PATHS_CACHE['strict_in_review_ids_set'].discard(cat_item.id)
                                if isinstance(_ENRICHED_PATHS_CACHE.get('strict_in_review_ids'), list):
                                    try:
                                        _ENRICHED_PATHS_CACHE['strict_in_review_ids'].remove(cat_item.id)
                                    except ValueError:
                                        pass
                        if isinstance(_ENRICHED_PATHS_CACHE.get('no_match_item_ids_set'), set):
                            if cat_item.id in _ENRICHED_PATHS_CACHE['no_match_item_ids_set']:
                                _ENRICHED_PATHS_CACHE['no_match_item_ids_set'].discard(cat_item.id)
                                if isinstance(_ENRICHED_PATHS_CACHE.get('no_match_item_ids'), list):
                                    try:
                                        _ENRICHED_PATHS_CACHE['no_match_item_ids'].remove(cat_item.id)
                                    except ValueError:
                                        pass
                        if isinstance(_ENRICHED_PATHS_CACHE.get('excluded_from_needs_enriching_ids_set'), set):
                            if cat_item.id not in _ENRICHED_PATHS_CACHE['excluded_from_needs_enriching_ids_set']:
                                _ENRICHED_PATHS_CACHE['excluded_from_needs_enriching_ids_set'].add(cat_item.id)
                                if isinstance(_ENRICHED_PATHS_CACHE.get('excluded_from_needs_enriching_ids'), list):
                                    _ENRICHED_PATHS_CACHE['excluded_from_needs_enriching_ids'].append(cat_item.id)
                        _save_enriched_cache_to_disk()
                except Exception:
                    merged_item_ids = []

                return Response({
                    'ok': True,
                    'action': 'approve',
                    'item_id': str(cat_item.id) if 'cat_item' in locals() and cat_item else (request.data.get('item_id') or ''),
                    'requested_item_id': (request.data.get('item_id') or ''),
                    'file_path': file_path,
                    'title': final_title,
                    'authors': final_author,
                    'publisher': final_pub,
                    'isbn': final_isbn,
                    'description': final_desc,
                    'cover_url': (cat_item.cover_thumbnail or cat_item.cover_image_url or final_cover) if 'cat_item' in locals() and cat_item else final_cover,
                    'merged_item_ids': merged_item_ids if 'merged_item_ids' in locals() else [],
                })
            elif action == 'ignore':
                import datetime as _dt_ign
                now_iso_ign = _dt_ign.datetime.now(_dt_ign.timezone.utc).isoformat()
                ph_ign = ','.join(['?'] * len(path_variants))
                cur.execute(
                    f"""
                    UPDATE processed_files
                    SET status = 'IGNORED',
                        title = COALESCE(NULLIF(orig_title, ''), title),
                        author = COALESCE(NULLIF(orig_author, ''), author),
                        isbn = COALESCE(NULLIF(orig_isbn, ''), isbn),
                        error_message = 'Ignored by user — keeping original file metadata',
                        updated_at = ?
                    WHERE file_path IN ({ph_ign})
                    """,
                    (now_iso_ign, *path_variants),
                )
                conn.commit()
                try:
                    from .opds import _ENRICHED_PATHS_CACHE
                    s_map = _ENRICHED_PATHS_CACHE.get('status_by_path')
                    if isinstance(s_map, dict):
                        s_map.pop(file_path, None)
                        if file_path.startswith('/volume1/common/Media/Books/'):
                            s_map.pop('/books/' + file_path[len('/volume1/common/Media/Books/'):], None)
                        elif file_path.startswith('/books/'):
                            s_map.pop('/volume1/common/Media/Books/' + file_path[len('/books/'):], None)
                except Exception:
                    pass
                return Response({'ok': True, 'action': 'ignore', 'file_path': file_path})
        except Exception as e:
            return Response({'ok': False, 'error': str(e)}, status=500)
        finally:
            if conn is not None:
                conn.close()


_TRACKED_HISTORY_CACHE: dict = {}


class ConversionHistoryAPIView(APIView):
    """
    Time-series history endpoint for charting epubmeta enrichments, review/quarantine counts,
    metadata cache growth, and tracked file syncs over time (hourly or daily).
    """

    def get(self, request):
        import time as _time
        granularity = (request.GET.get('granularity') or 'hour').strip().lower()
        substr_len = 10 if granularity == 'day' else 13  # 'YYYY-MM-DD' vs 'YYYY-MM-DDTHH'

        db_path = _get_scanner_db_path()
        if not is_postgres_scanner_enabled() and not db_path.exists():
            return Response({'granularity': granularity, 'labels': [], 'per_period': {}, 'cumulative': {}})

        conn = None
        try:
            conn = connect_scanner_db(db_path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()

            statuses = ['ALL', 'SUCCESS', 'NEEDS_REVIEW', 'NO_ISBN', 'QUARANTINED', 'FAILED', 'IGNORED']
            series_keys = statuses + ['CACHE', 'TRACKED', 'MAGAZINE']
            bucket_map: dict[str, dict[str, int]] = {}

            rows = cur.execute(
                """
                SELECT substr(updated_at, 1, 13) AS bucket,
                       status,
                       COUNT(*) AS cnt
                FROM processed_files
                WHERE updated_at IS NOT NULL AND updated_at != ''
                GROUP BY bucket, status
                ORDER BY bucket ASC
                """
            ).fetchall()

            for r in rows:
                b = _convert_utc_bucket_to_est(r['bucket'] or '', granularity)
                st = (r['status'] or 'UNKNOWN').upper()
                if st == 'NOT_FOUND':
                    st = 'NO_ISBN'
                cnt = int(r['cnt'] or 0)
                if b not in bucket_map:
                    bucket_map[b] = {k: 0 for k in series_keys}
                if st in bucket_map[b]:
                    bucket_map[b][st] += cnt
                bucket_map[b]['ALL'] += cnt

            # Also include metadata_cache timestamps if present
            try:
                c_rows = cur.execute(
                    """
                    SELECT substr(updated_at, 1, 13) AS bucket,
                           COUNT(*) AS cnt
                    FROM metadata_cache
                    WHERE updated_at IS NOT NULL AND updated_at != ''
                    GROUP BY bucket
                    ORDER BY bucket ASC
                    """
                ).fetchall()
                for r in c_rows:
                    b = _convert_utc_bucket_to_est(r['bucket'] or '', granularity)
                    if b not in bucket_map:
                        bucket_map[b] = {k: 0 for k in series_keys}
                    bucket_map[b]['CACHE'] += int(r['cnt'] or 0)
            except Exception:
                pass

            # Also include file_states (Tracked File States in SQLite) cached for 120s
            try:
                now_m = _time.monotonic()
                cache_entry = _TRACKED_HISTORY_CACHE.get('hour')
                if cache_entry and now_m < cache_entry['expires_at']:
                    t_rows = cache_entry['rows']
                else:
                    raw_t = cur.execute(
                        """
                        SELECT substr(synced_at, 1, 13) AS bucket,
                               COUNT(*) AS cnt
                        FROM file_states
                        WHERE synced_at IS NOT NULL AND synced_at != ''
                        GROUP BY bucket
                        ORDER BY bucket ASC
                        """
                    ).fetchall()
                    t_rows = [(r['bucket'], int(r['cnt'] or 0)) for r in raw_t]
                    _TRACKED_HISTORY_CACHE['hour'] = {
                        'expires_at': now_m + 120.0,
                        'rows': t_rows,
                    }
                for raw_b, cnt in t_rows:
                    b = _convert_utc_bucket_to_est(raw_b or '', granularity)
                    if b not in bucket_map:
                        bucket_map[b] = {k: 0 for k in series_keys}
                    bucket_map[b]['TRACKED'] += cnt
            except Exception:
                pass

            # Also include Periodicals/Magazines enriched over time (cached for 120s)
            try:
                now_m2 = _time.monotonic()
                mag_cache = _TRACKED_HISTORY_CACHE.get('mag_hour')
                if mag_cache and now_m2 < mag_cache['expires_at']:
                    m_rows = mag_cache['rows']
                else:
                    from django.db import connection as _dj_conn
                    with _dj_conn.cursor() as _mcur:
                        _mcur.execute(
                            """
                            SELECT to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24') AS bucket,
                                   COUNT(*) AS cnt
                            FROM catalog_catalogitem
                            WHERE item_type = 'MAGAZINE'
                              AND (COALESCE(cover_thumbnail, '') <> '' OR COALESCE(cover_image_url, '') <> '')
                              AND updated_at IS NOT NULL
                            GROUP BY bucket
                            ORDER BY bucket ASC
                            """
                        )
                        m_rows = [(r[0], int(r[1] or 0)) for r in _mcur.fetchall() if r and r[0]]
                    _TRACKED_HISTORY_CACHE['mag_hour'] = {
                        'expires_at': now_m2 + 120.0,
                        'rows': m_rows,
                    }
                for raw_b, cnt in m_rows:
                    b = _convert_utc_bucket_to_est(raw_b or '', granularity)
                    if b not in bucket_map:
                        bucket_map[b] = {k: 0 for k in series_keys}
                    bucket_map[b]['MAGAZINE'] += cnt
            except Exception:
                pass

            labels = sorted(bucket_map.keys())
            per_period = {k: [] for k in series_keys}
            cumulative = {k: [] for k in series_keys}
            running = {k: 0 for k in series_keys}

            for lbl in labels:
                entry = bucket_map[lbl]
                for k in series_keys:
                    val = entry.get(k, 0)
                    per_period[k].append(val)
                    running[k] += val
                    cumulative[k].append(running[k])

            return Response({
                'granularity': granularity,
                'labels': labels,
                'per_period': per_period,
                'cumulative': cumulative,
            })
        except Exception as e:
            return Response({'granularity': granularity, 'labels': [], 'error': str(e)}, status=500)
        finally:
            if conn is not None:
                conn.close()


def _serialize_catalog_item(item: CatalogItem, include_cover: bool = False, path_prefix: str = 'U:\\Media') -> dict:
    """Serialize a CatalogItem and its FileLocations for REST / CLI / MCP consumers."""
    files_list = []
    for f in item.files.all():
        raw_path = f.file_path or ''
        mapped_path = raw_path
        if path_prefix and raw_path.startswith('/'):
            clean_prefix = path_prefix.rstrip('/\\')
            sep = '\\' if ('\\' in clean_prefix or ':' in clean_prefix) else '/'
            rel = raw_path.lstrip('/').replace('/', sep).replace('\\', sep)
            mapped_path = f'{clean_prefix}{sep}{rel}'

        files_list.append({
            'id': str(f.id),
            'file_name': f.file_name,
            'file_path': raw_path,
            'mapped_path': mapped_path,
            'file_format': f.file_format,
            'file_size': f.file_size,
            'file_size_mb': round((f.file_size or 0) / (1024 * 1024), 2),
            'file_hash': f.file_hash,
            'is_invalid': f.is_invalid,
            'has_drm': f.has_drm,
            'library_name': f.library_name or 'NAS Library',
            'scanned_at': f.scanned_at.isoformat() if f.scanned_at else None,
        })

    payload = {
        'id': str(item.id),
        'title': item.title,
        'authors': item.authors,
        'publisher': item.publisher or '',
        'pub_date': str(item.pub_date) if item.pub_date else None,
        'isbn': item.isbn or '',
        'asin': item.asin or '',
        'item_type': item.item_type,
        'description': _strip_html(item.description or ''),
        'has_cover': bool(item.cover_thumbnail or item.cover_image_url),
        'cover_image_url': item.cover_image_url or '',
        'created_at': item.created_at.isoformat() if item.created_at else None,
        'updated_at': item.updated_at.isoformat() if item.updated_at else None,
        'edition_label': getattr(item, 'edition_label', '') or '',
        'latest_edition_info': getattr(item, 'latest_edition_info', None),
        'files': files_list,
    }
    if include_cover:
        payload['cover_thumbnail'] = item.cover_thumbnail or ''
    return payload


class CatalogSearchAPIView(APIView):
    """
    REST API endpoint to search, filter, and paginate the MyLibrary Catalog (BookDB).
    Supports query `q`, `type`, `format`, `isbn`, `author`, `enrich_status`, `folder`, `sort`,
    `limit`, `offset`, and `path_prefix`.
    """

    def get(self, request):
        from .opds import (
            get_bad_metadata_item_ids,
            get_enriched_item_ids_index,
            get_interesting_item_ids,
            get_needs_cover_enriched_shelf,
            get_packt_books_shelf_ids,
            get_removed_protection_item_ids,
            get_tomags_item_ids,
        )

        query = (request.GET.get('q') or '').strip()
        isbn_filter = (request.GET.get('isbn') or '').strip()
        author_filter = (request.GET.get('author') or '').strip()
        enrich_status = (request.GET.get('enrich_status') or '').strip().lower()
        folder_filter = (request.GET.get('folder') or '').strip()
        sort_by = (request.GET.get('sort') or '').strip().lower()
        path_prefix = (request.GET.get('path_prefix') or 'U:\\Media').strip()
        include_cover = (request.GET.get('include_cover') or '').lower() in ('1', 'true', 'yes')

        try:
            limit = min(max(int(request.GET.get('limit', 25)), 1), 200)
        except ValueError:
            limit = 25
        try:
            offset = max(int(request.GET.get('offset', 0)), 0)
        except ValueError:
            offset = 0

        item_types = []
        for t in request.GET.getlist('type'):
            item_types.extend([x.strip().upper() for x in t.split(',') if x.strip()])
        file_formats = []
        for f in request.GET.getlist('format'):
            file_formats.extend([x.strip().upper() for x in f.split(',') if x.strip()])

        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        filters = {'vx_unlocked': vx_unlocked}
        if item_types:
            filters['item_type'] = item_types
        if file_formats:
            filters['file_format'] = file_formats

        qs = perform_search(query, filters)
        if isbn_filter:
            isbn_cands = list({isbn_filter, isbn_filter.upper(), isbn_filter.lower()})
            qs = qs.filter(Q(isbn__in=isbn_cands) | Q(asin__in=isbn_cands))
        if author_filter:
            qs = qs.filter(build_author_q_filter(author_filter))
        if folder_filter:
            f_low = folder_filter.lower()
            if f_low in ('packt', 'packt books'):
                qs = qs.filter(id__in=get_packt_books_shelf_ids())
            else:
                f_q = build_top_folder_q_filter([folder_filter], vx_unlocked=vx_unlocked)
                if f_q:
                    qs = qs.filter(f_q)

        fast_exclude_ids_set = None
        if enrich_status:
            if enrich_status in ('interesting', 'starred'):
                qs = qs.filter(id__in=get_interesting_item_ids())
            elif enrich_status in ('bad_metadata', 'badmeta'):
                qs = qs.filter(id__in=get_bad_metadata_item_ids())
            elif enrich_status in ('removed_protection', 'nodrm'):
                qs = qs.filter(id__in=get_removed_protection_item_ids())
            elif enrich_status in ('tomags', 'to_mags'):
                qs = qs.filter(id__in=get_tomags_item_ids(sync_disk=True))
            elif enrich_status in ('missing_cover', 'missing_covers', 'needs_cover'):
                nc_data = get_needs_cover_enriched_shelf()
                qs = qs.filter(id__in=nc_data.get('item_ids', []))
            elif enrich_status in ('enriched', 'in_review', 'needs_review', 'no_match', 'no_isbn', 'not_found', 'needs_enriching'):
                api_is_per_scope = _is_periodical_only_scope(item_types, [folder_filter] if folder_filter else None)
                if api_is_per_scope:
                    fast_exclude_ids_set = None
                    if enrich_status == 'enriched':
                        qs = qs.filter(_periodical_has_cover_q())
                    elif enrich_status in ('no_match', 'no_isbn', 'not_found'):
                        qs = qs.filter(_periodical_unorganized_q())
                    elif enrich_status in ('in_review', 'needs_review'):
                        qs = CatalogItem.objects.none()
                    elif enrich_status == 'needs_enriching':
                        qs = qs.filter(_periodical_missing_cover_q())
                else:
                    enr_idx = get_enriched_item_ids_index()
                    if enrich_status == 'enriched':
                        qs = qs.filter(id__in=enr_idx['enriched_ids'])
                    elif enrich_status in ('no_match', 'no_isbn', 'not_found'):
                        qs = qs.filter(id__in=enr_idx.get('no_match_ids') or [])
                    elif enrich_status in ('in_review', 'needs_review'):
                        rev_type = (request.GET.get('review_type') or '').strip().lower()
                        target_rev = enr_idx['needs_review_ids'] if rev_type == 'all' else (enr_idx.get('strict_in_review_ids') or [])
                        qs = qs.filter(id__in=target_rev)
                    elif enrich_status == 'needs_enriching':
                        if not item_types:
                            qs = qs.filter(item_type='BOOK')
                        api_wf_scope = (
                            not isbn_filter
                            and not author_filter
                            and not folder_filter
                            and (not item_types or item_types == ['BOOK'])
                            and _is_waterfall_queue_query(query)
                        )
                        if api_wf_scope:
                            qs = qs.extra(where=[_SKIP_PRECOMPLETE_BOOK_SQL_WHERE])
                        excl_ids = enr_idx.get('excluded_from_needs_enriching_ids') or enr_idx['enriched_ids']
                        tm_excl = set(get_tomags_item_ids(sync_disk=False))
                        fast_exclude_ids_set = (enr_idx.get('excluded_from_needs_enriching_ids_set') or set(excl_ids)) | tm_excl

        if sort_by in ('newest', 'pub_desc', 'year_desc'):
            qs = qs.order_by(F('pub_date').desc(nulls_last=True), 'title')
        elif sort_by in ('oldest', 'pub_asc', 'year_asc'):
            qs = qs.order_by(F('pub_date').asc(nulls_last=True), 'title')
        elif sort_by in ('title', 'title_asc'):
            qs = qs.order_by('title')
        elif sort_by in ('author', 'authors', 'author_asc'):
            qs = qs.order_by('authors', 'title')
        elif sort_by in ('updated', 'recent'):
            qs = qs.order_by('-updated_at', 'title')

        if fast_exclude_ids_set is not None:
            qs._fast_exclude_ids_set = fast_exclude_ids_set
            qs._fast_exclude_cache_key = (
                f"v8|{query}|api|{enrich_status}|{sort_by}|"
                f"{','.join(sorted(item_types))}|{','.join(sorted(file_formats))}||"
                f"{folder_filter}||{author_filter}|{isbn_filter}|0"
            )
            api_paginator = _PrecomputedCountPaginator(qs, max(1, limit))
            page_num = (offset // max(1, limit)) + 1
            total = api_paginator.count
            try:
                page_items = list(api_paginator.page(page_num).object_list)
            except Exception:
                page_items = []
        else:
            if (
                not query
                and not isbn_filter
                and not author_filter
                and not file_formats
                and not item_types
                and not enrich_status
                and not folder_filter
            ):
                stats, _ = _get_cached_dashboard_meta()
                total = stats['total_items']
            else:
                total = qs.count()
            page_items = list(qs[offset:offset + limit])

        try:
            from .opds import attach_latest_edition_info_to_items
            attach_latest_edition_info_to_items(page_items)
        except Exception:
            pass
        serialized = [
            _serialize_catalog_item(it, include_cover=include_cover, path_prefix=path_prefix)
            for it in page_items
        ]

        return Response({
            'total': total,
            'limit': limit,
            'offset': offset,
            'query': query,
            'filters': {
                'type': item_types,
                'format': file_formats,
                'isbn': isbn_filter,
                'author': author_filter,
                'enrich_status': enrich_status,
                'folder': folder_filter,
                'sort': sort_by,
            },
            'items': serialized,
        })


class CatalogItemDetailAPIView(APIView):
    """
    Retrieve or update a single CatalogItem by UUID, ISBN/ASIN, or SHA-256 file_hash.
    Also attaches any matching epubmeta conversion record from scanner_state.db.
    """

    def _resolve_item(self, identifier: str) -> CatalogItem | None:
        ident = (identifier or '').strip()
        if not ident:
            return None
        import uuid as _uuid
        try:
            u = _uuid.UUID(ident)
            item = CatalogItem.objects.prefetch_related('files').filter(id=u).first()
            if item:
                return item
        except ValueError:
            pass

        ident_cands = list({ident, ident.upper(), ident.lower()})
        item = CatalogItem.objects.prefetch_related('files').filter(
            Q(isbn__in=ident_cands) | Q(asin__in=ident_cands)
        ).first()
        if item:
            return item

        loc = FileLocation.objects.select_related('catalog_item').filter(
            Q(file_hash=ident) | Q(file_path=ident) | Q(file_name__in=ident_cands)
        ).first()
        if loc and loc.catalog_item:
            return loc.catalog_item
        return None

    def get(self, request, identifier: str):
        item = self._resolve_item(identifier)
        if not item:
            return Response({'ok': False, 'error': f'Catalog item not found: {identifier}'}, status=404)
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        if not vx_unlocked and any(is_vx_restricted_path(f.file_path or '') for f in item.files.all()):
            return Response({'ok': False, 'error': 'Restricted Archive-X item'}, status=403)

        path_prefix = (request.GET.get('path_prefix') or 'U:\\Media').strip()
        include_cover = (request.GET.get('include_cover') or 'true').lower() in ('1', 'true', 'yes')
        try:
            from .opds import attach_latest_edition_info_to_items
            attach_latest_edition_info_to_items([item])
        except Exception:
            pass
        data = _serialize_catalog_item(item, include_cover=include_cover, path_prefix=path_prefix)

        # Look up any epubmeta enrichment history for this item's files in scanner_state.db / BookDB
        enrichment_records = []
        db_path = _get_scanner_db_path()
        if (is_postgres_scanner_enabled() or db_path.exists()) and data['files']:
            conn = None
            try:
                conn = connect_scanner_db(db_path, timeout=5.0)
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                paths = [f['file_path'] for f in data['files'] if f.get('file_path')]
                if paths:
                    placeholders = ','.join(['?'] * len(paths))
                    rows = cur.execute(
                        f"""
                        SELECT file_name, file_path, file_ext, status, isbn, title, author,
                               orig_title, orig_author, orig_isbn, match_confidence,
                               error_message, updated_at, file_size,
                               orig_sha256, file_sha256,
                               original_metadata_json, updated_metadata_json
                        FROM processed_files
                        WHERE file_path IN ({placeholders})
                        """,
                        paths,
                    ).fetchall()
                    enrichment_records = _serialize_conversion_rows(rows)
            except Exception:
                pass
            finally:
                if conn is not None:
                    conn.close()

        data['enrichment_records'] = enrichment_records
        return Response({'ok': True, 'item': data})

    def patch(self, request, identifier: str):
        return self._update(request, identifier)

    def post(self, request, identifier: str):
        return self._update(request, identifier)

    def _update(self, request, identifier: str):
        item = self._resolve_item(identifier)
        if not item:
            return Response({'ok': False, 'error': f'Catalog item not found: {identifier}'}, status=404)
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        if not vx_unlocked and any(is_vx_restricted_path(f.file_path or '') for f in item.files.all()):
            return Response({'ok': False, 'error': 'Restricted Archive-X item'}, status=403)

        body = request.data or {}
        updated_fields = []
        max_len_map = {
            'title': 500,
            'authors': 500,
            'publisher': 255,
            'isbn': 50,
            'asin': 50,
        }
        allowed_types = {t[0] for t in CatalogItem.ITEM_TYPES}
        for field in ('title', 'authors', 'publisher', 'isbn', 'asin', 'description', 'item_type', 'cover_image_url'):
            if field in body and body[field] is not None:
                val = str(body[field]).strip()
                if field == 'item_type':
                    val_up = val.upper()
                    if val_up not in allowed_types:
                        return Response({'ok': False, 'error': f'Invalid item_type: {val}'}, status=400)
                    val = val_up
                if field in max_len_map:
                    val = val[:max_len_map[field]]
                if val or field in ('publisher', 'isbn', 'asin', 'description', 'cover_image_url'):
                    setattr(item, field, val)
                    updated_fields.append(field)

        if 'pub_date' in body:
            raw_pd = body.get('pub_date')
            if raw_pd is None or str(raw_pd).strip() == '':
                item.pub_date = None
                updated_fields.append('pub_date')
            else:
                import datetime as _dt_pd
                pd_s = str(raw_pd).strip()
                m_pd = re.match(r'^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?', pd_s)
                if not m_pd:
                    return Response({'ok': False, 'error': f'Invalid pub_date format: {pd_s}'}, status=400)
                try:
                    item.pub_date = _dt_pd.date(
                        max(1, int(m_pd.group(1))),
                        min(max(int(m_pd.group(2) or 1), 1), 12),
                        min(max(int(m_pd.group(3) or 1), 1), 28),
                    )
                    updated_fields.append('pub_date')
                except ValueError:
                    return Response({'ok': False, 'error': f'Invalid pub_date value: {pd_s}'}, status=400)

        if updated_fields:
            item.save()

        return Response({
            'ok': True,
            'updated_fields': updated_fields,
            'item': _serialize_catalog_item(item, include_cover=False),
        })


class ScannerLogsAPIView(APIView):
    """
    Tail `scanner.log` and `epubmeta.log` with configurable line count and optional keyword filter.
    """

    def get(self, request):
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        source = (request.GET.get('source') or 'both').strip().lower()
        grep_q = (request.GET.get('grep') or '').strip().lower()
        try:
            lines_cnt = min(max(int(request.GET.get('lines', 60)), 1), 500)
        except ValueError:
            lines_cnt = 60

        base_dir = Path(settings.BASE_DIR)
        scanner_dir = base_dir / 'nas_scanner'
        if not (scanner_dir / 'logs').exists() and (base_dir / 'scanner' / 'logs').exists():
            scanner_dir = base_dir / 'scanner'

        scanner_log_path = scanner_dir / 'logs' / 'scanner.log'
        epubmeta_log_path = scanner_dir / 'logs' / 'epubmeta.log'

        fetch_mult = 4 if (grep_q or not vx_unlocked) else 1
        result = {'source': source, 'lines_requested': lines_cnt, 'grep': grep_q}
        if source in ('scanner', 'both'):
            raw = _tail_log_file(scanner_log_path, max_lines=min(lines_cnt * fetch_mult, 2000))
            raw, _ = _filter_vx_log_lines(raw, vx_unlocked)
            if grep_q:
                raw = [ln for ln in raw if grep_q in ln.lower()]
            result['scanner_log'] = raw[-lines_cnt:]
        if source in ('epubmeta', 'both'):
            raw = _tail_log_file(epubmeta_log_path, max_lines=min(lines_cnt * fetch_mult, 2000))
            raw, _ = _filter_vx_log_lines(raw, vx_unlocked)
            if grep_q:
                raw = [ln for ln in raw if grep_q in ln.lower()]
            result['epubmeta_log'] = raw[-lines_cnt:]

        return Response(result)


def _norm_lookup_str(val: str | None) -> str:
    if not val:
        return ''
    s = re.sub(r'\(.*?\)|\[.*?\]', '', str(val).lower())
    s = re.sub(r'[^a-z0-9]+', ' ', s)
    return ' '.join(s.split())


def _clean_single_line(val: str | None) -> str:
    """Strip control characters, newlines, tabs, and Unicode paragraph/line separators."""
    if not val:
        return ''
    s = re.sub(r'[\x00-\x1f\x7f-\x9f\r\n\t\u2028\u2029]+', ' ', str(val))
    return re.sub(r'\s+', ' ', s).strip()


def _moon_sanitize_stem(filename: str) -> str:
    """
    Replicate Moon+ Reader's outer WebDAV filename sanitization rule:
    replaces apostrophes, colons, and reserved path characters with `_`.
    """
    cleaned = _clean_single_line(filename)
    return re.sub(r"[':?*\"<>|/\\]", "_", cleaned).strip(" .")


class CalibreCheckEnrichedAPIView(APIView):
    """
    Batch API endpoint for `calibre_moon_sync.py` to check which books in a local
    Calibre library (`I:\\Calibre Library`) or Moon+ Reader WebDAV Cache
    (`U:\\webdav\\Apps\\Books\\.Moon+\\Cache`) have been enriched by `epubmeta`.

    - GET  /mylibrary/api/calibre/check-enriched/?path_prefix=U:\\Media
      Returns summary stats + list of enriched records (`status = 'SUCCESS'`).
    - POST /mylibrary/api/calibre/check-enriched/
      Body:
        {
          "path_prefix": "U:\\\\Media",
          "books": [
            {
              "calibre_id": 123,
              "sha256": "...",
              "isbn": "...",
              "title": "...",
              "authors": "...",
              "file_name": "..."
            }
          ],
          "moon_filenames": [
            "Death_s End - Cixin Liu.epub",
            "Access to Online Resources... -- Anna_s Archive.epub"
          ]
        }
    """

    def _load_enriched_index(self, path_prefix: str = 'U:\\Media'):
        db_path = _get_scanner_db_path()
        records = []
        if not is_postgres_scanner_enabled() and not db_path.exists():
            return records, {}, {}, {}, {}, {}

        conn = None
        try:
            conn = connect_scanner_db(db_path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            rows = cur.execute(
                """
                SELECT file_name, file_path, file_ext, status, isbn, title, author,
                       orig_title, orig_author, orig_isbn, match_confidence,
                       updated_at, file_size, orig_sha256, file_sha256,
                       original_metadata_json, updated_metadata_json
                FROM processed_files
                WHERE status = 'SUCCESS'
                ORDER BY updated_at DESC
                """
            ).fetchall()
        finally:
            if conn is not None:
                conn.close()

        by_orig_sha = {}
        by_new_sha = {}
        by_isbn = {}
        by_filename = {}
        by_norm_title = {}

        clean_prefix = (path_prefix or '').rstrip('/\\')
        sep = '\\' if ('\\' in clean_prefix or ':' in clean_prefix) else '/'

        for r in rows:
            fp = r['file_path'] or ''
            mapped_path = fp
            if clean_prefix and fp.startswith('/'):
                rel = fp.lstrip('/').replace('/', sep).replace('\\', sep)
                mapped_path = f'{clean_prefix}{sep}{rel}'

            cand_meta = {}
            if r['updated_metadata_json']:
                try:
                    cand_meta = json.loads(r['updated_metadata_json'])
                except Exception:
                    cand_meta = {}

            title = _clean_single_line(r['title'] or cand_meta.get('title') or '')
            author = _clean_single_line(r['author'] or '')
            if not author and isinstance(cand_meta.get('authors'), list):
                author = _clean_single_line(', '.join(str(a) for a in cand_meta['authors'] if a))
            isbn = _clean_single_line(r['isbn'] or cand_meta.get('isbn13') or cand_meta.get('isbn10') or '')
            orig_isbn = _clean_single_line(r['orig_isbn'] or '')
            publisher = _clean_single_line(cand_meta.get('publisher') or '')
            description = _strip_html(cand_meta.get('description') or '')
            cover_url = _clean_single_line(cand_meta.get('cover_url') or '')
            file_name = _clean_single_line(r['file_name'] or os.path.basename(fp))
            orig_title = _clean_single_line(r['orig_title'] or '')
            orig_author = _clean_single_line(r['orig_author'] or '')
            orig_sha = (r['orig_sha256'] or '').strip().lower()
            new_sha = (r['file_sha256'] or '').strip().lower()

            # Compute standard Calibre target filename: "<Title> - <Author>.epub"
            calibre_author = author.split(',')[0].strip() if ',' in author and '&' not in author else author
            raw_stem = f'{title} - {calibre_author}' if calibre_author else title
            expected_calibre_stem = re.sub(r'[\\/:*?"<>|]', '_', _clean_single_line(raw_stem)).strip(' .')
            if len(expected_calibre_stem) > 180:
                expected_calibre_stem = expected_calibre_stem[:180].rstrip(' ._-')
            expected_calibre_filename = f'{expected_calibre_stem}.epub'

            rec = {
                'file_name': file_name,
                'file_path': fp,
                'mapped_path': mapped_path,
                'orig_sha256': orig_sha,
                'file_sha256': new_sha,
                'title': title,
                'authors': author,
                'publisher': publisher,
                'isbn': isbn,
                'orig_isbn': orig_isbn,
                'orig_title': orig_title,
                'orig_author': orig_author,
                'description': description,
                'cover_url': cover_url,
                'updated_at': (r['updated_at'] or '')[:19].replace('T', ' '),
                'expected_calibre_filename': expected_calibre_filename,
                'expected_moon_stem': _moon_sanitize_stem(expected_calibre_filename),
            }
            records.append(rec)

            if orig_sha:
                by_orig_sha[orig_sha] = rec
            if new_sha:
                by_new_sha[new_sha] = rec
            for raw_i in (isbn, orig_isbn):
                ci = re.sub(r'[^0-9Xx]', '', raw_i).upper()
                if ci and ci not in by_isbn:
                    by_isbn[ci] = rec
            if file_name:
                by_filename[file_name.lower()] = rec
                by_filename[_moon_sanitize_stem(file_name).lower()] = rec
            for t_cand in (orig_title, title, os.path.splitext(file_name)[0]):
                nt = _norm_lookup_str(t_cand)
                if nt and len(nt) >= 4 and nt not in by_norm_title:
                    by_norm_title[nt] = rec

        return records, by_orig_sha, by_new_sha, by_isbn, by_filename, by_norm_title

    def get(self, request):
        path_prefix = (request.GET.get('path_prefix') or 'U:\\Media').strip()
        records, *_ = self._load_enriched_index(path_prefix=path_prefix)
        try:
            limit = min(max(int(request.GET.get('limit', 500)), 1), 10000)
        except ValueError:
            limit = 500
        return Response({
            'ok': True,
            'total_enriched': len(records),
            'items': records[:limit],
        })

    def post(self, request):
        body = request.data or {}
        path_prefix = (body.get('path_prefix') or 'U:\\Media').strip()
        books = body.get('books') or []
        moon_filenames = body.get('moon_filenames') or []

        records, by_orig_sha, by_new_sha, by_isbn, by_filename, by_norm_title = self._load_enriched_index(
            path_prefix=path_prefix
        )

        matched_books = []
        for b in books:
            cal_id = b.get('calibre_id')
            sha = (b.get('sha256') or '').strip().lower()
            raw_isbn = re.sub(r'[^0-9Xx]', '', str(b.get('isbn') or '')).upper()
            b_title = (b.get('title') or '').strip()
            b_authors = (b.get('authors') or '').strip()
            b_fname = (b.get('file_name') or '').strip()

            match_rec = None
            match_reason = ''
            already_same_binary = False

            if sha and sha in by_new_sha:
                match_rec = by_new_sha[sha]
                match_reason = 'exact_enriched_sha256'
                already_same_binary = True
            elif sha and sha in by_orig_sha:
                match_rec = by_orig_sha[sha]
                match_reason = 'orig_sha256'
            elif raw_isbn and raw_isbn in by_isbn:
                match_rec = by_isbn[raw_isbn]
                match_reason = 'isbn'
            elif b_fname and b_fname.lower() in by_filename:
                match_rec = by_filename[b_fname.lower()]
                match_reason = 'file_name'
            else:
                nt = _norm_lookup_str(b_title)
                if nt and nt in by_norm_title:
                    cand = by_norm_title[nt]
                    na_cal = _norm_lookup_str(b_authors)
                    na_enr = _norm_lookup_str(cand.get('authors') or cand.get('orig_author'))
                    if not na_cal or not na_enr or (na_cal in na_enr or na_enr in na_cal):
                        match_rec = cand
                        match_reason = 'title_author'

            if match_rec:
                if sha and match_rec.get('file_sha256') == sha:
                    already_same_binary = True
                matched_books.append({
                    'calibre_id': cal_id,
                    'match_reason': match_reason,
                    'already_same_binary': already_same_binary,
                    'calibre_title': b_title,
                    'calibre_authors': b_authors,
                    'calibre_isbn': b.get('isbn') or '',
                    'calibre_file_name': b_fname,
                    'enriched': match_rec,
                })

        matched_moon = []
        for mf in moon_filenames:
            mf_str = str(mf or '').strip()
            if not mf_str:
                continue
            mf_lower = mf_str.lower()
            if not mf_lower.endswith('.epub'):
                continue
            san_lower = _moon_sanitize_stem(mf_str).lower()
            stem_str = os.path.splitext(mf_str)[0]
            if ' - ' in stem_str:
                title_part, author_part = stem_str.rsplit(' - ', 1)
            else:
                title_part, author_part = stem_str, ''
            nt = _norm_lookup_str(title_part)
            na_moon = _norm_lookup_str(author_part)

            rec = by_filename.get(mf_lower) or by_filename.get(san_lower)
            if not rec and nt and len(nt) >= 4:
                cand = by_norm_title.get(nt)
                if cand:
                    # Verify that the enriched title still shares primary title tokens with the book
                    enr_title_norm = _norm_lookup_str(cand.get('title', ''))
                    moon_title_tokens = {t for t in nt.split() if len(t) >= 3}
                    enr_title_tokens = {t for t in enr_title_norm.split() if len(t) >= 3}
                    title_overlap = bool(
                        enr_title_norm.startswith(nt)
                        or nt.startswith(enr_title_norm)
                        or (moon_title_tokens and len(moon_title_tokens & enr_title_tokens) >= max(1, len(moon_title_tokens) // 2))
                    )
                    if title_overlap:
                        # Verify author token overlap unless Moon+ author was 'Unknown' or empty
                        if not na_moon or na_moon == 'unknown':
                            rec = cand
                        else:
                            cand_auth_tokens = set(_norm_lookup_str(cand.get('authors', '')).split())
                            moon_auth_tokens = {t for t in na_moon.split() if len(t) >= 2}
                            if moon_auth_tokens and (moon_auth_tokens & cand_auth_tokens):
                                rec = cand

            if rec:
                matched_moon.append({
                    'moon_book_filename': mf_str,
                    'match_found': True,
                    'enriched': rec,
                })

        return Response({
            'ok': True,
            'total_enriched_in_db': len(records),
            'books_checked': len(books),
            'books_matched': len(matched_books),
            'matched_books': matched_books,
            'moon_checked': len(moon_filenames),
            'moon_matched': len(matched_moon),
            'matched_moon': matched_moon,
        })


class OnDemandEnrichAPIView(APIView):
    """
    On-Demand Metadata Enrichment API (`POST /mylibrary/api/enrich/`).
    Accepts `{"item_id": "<uuid>"}` or `{"file_id": "<uuid>"}` (and optional `"force": true`),
    invokes `epubmeta` on the physical `.epub` / `.pdf` file on the NAS, updates the embedded OPF/XMP
    metadata on disk, updates `scanner_state.db`, and updates `CatalogItem` & `FileLocation` in BookDB.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import enrich_catalog_item_on_demand, enrich_file_location_on_demand

        body = request.data or {}
        action = str(body.get('action') or request.GET.get('action') or '').strip()
        if action in ('scan_enriched_duplicates', 'merge_enriched_duplicates'):
            from .opds import scan_and_merge_enriched_duplicates
            apply_m = (action == 'merge_enriched_duplicates') or (
                str(body.get('apply_merge', request.GET.get('apply_merge', 'false'))).lower() in ('1', 'true', 'yes')
            )
            return Response(scan_and_merge_enriched_duplicates(apply_merge=apply_m))
        if action in ('batch_fix_switched', 'fix_switched_status', 'stop_fix_switched'):
            from .opds import start_or_get_switched_no_match_batch
            sub_act = 'stop' if action == 'stop_fix_switched' else ('status' if action == 'fix_switched_status' else str(body.get('sub_action') or 'start'))
            sw_dry = str(body.get('dry_run', request.GET.get('dry_run', 'false'))).lower() in ('1', 'true', 'yes')
            try:
                sw_lim = max(0, int(body.get('limit') or request.GET.get('limit') or 0))
            except (ValueError, TypeError):
                sw_lim = 0
            sw_likely = str(body.get('only_likely', request.GET.get('only_likely', 'false'))).lower() in ('1', 'true', 'yes')
            return Response(start_or_get_switched_no_match_batch(action=sub_act, dry_run=sw_dry, limit=sw_lim, only_likely=sw_likely))
        if action in ('batch_ai_nomatch', 'ai_nomatch_status', 'stop_ai_nomatch'):
            from .opds import start_or_get_ai_expand_no_match_batch
            sub_act = 'stop' if action == 'stop_ai_nomatch' else ('status' if action == 'ai_nomatch_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                ai_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                ai_lim = 100
            ai_mark_enr = str(body.get('mark_enriched', request.GET.get('mark_enriched', 'true'))).lower() not in ('0', 'false', 'no')
            ai_only_missing = str(body.get('only_missing_desc', request.GET.get('only_missing_desc', 'true'))).lower() not in ('0', 'false', 'no')
            ai_scope = str(body.get('target_scope') or request.GET.get('target_scope') or 'all').strip().lower()
            return Response(start_or_get_ai_expand_no_match_batch(action=sub_act, limit=ai_lim, mark_enriched=ai_mark_enr, only_missing_desc=ai_only_missing, target_scope=ai_scope))
        if action in ('batch_magazine_toc', 'magazine_toc_status', 'stop_magazine_toc'):
            from .opds import start_or_get_magazine_toc_batch
            sub_act = 'stop' if action == 'stop_magazine_toc' else ('status' if action == 'magazine_toc_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                toc_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                toc_lim = 100
            toc_folder = str(body.get('folder') or request.GET.get('folder') or 'Periodicals').strip()
            toc_series = str(body.get('series') or request.GET.get('series') or '').strip()
            toc_q = str(body.get('q') or request.GET.get('q') or '').strip()
            toc_only_missing = str(body.get('only_missing_toc', request.GET.get('only_missing_toc', 'true'))).lower() not in ('0', 'false', 'no')
            toc_use_batch_api = str(body.get('use_batch_api', request.GET.get('use_batch_api', 'true'))).lower() not in ('0', 'false', 'no')
            raw_auto_loop = body.get('auto_loop', request.GET.get('auto_loop', None))
            toc_auto_loop = None if raw_auto_loop is None else (str(raw_auto_loop).lower() in ('1', 'true', 'yes'))
            vx_unl = bool(request.session.get('vx_unlocked', False))
            return Response(
                start_or_get_magazine_toc_batch(
                    action=sub_act,
                    limit=toc_lim,
                    folder_filter=toc_folder,
                    series_filter=toc_series,
                    search_query=toc_q,
                    only_missing_toc=toc_only_missing,
                    use_batch_api=toc_use_batch_api,
                    vx_unlocked=vx_unl,
                    auto_loop=toc_auto_loop,
                )
            )
        if action == 'extract_magazine_toc':
            from .opds import extract_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            t_force = str(body.get('force_refresh', request.GET.get('force_refresh', 'true'))).lower() in ('1', 'true', 'yes')
            return Response(extract_periodical_toc_for_item(t_item_id, use_ai=True, force_refresh=t_force))
        if action == 'get_magazine_toc':
            from .opds import get_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            entries = get_periodical_toc_for_item(t_item_id)
            return Response({'ok': True, 'item_id': t_item_id, 'toc_entries': entries, 'toc_count': len(entries)})
        item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
        file_id = str(body.get('file_id') or request.GET.get('file_id') or '').strip()
        file_path = (body.get('file_path') or request.GET.get('file_path') or '').strip()
        force = str(body.get('force', request.GET.get('force', 'false'))).lower() in ('1', 'true', 'yes', 'force')
        re_enrich = str(body.get('re_enrich', request.GET.get('re_enrich', 'false'))).lower() in ('1', 'true', 'yes')
        hint_title = (body.get('hint_title') or request.GET.get('hint_title') or '').strip()
        hint_authors = (body.get('hint_authors') or request.GET.get('hint_authors') or '').strip()
        hint_isbn = (body.get('hint_isbn') or request.GET.get('hint_isbn') or '').strip()
        force_ai_vision = str(body.get('force_ai_vision', request.GET.get('force_ai_vision', 'false'))).lower() in ('1', 'true', 'yes')
        review_only = str(body.get('review_only', request.GET.get('review_only', 'false'))).lower() in ('1', 'true', 'yes')
        ai_describe_no_match = str(body.get('ai_describe_no_match', request.GET.get('ai_describe_no_match', 'false'))).lower() in ('1', 'true', 'yes')
        extract_toc_ai = str(body.get('extract_toc_ai', request.GET.get('extract_toc_ai', 'false'))).lower() in ('1', 'true', 'yes')
        raw_ai_imgs = body.get('ai_image_data_uris') or body.get('ai_image_data_uri') or []
        if isinstance(raw_ai_imgs, str):
            ai_image_data_uris = [raw_ai_imgs.strip()] if raw_ai_imgs.strip() else []
        elif isinstance(raw_ai_imgs, list):
            ai_image_data_uris = [str(x).strip() for x in raw_ai_imgs if str(x or '').strip()]
        else:
            ai_image_data_uris = []

        if file_id:
            loc = FileLocation.objects.select_related('catalog_item').filter(id=file_id).first()
            if not loc:
                return Response({'ok': False, 'error': f'FileLocation not found: {file_id}'}, status=404)
            res = enrich_file_location_on_demand(
                loc,
                force=force,
                re_enrich=re_enrich,
                hint_title=hint_title,
                hint_authors=hint_authors,
                hint_isbn=hint_isbn,
                ai_image_data_uris=ai_image_data_uris,
                force_ai_vision=force_ai_vision,
                review_only=review_only,
                ai_describe_no_match=ai_describe_no_match,
                extract_toc_ai=extract_toc_ai,
            )
            if res.get('ok'):
                _mark_status_cache_dirty()
            return Response(res, status=200)

        if file_path and not item_id:
            path_cands = [file_path]
            if file_path.startswith('/books/'):
                path_cands.append('/volume1/common/Media/Books/' + file_path[len('/books/'):])
            elif file_path.startswith('/volume1/common/Media/Books/'):
                path_cands.append('/books/' + file_path[len('/volume1/common/Media/Books/'):])
            loc = FileLocation.objects.select_related('catalog_item').filter(file_path__in=path_cands).first()
            if loc:
                res = enrich_file_location_on_demand(
                    loc,
                    force=force,
                    re_enrich=re_enrich,
                    hint_title=hint_title,
                    hint_authors=hint_authors,
                    hint_isbn=hint_isbn,
                    ai_image_data_uris=ai_image_data_uris,
                    force_ai_vision=force_ai_vision,
                    review_only=review_only,
                    ai_describe_no_match=ai_describe_no_match,
                    extract_toc_ai=extract_toc_ai,
                )
                if res.get('ok'):
                    _mark_status_cache_dirty()
                return Response(res, status=200)

        if item_id:
            from .opds import resolve_catalog_item_by_id_or_fallback
            item = resolve_catalog_item_by_id_or_fallback(
                item_id,
                file_id=(body.get('fallback_file_id') or '').strip(),
                file_path=file_path,
                isbn=hint_isbn or (body.get('isbn') or '').strip(),
                title=(body.get('title') or '').strip() or hint_title,
                authors=(body.get('authors') or '').strip() or hint_authors,
            )
            if not item:
                # If this CatalogItem was already merged/deduplicated into a sibling enriched item during batch enrichment,
                # return a clean already_enriched SUCCESS response so the duplicate card does not turn red 'Failed'.
                return Response(
                    {
                        'ok': True,
                        'status': 'SUCCESS',
                        'already_enriched': True,
                        'merged_away': True,
                        'item_id': item_id,
                        'requested_item_id': item_id,
                        'message': 'Merged into duplicate enriched item.',
                    },
                    status=200,
                )
            res = enrich_catalog_item_on_demand(
                item,
                force=force,
                re_enrich=re_enrich,
                hint_title=hint_title,
                hint_authors=hint_authors,
                hint_isbn=hint_isbn,
                ai_image_data_uris=ai_image_data_uris,
                force_ai_vision=force_ai_vision,
                review_only=review_only,
                ai_describe_no_match=ai_describe_no_match,
                extract_toc_ai=extract_toc_ai,
            )
            if res.get('ok'):
                _mark_status_cache_dirty()
            res['requested_item_id'] = item_id
            return Response(res, status=200)

        return Response({'ok': False, 'error': 'Please provide item_id or file_id.'}, status=400)


class RevertEnrichAPIView(APIView):
    """
    Revert an enriched or in-review `CatalogItem` / `FileLocation` back to its original
    pre-enrichment metadata (`POST /mylibrary/api/revert-enrich/`).
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import resolve_catalog_item_by_id_or_fallback, revert_catalog_item_enrichment

        body = request.data or {}
        action = str(body.get('action') or request.GET.get('action') or '').strip()
        if action in ('scan_enriched_duplicates', 'merge_enriched_duplicates'):
            from .opds import scan_and_merge_enriched_duplicates
            apply_m = (action == 'merge_enriched_duplicates') or (
                str(body.get('apply_merge', request.GET.get('apply_merge', 'false'))).lower() in ('1', 'true', 'yes')
            )
            return Response(scan_and_merge_enriched_duplicates(apply_merge=apply_m))
        if action in ('batch_fix_switched', 'fix_switched_status', 'stop_fix_switched'):
            from .opds import start_or_get_switched_no_match_batch
            sub_act = 'stop' if action == 'stop_fix_switched' else ('status' if action == 'fix_switched_status' else str(body.get('sub_action') or 'start'))
            sw_dry = str(body.get('dry_run', request.GET.get('dry_run', 'false'))).lower() in ('1', 'true', 'yes')
            try:
                sw_lim = max(0, int(body.get('limit') or request.GET.get('limit') or 0))
            except (ValueError, TypeError):
                sw_lim = 0
            sw_likely = str(body.get('only_likely', request.GET.get('only_likely', 'false'))).lower() in ('1', 'true', 'yes')
            return Response(start_or_get_switched_no_match_batch(action=sub_act, dry_run=sw_dry, limit=sw_lim, only_likely=sw_likely))
        if action in ('batch_ai_nomatch', 'ai_nomatch_status', 'stop_ai_nomatch'):
            from .opds import start_or_get_ai_expand_no_match_batch
            sub_act = 'stop' if action == 'stop_ai_nomatch' else ('status' if action == 'ai_nomatch_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                ai_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                ai_lim = 100
            ai_mark_enr = str(body.get('mark_enriched', request.GET.get('mark_enriched', 'true'))).lower() not in ('0', 'false', 'no')
            ai_only_missing = str(body.get('only_missing_desc', request.GET.get('only_missing_desc', 'true'))).lower() not in ('0', 'false', 'no')
            ai_scope = str(body.get('target_scope') or request.GET.get('target_scope') or 'all').strip().lower()
            return Response(start_or_get_ai_expand_no_match_batch(action=sub_act, limit=ai_lim, mark_enriched=ai_mark_enr, only_missing_desc=ai_only_missing, target_scope=ai_scope))
        if action in ('batch_magazine_toc', 'magazine_toc_status', 'stop_magazine_toc'):
            from .opds import start_or_get_magazine_toc_batch
            sub_act = 'stop' if action == 'stop_magazine_toc' else ('status' if action == 'magazine_toc_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                toc_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                toc_lim = 100
            toc_folder = str(body.get('folder') or request.GET.get('folder') or 'Periodicals').strip()
            toc_series = str(body.get('series') or request.GET.get('series') or '').strip()
            toc_q = str(body.get('q') or request.GET.get('q') or '').strip()
            toc_only_missing = str(body.get('only_missing_toc', request.GET.get('only_missing_toc', 'true'))).lower() not in ('0', 'false', 'no')
            toc_use_batch_api = str(body.get('use_batch_api', request.GET.get('use_batch_api', 'true'))).lower() not in ('0', 'false', 'no')
            raw_auto_loop = body.get('auto_loop', request.GET.get('auto_loop', None))
            toc_auto_loop = None if raw_auto_loop is None else (str(raw_auto_loop).lower() in ('1', 'true', 'yes'))
            vx_unl = bool(request.session.get('vx_unlocked', False))
            return Response(
                start_or_get_magazine_toc_batch(
                    action=sub_act,
                    limit=toc_lim,
                    folder_filter=toc_folder,
                    series_filter=toc_series,
                    search_query=toc_q,
                    only_missing_toc=toc_only_missing,
                    use_batch_api=toc_use_batch_api,
                    vx_unlocked=vx_unl,
                    auto_loop=toc_auto_loop,
                )
            )
        if action == 'extract_magazine_toc':
            from .opds import extract_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            t_force = str(body.get('force_refresh', request.GET.get('force_refresh', 'true'))).lower() in ('1', 'true', 'yes')
            return Response(extract_periodical_toc_for_item(t_item_id, use_ai=True, force_refresh=t_force))
        if action == 'get_magazine_toc':
            from .opds import get_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            entries = get_periodical_toc_for_item(t_item_id)
            return Response({'ok': True, 'item_id': t_item_id, 'toc_entries': entries, 'toc_count': len(entries)})
        item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
        file_id = str(body.get('file_id') or request.GET.get('file_id') or '').strip()
        file_path = (body.get('file_path') or request.GET.get('file_path') or '').strip()

        loc = None
        item = None
        if file_id:
            loc = FileLocation.objects.select_related('catalog_item').filter(id=file_id).first()
            if loc:
                item = loc.catalog_item
        if not item and item_id:
            item = resolve_catalog_item_by_id_or_fallback(item_id, file_id=file_id, file_path=file_path)

        if not item and not loc and not file_path:
            return Response({'ok': False, 'error': 'Please provide item_id, file_id, or file_path.'}, status=400)

        res = revert_catalog_item_enrichment(item=item, file_loc=loc, file_path=file_path)
        if res.get('ok'):
            _mark_status_cache_dirty()
        return Response(res, status=200 if res.get('ok') else 422)


class MoveToMagAPIView(APIView):
    """
    Move a Magazine / Periodical `CatalogItem` or `FileLocation` from `/books` to `/toMags`
    (`POST /mylibrary/api/move-to-mag/`), cleaning up `scanner_state.db` and `BookDB`.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import (
            move_catalog_item_to_tomags,
            move_file_location_to_tomags,
            resolve_catalog_item_by_id_or_fallback,
        )

        body = request.data or {}
        action = str(body.get('action') or request.GET.get('action') or '').strip()
        if action in ('scan_enriched_duplicates', 'merge_enriched_duplicates'):
            from .opds import scan_and_merge_enriched_duplicates
            apply_m = (action == 'merge_enriched_duplicates') or (
                str(body.get('apply_merge', request.GET.get('apply_merge', 'false'))).lower() in ('1', 'true', 'yes')
            )
            return Response(scan_and_merge_enriched_duplicates(apply_merge=apply_m))
        if action in ('batch_fix_switched', 'fix_switched_status', 'stop_fix_switched'):
            from .opds import start_or_get_switched_no_match_batch
            sub_act = 'stop' if action == 'stop_fix_switched' else ('status' if action == 'fix_switched_status' else str(body.get('sub_action') or 'start'))
            sw_dry = str(body.get('dry_run', request.GET.get('dry_run', 'false'))).lower() in ('1', 'true', 'yes')
            try:
                sw_lim = max(0, int(body.get('limit') or request.GET.get('limit') or 0))
            except (ValueError, TypeError):
                sw_lim = 0
            sw_likely = str(body.get('only_likely', request.GET.get('only_likely', 'false'))).lower() in ('1', 'true', 'yes')
            return Response(start_or_get_switched_no_match_batch(action=sub_act, dry_run=sw_dry, limit=sw_lim, only_likely=sw_likely))
        if action in ('batch_ai_nomatch', 'ai_nomatch_status', 'stop_ai_nomatch'):
            from .opds import start_or_get_ai_expand_no_match_batch
            sub_act = 'stop' if action == 'stop_ai_nomatch' else ('status' if action == 'ai_nomatch_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                ai_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                ai_lim = 100
            ai_mark_enr = str(body.get('mark_enriched', request.GET.get('mark_enriched', 'true'))).lower() not in ('0', 'false', 'no')
            ai_only_missing = str(body.get('only_missing_desc', request.GET.get('only_missing_desc', 'true'))).lower() not in ('0', 'false', 'no')
            ai_scope = str(body.get('target_scope') or request.GET.get('target_scope') or 'all').strip().lower()
            return Response(start_or_get_ai_expand_no_match_batch(action=sub_act, limit=ai_lim, mark_enriched=ai_mark_enr, only_missing_desc=ai_only_missing, target_scope=ai_scope))
        if action in ('batch_magazine_toc', 'magazine_toc_status', 'stop_magazine_toc'):
            from .opds import start_or_get_magazine_toc_batch
            sub_act = 'stop' if action == 'stop_magazine_toc' else ('status' if action == 'magazine_toc_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                toc_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                toc_lim = 100
            toc_folder = str(body.get('folder') or request.GET.get('folder') or 'Periodicals').strip()
            toc_series = str(body.get('series') or request.GET.get('series') or '').strip()
            toc_q = str(body.get('q') or request.GET.get('q') or '').strip()
            toc_only_missing = str(body.get('only_missing_toc', request.GET.get('only_missing_toc', 'true'))).lower() not in ('0', 'false', 'no')
            toc_use_batch_api = str(body.get('use_batch_api', request.GET.get('use_batch_api', 'true'))).lower() not in ('0', 'false', 'no')
            raw_auto_loop = body.get('auto_loop', request.GET.get('auto_loop', None))
            toc_auto_loop = None if raw_auto_loop is None else (str(raw_auto_loop).lower() in ('1', 'true', 'yes'))
            vx_unl = bool(request.session.get('vx_unlocked', False))
            return Response(
                start_or_get_magazine_toc_batch(
                    action=sub_act,
                    limit=toc_lim,
                    folder_filter=toc_folder,
                    series_filter=toc_series,
                    search_query=toc_q,
                    only_missing_toc=toc_only_missing,
                    use_batch_api=toc_use_batch_api,
                    vx_unlocked=vx_unl,
                    auto_loop=toc_auto_loop,
                )
            )
        if action == 'extract_magazine_toc':
            from .opds import extract_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            t_force = str(body.get('force_refresh', request.GET.get('force_refresh', 'true'))).lower() in ('1', 'true', 'yes')
            return Response(extract_periodical_toc_for_item(t_item_id, use_ai=True, force_refresh=t_force))
        if action == 'get_magazine_toc':
            from .opds import get_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            entries = get_periodical_toc_for_item(t_item_id)
            return Response({'ok': True, 'item_id': t_item_id, 'toc_entries': entries, 'toc_count': len(entries)})
        item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
        file_id = str(body.get('file_id') or request.GET.get('file_id') or '').strip()
        target_bucket = str(body.get('target_bucket') or request.GET.get('target_bucket') or '').strip()
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        force_adult = vx_unlocked and target_bucket.lower() in ('archive-x', 'xadult', 'xtoadult')
        force_standard = target_bucket.lower() in ('periodicals', 'magazine', 'magazines')

        if file_id:
            loc = FileLocation.objects.select_related('catalog_item').filter(id=file_id).first()
            if not loc:
                return Response({'ok': False, 'error': f'FileLocation not found: {file_id}'}, status=404)
            res = move_file_location_to_tomags(loc, force_adult=force_adult, force_standard=force_standard)
            return Response(res, status=200 if res.get('ok') else 422)

        if item_id:
            item = resolve_catalog_item_by_id_or_fallback(item_id)
            if not item:
                return Response({'ok': False, 'error': f'CatalogItem not found: {item_id}'}, status=404)
            res = move_catalog_item_to_tomags(
                item,
                only_detected_mags=False,
                force_adult=force_adult,
                force_standard=force_standard,
            )
            return Response(res, status=200 if res.get('ok') else 422)

        return Response({'ok': False, 'error': 'Please provide item_id or file_id.'}, status=400)


class MoveToBookAPIView(APIView):
    """
    Move a Magazine / Periodical `CatalogItem` or `FileLocation` from `/periodicals` (or `/toMags`)
    to `/toBooks` -> `/books/<Category>/<Shard>/` (`POST /mylibrary/api/move-to-book/`),
    converting `item_type` to `BOOK` and triggering background `epubmeta` Book Enrichment.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import (
            move_catalog_item_to_tobooks,
            move_file_location_to_tobooks,
            resolve_catalog_item_by_id_or_fallback,
        )

        body = request.data or {}
        action = str(body.get('action') or request.GET.get('action') or '').strip()
        if action in ('scan_enriched_duplicates', 'merge_enriched_duplicates'):
            from .opds import scan_and_merge_enriched_duplicates
            apply_m = (action == 'merge_enriched_duplicates') or (
                str(body.get('apply_merge', request.GET.get('apply_merge', 'false'))).lower() in ('1', 'true', 'yes')
            )
            return Response(scan_and_merge_enriched_duplicates(apply_merge=apply_m))
        if action in ('batch_fix_switched', 'fix_switched_status', 'stop_fix_switched'):
            from .opds import start_or_get_switched_no_match_batch
            sub_act = 'stop' if action == 'stop_fix_switched' else ('status' if action == 'fix_switched_status' else str(body.get('sub_action') or 'start'))
            sw_dry = str(body.get('dry_run', request.GET.get('dry_run', 'false'))).lower() in ('1', 'true', 'yes')
            try:
                sw_lim = max(0, int(body.get('limit') or request.GET.get('limit') or 0))
            except (ValueError, TypeError):
                sw_lim = 0
            sw_likely = str(body.get('only_likely', request.GET.get('only_likely', 'false'))).lower() in ('1', 'true', 'yes')
            return Response(start_or_get_switched_no_match_batch(action=sub_act, dry_run=sw_dry, limit=sw_lim, only_likely=sw_likely))
        if action in ('batch_ai_nomatch', 'ai_nomatch_status', 'stop_ai_nomatch'):
            from .opds import start_or_get_ai_expand_no_match_batch
            sub_act = 'stop' if action == 'stop_ai_nomatch' else ('status' if action == 'ai_nomatch_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                ai_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                ai_lim = 100
            ai_mark_enr = str(body.get('mark_enriched', request.GET.get('mark_enriched', 'true'))).lower() not in ('0', 'false', 'no')
            ai_only_missing = str(body.get('only_missing_desc', request.GET.get('only_missing_desc', 'true'))).lower() not in ('0', 'false', 'no')
            ai_scope = str(body.get('target_scope') or request.GET.get('target_scope') or 'all').strip().lower()
            return Response(start_or_get_ai_expand_no_match_batch(action=sub_act, limit=ai_lim, mark_enriched=ai_mark_enr, only_missing_desc=ai_only_missing, target_scope=ai_scope))
        if action in ('batch_magazine_toc', 'magazine_toc_status', 'stop_magazine_toc'):
            from .opds import start_or_get_magazine_toc_batch
            sub_act = 'stop' if action == 'stop_magazine_toc' else ('status' if action == 'magazine_toc_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                toc_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                toc_lim = 100
            toc_folder = str(body.get('folder') or request.GET.get('folder') or 'Periodicals').strip()
            toc_series = str(body.get('series') or request.GET.get('series') or '').strip()
            toc_q = str(body.get('q') or request.GET.get('q') or '').strip()
            toc_only_missing = str(body.get('only_missing_toc', request.GET.get('only_missing_toc', 'true'))).lower() not in ('0', 'false', 'no')
            toc_use_batch_api = str(body.get('use_batch_api', request.GET.get('use_batch_api', 'true'))).lower() not in ('0', 'false', 'no')
            raw_auto_loop = body.get('auto_loop', request.GET.get('auto_loop', None))
            toc_auto_loop = None if raw_auto_loop is None else (str(raw_auto_loop).lower() in ('1', 'true', 'yes'))
            vx_unl = bool(request.session.get('vx_unlocked', False))
            return Response(
                start_or_get_magazine_toc_batch(
                    action=sub_act,
                    limit=toc_lim,
                    folder_filter=toc_folder,
                    series_filter=toc_series,
                    search_query=toc_q,
                    only_missing_toc=toc_only_missing,
                    use_batch_api=toc_use_batch_api,
                    vx_unlocked=vx_unl,
                    auto_loop=toc_auto_loop,
                )
            )
        if action == 'extract_magazine_toc':
            from .opds import extract_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            t_force = str(body.get('force_refresh', request.GET.get('force_refresh', 'true'))).lower() in ('1', 'true', 'yes')
            return Response(extract_periodical_toc_for_item(t_item_id, use_ai=True, force_refresh=t_force))
        if action == 'get_magazine_toc':
            from .opds import get_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            entries = get_periodical_toc_for_item(t_item_id)
            return Response({'ok': True, 'item_id': t_item_id, 'toc_entries': entries, 'toc_count': len(entries)})
        item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
        file_id = str(body.get('file_id') or request.GET.get('file_id') or '').strip()
        target_folder = (body.get('target_folder') or request.GET.get('target_folder') or '').strip() or None

        if file_id:
            loc = FileLocation.objects.select_related('catalog_item').filter(id=file_id).first()
            if not loc:
                return Response({'ok': False, 'error': f'FileLocation not found: {file_id}'}, status=404)
            res = move_file_location_to_tobooks(loc, explicit_folder=target_folder, enrich_in_background=True)
            return Response(res, status=200 if res.get('ok') else 422)

        if item_id:
            item = resolve_catalog_item_by_id_or_fallback(item_id)
            if not item:
                return Response({'ok': False, 'error': f'CatalogItem not found: {item_id}'}, status=404)
            res = move_catalog_item_to_tobooks(item, explicit_folder=target_folder, enrich_in_background=True)
            return Response(res, status=200 if res.get('ok') else 422)

        return Response({'ok': False, 'error': 'Please provide item_id or file_id.'}, status=400)


class UndoMoveToMagAPIView(APIView):
    """
    Restore a `CatalogItem` or `FileLocation` from `/toMags` back to `/books/...`
    (`POST /mylibrary/api/undo-to-mag/`), optionally running `epubmeta` enrichment as a Book.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import undo_move_from_tomags

        body = request.data or {}
        action = str(body.get('action') or request.GET.get('action') or '').strip()
        if action in ('scan_enriched_duplicates', 'merge_enriched_duplicates'):
            from .opds import scan_and_merge_enriched_duplicates
            apply_m = (action == 'merge_enriched_duplicates') or (
                str(body.get('apply_merge', request.GET.get('apply_merge', 'false'))).lower() in ('1', 'true', 'yes')
            )
            return Response(scan_and_merge_enriched_duplicates(apply_merge=apply_m))
        if action in ('batch_fix_switched', 'fix_switched_status', 'stop_fix_switched'):
            from .opds import start_or_get_switched_no_match_batch
            sub_act = 'stop' if action == 'stop_fix_switched' else ('status' if action == 'fix_switched_status' else str(body.get('sub_action') or 'start'))
            sw_dry = str(body.get('dry_run', request.GET.get('dry_run', 'false'))).lower() in ('1', 'true', 'yes')
            try:
                sw_lim = max(0, int(body.get('limit') or request.GET.get('limit') or 0))
            except (ValueError, TypeError):
                sw_lim = 0
            sw_likely = str(body.get('only_likely', request.GET.get('only_likely', 'false'))).lower() in ('1', 'true', 'yes')
            return Response(start_or_get_switched_no_match_batch(action=sub_act, dry_run=sw_dry, limit=sw_lim, only_likely=sw_likely))
        if action in ('batch_ai_nomatch', 'ai_nomatch_status', 'stop_ai_nomatch'):
            from .opds import start_or_get_ai_expand_no_match_batch
            sub_act = 'stop' if action == 'stop_ai_nomatch' else ('status' if action == 'ai_nomatch_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                ai_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                ai_lim = 100
            ai_mark_enr = str(body.get('mark_enriched', request.GET.get('mark_enriched', 'true'))).lower() not in ('0', 'false', 'no')
            ai_only_missing = str(body.get('only_missing_desc', request.GET.get('only_missing_desc', 'true'))).lower() not in ('0', 'false', 'no')
            ai_scope = str(body.get('target_scope') or request.GET.get('target_scope') or 'all').strip().lower()
            return Response(start_or_get_ai_expand_no_match_batch(action=sub_act, limit=ai_lim, mark_enriched=ai_mark_enr, only_missing_desc=ai_only_missing, target_scope=ai_scope))
        if action in ('batch_magazine_toc', 'magazine_toc_status', 'stop_magazine_toc'):
            from .opds import start_or_get_magazine_toc_batch
            sub_act = 'stop' if action == 'stop_magazine_toc' else ('status' if action == 'magazine_toc_status' else str(body.get('sub_action') or 'start'))
            raw_lim = body.get('limit') if body.get('limit') is not None else request.GET.get('limit')
            try:
                toc_lim = max(0, int(raw_lim)) if raw_lim is not None and str(raw_lim).strip() != '' else 100
            except (ValueError, TypeError):
                toc_lim = 100
            toc_folder = str(body.get('folder') or request.GET.get('folder') or 'Periodicals').strip()
            toc_series = str(body.get('series') or request.GET.get('series') or '').strip()
            toc_q = str(body.get('q') or request.GET.get('q') or '').strip()
            toc_only_missing = str(body.get('only_missing_toc', request.GET.get('only_missing_toc', 'true'))).lower() not in ('0', 'false', 'no')
            toc_use_batch_api = str(body.get('use_batch_api', request.GET.get('use_batch_api', 'true'))).lower() not in ('0', 'false', 'no')
            raw_auto_loop = body.get('auto_loop', request.GET.get('auto_loop', None))
            toc_auto_loop = None if raw_auto_loop is None else (str(raw_auto_loop).lower() in ('1', 'true', 'yes'))
            vx_unl = bool(request.session.get('vx_unlocked', False))
            return Response(
                start_or_get_magazine_toc_batch(
                    action=sub_act,
                    limit=toc_lim,
                    folder_filter=toc_folder,
                    series_filter=toc_series,
                    search_query=toc_q,
                    only_missing_toc=toc_only_missing,
                    use_batch_api=toc_use_batch_api,
                    vx_unlocked=vx_unl,
                    auto_loop=toc_auto_loop,
                )
            )
        if action == 'extract_magazine_toc':
            from .opds import extract_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            t_force = str(body.get('force_refresh', request.GET.get('force_refresh', 'true'))).lower() in ('1', 'true', 'yes')
            return Response(extract_periodical_toc_for_item(t_item_id, use_ai=True, force_refresh=t_force))
        if action == 'get_magazine_toc':
            from .opds import get_periodical_toc_for_item
            t_item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
            entries = get_periodical_toc_for_item(t_item_id)
            return Response({'ok': True, 'item_id': t_item_id, 'toc_entries': entries, 'toc_count': len(entries)})
        item_id = str(body.get('item_id') or request.GET.get('item_id') or '').strip()
        file_id = str(body.get('file_id') or request.GET.get('file_id') or '').strip()
        moved_files = body.get('moved_files')
        if isinstance(moved_files, str):
            moved_files = [x.strip() for x in moved_files.split(',') if x.strip()]
        elif not isinstance(moved_files, list):
            moved_files = None
        enrich_after = str(body.get('enrich') or request.GET.get('enrich') or '').strip().lower() in ('1', 'true', 'yes')

        res = undo_move_from_tomags(
            item_id=item_id,
            file_id=file_id,
            moved_files=moved_files,
            enrich_after=enrich_after,
        )
        return Response(res, status=200 if (res.get('ok') or res.get('restored_from_tomags')) else 422)


class RetagFolderAPIView(APIView):
    """
    Single & Bulk Retag / Move Folder API (`POST /mylibrary/api/retag-folder/`).
    Physically moves one or more items/files into an existing or newly created top-level folder
    under `/books/<target_folder>`, `/periodicals/<Series>/<Year>/` (`target_folder="Periodicals"`),
    or `/xAdult/<Series>/<Year>/` (`target_folder="Archive-X"`, when session is unlocked),
    and updates `FileLocation`, `processed_files`, and `file_states` atomically.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import retag_catalog_items_to_folder

        body = request.data or {}
        target_folder = (body.get('target_folder') or request.GET.get('target_folder') or '').strip()
        raw_item_ids = body.get('item_ids') or body.get('item_id') or []
        raw_file_ids = body.get('file_ids') or body.get('file_id') or []

        if isinstance(raw_item_ids, str):
            item_ids = [x.strip() for x in raw_item_ids.split(',') if x.strip()]
        elif isinstance(raw_item_ids, list):
            item_ids = [str(x).strip() for x in raw_item_ids if str(x or '').strip()]
        else:
            item_ids = []

        if isinstance(raw_file_ids, str):
            file_ids = [x.strip() for x in raw_file_ids.split(',') if x.strip()]
        elif isinstance(raw_file_ids, list):
            file_ids = [str(x).strip() for x in raw_file_ids if str(x or '').strip()]
        else:
            file_ids = []

        if not target_folder:
            return Response({'ok': False, 'error': 'target_folder is required.'}, status=400)
        if not item_ids and not file_ids:
            return Response({'ok': False, 'error': 'Provide item_ids or file_ids to move.'}, status=400)

        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        series_name = (body.get('series_name') or request.GET.get('series_name') or '').strip()
        res = retag_catalog_items_to_folder(
            item_ids=item_ids,
            file_ids=file_ids,
            target_folder=target_folder,
            vx_unlocked=vx_unlocked,
            series_name=series_name,
        )
        return Response(res, status=200 if res.get('ok') else 422)


class VxToggleAPIView(APIView):
    """
    Disguised session state toggle endpoint (`POST /mylibrary/api/vx-toggle/`).
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        body = request.data or {}
        mode = (body.get('mode') or '').strip().lower()
        cur = bool(request.session.get('vx_unlocked', False))
        if mode in ('1', 'true', 'on', 'x'):
            new_state = True
        elif mode in ('0', 'false', 'off'):
            new_state = False
        else:
            new_state = not cur
        request.session['vx_unlocked'] = new_state
        if new_state:
            request.session.set_expiry(0)
        return Response({'ok': True, 'v': 'x' if new_state else '0'})


class ToggleInterestingAPIView(APIView):
    """
    Toggle or set the 'Interesting' flag for a `CatalogItem` (`POST /mylibrary/api/interesting/`).
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import invalidate_audiobook_catalog_cache, set_book_interesting

        body = request.data or {}
        item_id = (body.get('item_id') or request.GET.get('item_id') or '').strip()
        raw_state = body.get('is_interesting')
        is_interesting = None
        if raw_state is not None:
            is_interesting = str(raw_state).lower() in ('1', 'true', 'yes')

        res = set_book_interesting(item_id, is_interesting)
        invalidate_audiobook_catalog_cache()
        return Response(res, status=200 if res.get('ok') else 400)


class ToggleBadMetadataAPIView(APIView):
    """
    Toggle or set the 'Bad Metadata' flag for a `CatalogItem` (`POST /mylibrary/api/bad-metadata/`).
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import set_book_bad_metadata

        body = request.data or {}
        item_id = (body.get('item_id') or request.GET.get('item_id') or '').strip()
        reason = (body.get('reason') or request.GET.get('reason') or '').strip()
        raw_state = body.get('is_bad_metadata')
        is_bad = None
        if raw_state is not None:
            is_bad = str(raw_state).lower() in ('1', 'true', 'yes')

        res = set_book_bad_metadata(item_id, is_bad=is_bad, reason=reason)
        return Response(res, status=200 if res.get('ok') else 400)


class ToggleNeedsCoverAPIView(APIView):
    """
    Flag or dismiss a `CatalogItem` on the 'Missing / Text Cover' shelf (`POST /mylibrary/api/needs-cover/`).
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import set_book_needs_cover

        body = request.data or {}
        item_id = (body.get('item_id') or request.GET.get('item_id') or '').strip()
        cover_issue = (body.get('cover_issue') or request.GET.get('cover_issue') or 'text_only').strip()
        reason = (body.get('reason') or request.GET.get('reason') or '').strip()
        raw_state = body.get('needs_cover')
        needs_cover = None
        if raw_state is not None:
            needs_cover = str(raw_state).lower() in ('1', 'true', 'yes')

        res = set_book_needs_cover(item_id, needs_cover=needs_cover, cover_issue=cover_issue, reason=reason)
        return Response(res, status=200 if res.get('ok') else 400)


class CoverSearchAPIView(APIView):
    """
    Web Cover Search API (`POST /mylibrary/api/cover-search/`), modeled after Moon+ Reader's
    'Download cover from internet' feature. Queries Apple Books, Google Books, and Open Library
    in parallel and returns candidate cover thumbnails (with the book's Original Cover first unless missing).
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return self.post(request)

    def post(self, request):
        from .opds import search_book_covers_web

        body = request.data if hasattr(request, 'data') and isinstance(request.data, dict) else {}
        query = (body.get('query') or request.GET.get('query') or request.GET.get('q') or '').strip()
        title = (body.get('title') or request.GET.get('title') or '').strip()
        authors = (body.get('authors') or request.GET.get('authors') or '').strip()
        isbn = (body.get('isbn') or request.GET.get('isbn') or '').strip()
        item_id = (body.get('item_id') or request.GET.get('item_id') or '').strip()

        covers = search_book_covers_web(query=query, title=title, authors=authors, isbn=isbn, item_id=item_id)
        return Response({'ok': True, 'count': len(covers), 'covers': covers})


class CoverApplyAPIView(APIView):
    """
    Apply a chosen web cover URL to a `CatalogItem` (`POST /mylibrary/api/cover-apply/`).
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import apply_book_cover_to_item

        body = request.data or {}
        item_id = (body.get('item_id') or '').strip()
        cover_url = (body.get('cover_url') or '').strip()
        fallback_url = (body.get('fallback_url') or '').strip()
        file_id = (body.get('file_id') or '').strip()
        file_path = (body.get('file_path') or '').strip()
        isbn = (body.get('isbn') or '').strip()
        title = (body.get('title') or '').strip()
        authors = (body.get('authors') or '').strip()
        query = (body.get('query') or '').strip()
        selected_candidate = body.get('selected_candidate') if isinstance(body.get('selected_candidate'), dict) else None
        all_candidates = body.get('all_candidates') if isinstance(body.get('all_candidates'), list) else None
        if not (item_id or file_id or file_path or isbn or title or query) or not cover_url:
            return Response({'ok': False, 'error': 'item_id and cover_url are required.'}, status=400)

        res = apply_book_cover_to_item(
            item_id,
            cover_url,
            fallback_url=fallback_url,
            file_id=file_id,
            file_path=file_path,
            isbn=isbn,
            title=title,
            authors=authors,
            query=query,
            selected_candidate=selected_candidate,
            all_candidates=all_candidates,
        )
        return Response(res, status=200 if res.get('ok') else 422)


class CoverTelemetryAPIView(APIView):
    """
    Cover Selection Telemetry API (`GET /mylibrary/api/cover-telemetry/`):
    Returns captured cover selection records (manual & automatic) with before/after image metrics,
    title/author similarity scores, candidate lists, and optional base64 thumbnails for algorithm analysis.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .opds import get_cover_selection_telemetry
        try:
            limit = int(request.query_params.get('limit') or 100)
        except Exception:
            limit = 100
        include_thumbnails = str(request.query_params.get('thumbnails') or '0').lower() in ('1', 'true', 'yes')
        rows = get_cover_selection_telemetry(limit=limit, include_thumbnails=include_thumbnails)
        return Response({
            'ok': True,
            'count': len(rows),
            'records': rows,
        })


class CoverGenerateAPIView(APIView):
    """
    On-demand Book Cover Generator & Original Cover Revert API (`POST /mylibrary/api/cover-generate/`):
      - `action="generate"` (default): Generates a new custom cover based on the book's description,
        content, tags, and title, saves it to `catalog_generated_covers` in BookDB, and applies it.
      - `action="revert_original"`: Reverts the book's active cover back to its original cover
        while keeping generated covers saved in BookDB.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import generate_book_cover_for_item, revert_book_cover_to_original

        body = request.data or {}
        action = (body.get('action') or 'generate').strip().lower()
        item_id = (body.get('item_id') or '').strip()
        file_id = (body.get('file_id') or '').strip()
        file_path = (body.get('file_path') or '').strip()
        isbn = (body.get('isbn') or '').strip()
        title = (body.get('title') or '').strip()
        authors = (body.get('authors') or '').strip()
        publisher = (body.get('publisher') or '').strip()
        description = (body.get('description') or '').strip()
        style_hint = (body.get('style_hint') or '').strip()
        query = (body.get('query') or '').strip()
        apply_immediately = str(body.get('apply_immediately', 'true')).lower() not in ('0', 'false', 'no')

        if action in ('flip_vertical', 'flip_horizontal', 'rotate_90_cw', 'rotate_90_ccw', 'rotate_180'):
            import base64
            import io
            import requests
            from PIL import Image
            from .opds import apply_book_cover_to_item, resolve_catalog_item_by_id_or_fallback

            item = resolve_catalog_item_by_id_or_fallback(
                item_id,
                file_id=file_id,
                file_path=file_path,
                isbn=isbn,
                title=title,
                authors=authors,
                query=query,
            )
            if not item:
                return Response({'ok': False, 'error': f'CatalogItem not found: {item_id}'}, status=404)

            raw_bytes = None
            src_thumb = (item.cover_thumbnail or '').strip()
            if src_thumb.startswith('data:image/') and ',' in src_thumb:
                try:
                    raw_bytes = base64.b64decode(src_thumb.split(',', 1)[1])
                except Exception:
                    raw_bytes = None
            if not raw_bytes and item.cover_image_url:
                try:
                    r_img = requests.get(item.cover_image_url, timeout=8.0)
                    if r_img.status_code == 200 and len(r_img.content) > 200:
                        raw_bytes = r_img.content
                except Exception:
                    raw_bytes = None
            if not raw_bytes:
                return Response({'ok': False, 'error': 'This item has no active cover image to flip or rotate.'}, status=422)

            try:
                img = Image.open(io.BytesIO(raw_bytes))
                if img.mode not in ('RGB', 'L'):
                    img = img.convert('RGB')
                if action == 'flip_vertical':
                    img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                    op_label = 'Flipped Vertically'
                elif action == 'flip_horizontal':
                    img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                    op_label = 'Flipped Horizontally'
                elif action == 'rotate_90_cw':
                    img = img.transpose(Image.Transpose.ROTATE_270)
                    op_label = 'Rotated 90° CW'
                elif action == 'rotate_90_ccw':
                    img = img.transpose(Image.Transpose.ROTATE_90)
                    op_label = 'Rotated 90° CCW'
                else:
                    img = img.transpose(Image.Transpose.ROTATE_180)
                    op_label = 'Rotated 180°'

                buf = io.BytesIO()
                img.save(buf, format='JPEG', quality=90, optimize=True)
                data_uri = f"data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"
            except Exception as exc:
                return Response({'ok': False, 'error': f'Failed to transform cover image: {exc}'}, status=422)

            res = apply_book_cover_to_item(
                item.id,
                data_uri,
                file_id=file_id,
                file_path=file_path,
                isbn=isbn,
                title=title,
                authors=authors,
                query=query,
                user_selected=True,
                selected_candidate={'source': f'Cover {op_label}', 'title': item.title or ''},
            )
            res['transform_label'] = op_label
            return Response(res, status=200 if res.get('ok') else 422)

        if action in ('revert', 'revert_original', 'original'):
            res = revert_book_cover_to_original(
                item_id,
                file_id=file_id,
                file_path=file_path,
                isbn=isbn,
                title=title,
                authors=authors,
                query=query,
            )
            return Response(res, status=200 if res.get('ok') else 422)

        res = generate_book_cover_for_item(
            item_id,
            file_id=file_id,
            file_path=file_path,
            isbn=isbn,
            title=title,
            authors=authors,
            publisher=publisher,
            description=description,
            style_hint=style_hint,
            query=query,
            apply_immediately=apply_immediately,
        )
        return Response(res, status=200 if res.get('ok') else 422)


class AiDescriptionGenerateAPIView(APIView):
    """
    On-demand AI Content-Based Description & Metadata Generator API (`POST /mylibrary/api/ai-description/`):
    Generates a 2-4 sentence synopsis grounded in the book's actual content (front matter,
    table of contents, preface, opening chapters, and/or rendered page images) and/or extracts
    clean Title & Author(s) (`mode='description' | 'title_author' | 'all'`), saving directly to BookDB.
    """
    authentication_classes = []
    permission_classes = []
    default_mode = 'description'

    def post(self, request):
        from .opds import generate_ai_description_from_content, repair_truncated_descriptions_in_bookdb

        body = request.data or {}
        action = str(body.get('action') or request.GET.get('action') or '').strip().lower()
        if action == 'repair_truncated_status':
            from .opds import get_truncated_repair_job_status
            return Response(get_truncated_repair_job_status(), status=200)
        if action in ('repair_truncated', 'scan_truncated'):
            dry_run = (action == 'scan_truncated') or (
                str(body.get('dry_run', request.GET.get('dry_run', 'false'))).lower() in ('1', 'true', 'yes')
            )
            bg = str(body.get('background', request.GET.get('background', 'false'))).lower() in ('1', 'true', 'yes')
            try:
                limit = int(body.get('limit') or request.GET.get('limit') or 100)
            except Exception:
                limit = 100
            if bg and not dry_run:
                from .opds import start_background_truncated_description_repair
                return Response(start_background_truncated_description_repair(limit=limit), status=200)
            return Response(repair_truncated_descriptions_in_bookdb(limit=limit, dry_run=dry_run), status=200)
        item_id = str(body.get('item_id') or '').strip()
        file_id = str(body.get('file_id') or '').strip()
        file_path = str(body.get('file_path') or '').strip()
        isbn = str(body.get('isbn') or '').strip()
        title = str(body.get('title') or '').strip()
        raw_authors = body.get('authors')
        if isinstance(raw_authors, list):
            authors = ', '.join(str(a).strip() for a in raw_authors if str(a or '').strip())
        else:
            authors = str(raw_authors or '').strip()
        publisher = str(body.get('publisher') or '').strip()
        apply_immediately = str(body.get('apply_immediately', 'true')).lower() not in ('0', 'false', 'no')
        mode = str(body.get('mode') or self.default_mode or 'description').strip().lower()
        raw_imgs = body.get('image_data_uris')
        extra_imgs = [str(u) for u in raw_imgs if isinstance(u, str) and u.startswith('data:image')] if isinstance(raw_imgs, list) else []

        if not (item_id or file_id or file_path or isbn or title):
            return Response({'ok': False, 'error': 'Please provide item_id, file_id, file_path, isbn, or title.'}, status=400)

        res = generate_ai_description_from_content(
            item_or_id=item_id,
            file_id=file_id,
            file_path=file_path,
            isbn=isbn,
            title=title,
            authors=authors,
            publisher=publisher,
            apply_immediately=apply_immediately,
            mode=mode,
            extra_image_data_uris=extra_imgs,
        )
        return Response(res, status=200 if res.get('ok') else 422)


class AiTitleAuthorGenerateAPIView(AiDescriptionGenerateAPIView):
    """
    On-demand AI Title & Author Generator API (`POST /mylibrary/api/ai-title-author/`):
    Inspects cover/title/copyright page images, front-matter text, and filename clues via Gemini AI
    to determine and save the clean human-readable Title, Author(s), and Publisher.
    """
    default_mode = 'title_author'


class BookPreviewAPIView(APIView):
    """
    Inline Book Preview API (`GET /mylibrary/api/book-preview/`).
    Extracts cover/front-matter page images, readable front-matter text sections,
    and detected ISBNs from a physical `.epub` or `.pdf` file on the NAS.
    """

    def get(self, request):
        from .opds import extract_book_preview_data

        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        file_path = (request.GET.get('file_path') or '').strip()
        file_id = (request.GET.get('file_id') or '').strip()
        item_id = (request.GET.get('item_id') or '').strip()
        if not vx_unlocked:
            if file_path and is_vx_restricted_path(file_path):
                return Response({'ok': False, 'error': 'Restricted Archive-X item'}, status=403)
            if file_id:
                fl_chk = FileLocation.objects.filter(id=file_id).values_list('file_path', flat=True).first()
                if fl_chk and is_vx_restricted_path(fl_chk):
                    return Response({'ok': False, 'error': 'Restricted Archive-X item'}, status=403)
            if item_id:
                if any(is_vx_restricted_path(fp) for fp in FileLocation.objects.filter(catalog_item_id=item_id).values_list('file_path', flat=True)):
                    return Response({'ok': False, 'error': 'Restricted Archive-X item'}, status=403)
        res = extract_book_preview_data(file_path=file_path, file_id=file_id, item_id=item_id)
        return Response(res, status=200 if res.get('ok') else 404)


class BookRawStreamView(View):
    """
    Stream a physical `.pdf` file inline (`GET /mylibrary/api/book-preview/raw/`)
    or render an in-browser HTML reader view for `.epub`, `.mobi`, `.azw3`, `.fb2`, `.cbz`, `.txt`, etc.
    Pass `&download=1` to download the raw binary file directly.
    """

    def get(self, request):
        import html as _html
        import urllib.parse as _up
        from django.http import FileResponse, Http404, HttpResponse
        from .opds import _resolve_physical_file_path, extract_book_preview_data

        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        file_path = (request.GET.get('file_path') or '').strip()
        if not vx_unlocked and file_path and is_vx_restricted_path(file_path):
            return HttpResponse('Restricted Archive-X file', status=403)
        phys = _resolve_physical_file_path(file_path) if file_path else None
        if not phys or not phys.exists():
            raise Http404('Physical book file not found on NAS.')
        if not vx_unlocked and is_vx_restricted_path(str(phys)):
            return HttpResponse('Restricted Archive-X file', status=403)
        ext = phys.suffix.lower()
        force_download = request.GET.get('download') == '1'

        if ext == '.pdf' or force_download:
            ctype = 'application/pdf' if ext == '.pdf' else ('application/epub+zip' if ext == '.epub' else 'application/octet-stream')
            disp = 'attachment' if force_download else 'inline'
            safe_fname = re.sub(r'[\r\n"\\]+', '_', phys.name)
            resp = FileResponse(open(phys, 'rb'), content_type=ctype)
            resp['Content-Disposition'] = f'{disp}; filename="{safe_fname}"'
            return resp

        preview = extract_book_preview_data(file_path=str(phys))
        dl_url = f"{request.path}?{_up.urlencode({'file_path': str(phys), 'download': '1'})}"
        imgs_html = ''.join(
            f'<div style="background:#1e293b;padding:8px;border-radius:8px;border:1px solid #334155;text-align:center;display:flex;flex-direction:column;gap:6px;">'
            f'<img class="prev-page-img" src="{img["data_uri"]}" style="max-height:320px;max-width:240px;border-radius:4px;display:block;margin:0 auto;">'
            f'<div style="font-size:12px;color:#94a3b8;">{_html.escape(img.get("label", ""))}</div>'
            f'<button type="button" onclick="aiReeval({i}, this)" style="background:rgba(168,85,247,0.22);border:1px solid rgba(168,85,247,0.55);color:#e9d5ff;border-radius:5px;padding:5px 8px;font-size:12px;font-weight:700;cursor:pointer;">✨ AI Re-Evaluate from This Image</button>'
            f'</div>'
            for i, img in enumerate(preview.get('images') or [])
        )
        secs_html = ''.join(
            f'<div style="background:#0f172a;border:1px solid #1e293b;border-radius:10px;padding:18px 22px;margin-bottom:16px;">'
            f'<div style="font-size:13px;font-weight:700;color:#38bdf8;margin-bottom:10px;text-transform:uppercase;">{_html.escape(p.get("label", ""))}</div>'
            f'<div style="white-space:pre-wrap;line-height:1.68;font-size:15px;color:#e2e8f0;font-family:Georgia,serif;">{_html.escape(p.get("text", ""))}</div></div>'
            for p in (preview.get('pages') or [])
        )
        if not secs_html:
            secs_html = f'<div style="color:#94a3b8;padding:20px;">{_html.escape(preview.get("error") or "No text sections extracted.")}</div>'

        page_html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{_html.escape(phys.name)} — Book Preview</title></head>
<body style="margin:0;background:#020617;color:#f8fafc;font-family:system-ui,-apple-system,sans-serif;">
  <div style="position:sticky;top:0;background:rgba(15,23,42,0.95);border-bottom:1px solid #1e293b;padding:12px 24px;display:flex;justify-content:space-between;align-items:center;backdrop-filter:blur(8px);gap:12px;flex-wrap:wrap;">
    <div>
      <strong style="font-size:16px;color:#f8fafc;">{_html.escape(phys.name)}</strong>
      <span style="margin-left:10px;font-size:12px;color:#94a3b8;font-family:monospace;">{_html.escape(str(phys))} ({preview.get('file_size_mb', 0)} MB)</span>
    </div>
    <div style="display:flex;gap:10px;align-items:center;">
      <button type="button" onclick="aiReeval(null, this)" style="background:rgba(168,85,247,0.25);border:1px solid rgba(168,85,247,0.6);color:#e9d5ff;padding:7px 14px;border-radius:7px;font-size:13px;font-weight:700;cursor:pointer;">✨ AI Re-Evaluate from Image(s)</button>
      <a href="{_html.escape(dl_url)}" style="background:#3b82f6;color:#fff;text-decoration:none;padding:7px 14px;border-radius:7px;font-size:13px;font-weight:600;">⬇ Download Raw {_html.escape(ext.upper())} File</a>
    </div>
  </div>
  <div id="ai-status-banner" style="display:none;max-width:960px;margin:16px auto 0;padding:12px 18px;border-radius:8px;background:rgba(168,85,247,0.16);border:1px solid rgba(168,85,247,0.45);color:#f8fafc;font-size:14px;"></div>
  <div style="max-width:960px;margin:24px auto;padding:0 20px;">
    {f'<div style="display:flex;gap:14px;overflow-x:auto;padding-bottom:16px;margin-bottom:20px;">{imgs_html}</div>' if imgs_html else ''}
    {secs_html}
  </div>
  <script>
    async function aiReeval(idx, btn) {{
      const banner = document.getElementById('ai-status-banner');
      const imgs = Array.from(document.querySelectorAll('.prev-page-img')).map(el => el.src);
      const uris = (idx !== null && idx !== undefined && imgs[idx]) ? [imgs[idx]] : imgs.slice(0, 3);
      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = '⏳ AI Analyzing...';
      banner.style.display = 'block';
      banner.textContent = 'Gemini AI Vision is inspecting the book image(s) and re-evaluating metadata...';
      try {{
        const r = await fetch('/mylibrary/api/enrich/', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{
            file_path: {json.dumps(str(phys)).replace('</', '<\\/')},
            re_enrich: true,
            force_ai_vision: true,
            ai_image_data_uris: uris
          }})
        }});
        const res = await r.json();
        banner.textContent = (res.message || res.error || ('Status: ' + (res.status || 'Done'))) + (res.candidate_title ? (' | Candidate: ' + res.candidate_title + ' by ' + (res.candidate_authors || '')) : '');
      }} catch (e) {{
        banner.textContent = 'Error: ' + e.message;
      }} finally {{
        btn.disabled = false;
        btn.textContent = orig;
      }}
    }}
  </script>
</body></html>"""
        return HttpResponse(page_html, content_type='text/html; charset=utf-8')


class WebLoginView(View):
    """
    Browser login page (`/mylibrary/login/`) for external access security.
    """

    def get(self, request):
        next_url = request.GET.get('next') or '/mylibrary/'
        return render(request, 'catalog/login.html', {'next_url': next_url})

    def post(self, request):
        from .security import (
            _clear_failed_attempts,
            _is_ip_locked_out,
            _record_failed_attempt,
            get_client_ip,
            verify_credentials,
        )
        from django.http import HttpResponseRedirect
        from django.urls import reverse
        from django.utils.http import url_has_allowed_host_and_scheme

        client_ip = get_client_ip(request)
        default_next = reverse('catalog:dashboard')
        raw_next = (request.POST.get('next') or '').strip()
        next_url = (
            raw_next
            if raw_next and url_has_allowed_host_and_scheme(
                raw_next,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            )
            else default_next
        )
        username = (request.POST.get('username') or '').strip()
        password = request.POST.get('password') or ''

        if _is_ip_locked_out(client_ip):
            return render(
                request,
                'catalog/login.html',
                {
                    'next_url': next_url,
                    'username': username,
                    'error_message': 'Too many failed login attempts. Please wait 15 minutes.',
                },
                status=429,
            )

        if verify_credentials(request, username, password):
            _clear_failed_attempts(client_ip)
            request.session['mylibrary_authenticated'] = True
            request.session['mylibrary_user'] = username
            return HttpResponseRedirect(next_url)

        _record_failed_attempt(client_ip)
        return render(
            request,
            'catalog/login.html',
            {
                'next_url': next_url,
                'username': username,
                'error_message': 'Invalid username or password.',
            },
            status=401,
        )


class WebLogoutView(View):
    """
    Browser logout endpoint (`/mylibrary/logout/`).
    """

    def get(self, request):
        from django.contrib.auth import logout
        from django.http import HttpResponseRedirect

        request.session.flush()
        logout(request)
        script_prefix = getattr(settings, 'FORCE_SCRIPT_NAME', '') or ''
        return HttpResponseRedirect(f"{script_prefix.rstrip('/')}/login/")


class MalformedQueryRedirectView(View):
    """
    Redirects URLs where query parameters were appended to `/mylibrary/` without a `?`
    (e.g. `/mylibrary/enrich_status=needs_enriching` -> `/mylibrary/?enrich_status=needs_enriching`).
    """

    def get(self, request, malformed_query=''):
        from django.http import HttpResponseRedirect
        from urllib.parse import unquote

        script_prefix = getattr(settings, 'FORCE_SCRIPT_NAME', '') or ''
        base_path = f"{script_prefix.rstrip('/')}/" if script_prefix else '/'
        clean_q = unquote(malformed_query or '').lstrip('?&')
        extra_qs = request.META.get('QUERY_STRING', '').strip()
        if extra_qs:
            clean_q = f"{clean_q}&{extra_qs}" if clean_q else extra_qs
        target = f"{base_path}?{clean_q}" if clean_q else base_path
        return HttpResponseRedirect(target)


class DuplicatesDashboardView(_VxSessionDispatchMixin, TemplateView):
    """
    Dedicated Duplicates Management screen (`/mylibrary/duplicates/`) for working enriched
    duplicate book files that share the exact same format and book content.
    """
    template_name = 'catalog/duplicates.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from .opds import get_enriched_duplicate_groups

        filter_mode = (self.request.GET.get('mode') or 'all').strip().lower()
        format_filter = (self.request.GET.get('format') or '').strip().upper()
        search_q = (self.request.GET.get('q') or '').strip()
        exclude_bm = self.request.GET.get('exclude_bm', '1') != '0'
        all_enr = self.request.GET.get('all_enr', '0') == '1'
        force_refresh = self.request.GET.get('refresh', '0') == '1'
        try:
            page = max(1, int(self.request.GET.get('page', 1)))
        except ValueError:
            page = 1

        dup_data = get_enriched_duplicate_groups(
            filter_mode=filter_mode,
            format_filter=format_filter,
            search_q=search_q,
            exclude_unfinished_bookmarks=exclude_bm,
            require_all_files_enriched=all_enr,
            page=page,
            page_size=25,
            force_refresh=force_refresh,
        )
        context['vx_unlocked'] = bool(self.request.session.get('vx_unlocked', False))
        context['dup_data'] = dup_data
        context['summary'] = dup_data.get('summary') or {}
        context['groups'] = dup_data.get('groups') or []
        return context


class DuplicatesAPIView(APIView):
    """
    JSON API endpoint (`/mylibrary/api/duplicates/`) to query enriched duplicate groups
    and resolve single or batch duplicate groups safely (moving redundant copies to `/books_bad/duplicates/`).
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .opds import get_enriched_duplicate_groups

        filter_mode = (request.GET.get('mode') or 'all').strip().lower()
        format_filter = (request.GET.get('format') or '').strip().upper()
        search_q = (request.GET.get('q') or '').strip()
        exclude_bm = request.GET.get('exclude_bm', '1') != '0'
        all_enr = request.GET.get('all_enr', '0') == '1'
        force_refresh = request.GET.get('refresh', '0') == '1'
        try:
            page = max(1, int(request.GET.get('page', 1)))
        except ValueError:
            page = 1
        try:
            page_size = min(100, max(1, int(request.GET.get('page_size', 25))))
        except ValueError:
            page_size = 25

        res = get_enriched_duplicate_groups(
            filter_mode=filter_mode,
            format_filter=format_filter,
            search_q=search_q,
            exclude_unfinished_bookmarks=exclude_bm,
            require_all_files_enriched=all_enr,
            page=page,
            page_size=page_size,
            force_refresh=force_refresh,
        )
        return Response(res)

    def post(self, request):
        from .opds import resolve_enriched_duplicate_group

        action = (request.data.get('action') or 'resolve_one').strip().lower()
        allow_bm = bool(request.data.get('allow_unfinished_bookmark', False))

        if action == 'resolve_batch':
            resolutions = request.data.get('resolutions') or []
            if not isinstance(resolutions, list) or not resolutions:
                return Response({'ok': False, 'error': 'No duplicate resolutions provided.'}, status=400)

            resolved_groups = 0
            removed_files_total = 0
            reclaimed_bytes_total = 0
            errors = []
            results = []

            for entry in resolutions:
                if not isinstance(entry, dict):
                    continue
                keep_id = str(entry.get('keep_file_id') or '').strip()
                rem_ids = entry.get('remove_file_ids') or []
                if not keep_id or not rem_ids:
                    continue
                r = resolve_enriched_duplicate_group(
                    keep_file_id=keep_id,
                    remove_file_ids=rem_ids,
                    allow_unfinished_bookmark=allow_bm,
                )
                if r.get('ok'):
                    resolved_groups += 1
                    removed_files_total += int(r.get('removed_count') or 0)
                    reclaimed_bytes_total += int(r.get('reclaimed_bytes') or 0)
                    results.append(r)
                else:
                    errors.append(r.get('error') or 'Unknown error')

            return Response({
                'ok': resolved_groups > 0 or not errors,
                'resolved_groups': resolved_groups,
                'removed_files_total': removed_files_total,
                'reclaimed_bytes_total': reclaimed_bytes_total,
                'reclaimed_mb_total': round(reclaimed_bytes_total / (1024 * 1024), 2),
                'errors': errors,
                'results': results,
            })

        keep_file_id = str(request.data.get('keep_file_id') or '').strip()
        remove_file_ids = request.data.get('remove_file_ids') or []
        if isinstance(remove_file_ids, str):
            remove_file_ids = [x.strip() for x in remove_file_ids.split(',') if x.strip()]

        res = resolve_enriched_duplicate_group(
            keep_file_id=keep_file_id,
            remove_file_ids=remove_file_ids,
            allow_unfinished_bookmark=allow_bm,
        )
        return Response(res, status=200 if res.get('ok') else 400)


class SplitCatalogItemAPIView(APIView):
    """
    POST /mylibrary/api/split-item/
    Body: {"item_id": "<uuid>", "file_id": "<optional-uuid>", "enrich_split": true|false, "force_split_all": true|false}
    Splits unrelated `FileLocation`s on a multi-file `CatalogItem` into separate `CatalogItem` entries.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .opds import split_unrelated_files_on_catalog_item

        item_id = str(request.data.get('item_id') or '').strip()
        file_id = str(request.data.get('file_id') or '').strip() or None
        enrich_split = bool(request.data.get('enrich_split', False))
        force_split_all = bool(request.data.get('force_split_all', False))

        if not item_id:
            return Response({'ok': False, 'error': 'item_id is required.'}, status=400)

        res = split_unrelated_files_on_catalog_item(
            item_or_id=item_id,
            target_file_id=file_id,
            enrich_split=enrich_split,
            force_split_all=force_split_all,
        )
        return Response(res, status=200 if res.get('ok') else 400)


def _isbn10_to_isbn13(isbn10: str) -> str:
    clean = re.sub(r'[^0-9Xx]', '', str(isbn10 or '')).upper()
    if len(clean) != 10 or not clean[:9].isdigit():
        return ''
    prefix = '978' + clean[:9]
    total = sum((1 if i % 2 == 0 else 3) * int(ch) for i, ch in enumerate(prefix))
    check = (10 - (total % 10)) % 10
    return f'{prefix}{check}'


def _isbn13_to_isbn10(isbn13: str) -> str:
    clean = re.sub(r'[^0-9]', '', str(isbn13 or ''))
    if len(clean) != 13 or not clean.startswith('978'):
        return ''
    core = clean[3:12]
    total = sum((10 - i) * int(ch) for i, ch in enumerate(core))
    rem = (11 - (total % 11)) % 11
    check = 'X' if rem == 10 else str(rem)
    return f'{core}{check}'


def _clean_wishlist_title(raw_title: str) -> tuple[str, str]:
    """
    Return `(cleaned_full_title, base_title_before_colon)` stripped of Amazon format noise
    while preserving edition/volume qualifiers in `cleaned_full_title`.
    """
    t = _clean_single_line(raw_title)
    if not t:
        return '', ''
    # Strip trailing parenthetical/bracketed format tags (Kindle, Hardcover, Paperback, etc.)
    # Do NOT strip edition/volume numbers from full_title so 2nd Edition / Vol. 2 stay distinct.
    for _ in range(3):
        t_next = re.sub(
            r'\s*[\(\[](?:kindle\s+edition|kindle|hardcover|paperback|mass\s+market\s+paperback|'
            r'spiral[\-\s]*bound|audio\s+cd|audible\s+audio\s+edition|unabridged|abridged|'
            r'print\s+replica|illustrated\s+edition|reprint)[\)\]]\s*$',
            '',
            t,
            flags=re.IGNORECASE,
        ).strip()
        if t_next == t:
            break
        t = t_next
    base = re.split(r'\s*[:\-–—]\s+', t, maxsplit=1)[0].strip()
    base = re.sub(r'\s*[\(\[][^)\]]*[\)\]]\s*$', '', base).strip()
    if len(base) < 3:
        base = t
    return t, base


_ORDINAL_MAP = {
    'first': '1', '1st': '1', 'one': '1', 'i': '1',
    'second': '2', '2nd': '2', 'two': '2', 'ii': '2',
    'third': '3', '3rd': '3', 'three': '3', 'iii': '3',
    'fourth': '4', '4th': '4', 'four': '4', 'iv': '4',
    'fifth': '5', '5th': '5', 'five': '5', 'v': '5',
    'sixth': '6', '6th': '6', 'six': '6', 'vi': '6',
    'seventh': '7', '7th': '7', 'seven': '7', 'vii': '7',
    'eighth': '8', '8th': '8', 'eight': '8', 'viii': '8',
    'ninth': '9', '9th': '9', 'nine': '9', 'ix': '9',
    'tenth': '10', '10th': '10', 'ten': '10', 'x': '10',
}


def _extract_edition_and_year_markers(text: str) -> tuple[set[str], int | None]:
    """
    Extract normalized edition/volume/part markers (e.g. `{'ed:2', 'vol:3'}`) and a 4-digit
    publication year (if present) from a title or filename string.
    """
    s = _clean_single_line(text).lower()
    if not s:
        return set(), None
    markers: set[str] = set()
    for m in re.finditer(r'\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th)?)\s+(?:ed\.?|edition)\b', s):
        raw_num = m.group(1)
        norm_num = _ORDINAL_MAP.get(raw_num, re.sub(r'\D', '', raw_num))
        if norm_num and norm_num != '1':
            markers.add(f'ed:{norm_num}')
    for m in re.finditer(r'\b(?:vol\.?|volume|book|part)\s*(?:no\.?\s*)?(\d+|i{1,3}|iv|v|vi{0,3}|ix|x)\b', s):
        raw_num = m.group(1)
        norm_num = _ORDINAL_MAP.get(raw_num, raw_num)
        if norm_num:
            markers.add(f'vol:{norm_num}')
    for m in re.finditer(r'\b(ii|iii|iv|vi|vii|viii|ix)\b', s):
        norm_num = _ORDINAL_MAP.get(m.group(1))
        if norm_num:
            markers.add(f'roman:{norm_num}')

    years = [int(y) for y in re.findall(r'\b(19[7-9]\d|20[0-2]\d)\b', s)]
    pub_year = max(years) if years else None
    return markers, pub_year


def _norm_title_preserve_qualifiers(val: str | None) -> str:
    """Normalize a book title for comparison WITHOUT stripping parenthetical edition/volume qualifiers."""
    if not val:
        return ''
    s = str(val).lower()
    s = re.sub(
        r'\s*[\(\[](?:kindle\s+edition|kindle|hardcover|paperback|mass\s+market\s+paperback|'
        r'spiral[\-\s]*bound|audio\s+cd|audible\s+audio\s+edition|unabridged|abridged|'
        r'print\s+replica)[\)\]]',
        ' ',
        s,
    )
    # Strip Anna's Archive / scanner filename suffixes if present in un-enriched CatalogItem titles
    s = re.split(r'\s+--\s+', s, maxsplit=1)[0]
    s = re.sub(r'[^a-z0-9]+', ' ', s)
    return ' '.join(s.split())


_AUTHOR_SUFFIX_TOKENS = {'jr', 'sr', 'ii', 'iii', 'iv', 'dr', 'md', 'phd', 'prof', 'esq'}


def _parse_wishlist_author_persons(raw_author: str) -> list[tuple[list[str], str]]:
    """
    Parse an author string into a list of `(given_name_tokens, surname_token)` tuples.
    Handles both 'First Middle Last' and 'Last, First' formats.
    """
    a = _clean_single_line(raw_author)
    if not a:
        return []
    a = re.sub(r'<br\b.*$', '', a, flags=re.IGNORECASE).strip()
    a = re.sub(r'<[^>]+>', ' ', a).strip()
    a = re.sub(r'(?:foreword|preface|introduction|afterword)\s+by\b.*$', '', a, flags=re.IGNORECASE).strip()
    a = re.sub(r'^\s*by\s+', '', a, flags=re.IGNORECASE).strip()
    a = re.sub(r'\|.*$', '', a).strip()
    a = re.sub(
        r'\s*\([^)]*(?:author|editor|translator|narrator|illustrator|foreword|edition|hardcover|paperback|kindle)[^)]*\)',
        '',
        a,
        flags=re.IGNORECASE,
    ).strip()
    if not a or a.lower() in ('unknown', 'unknown author', 'n/a', 'various', 'anonymous'):
        return []

    semi_parts = [p.strip() for p in re.split(r'\s*(?:;|&|\band\b)\s*', a, flags=re.IGNORECASE) if p.strip()]
    person_chunks: list[str] = []
    for sp in semi_parts:
        if ',' in sp:
            c_parts = [cp.strip() for cp in sp.split(',') if cp.strip()]
            if (
                len(c_parts) == 2
                and len(c_parts[0].split()) == 1
                and 1 <= len(c_parts[1].split()) <= 2
                and c_parts[1].lower() not in _AUTHOR_SUFFIX_TOKENS
            ):
                person_chunks.append(f"{c_parts[1]} {c_parts[0]}")
            else:
                person_chunks.extend(c_parts)
        else:
            person_chunks.append(sp)

    persons: list[tuple[list[str], str]] = []
    for chunk in person_chunks:
        toks = [
            tok.lower()
            for tok in re.split(r'[^A-Za-z0-9\'\-]+', chunk)
            if tok and tok.lower() not in _AUTHOR_SUFFIX_TOKENS
        ]
        toks = [t.strip("'-") for t in toks if t.strip("'-")]
        if not toks:
            continue
        surname = toks[-1]
        if len(surname) < 2:
            continue
        given = [t for t in toks[:-1] if len(t) >= 1]
        persons.append((given, surname))
    return persons


def _wishlist_authors_match(query_author: str, item_authors: str) -> bool:
    """
    Return True only if `query_author` and `item_authors` share at least one author with the
    same whole-word surname AND compatible given name/initial (when both specify a given name).
    """
    q_persons = _parse_wishlist_author_persons(query_author)
    it_persons = _parse_wishlist_author_persons(item_authors)
    if not q_persons or not it_persons:
        return False

    for q_given, q_sur in q_persons:
        for it_given, it_sur in it_persons:
            if q_sur != it_sur:
                continue
            if q_given and it_given:
                qg0 = q_given[0]
                ig0 = it_given[0]
                if (
                    qg0 == ig0
                    or (len(qg0) == 1 and ig0.startswith(qg0))
                    or (len(ig0) == 1 and qg0.startswith(ig0))
                    or bool(set(q_given) & set(it_given))
                ):
                    return True
            else:
                return True
    return False


def _clean_wishlist_author(raw_author: str) -> tuple[str, str]:
    """
    Return `(cleaned_author, primary_author_surname)` stripped of Amazon/publisher byline noise.
    """
    a = _clean_single_line(raw_author)
    if not a:
        return '', ''
    a = re.sub(r'<br\b.*$', '', a, flags=re.IGNORECASE).strip()
    a = re.sub(r'<[^>]+>', ' ', a).strip()
    a = re.sub(r'(?:foreword|preface|introduction|afterword)\s+by\b.*$', '', a, flags=re.IGNORECASE).strip()
    a = re.sub(r'^\s*by\s+', '', a, flags=re.IGNORECASE).strip()
    a = re.sub(r'\|.*$', '', a).strip()
    a = re.sub(r'\s*\([^)]*(?:author|editor|translator|narrator|illustrator|foreword|edition|hardcover|paperback|kindle)[^)]*\)', '', a, flags=re.IGNORECASE).strip()
    persons = _parse_wishlist_author_persons(a)
    surname = persons[0][1] if persons else ''
    return a, surname


_WISHLIST_IDX_STATE: dict[str, bool] = {
    'checked': False,
    'building': False,
    'upper_ready': False,
    'trgm_ready': False,
}

_STOP_PREPOSITIONS = {'a', 'an', 'and', 'as', 'at', 'by', 'for', 'from', 'in', 'into', 'nor', 'of', 'on', 'or', 'over', 'the', 'to', 'up', 'via', 'with'}


def _generate_indexed_title_variants(raw_title: str) -> list[str]:
    """Generate common case variants of a title so standard B-tree `title__in` index lookups hit immediately."""
    t = _clean_single_line(raw_title)
    if not t:
        return []
    variants = {t, t.title(), t.capitalize(), t.lower(), t.upper()}
    words = t.split()
    if len(words) > 1:
        smart_words = [
            w.capitalize() if (idx == 0 or idx == len(words) - 1 or w.lower() not in _STOP_PREPOSITIONS) else w.lower()
            for idx, w in enumerate(words)
        ]
        variants.add(' '.join(smart_words))
    return [v for v in variants if v]


def _ensure_wishlist_fast_indexes() -> None:
    """
    Check if functional `UPPER(title)` and `pg_trgm` GIN indexes exist on `catalog_catalogitem`;
    if missing, build them asynchronously in the background via `CREATE INDEX CONCURRENTLY`.
    """
    if _WISHLIST_IDX_STATE['upper_ready'] and _WISHLIST_IDX_STATE['trgm_ready']:
        return
    if _WISHLIST_IDX_STATE['building']:
        return
    try:
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute(
                "SELECT indexname FROM pg_indexes WHERE tablename = 'catalog_catalogitem' "
                "AND indexname IN ('idx_catalogitem_upper_title_btree', 'idx_catalogitem_upper_basetitle_btree')"
            )
            found = {row[0] for row in cur.fetchall()}
        _WISHLIST_IDX_STATE['upper_ready'] = 'idx_catalogitem_upper_title_btree' in found
        _WISHLIST_IDX_STATE['trgm_ready'] = 'idx_catalogitem_upper_basetitle_btree' in found
        _WISHLIST_IDX_STATE['checked'] = True
        if _WISHLIST_IDX_STATE['upper_ready'] and _WISHLIST_IDX_STATE['trgm_ready']:
            return
    except Exception:
        return

    def _bg_build():
        try:
            from django.db import connections
            conn = connections['default']
            conn.ensure_connection()
            old_autocommit = conn.get_autocommit()
            conn.set_autocommit(True)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_catalogitem_upper_title_btree "
                        "ON catalog_catalogitem (UPPER(title))"
                    )
                    _WISHLIST_IDX_STATE['upper_ready'] = True
                    cur.execute(
                        "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_catalogitem_upper_basetitle_btree "
                        "ON catalog_catalogitem (UPPER(TRIM(SPLIT_PART(SPLIT_PART(title, ':', 1), ' (', 1))))"
                    )
                    _WISHLIST_IDX_STATE['trgm_ready'] = True
            finally:
                conn.set_autocommit(old_autocommit)
        except Exception:
            pass
        finally:
            _WISHLIST_IDX_STATE['building'] = False

    _WISHLIST_IDX_STATE['building'] = True
    import threading
    threading.Thread(target=_bg_build, daemon=True).start()


class WishlistCheckAPIView(APIView):
    """
    Batch & Single-Item API endpoint (`/mylibrary/api/wishlist/check/`) for the MyLibrary
    Amazon Wishlist & Anna's Archive Chrome Extension.

    Checks whether books on Amazon Wishlists (`Books (Kindle)`, `Print Books`, etc.)
    already exist in MyLibrary (`BookDB` `CatalogItem` / `FileLocation`, Kindle/Audible shelf,
    or enriched `scanner_state.db` records).
    """
    authentication_classes = []
    permission_classes = []

    def _check_books_batch(self, raw_books: list[dict]) -> list[dict]:
        import time as _t
        import urllib.parse
        from django.db.models.functions import Upper
        from .opds import (
            _ENRICHED_PATHS_CACHE,
            get_enriched_paths_set,
            is_file_enriched,
            lookup_amazon_info_for_item,
        )

        get_enriched_paths_set()
        status_by_path = _ENRICHED_PATHS_CACHE.get('status_by_path') or {}

        def _is_file_quarantined(fp: str) -> bool:
            if not fp:
                return False
            st_obj = status_by_path.get(fp)
            if st_obj is None:
                if fp.startswith('/books/'):
                    st_obj = status_by_path.get('/volume1/common/Media/Books/' + fp[len('/books/'):])
                elif fp.startswith('/volume1/common/Media/Books/'):
                    st_obj = status_by_path.get('/books/' + fp[len('/volume1/common/Media/Books/'):])
            st_val = st_obj.get('status') if isinstance(st_obj, dict) else st_obj
            return str(st_val or '').upper() == 'QUARANTINED'

        def _get_valid_item_files(it_obj: CatalogItem) -> list[FileLocation]:
            return [
                fl for fl in it_obj.files.all()
                if not fl.is_invalid and not _is_file_quarantined(fl.file_path or '')
            ]

        def _is_usable_library_item(it_obj: CatalogItem) -> bool:
            if it_obj.item_type in ('KINDLE', 'AUDIBLE'):
                return True
            if _get_valid_item_files(it_obj):
                return True
            try:
                if lookup_amazon_info_for_item(it_obj):
                    return True
            except Exception:
                pass
            return False

        t_start = _t.monotonic()
        _ensure_wishlist_fast_indexes()
        t_idx = _t.monotonic()

        parsed_entries = []
        all_asins = set()
        all_isbns = set()
        exact_titles_lower = set()

        for idx, b in enumerate(raw_books[:120]):
            if not isinstance(b, dict):
                continue
            key = str(b.get('key') or b.get('asin') or b.get('id') or idx)
            raw_asin = re.sub(r'[^A-Za-z0-9]', '', str(b.get('asin') or '')).upper()
            raw_isbn = re.sub(r'[^0-9Xx]', '', str(b.get('isbn') or '')).upper()
            is_audible_query = bool(b.get('is_audible_query'))

            cand_asins = set()
            if raw_asin:
                cand_asins.add(raw_asin)
            raw_alt_asins = b.get('alt_asins') or []
            if isinstance(raw_alt_asins, str):
                raw_alt_asins = [x.strip() for x in raw_alt_asins.split(',') if x.strip()]
            for aa in raw_alt_asins:
                ca_alt = re.sub(r'[^A-Za-z0-9]', '', str(aa or '')).upper()
                if len(ca_alt) in (10, 13):
                    cand_asins.add(ca_alt)

            cand_isbns = set()
            if len(raw_isbn) in (10, 13):
                cand_isbns.add(raw_isbn)
            for ca_chk in list(cand_asins):
                if len(ca_chk) == 10 and ca_chk[:9].isdigit():
                    cand_isbns.add(ca_chk)
                elif len(ca_chk) == 13 and ca_chk.isdigit():
                    cand_isbns.add(ca_chk)
            for ci in list(cand_isbns):
                if len(ci) == 10:
                    i13 = _isbn10_to_isbn13(ci)
                    if i13:
                        cand_isbns.add(i13)
                elif len(ci) == 13:
                    i10 = _isbn13_to_isbn10(ci)
                    if i10:
                        cand_isbns.add(i10)

            full_t, base_t = _clean_wishlist_title(b.get('title') or '')
            clean_a, surname = _clean_wishlist_author(b.get('author') or b.get('authors') or '')
            ed_markers, det_year = _extract_edition_and_year_markers(
                f"{b.get('title') or ''} {b.get('edition') or ''} {b.get('author') or ''} {b.get('pub_year') or b.get('year') or b.get('pub_date') or ''}"
            )
            raw_pub_year = None
            raw_yr_val = b.get('pub_year') or b.get('year')
            if raw_yr_val:
                try:
                    raw_pub_year = int(str(raw_yr_val)[:4])
                except (ValueError, TypeError):
                    pass
            pub_year = raw_pub_year or det_year

            all_asins.update(cand_asins)
            all_isbns.update(cand_isbns)
            if full_t:
                exact_titles_lower.add(full_t.lower())
            if base_t:
                exact_titles_lower.add(base_t.lower())

            parsed_entries.append({
                'key': key,
                'raw_asin': raw_asin,
                'cand_asins': cand_asins,
                'cand_isbns': cand_isbns,
                'is_audible_query': is_audible_query,
                'orig_title': _clean_single_line(b.get('title') or ''),
                'full_title': full_t,
                'base_title': base_t,
                'norm_full_title': _norm_title_preserve_qualifiers(full_t),
                'norm_base_title': _norm_lookup_str(base_t),
                'ed_markers': ed_markers,
                'pub_year': pub_year,
                'clean_author': clean_a,
                'surname': surname,
                'wishlist_name': _clean_single_line(b.get('wishlist_name') or ''),
            })

        by_asin: dict[str, list[CatalogItem]] = {}
        by_isbn: dict[str, list[CatalogItem]] = {}
        if all_asins or all_isbns:
            q_id = Q()
            if all_asins:
                q_id |= Q(asin__in=list(all_asins))
            if all_isbns:
                q_id |= Q(isbn__in=list(all_isbns)) | Q(asin__in=list(all_isbns))
            for it in CatalogItem.objects.filter(q_id).defer('cover_thumbnail', 'description').order_by().prefetch_related('files')[:500]:
                if not _is_usable_library_item(it):
                    continue
                if it.asin:
                    ca = re.sub(r'[^A-Za-z0-9]', '', it.asin).upper()
                    by_asin.setdefault(ca, []).append(it)
                    if ca in all_isbns:
                        by_isbn.setdefault(ca, []).append(it)
                if it.isbn:
                    ci = re.sub(r'[^0-9Xx]', '', it.isbn).upper()
                    by_isbn.setdefault(ci, []).append(it)

        # Batch Title / Prefix / Author lookup across all entries that did not already match by ISBN/ASIN
        # (Also always include `is_audible_query` entries so an Audible ASIN match still finds the paired Ebook row for Kindle+ availability!)
        need_title_entries = [
            e for e in parsed_entries
            if e['base_title']
            and len(e['base_title']) >= 3
            and (
                e.get('is_audible_query')
                or (
                    not any(ci in by_isbn for ci in e['cand_isbns'])
                    and not any(ca in by_asin for ca in e['cand_asins'])
                )
            )
        ]

        cands_by_norm_base: dict[str, list[CatalogItem]] = {}
        cands_by_norm_full: dict[str, list[CatalogItem]] = {}
        seen_batch_cand_ids: set = set()

        def _index_batch_cand(it_obj: CatalogItem):
            if it_obj.id in seen_batch_cand_ids:
                return
            seen_batch_cand_ids.add(it_obj.id)
            if not _is_usable_library_item(it_obj):
                return
            it_cf, it_cb = _clean_wishlist_title(it_obj.title or '')
            it_nf = _norm_title_preserve_qualifiers(it_cf or it_obj.title)
            it_nb = _norm_lookup_str(it_cb or it_obj.title)
            if it_nb:
                cands_by_norm_base.setdefault(it_nb, []).append(it_obj)
            if it_nf and it_nf != it_nb:
                cands_by_norm_full.setdefault(it_nf, []).append(it_obj)

        if need_title_entries:
            upper_titles: set[str] = set()
            indexed_variants: set[str] = set()

            for e in need_title_entries:
                for raw_t in (e['full_title'], e['base_title'], e['orig_title']):
                    if raw_t and len(raw_t) >= 3:
                        upper_titles.add(raw_t.upper())
                        if not _WISHLIST_IDX_STATE.get('upper_ready'):
                            indexed_variants.update(_generate_indexed_title_variants(raw_t))

            t_q1 = _t.monotonic()
            if _WISHLIST_IDX_STATE.get('upper_ready') and upper_titles:
                # Single B-tree index scan on `idx_catalogitem_upper_title_btree` (`UPPER(title) IN (...)`)
                for it_obj in (
                    CatalogItem.objects.annotate(_up_title=Upper('title'))
                    .filter(_up_title__in=list(upper_titles)[:400])
                    .defer('cover_thumbnail', 'description')
                    .order_by()
                    .prefetch_related('files')[:400]
                ):
                    _index_batch_cand(it_obj)
            elif indexed_variants:
                for it_obj in CatalogItem.objects.filter(title__in=list(indexed_variants)[:600]).defer('cover_thumbnail', 'description').order_by().prefetch_related('files')[:400]:
                    _index_batch_cand(it_obj)
            t_q2 = _t.monotonic()

            # 2. Subtitle-stripped base-title B-tree `= ANY(...)` lookup using `idx_catalogitem_upper_basetitle_btree`
            if _WISHLIST_IDX_STATE.get('trgm_ready') and upper_titles:
                up_list = list(upper_titles)[:400]
                for it_obj in (
                    CatalogItem.objects.extra(
                        where=["UPPER(TRIM(SPLIT_PART(SPLIT_PART(title, ':', 1), ' (', 1))) = ANY(%s)"],
                        params=[up_list],
                    )
                    .defer('cover_thumbnail', 'description')
                    .order_by()
                    .prefetch_related('files')[:400]
                ):
                    _index_batch_cand(it_obj)
            t_q3 = _t.monotonic()

            self._last_timings = {
                'idx_ms': round((t_idx - t_start) * 1000, 1),
                'q_upper_in_ms': round((t_q2 - t_q1) * 1000, 1),
                'q_prefix_ms': round((t_q3 - t_q2) * 1000, 1),
                'idx_state': dict(_WISHLIST_IDX_STATE),
            }

        results = []
        pub_shelf = {}
        lookup_pub_fn = None
        try:
            from .opds import get_dynamic_publisher_owned_shelf, lookup_publisher_owned_info_for_item
            pub_shelf = get_dynamic_publisher_owned_shelf() or {}
            lookup_pub_fn = lookup_publisher_owned_info_for_item
        except Exception:
            pub_shelf = {}
        for entry in parsed_entries:
            matched_items: list[CatalogItem] = []
            other_edition_items: list[tuple[CatalogItem, str]] = []
            seen_ids = set()
            seen_other_ids = set()
            match_type = ''

            def _add_item(item_obj: CatalogItem, m_type: str):
                nonlocal match_type
                if item_obj.id not in seen_ids:
                    seen_ids.add(item_obj.id)
                    matched_items.append(item_obj)
                    if not match_type:
                        match_type = m_type

            def _add_other_edition(item_obj: CatalogItem, reason: str):
                if item_obj.id not in seen_ids and item_obj.id not in seen_other_ids:
                    seen_other_ids.add(item_obj.id)
                    other_edition_items.append((item_obj, reason))

            # 1. Exact ISBN-10 / ISBN-13 match
            for ci in entry['cand_isbns']:
                for it in by_isbn.get(ci, []):
                    _add_item(it, 'isbn')

            # 2. Exact ASIN match (primary + alt_asins)
            for ca_val in entry['cand_asins']:
                for it in by_asin.get(ca_val, []):
                    _add_item(it, 'asin')

            # 3. Title + Author / Base-Title match from batched in-memory candidate map
            if (not matched_items or entry.get('is_audible_query')) and entry['base_title'] and len(entry['base_title']) >= 3:
                sname = entry['surname']
                norm_bt = entry['norm_base_title']
                norm_ft = entry['norm_full_title']
                bt_words = [
                    w for w in norm_bt.split()
                    if len(w) >= 3 and w not in (
                        'the', 'and', 'for', 'with', 'from', 'into', 'this', 'that', 'your', 'our',
                        'his', 'her', 'their', 'about', 'through', 'under', 'over', 'between',
                    )
                ]

                cand_seen = set()
                cands = []
                for bucket_key in (norm_bt, norm_ft):
                    if not bucket_key:
                        continue
                    for it_c in cands_by_norm_base.get(bucket_key, []) + cands_by_norm_full.get(bucket_key, []):
                        if it_c.id not in cand_seen:
                            cand_seen.add(it_c.id)
                            cands.append(it_c)

                for it in cands:
                    it_clean_full, it_clean_base = _clean_wishlist_title(it.title or '')
                    it_norm_full = _norm_title_preserve_qualifiers(it_clean_full or it.title)
                    it_norm_base = _norm_lookup_str(it_clean_base or it.title)
                    if not it_norm_base:
                        continue

                    # Check base title or full title equality first (do NOT allow partial word subset matches)
                    base_or_full_eq = (
                        it_norm_full == norm_ft
                        or it_norm_full == norm_bt
                        or it_norm_base == norm_bt
                        or it_norm_base == norm_ft
                    )
                    if not base_or_full_eq:
                        continue

                    # Check strict author agreement (whole-word surname + compatible given name/initial)
                    it_auth_norm = _norm_lookup_str(it.authors or '')
                    is_unknown_auth = not it_auth_norm or it_auth_norm in ('unknown', 'unknown author')
                    author_verified = False
                    if sname and not is_unknown_auth:
                        author_verified = _wishlist_authors_match(entry['clean_author'], it.authors or '')
                        if not author_verified:
                            # Different known authors with the same title -> different book altogether
                            continue
                    elif sname and is_unknown_auth:
                        # Query has a known author, but library item has 'Unknown Author':
                        # Check if query author surname appears in the library item's filename or raw title
                        it_files_text = _norm_lookup_str(f"{it.title or ''} {' '.join(f.file_name or '' for f in _get_valid_item_files(it))}")
                        if sname in it_files_text.split():
                            author_verified = True
                        elif it_norm_full == norm_ft and len(bt_words) >= 3:
                            _add_other_edition(it, f"Unverified author in MyLibrary ({it.authors or 'Unknown Author'})")
                            continue
                        else:
                            continue
                    elif not sname and not is_unknown_auth:
                        # Query did NOT provide an author, while the library item belongs to a specific author (e.g. Robert Santelli):
                        # Check if the library item's author surname appears in the query's raw title
                        _, it_primary_surname = _clean_wishlist_author(it.authors or '')
                        orig_q_tokens = set(_norm_lookup_str(entry['orig_title']).split())
                        if it_primary_surname and it_primary_surname in orig_q_tokens:
                            author_verified = True
                        else:
                            # Do NOT claim in_library=True without a matching author when subtitles differ or title is generic
                            if it_norm_full != norm_ft or len(bt_words) < 4:
                                _add_other_edition(it, f"Same base title by {it.authors} (author not matched)")
                                continue
                    else:
                        # Neither side has a known author: require exact full title equality (including subtitle)
                        if it_norm_full != norm_ft or len(bt_words) < 3:
                            continue

                    # Collect candidate item's ISBNs, ASIN, edition markers, and publication year
                    it_isbns = set()
                    if it.isbn:
                        ci_clean = re.sub(r'[^0-9Xx]', '', str(it.isbn)).upper()
                        if len(ci_clean) in (10, 13):
                            it_isbns.add(ci_clean)
                    valid_it_files = _get_valid_item_files(it)
                    for m_isbn in re.findall(r'\b(97[89]\d{10})\b', f"{it.title or ''} {' '.join(f.file_name or '' for f in valid_it_files)}"):
                        it_isbns.add(m_isbn)
                    for ci_code in list(it_isbns):
                        if len(ci_code) == 10:
                            i13 = _isbn10_to_isbn13(ci_code)
                            if i13:
                                it_isbns.add(i13)
                        elif len(ci_code) == 13:
                            i10 = _isbn13_to_isbn10(ci_code)
                            if i10:
                                it_isbns.add(i10)

                    it_ed_markers, it_text_year = _extract_edition_and_year_markers(
                        f"{it.title or ''} {' '.join(f.file_name or '' for f in valid_it_files)}"
                    )
                    it_pub_year = it.pub_date.year if it.pub_date else it_text_year

                    # Conflict 1: Both have ISBNs and they do NOT overlap -> Different book or edition!
                    if entry['cand_isbns'] and it_isbns and entry['cand_isbns'].isdisjoint(it_isbns):
                        _add_other_edition(it, f"Different ISBN ({next(iter(sorted(it_isbns, key=len, reverse=True)))})")
                        continue

                    # Conflict 2: Both have ASINs and they do NOT match -> Different book or edition!
                    # (Exception: Audible Audiobook ASINs naturally differ from Kindle Ebook ASINs of the same work.)
                    it_asin_clean = re.sub(r'[^A-Za-z0-9]', '', str(it.asin or '')).upper()
                    if (
                        entry['cand_asins']
                        and it_asin_clean
                        and it_asin_clean not in entry['cand_asins']
                        and not entry.get('is_audible_query')
                        and it.item_type != 'AUDIOBOOK'
                    ):
                        _add_other_edition(it, f"Different ASIN ({it_asin_clean})")
                        continue

                    # Conflict 3: Both have publication years and they differ by >= 2 years -> Older/different book with same title!
                    if entry['pub_year'] and it_pub_year and abs(entry['pub_year'] - it_pub_year) >= 2:
                        _add_other_edition(it, f"Published {it_pub_year} vs Wishlist {entry['pub_year']}")
                        continue

                    # Conflict 4: Edition / Volume / Part number mismatch (e.g. 2nd Edition vs 1st Edition, Vol 2 vs Vol 1)
                    if entry['ed_markers'] != it_ed_markers and (entry['ed_markers'] or it_ed_markers):
                        _add_other_edition(it, "Different Edition/Volume")
                        continue

                    # Conflict 5: Both have subtitles (full != base) and the full titles differ -> Different book in series!
                    entry_has_sub = norm_ft != norm_bt
                    it_has_sub = it_norm_full != it_norm_base
                    if entry_has_sub and it_has_sub and it_norm_full != norm_ft:
                        _add_other_edition(it, f"Different subtitle ({it.title})")
                        continue

                    # Conflict 6: Wishlist has a specific subtitle (or ISBN) that the library book lacks, and base title is short (<= 2 words, e.g. "Visualization")
                    if (entry_has_sub != it_has_sub) and (len(bt_words) <= 2 or not author_verified):
                        _add_other_edition(it, f"Different title/subtitle ({it.title})")
                        continue

                    _add_item(it, 'title_author' if author_verified else 'title')

                # If any candidate for this title/author had an explicit ISBN, ASIN, Year, or Edition conflict
                # and we only matched a sibling/duplicate row by title (e.g. a row missing its ISBN or pub_date),
                # demote the title-only match into other_edition_items so it does not cause a false positive.
                if other_edition_items and matched_items and match_type in ('title', 'title_author'):
                    first_conflict_reason = other_edition_items[0][1]
                    for m_it in list(matched_items):
                        m_isbns = set()
                        if m_it.isbn:
                            c_i = re.sub(r'[^0-9Xx]', '', str(m_it.isbn)).upper()
                            if len(c_i) in (10, 13):
                                m_isbns.add(c_i)
                                if len(c_i) == 10:
                                    m_isbns.add(_isbn10_to_isbn13(c_i))
                                elif len(c_i) == 13:
                                    m_isbns.add(_isbn13_to_isbn10(c_i))
                        has_exact_isbn = bool(entry['cand_isbns'] and m_isbns and not entry['cand_isbns'].isdisjoint(m_isbns))
                        if not has_exact_isbn:
                            matched_items.remove(m_it)
                            seen_ids.discard(m_it.id)
                            _add_other_edition(m_it, first_conflict_reason)
                    if not matched_items:
                        match_type = ''

            def _serialize_match_obj(it: CatalogItem, note: str = '') -> dict:
                files_data = []
                is_enr = False
                is_rtm_item = 'read-to-me' in str(it.publisher or '').lower()
                for fl in _get_valid_item_files(it):
                    if not is_enr and fl.file_path and is_file_enriched(fl.file_path):
                        is_enr = True
                    if '[read-to-me]' in str(fl.file_path or '').lower() or '[read-to-me]' in str(fl.file_name or '').lower():
                        is_rtm_item = True
                    fmt = (fl.file_format or '').upper()
                    files_data.append({
                        'id': str(fl.id),
                        'file_name': fl.file_name,
                        'file_format': fmt,
                        'file_size': fl.file_size,
                        'download_url': f'/mylibrary/opds/download/{fl.id}/{fl.file_name}',
                    })
                _, text_year = _extract_edition_and_year_markers(
                    f"{it.title or ''} {' '.join(f['file_name'] or '' for f in files_data)}"
                )
                pub_date_str = str(it.pub_date) if it.pub_date else (str(text_year) if text_year else '')
                pub_year_val = it.pub_date.year if it.pub_date else text_year
                return {
                    'id': str(it.id),
                    'title': it.title,
                    'authors': it.authors,
                    'isbn': it.isbn or '',
                    'asin': it.asin or '',
                    'pub_date': pub_date_str,
                    'pub_year': pub_year_val,
                    'item_type': it.item_type,
                    'is_enriched': is_enr,
                    'is_read_to_me': is_rtm_item,
                    'note': note,
                    'formats': [f['file_format'] for f in files_data if f['file_format']],
                    'files': files_data,
                }

            # Format matched items for Chrome Extension badge & modal
            serialized_matches = []
            all_formats = []
            all_types = []
            any_enriched = False
            for it in matched_items[:6]:
                m_obj = _serialize_match_obj(it)
                if m_obj['is_enriched']:
                    any_enriched = True
                if it.item_type and it.item_type not in all_types:
                    all_types.append(it.item_type)
                for fmt in m_obj['formats']:
                    if fmt and fmt not in all_formats:
                        all_formats.append(fmt)
                # Only adopt ISBN from MyLibrary item when it was an exact ASIN/ISBN match
                if match_type in ('isbn', 'asin') and it.isbn:
                    ci_clean = re.sub(r'[^0-9Xx]', '', str(it.isbn)).upper()
                    if len(ci_clean) in (10, 13):
                        entry['cand_isbns'].add(ci_clean)
                        if len(ci_clean) == 10:
                            i13 = _isbn10_to_isbn13(ci_clean)
                            if i13:
                                entry['cand_isbns'].add(i13)
                        elif len(ci_clean) == 13:
                            i10 = _isbn13_to_isbn10(ci_clean)
                            if i10:
                                entry['cand_isbns'].add(i10)
                serialized_matches.append(m_obj)

            serialized_other_editions = [
                _serialize_match_obj(it_other, reason)
                for it_other, reason in other_edition_items[:4]
            ]

            sorted_isbns = sorted(entry['cand_isbns'], key=lambda x: (-len(x), x))
            primary_isbn = sorted_isbns[0] if sorted_isbns else ''
            title_core = entry['base_title'] or entry['full_title'] or entry['orig_title']
            annas_title_q = ' '.join(filter(None, [title_core, entry['surname']])).strip()
            search_q = title_core or entry['raw_asin']
            annas_q = primary_isbn or annas_title_q or search_q

            # Check if this book is also owned in Packt / Springer Owned shelves (synced via sync_owned.bat)
            server_owned_sources = []
            try:
                if lookup_pub_fn is not None:
                    for it_m in matched_items:
                        p_info = lookup_pub_fn(it_m)
                        if p_info:
                            lbl = p_info.get('short_badge') or ('Owned on Springer' if 'SPRINGER' in str(p_info.get('source', '')).upper() else 'Owned on Packt')
                            if lbl not in server_owned_sources:
                                server_owned_sources.append(lbl)
                if not server_owned_sources:
                    for ci_code in sorted_isbns:
                        p_info = (pub_shelf.get('by_isbn') or {}).get(ci_code)
                        if p_info:
                            lbl = p_info.get('short_badge') or ('Owned on Springer' if 'SPRINGER' in str(p_info.get('source', '')).upper() else 'Owned on Packt')
                            if lbl not in server_owned_sources:
                                server_owned_sources.append(lbl)
                if not server_owned_sources and entry['norm_base_title']:
                    p_info = (pub_shelf.get('by_norm_title') or {}).get(entry['norm_base_title'])
                    if p_info:
                        lbl = p_info.get('short_badge') or ('Owned on Springer' if 'SPRINGER' in str(p_info.get('source', '')).upper() else 'Owned on Packt')
                        if lbl not in server_owned_sources:
                            server_owned_sources.append(lbl)
            except Exception:
                pass

            results.append({
                'key': entry['key'],
                'asin': entry['raw_asin'],
                'isbns': sorted_isbns,
                'primary_isbn': primary_isbn,
                'pub_year': entry['pub_year'],
                'cleaned_title': entry['full_title'],
                'base_title': entry['base_title'],
                'cleaned_author': entry['clean_author'],
                'author_surname': entry['surname'],
                'in_library': bool(serialized_matches),
                'owned_sources': server_owned_sources,
                'match_type': match_type,
                'match_count': len(serialized_matches),
                'is_enriched': any_enriched,
                'formats': all_formats,
                'item_types': all_types,
                'search_query': search_q,
                'annas_query': annas_q,
                'annas_isbn_query': primary_isbn,
                'annas_title_query': annas_title_q,
                'annas_title_only_query': title_core,
                'annas_search_url': '',
                'annas_isbn_search_url': '',
                'annas_title_search_url': '',
                'matches': serialized_matches,
                'other_editions': serialized_other_editions,
            })

        # Batch-load NAS Audiobook index, Synced Amazon/Audible shelf, Store Availability, and KU Borrow History
        # once across all entries so every result gets rich `audio_status` in O(1) per-item time!
        nas_audio_by_id: dict[str, dict] = {}
        nas_audio_by_code: dict[str, list[str]] = {}
        nas_audio_by_norm: dict[str, list[tuple[str, set, Any]]] = {}
        nas_audio_by_base: dict[str, list[tuple[str, set, Any]]] = {}
        xref_b2a: dict[str, list[dict]] = {}
        try:
            from .opds import _refresh_in_memory_audio_lookup, get_book_audiobook_crossref_index
            ab_lk = _refresh_in_memory_audio_lookup()
            for aid_k, a_meta in (ab_lk.get('audio_items') or {}).items():
                if (a_meta or {}).get('item_type') == 'AUDIOBOOK' and not (a_meta or {}).get('is_read_to_me'):
                    nas_audio_by_id[str(aid_k)] = a_meta
            for cd_k, aid_list in (ab_lk.get('audio_by_code') or {}).items():
                filt_a = [str(a) for a in (aid_list or []) if str(a) in nas_audio_by_id]
                if filt_a:
                    nas_audio_by_code[str(cd_k).upper()] = filt_a
            for nt_k, tup_list in (ab_lk.get('audio_by_norm') or {}).items():
                filt_t = [(str(a), s, v) for (a, s, v) in (tup_list or []) if str(a) in nas_audio_by_id]
                if filt_t:
                    nas_audio_by_norm[nt_k] = filt_t
            for bt_k, tup_list in (ab_lk.get('audio_by_base') or {}).items():
                filt_b = [(str(a), s, v) for (a, s, v) in (tup_list or []) if str(a) in nas_audio_by_id]
                if filt_b:
                    nas_audio_by_base[bt_k] = filt_b
            xref_idx = get_book_audiobook_crossref_index(allow_blocking=False)
            raw_b2a = xref_idx.get('book_to_audios') or {}
            xref_b2a = {
                bid: [a for a in (alist or []) if not (a or {}).get('is_read_to_me')]
                for bid, alist in raw_b2a.items()
            }
        except Exception:
            pass

        amz_by_asin: dict[str, list[dict]] = {}
        amz_by_cid: dict[str, list[dict]] = {}
        amz_by_norm_title: dict[str, list[dict]] = {}
        try:
            import json as _json_amz
            from .opds import _get_amazon_state_file_path
            st_p = _get_amazon_state_file_path()
            if st_p.exists():
                for rec in (_json_amz.loads(st_p.read_text(encoding='utf-8')) or []):
                    if not isinstance(rec, dict) or rec.get('is_missing_owned'):
                        continue
                    ra = str(rec.get('asin') or '').strip().upper()
                    if ra:
                        amz_by_asin.setdefault(ra, []).append(rec)
                    rcid = str(rec.get('catalog_item_id') or '').strip()
                    if rcid:
                        amz_by_cid.setdefault(rcid, []).append(rec)
                    rnt = str(rec.get('norm_title') or _norm_lookup_str(rec.get('title') or '')).strip()
                    if rnt:
                        amz_by_norm_title.setdefault(rnt, []).append(rec)
                        rbt = _norm_lookup_str(re.split(r'[:(\[\-–—]', rec.get('title') or '', maxsplit=1)[0])
                        if rbt and rbt != rnt and len(rbt) >= 4:
                            amz_by_norm_title.setdefault(rbt, []).append(rec)
        except Exception:
            pass

        all_matched_cids: list[str] = []
        all_lookup_codes: set[str] = set(all_asins) | set(all_isbns)
        for r_tmp in results:
            for m_tmp in (r_tmp.get('matches') or []):
                mcid = str(m_tmp.get('id') or '').strip()
                if mcid:
                    all_matched_cids.append(mcid)
                for m_cd in (m_tmp.get('asin'), m_tmp.get('isbn')):
                    c_up = re.sub(r'[^A-Za-z0-9]', '', str(m_cd or '')).upper()
                    if c_up:
                        all_lookup_codes.add(c_up)

        avail_by_cid: dict[str, dict] = {}
        avail_by_asin: dict[str, dict] = {}
        ku_by_asin: dict[str, dict] = {}
        ku_by_cid: dict[str, dict] = {}
        ku_by_norm_title: dict[str, list[dict]] = {}
        try:
            from django.db import connection as _dj_conn
            with _dj_conn.cursor() as cur:
                if all_matched_cids or all_lookup_codes:
                    code_list = sorted(c for c in all_lookup_codes if c)
                    cid_list = sorted(set(all_matched_cids))
                    cur.execute(
                        """
                        SELECT catalog_item_id::text, is_kindle_plus, is_kindle_plus_audio, is_audible_purchasable,
                               amazon_asin, amazon_price, audible_asin, audible_price,
                               series_title, series_position, series_total, amazon_checked,
                               is_matchmaker_deal, matchmaker_price, matchmaker_list_price, matchmaker_savings,
                               prev_matchmaker_price, matchmaker_price_dropped_at
                          FROM catalog_book_availability
                         WHERE catalog_item_id::text = ANY(%s)
                            OR (amazon_asin <> '' AND UPPER(amazon_asin) = ANY(%s))
                            OR (audible_asin <> '' AND UPPER(audible_asin) = ANY(%s))
                        """,
                        [cid_list, code_list, code_list],
                    )
                    for (
                        a_cid, a_ku, a_kua, a_audp, a_amz_asin, a_amz_pr,
                        a_aud_asin, a_aud_pr, a_ser_t, a_ser_pos, a_ser_tot, a_amz_chk,
                        a_mm_deal, a_mm_pr, a_mm_lpr, a_mm_sav, a_mm_prev, a_mm_drop,
                    ) in cur.fetchall():
                        av_rec = {
                            'catalog_item_id': str(a_cid),
                            'is_kindle_plus': bool(a_ku),
                            'is_kindle_plus_audio': bool(a_kua),
                            'is_audible_purchasable': bool(a_audp),
                            'amazon_asin': str(a_amz_asin or '').strip().upper(),
                            'amazon_price': str(a_amz_pr or '').strip(),
                            'audible_asin': str(a_aud_asin or '').strip().upper(),
                            'audible_price': str(a_aud_pr or '').strip(),
                            'series_title': str(a_ser_t or '').strip(),
                            'series_position': str(a_ser_pos or '').strip(),
                            'series_total': int(a_ser_tot or 0),
                            'amazon_checked': bool(a_amz_chk),
                            'is_matchmaker_deal': bool(a_mm_deal),
                            'matchmaker_price': str(a_mm_pr or '').strip(),
                            'matchmaker_list_price': str(a_mm_lpr or '').strip(),
                            'matchmaker_savings': str(a_mm_sav or '').strip(),
                            'prev_matchmaker_price': str(a_mm_prev or '').strip(),
                            'price_dropped': bool(a_mm_prev and a_mm_drop is not None),
                        }
                        avail_by_cid[str(a_cid)] = av_rec
                        if av_rec['amazon_asin']:
                            avail_by_asin[av_rec['amazon_asin']] = av_rec
                        if av_rec['audible_asin']:
                            avail_by_asin[av_rec['audible_asin']] = av_rec

                norm_titles_for_ku = sorted({
                    e['norm_base_title'] for e in parsed_entries if e.get('norm_base_title') and len(e['norm_base_title']) >= 4
                })
                if all_matched_cids or all_lookup_codes or norm_titles_for_ku:
                    cur.execute(
                        """
                        SELECT UPPER(asin), title, author, status, borrowed_on,
                               has_audiobook, in_mylibrary_audiobook, matched_book_id, matched_audiobook_id
                          FROM catalog_ku_borrowed_items
                         WHERE UPPER(asin) = ANY(%s)
                            OR matched_book_id = ANY(%s)
                            OR matched_audiobook_id = ANY(%s)
                        """,
                        [sorted(all_lookup_codes), sorted(set(all_matched_cids)), sorted(set(all_matched_cids))],
                    )
                    ku_rows = list(cur.fetchall())
                    if norm_titles_for_ku:
                        cur.execute(
                            """
                            SELECT UPPER(asin), title, author, status, borrowed_on,
                                   has_audiobook, in_mylibrary_audiobook, matched_book_id, matched_audiobook_id
                              FROM catalog_ku_borrowed_items
                             WHERE TRIM(REGEXP_REPLACE(LOWER(SPLIT_PART(SPLIT_PART(title, ':', 1), ' (', 1)), '[^a-z0-9]+', ' ', 'g')) = ANY(%s)
                            """,
                            [norm_titles_for_ku],
                        )
                        ku_rows.extend(cur.fetchall())
                    for k_asin, k_t, k_a, k_state, k_bon, k_inc_aud, k_has_loc, k_bid, k_aid in ku_rows:
                        k_rec = {
                            'asin': str(k_asin or '').strip().upper(),
                            'title': str(k_t or '').strip(),
                            'authors': str(k_a or '').strip(),
                            'loan_state': str(k_state or '').strip(),
                            'borrowed_on': str(k_bon or '').strip(),
                            'includes_audiobook': bool(k_inc_aud),
                            'has_local_audiobook': bool(k_has_loc),
                            'matched_book_id': str(k_bid or '').strip(),
                            'matched_audiobook_id': str(k_aid or '').strip(),
                        }
                        if k_rec['asin']:
                            ku_by_asin[k_rec['asin']] = k_rec
                        if k_rec['matched_book_id']:
                            ku_by_cid[k_rec['matched_book_id']] = k_rec
                        if k_rec['matched_audiobook_id']:
                            ku_by_cid[k_rec['matched_audiobook_id']] = k_rec
                        k_nt = _norm_lookup_str(re.split(r'[:(\[]', k_rec['title'], maxsplit=1)[0])
                        if k_nt:
                            ku_by_norm_title.setdefault(k_nt, []).append(k_rec)
        except Exception:
            pass

        for idx_r, res_obj in enumerate(results):
            ent = parsed_entries[idx_r]
            ent_codes = set(ent['cand_asins']) | set(ent['cand_isbns'])
            ent_cids = []
            has_nas_ebook = False
            found_nas_audio = None

            for m_obj in (res_obj.get('matches') or []):
                mcid = str(m_obj.get('id') or '').strip()
                if mcid:
                    ent_cids.append(mcid)
                for m_cd in (m_obj.get('asin'), m_obj.get('isbn')):
                    c_up = re.sub(r'[^A-Za-z0-9]', '', str(m_cd or '')).upper()
                    if c_up:
                        ent_codes.add(c_up)
                m_type = str(m_obj.get('item_type') or '').upper()
                m_fmts = [str(f).upper() for f in (m_obj.get('formats') or [])]
                if (m_type == 'AUDIOBOOK' or any(f in ('M4B', 'MP3', 'M4A', 'OPUS', 'FLAC') for f in m_fmts)) and not m_obj.get('is_read_to_me'):
                    if found_nas_audio is None:
                        found_nas_audio = {
                            'id': mcid,
                            'title': m_obj.get('title') or '',
                            'authors': m_obj.get('authors') or '',
                            'asin': m_obj.get('asin') or '',
                        }
                elif m_type == 'BOOK' or any(f in ('EPUB', 'PDF', 'AZW3', 'AZW', 'MOBI') for f in m_fmts):
                    has_nas_ebook = True
                if found_nas_audio is None and mcid in xref_b2a:
                    for x_aud in (xref_b2a.get(mcid) or []):
                        xid = str((x_aud or {}).get('id') or '')
                        if xid in nas_audio_by_id:
                            na = nas_audio_by_id[xid]
                            found_nas_audio = {
                                'id': xid,
                                'title': na.get('title') or '',
                                'authors': na.get('authors') or '',
                                'asin': '',
                            }
                            break

            # Direct NAS /audiobooks check by ASIN/ISBN or (title, surname)
            if found_nas_audio is None:
                for cd_v in ent_codes:
                    for aid_hit in (nas_audio_by_code.get(cd_v) or []):
                        na = nas_audio_by_id.get(aid_hit)
                        if na:
                            found_nas_audio = {
                                'id': aid_hit,
                                'title': na.get('title') or '',
                                'authors': na.get('authors') or '',
                                'asin': cd_v,
                            }
                            break
                    if found_nas_audio:
                        break
            if found_nas_audio is None and ent['norm_base_title']:
                sname = ent['surname']
                for bucket_map, key_n in ((nas_audio_by_norm, ent['norm_full_title']), (nas_audio_by_norm, ent['norm_base_title']), (nas_audio_by_base, ent['norm_base_title'])):
                    if not key_n:
                        continue
                    for aid_hit, a_surns, _vol in (bucket_map.get(key_n) or []):
                        if sname and a_surns and sname not in a_surns:
                            continue
                        if not sname and len(key_n.split()) < 3:
                            continue
                        na = nas_audio_by_id.get(aid_hit)
                        if na:
                            found_nas_audio = {
                                'id': aid_hit,
                                'title': na.get('title') or '',
                                'authors': na.get('authors') or '',
                                'asin': '',
                            }
                            break
                    if found_nas_audio:
                        break

            # Synced Amazon / Audible / Kindle+ ownership check
            purchased_on_audible = False
            in_audible_plus = False
            purchased_on_kindle = False
            in_synced_kindle_plus = False
            amz_hits: list[dict] = []
            seen_amz_asins = set()
            for cd_v in ent_codes:
                for rec in (amz_by_asin.get(cd_v) or []):
                    rk = f"{rec.get('item_type')}:{rec.get('asin')}"
                    if rk not in seen_amz_asins:
                        seen_amz_asins.add(rk)
                        amz_hits.append(rec)
            for mcid in ent_cids:
                for rec in (amz_by_cid.get(mcid) or []):
                    rk = f"{rec.get('item_type')}:{rec.get('asin')}"
                    if rk not in seen_amz_asins:
                        seen_amz_asins.add(rk)
                        amz_hits.append(rec)
            if ent['norm_base_title']:
                for rec in (amz_by_norm_title.get(ent['norm_full_title']) or []) + (amz_by_norm_title.get(ent['norm_base_title']) or []):
                    if ent['surname']:
                        _, rec_surn = _clean_wishlist_author(rec.get('authors') or '')
                        if rec_surn and rec_surn != ent['surname']:
                            continue
                    elif len(ent['norm_base_title'].split()) < 3:
                        continue
                    rk = f"{rec.get('item_type')}:{rec.get('asin')}"
                    if rk not in seen_amz_asins:
                        seen_amz_asins.add(rk)
                        amz_hits.append(rec)
            for rec in amz_hits:
                it_tp = str(rec.get('item_type') or '').upper()
                orig_tp = str(rec.get('origin_type') or '').upper()
                if it_tp == 'AUDIBLE':
                    if orig_tp == 'AUDIBLE_PLUS' or bool(rec.get('is_kindle_plus')):
                        in_audible_plus = True
                    else:
                        purchased_on_audible = True
                elif it_tp == 'KINDLE':
                    if bool(rec.get('is_kindle_plus')) or orig_tp in ('KINDLE_UNLIMITED', 'KINDLE_PLUS', 'PRIME_READING'):
                        in_synced_kindle_plus = True
                    else:
                        purchased_on_kindle = True

            # Store availability (`catalog_book_availability`) + KU borrow history (`catalog_ku_borrowed_items`)
            av_hit = None
            for mcid in ent_cids:
                if mcid in avail_by_cid:
                    av_hit = avail_by_cid[mcid]
                    if av_hit.get('is_kindle_plus_audio') or av_hit.get('is_kindle_plus'):
                        break
            if av_hit is None:
                for cd_v in ent_codes:
                    if cd_v in avail_by_asin:
                        av_hit = avail_by_asin[cd_v]
                        break

            ku_hit = None
            for cd_v in ent_codes:
                if cd_v in ku_by_asin:
                    ku_hit = ku_by_asin[cd_v]
                    break
            if ku_hit is None:
                for mcid in ent_cids:
                    if mcid in ku_by_cid:
                        ku_hit = ku_by_cid[mcid]
                        break
            if ku_hit is None and ent['norm_base_title'] in ku_by_norm_title:
                for cand_ku in ku_by_norm_title[ent['norm_base_title']]:
                    if ent['surname']:
                        _, ksurn = _clean_wishlist_author(cand_ku.get('authors') or '')
                        if ksurn and ksurn != ent['surname']:
                            continue
                    ku_hit = cand_ku
                    break

            is_ku = bool(
                (av_hit and av_hit.get('is_kindle_plus'))
                or (ku_hit is not None)
                or in_synced_kindle_plus
            )
            is_ku_audio = bool(
                (av_hit and av_hit.get('is_kindle_plus_audio'))
                or (ku_hit and ku_hit.get('includes_audiobook'))
            )

            res_obj['audio_status'] = {
                'has_nas_audiobook': found_nas_audio is not None,
                'nas_audiobook': found_nas_audio,
                'has_nas_ebook': has_nas_ebook,
                'purchased_on_audible': purchased_on_audible,
                'in_audible_plus': in_audible_plus,
                'purchased_on_kindle': purchased_on_kindle,
                'in_synced_kindle_plus': in_synced_kindle_plus,
                'availability_checked': bool(av_hit and av_hit.get('amazon_checked')),
                'is_kindle_plus': is_ku,
                'is_kindle_plus_audio': is_ku_audio,
                'avail_amazon_asin': (av_hit.get('amazon_asin') if av_hit else '') or (ku_hit.get('asin') if ku_hit else ''),
                'avail_audible_asin': av_hit.get('audible_asin') if av_hit else '',
                'avail_audible_price': av_hit.get('audible_price') if av_hit else '',
                'is_matchmaker_deal': bool(av_hit and av_hit.get('is_matchmaker_deal') and not is_ku_audio and found_nas_audio is None and not purchased_on_audible),
                'matchmaker_price': (av_hit.get('matchmaker_price') if av_hit else '') or '',
                'matchmaker_list_price': (av_hit.get('matchmaker_list_price') if av_hit else '') or '',
                'matchmaker_savings': (av_hit.get('matchmaker_savings') if av_hit else '') or '',
                'prev_matchmaker_price': (av_hit.get('prev_matchmaker_price') if av_hit else '') or '',
                'price_dropped': bool(av_hit and av_hit.get('price_dropped')),
                'ku_borrowed_before': ku_hit is not None,
                'ku_loan_state': ku_hit.get('loan_state') if ku_hit else '',
                'ku_includes_audiobook': bool(ku_hit and ku_hit.get('includes_audiobook')),
                'ku_borrowed_on': ku_hit.get('borrowed_on') if ku_hit else '',
                'series_title': av_hit.get('series_title') if av_hit else '',
                'series_position': av_hit.get('series_position') if av_hit else '',
                'series_total': int(av_hit.get('series_total') or 0) if av_hit else 0,
            }
            if found_nas_audio is not None and not res_obj.get('in_library'):
                res_obj['in_library'] = True
                if 'AUDIOBOOK' not in res_obj['item_types']:
                    res_obj['item_types'].append('AUDIOBOOK')
                if 'M4B' not in res_obj['formats']:
                    res_obj['formats'].append('M4B')

        return results

    def get(self, request):
        book = {
            'key': request.GET.get('key') or '0',
            'asin': request.GET.get('asin') or '',
            'isbn': request.GET.get('isbn') or '',
            'title': request.GET.get('title') or '',
            'author': request.GET.get('author') or '',
            'wishlist_name': request.GET.get('wishlist_name') or '',
        }
        res = self._check_books_batch([book])
        resp = Response({'ok': True, 'timings': getattr(self, '_last_timings', {}), 'results': res, 'item': res[0] if res else None})
        resp['Access-Control-Allow-Origin'] = '*'
        return resp

    def post(self, request):
        body = request.data or {}
        books = body.get('books') or []
        if isinstance(books, dict):
            books = [books]
        res = self._check_books_batch(books)
        in_lib_cnt = sum(1 for r in res if r.get('in_library'))
        resp = Response({
            'ok': True,
            'checked_count': len(res),
            'in_library_count': in_lib_cnt,
            'missing_count': len(res) - in_lib_cnt,
            'results': res,
        })
        resp['Access-Control-Allow-Origin'] = '*'
        return resp


class QuarantinedMissingShelfAPIView(APIView):
    """
    REST API endpoint (`/mylibrary/api/quarantined-missing/`) to list quarantined books
    that have no valid copy in `BookDB`, or to dismiss / restore entries.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .opds import get_quarantined_missing_shelf
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        force = request.GET.get('refresh') == '1'
        mode = (request.GET.get('mode') or 'missing').strip().lower()
        data = get_quarantined_missing_shelf(vx_unlocked=vx_unlocked, force_refresh=force)
        if mode == 'covered':
            items = data.get('covered_items', [])
        elif mode == 'dismissed':
            items = data.get('dismissed_items', [])
        elif mode == 'all':
            items = data.get('all_items', [])
        else:
            items = data.get('missing_items', [])
        return Response({
            'ok': True,
            'mode': mode,
            'counts': data.get('counts', {}),
            'items': items,
        })

    def post(self, request):
        from .opds import get_quarantined_missing_shelf, set_quarantined_book_dismissed
        vx_unlocked = bool(request.session.get('vx_unlocked', False))
        body = request.data or {}
        action = str(body.get('action') or 'dismiss').strip().lower()
        if action == 'refresh':
            data = get_quarantined_missing_shelf(vx_unlocked=vx_unlocked, force_refresh=True)
            return Response({'ok': True, 'counts': data.get('counts', {})})

        quar_key = str(body.get('quar_key') or '').strip()
        dismissed = action not in ('undismiss', 'restore', 'false', '0')
        res = set_quarantined_book_dismissed(quar_key, dismissed=dismissed)
        if not res.get('ok'):
            return Response(res, status=status.HTTP_400_BAD_REQUEST)
        data = get_quarantined_missing_shelf(vx_unlocked=vx_unlocked, force_refresh=True)
        res['counts'] = data.get('counts', {})
        return Response(res)


class AudiobookPlayerAPIView(APIView):
    """
    REST API endpoint (`/mylibrary/api/audiobook/`) for the built-in Audiobook Server & Player:
      - `GET ?item_id=<uuid>`: Returns full audiobook metadata, sorted chapters list with durations
        and byte-range stream URLs, companion PDFs, current saved listening position, and bookmark pins.
      - `POST`:
          * `action: "save_position"` — saves current chapter, position (seconds), overall elapsed,
            playback speed, sleep timer setting, and optional auto-bookmark pin.
          * `action: "add_bookmark"` — adds a timestamped bookmark pin at the current listening position.
          * `action: "delete_bookmark"` — deletes a saved bookmark pin by id.
          * `action: "sync_audiobooks"` — scans `/audiobooks` (`U:\\Media\\Audiobooks`) and imports/updates
            all audiobooks into `BookDB`.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .opds import (
            _get_audiobook_webdav_dir,
            compute_audiobook_webdav_key,
            get_all_audiobook_bookmarks_map,
            get_audiobook_bookmark,
            inspect_audiobook_directory,
            resolve_catalog_item_by_id_or_fallback,
        )
        # Lightweight OTA update check & APK download for MyLibrary Audio Android app
        if request.GET.get('app_update') in ('1', 'true', 'yes'):
            import json as _json
            dav_dir = _get_audiobook_webdav_dir()
            ver_file = (dav_dir / 'version.json') if dav_dir else None
            if not ver_file or not ver_file.exists():
                return Response({'ok': False, 'error': 'No app version.json published yet'}, status=404)
            try:
                vdata = _json.loads(ver_file.read_text(encoding='utf-8-sig'))
            except Exception as exc:
                return Response({'ok': False, 'error': f'Invalid version.json: {exc}'}, status=500)
            vdata['ok'] = True
            vdata['apk_url'] = '/mylibrary/api/audiobook/?app_apk=1'
            return Response(vdata)

        if request.GET.get('app_apk') in ('1', 'true', 'yes'):
            from django.http import FileResponse
            dav_dir = _get_audiobook_webdav_dir()
            apk_file = (dav_dir / 'MyLibraryAudio.apk') if dav_dir else None
            if not apk_file or not apk_file.exists():
                return Response({'ok': False, 'error': 'MyLibraryAudio.apk not found'}, status=404)
            resp = FileResponse(
                open(str(apk_file), 'rb'),
                content_type='application/vnd.android.package-archive',
            )
            resp['Content-Disposition'] = 'attachment; filename="MyLibraryAudio.apk"'
            resp['Content-Length'] = str(apk_file.stat().st_size)
            return resp

        # Direct Server <-> WebDAV JSON bookmark mirror (`/webdav/Apps/Audiobooks/*.json`)
        # Works seamlessly on LAN/VPN without requiring Synology WebDAV port 5005 or separate password.
        if request.GET.get('webdav_bookmarks') in ('1', 'true', 'yes'):
            import json as _json
            import os as _os
            import re as _re
            dav_dir = _get_audiobook_webdav_dir()
            if not dav_dir or not dav_dir.exists():
                return Response({'ok': True, 'bookmarks': {}, 'count': 0})
            only_key = _re.sub(r'[^a-zA-Z0-9._-]+', '_', str(request.GET.get('book_key') or '').strip()).strip('_')
            if only_key:
                fp = dav_dir / f'{only_key}.json'
                if not fp.exists():
                    return Response({'ok': True, 'book_key': only_key, 'bookmark': None})
                try:
                    obj = _json.loads(fp.read_text(encoding='utf-8-sig'))
                    return Response({'ok': True, 'book_key': only_key, 'bookmark': obj if isinstance(obj, dict) else None})
                except Exception:
                    return Response({'ok': True, 'book_key': only_key, 'bookmark': None})

            bm_map = {}
            try:
                for entry in _os.scandir(dav_dir):
                    if not entry.is_file() or not entry.name.endswith('.json') or entry.name == 'version.json':
                        continue
                    k = entry.name[:-5]
                    try:
                        with open(entry.path, 'r', encoding='utf-8-sig') as fh:
                            obj = _json.load(fh)
                        if isinstance(obj, dict):
                            bm_map[k] = obj
                    except Exception:
                        continue
            except Exception:
                pass
            return Response({'ok': True, 'bookmarks': bm_map, 'count': len(bm_map)})

        item_id = (request.GET.get('item_id') or '').strip()
        if request.GET.get('shelves') in ('1', 'true', 'yes'):
            from .opds import get_audiobook_catalog_index
            force_ref = request.GET.get('refresh') in ('1', 'true', 'yes')
            idx = get_audiobook_catalog_index(force_refresh=force_ref)
            return Response({'ok': True, **idx['shelves']})

        if not item_id or request.GET.get('list') in ('1', 'true', 'yes'):
            # Fast searchable paginated list of NAS audiobooks with Interesting, New Additions & Tag Bookshelves
            from .opds import filter_audiobook_rows_by_query, get_audiobook_catalog_index
            q = (request.GET.get('q') or '').strip()
            sort_mode = (request.GET.get('sort') or 'recent').strip().lower()
            only_interesting = request.GET.get('interesting') in ('1', 'true', 'yes')
            tag_filter = (request.GET.get('tag') or '').strip()
            author_filter = (request.GET.get('author') or '').strip()
            publisher_filter = (request.GET.get('publisher') or '').strip()
            include_shelves = request.GET.get('include_shelves') in ('1', 'true', 'yes')
            force_ref = request.GET.get('refresh') in ('1', 'true', 'yes')
            try:
                new_days = max(0, int(request.GET.get('new_days') or 0))
            except ValueError:
                new_days = 0
            try:
                page = max(1, int(request.GET.get('page') or 1))
            except ValueError:
                page = 1
            try:
                per_page = max(1, min(200, int(request.GET.get('per_page') or 60)))
            except ValueError:
                per_page = 60

            idx = get_audiobook_catalog_index(force_refresh=force_ref)
            rows_out = list(idx['rows'])

            if only_interesting:
                rows_out = [r for r in rows_out if r.get('is_interesting')]
            if new_days > 0:
                import time as _t
                cutoff_ts = _t.time() - new_days * 86400
                rows_out = [r for r in rows_out if float(r.get('added_epoch') or 0.0) >= cutoff_ts]
            if tag_filter:
                tf_low = tag_filter.lower()
                rows_out = [r for r in rows_out if any(t.lower() == tf_low for t in (r.get('tags') or []))]
            if author_filter:
                af_low = author_filter.lower()
                rows_out = [r for r in rows_out if af_low in (r.get('authors') or '').lower()]
            if publisher_filter:
                pf_low = publisher_filter.lower()
                rows_out = [r for r in rows_out if pf_low in (r.get('publisher') or '').lower()]
            if q:
                rows_out = filter_audiobook_rows_by_query(rows_out, q)

            if only_interesting and sort_mode == 'recent':
                rows_out.sort(key=lambda x: (x.get('interesting_rank', 999999), -x['updated_epoch'], x['title'].lower()))
            elif sort_mode == 'added' or new_days > 0:
                rows_out.sort(key=lambda x: (-x.get('added_epoch', 0.0), -x['created_epoch'], x['title'].lower()))
            elif sort_mode == 'recent':
                rows_out.sort(key=lambda x: (-x['updated_epoch'], -x.get('added_epoch', 0.0), x['title'].lower()))
            elif sort_mode == 'author':
                rows_out.sort(key=lambda x: (x['authors'].lower(), x['title'].lower()))
            else:
                rows_out.sort(key=lambda x: x['title'].lower())

            total = len(rows_out)
            start_i = (page - 1) * per_page
            page_items = [
                {k: v for k, v in r.items() if not k.startswith('_')}
                for r in rows_out[start_i : start_i + per_page]
            ]
            resp_data = {
                'ok': True,
                'total': total,
                'page': page,
                'per_page': per_page,
                'has_more': (start_i + per_page) < total,
                'items': page_items,
            }
            if include_shelves:
                resp_data['shelves'] = idx['shelves']
            return Response(resp_data)

        item = resolve_catalog_item_by_id_or_fallback(item_id)
        if not item:
            return Response({'ok': False, 'error': f'Audiobook item not found: {item_id}'}, status=404)

        f_list = list(item.files.all())
        target_path = ''
        for fl in f_list:
            fp = str(fl.file_path or '')
            if fp.startswith('/audiobooks/') or (fl.file_format or '').upper().lstrip('.') in ('M4B', 'MP3', 'M4A', 'DIR', 'OPUS', 'OGG', 'FLAC'):
                target_path = fp
                break
        if not target_path and f_list:
            target_path = str(f_list[0].file_path or '')

        info = inspect_audiobook_directory(target_path, include_cover=False)
        if not info.get('ok'):
            return Response(info, status=404)

        chapters = info.get('chapters') or []
        for ch in chapters:
            ch['stream_url'] = f"/mylibrary/api/audiobook/stream/?item_id={item.id}&chapter={ch['index']}"
        companion_pdfs = list(info.get('companion_pdfs') or [])
        for idx_p, pdf_info in enumerate(companion_pdfs):
            pdf_info['pdf_url'] = f"/mylibrary/api/audiobook/stream/?item_id={item.id}&pdf={idx_p}"
        try:
            from .app_options import is_feature_enabled
            if is_feature_enabled('scene_illustrations_enabled', True):
                from .illustrations import resolve_illustration_badge_for_item
                _qr_badge = resolve_illustration_badge_for_item(item)
                if _qr_badge and _qr_badge.get('pdf_ready'):
                    _qr_name = str(_qr_badge.get('pdf_name') or 'Quick-Reference.pdf')
                    companion_pdfs.append({
                        'file_name': f"📐 {_qr_name}",
                        'size': int(_qr_badge.get('pdf_size') or 0),
                        'pdf_url': f"/mylibrary/api/illustrations/pdf/{_qr_badge['source_book_id']}/?inline=1",
                    })
        except Exception:
            pass

        dir_path_val = info.get('dir_path') or target_path
        bm_state = get_audiobook_bookmark(item.id, title=item.title or '', file_path=dir_path_val)
        wkey = compute_audiobook_webdav_key(title=item.title or '', file_path=dir_path_val, item_id=item.id)
        from .opds import (
            _strip_audiobook_desc_header,
            derive_audiobook_tags,
            get_all_audiobook_custom_tags_map,
            get_interesting_item_ids,
            lookup_counterpart_for_item,
        )
        cid_str = str(item.id)
        is_interesting = cid_str in set(get_interesting_item_ids())
        custom_tags = get_all_audiobook_custom_tags_map().get(cid_str, [])
        tags_list = derive_audiobook_tags(
            item.title or info.get('title') or '',
            item.description or info.get('description') or '',
            item.publisher or info.get('publisher') or '',
            custom_tags,
        )
        counterpart_book = lookup_counterpart_for_item(item, is_audiobook_override=True)
        bm_sync_info = None
        try:
            from .bookmark_sync import get_pair_sync_status
            bm_sync_info = get_pair_sync_status(cid_str, include_history=False)
        except Exception:
            bm_sync_info = None
        return Response({
            'ok': True,
            'item_id': cid_str,
            'webdav_key': wkey,
            'title': item.title or info.get('title') or '',
            'authors': item.authors or info.get('authors') or '',
            'publisher': item.publisher or info.get('publisher') or '',
            'asin': item.asin or info.get('asin') or '',
            'cover_url': f"/mylibrary/opds/cover/{item.id}.jpg",
            'dir_path': dir_path_val,
            'is_interesting': is_interesting,
            'tags': tags_list,
            'counterpart_book': counterpart_book,
            'bookmark_sync': bm_sync_info,
            'description_snippet': _strip_audiobook_desc_header(item.description or info.get('description') or '')[:600],
            'pub_year': item.pub_date.year if item.pub_date else info.get('pub_year'),
            'total_size': info.get('total_size') or 0,
            'total_duration_sec': info.get('total_duration_sec') or 0.0,
            'formatted_duration': info.get('formatted_duration') or '0:00',
            'chapters_count': len(chapters),
            'chapters': chapters,
            'companion_pdfs': companion_pdfs,
            'bookmark_state': bm_state,
            'scene_illustrations': _safe_audio_scene_timeline(item, chapters, info.get('total_duration_sec') or 0.0),
        })

    def post(self, request):
        from .opds import (
            delete_audiobook_bookmark_pin,
            invalidate_audiobook_catalog_cache,
            save_audiobook_position,
            set_audiobook_custom_tag,
            set_book_interesting,
            sync_nas_audiobooks_to_bookdb,
        )
        body = request.data or {}
        action = str(body.get('action') or 'save_position').strip().lower()

        if action == 'sync_audiobooks':
            force = bool(body.get('force_refresh', False))
            res = sync_nas_audiobooks_to_bookdb(force_refresh=force)
            _MAIN_DASHBOARD_CACHE['expires_at'] = 0.0
            invalidate_audiobook_catalog_cache()
            return Response(res)

        if action == 'put_webdav_bookmark':
            import json as _json
            import re as _re
            from .opds import _get_audiobook_webdav_dir, _merge_linked_ebook_dicts
            dav_dir = _get_audiobook_webdav_dir()
            if not dav_dir:
                return Response({'ok': False, 'error': 'WebDAV audiobooks directory not mounted'}, status=500)
            raw_key = str(body.get('book_key') or '').strip()
            bm_obj = body.get('bookmark')
            if not raw_key or not isinstance(bm_obj, dict):
                return Response({'ok': False, 'error': 'book_key and bookmark object are required'}, status=400)
            safe_key = _re.sub(r'[^a-zA-Z0-9._-]+', '_', raw_key).strip('_') or 'book'
            try:
                dav_dir.mkdir(parents=True, exist_ok=True)
                dest = dav_dir / f'{safe_key}.json'
                if dest.exists():
                    try:
                        old_obj = _json.loads(dest.read_text(encoding='utf-8-sig'))
                        if isinstance(old_obj, dict):
                            merged_lk = _merge_linked_ebook_dicts(old_obj.get('linked_ebook'), bm_obj.get('linked_ebook'))
                            if merged_lk:
                                bm_obj = dict(bm_obj)
                                bm_obj['linked_ebook'] = merged_lk
                    except Exception:
                        pass
                tmp = dav_dir / f'.{safe_key}.json.tmp'
                tmp.write_text(_json.dumps(bm_obj, indent=2, ensure_ascii=False), encoding='utf-8')
                tmp.replace(dest)
                return Response({'ok': True, 'book_key': safe_key})
            except Exception as exc:
                return Response({'ok': False, 'error': str(exc)}, status=500)

        item_id = str(body.get('item_id') or '').strip()
        if not item_id:
            return Response({'ok': False, 'error': 'item_id is required'}, status=400)

        if action == 'toggle_interesting':
            raw_state = body.get('is_interesting')
            target_state = None if raw_state is None else (str(raw_state).lower() in ('1', 'true', 'yes'))
            res = set_book_interesting(item_id, target_state)
            invalidate_audiobook_catalog_cache()
            return Response(res, status=200 if res.get('ok') else 400)

        if action == 'add_tag':
            res = set_audiobook_custom_tag(item_id, str(body.get('tag') or ''), remove=False)
            return Response(res, status=200 if res.get('ok') else 400)

        if action == 'remove_tag':
            res = set_audiobook_custom_tag(item_id, str(body.get('tag') or ''), remove=True)
            return Response(res, status=200 if res.get('ok') else 400)

        if action == 'delete_bookmark':
            bm_id = str(body.get('bookmark_id') or '').strip()
            invalidate_audiobook_catalog_cache()
            return Response(delete_audiobook_bookmark_pin(item_id, bm_id))

        label = str(body.get('label') or '').strip()
        if action == 'add_bookmark' and not label:
            label = 'Bookmarked Position'

        res = save_audiobook_position(
            item_id=item_id,
            chapter_index=int(body.get('chapter_index') or 0),
            chapter_title=str(body.get('chapter_title') or ''),
            position_sec=float(body.get('position_sec') or 0.0),
            total_elapsed_sec=float(body.get('total_elapsed_sec') or 0.0),
            total_duration_sec=float(body.get('total_duration_sec') or 0.0),
            playback_rate=float(body.get('playback_rate') or 1.0),
            sleep_timer_minutes=int(body.get('sleep_timer_minutes') or 30),
            file_path=str(body.get('file_path') or ''),
            auto_bookmark_label=label,
        )
        return Response(res)


class AudiobookStreamView(View):
    """
    HTTP 206 Byte-Range streaming endpoint (`/mylibrary/api/audiobook/stream/?item_id=<uuid>&chapter=<idx>`)
    for M4B / MP3 / M4A / OGG / FLAC audiobook chapter files and companion PDF booklets.
    Supports instant seeking to any timestamp in HTML5 `<audio>` across desktop and mobile browsers.
    """

    def get(self, request):
        import mimetypes
        from django.http import Http404, HttpResponse, StreamingHttpResponse
        from .opds import (
            _resolve_physical_file_path,
            inspect_audiobook_directory,
            resolve_catalog_item_by_id_or_fallback,
        )

        item_id = (request.GET.get('item_id') or '').strip()
        if not item_id:
            raise Http404('item_id is required.')
        item = resolve_catalog_item_by_id_or_fallback(item_id)
        if not item:
            raise Http404('Audiobook not found.')

        f_list = list(item.files.all())
        target_path = ''
        for fl in f_list:
            fp = str(fl.file_path or '')
            if fp.startswith('/audiobooks/') or (fl.file_format or '').upper().lstrip('.') in ('M4B', 'MP3', 'M4A', 'DIR', 'OPUS', 'OGG', 'FLAC'):
                target_path = fp
                break
        if not target_path and f_list:
            target_path = str(f_list[0].file_path or '')

        info = inspect_audiobook_directory(target_path, include_cover=False)
        if not info.get('ok'):
            raise Http404('Audiobook directory not found.')

        pdf_idx_str = request.GET.get('pdf')
        if pdf_idx_str is not None and str(pdf_idx_str).isdigit():
            pdfs = info.get('companion_pdfs') or []
            p_idx = int(pdf_idx_str)
            if p_idx < 0 or p_idx >= len(pdfs):
                raise Http404('Companion PDF not found.')
            phys_file = _resolve_physical_file_path(pdfs[p_idx]['file_path'])
            content_type = 'application/pdf'
        else:
            chapters = info.get('chapters') or []
            if not chapters:
                raise Http404('No audio chapters found.')
            try:
                ch_idx = int(request.GET.get('chapter') or 0)
            except (ValueError, TypeError):
                ch_idx = 0
            if ch_idx < 0 or ch_idx >= len(chapters):
                ch_idx = 0
            ch_entry = chapters[ch_idx]
            phys_file = _resolve_physical_file_path(ch_entry['file_path'])
            ext = (phys_file.suffix.lower() if phys_file else '.m4b')
            mime_map = {
                '.m4b': 'audio/mp4',
                '.m4a': 'audio/mp4',
                '.mp4': 'audio/mp4',
                '.mp3': 'audio/mpeg',
                '.ogg': 'audio/ogg',
                '.opus': 'audio/ogg',
                '.flac': 'audio/flac',
                '.wav': 'audio/wav',
                '.aac': 'audio/aac',
            }
            content_type = mime_map.get(ext) or mimetypes.guess_type(str(phys_file))[0] or 'audio/mp4'

        if not phys_file or not phys_file.exists():
            raise Http404('Audio file not found on NAS.')

        file_size = phys_file.stat().st_size
        range_header = request.META.get('HTTP_RANGE', '').strip()

        def _file_chunk_iterator(path_obj: Path, offset: int, length: int, chunk_sz: int = 65536):
            with open(str(path_obj), 'rb') as f:
                f.seek(offset)
                rem = length
                while rem > 0:
                    data = f.read(min(chunk_sz, rem))
                    if not data:
                        break
                    rem -= len(data)
                    yield data

        if range_header and range_header.startswith('bytes='):
            try:
                range_spec = range_header.split('=', 1)[1].split(',')[0].strip()
                start_s, end_s = range_spec.split('-', 1)
                if start_s == '':
                    suffix_len = int(end_s)
                    start_b = max(0, file_size - suffix_len)
                    end_b = file_size - 1
                else:
                    start_b = int(start_s)
                    end_b = int(end_s) if end_s else (file_size - 1)
                start_b = max(0, min(start_b, file_size - 1))
                end_b = max(start_b, min(end_b, file_size - 1))
                content_len = (end_b - start_b) + 1
                resp = StreamingHttpResponse(
                    _file_chunk_iterator(phys_file, start_b, content_len),
                    status=206,
                    content_type=content_type,
                )
                resp['Content-Length'] = str(content_len)
                resp['Content-Range'] = f'bytes {start_b}-{end_b}/{file_size}'
                resp['Accept-Ranges'] = 'bytes'
                resp['Cache-Control'] = 'no-cache'
                return resp
            except Exception:
                pass

        resp = StreamingHttpResponse(
            _file_chunk_iterator(phys_file, 0, file_size),
            status=200,
            content_type=content_type,
        )
        resp['Content-Length'] = str(file_size)
        resp['Accept-Ranges'] = 'bytes'
        return resp


class StoreAvailabilityAPIView(APIView):
    """
    REST API endpoint (`/mylibrary/api/store-availability/`) for Amazon Kindle+, Kindle+ w/ Audiobook,
    and Audible Purchasability checking and background worker control:
      - `GET`: returns `get_worker_status_snapshot()` (counts, worker status, current book/tier, cooldown).
      - `POST`:
          * `action: "status"` -> returns `get_worker_status_snapshot()`
          * `action: "control"` -> toggles `enabled` (`true`/`false`), adjusts `delay_min_sec`/`delay_max_sec`, or `clear_cooldown`
          * `action: "check_item"` (`item_id`) -> checks 1 book on demand and returns `availability` + `counts`
          * `action: "check_batch"` (`item_ids`) -> checks up to 24 books on the current page politely
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .store_availability import get_worker_status_snapshot
        return Response(get_worker_status_snapshot(auto_ensure=True))

    def post(self, request):
        import time as _t
        import requests as _reqs
        from .opds import resolve_catalog_item_by_id_or_fallback
        from .store_availability import (
            check_and_save_item_store_availability,
            get_store_availability_counts,
            get_worker_status_snapshot,
            set_worker_control,
        )

        action = str(request.data.get('action') or 'status').strip().lower()
        if action == 'status':
            return Response(get_worker_status_snapshot(auto_ensure=True))

        if action == 'control':
            en = request.data.get('enabled')
            if isinstance(en, str):
                en = en.strip().lower() in ('1', 'true', 'yes', 'on')
            d_min = request.data.get('delay_min_sec')
            d_max = request.data.get('delay_max_sec')
            clr = bool(request.data.get('clear_cooldown'))
            snap = set_worker_control(
                enabled=en if isinstance(en, bool) else None,
                delay_min_sec=float(d_min) if d_min is not None else None,
                delay_max_sec=float(d_max) if d_max is not None else None,
                clear_cooldown=clr,
            )
            return Response(snap)

        if action == 'check_item':
            item_id = str(request.data.get('item_id') or '').strip()
            if not item_id:
                return Response({'ok': False, 'error': 'item_id is required'}, status=400)
            item = resolve_catalog_item_by_id_or_fallback(item_id)
            if not item:
                return Response({'ok': False, 'error': f'CatalogItem not found: {item_id}'}, status=404)
            res = check_and_save_item_store_availability(item, check_amazon=True, force_even_if_owned=False)
            res['counts'] = get_store_availability_counts(force_refresh=True)
            return Response(res)

        if action == 'check_batch':
            raw_ids = request.data.get('item_ids') or []
            if not isinstance(raw_ids, list) or not raw_ids:
                return Response({'ok': False, 'error': 'item_ids list is required'}, status=400)
            sess = _reqs.Session()
            results = {}
            throttled_any = False
            clean_ids = [str(x).strip() for x in raw_ids if str(x).strip()][:24]
            for idx, cid in enumerate(clean_ids):
                item = resolve_catalog_item_by_id_or_fallback(cid)
                if not item:
                    continue
                r_one = check_and_save_item_store_availability(
                    item,
                    check_amazon=(not throttled_any),
                    session=sess,
                    force_even_if_owned=False,
                )
                if r_one.get('throttled'):
                    throttled_any = True
                if r_one.get('availability'):
                    results[str(item.id)] = r_one['availability']
                if idx + 1 < len(clean_ids) and not r_one.get('skipped'):
                    _t.sleep(1.2)
            return Response({
                'ok': True,
                'throttled': throttled_any,
                'results': results,
                'counts': get_store_availability_counts(force_refresh=True),
            })

        return Response({'ok': False, 'error': f'Unsupported action: {action}'}, status=400)


class BookmarkSyncAPIView(APIView):
    """
    REST API (`/mylibrary/api/bookmark-sync/`) for bidirectional Audio <-> Ebook
    bookmark sync with revertible history:
      - `GET ?item_id=<uuid>&include_history=1`: returns pair status, `moon_is_ahead`, & history.
      - `POST {action: "sync", item_id, mode: "furthest"|"audio"|"ebook", source_device}`
      - `POST {action: "revert", history_id, source_device}`
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .bookmark_sync import get_pair_sync_status, search_ebooks_for_linking
        item_id = str(request.GET.get('item_id') or '').strip()
        if not item_id:
            return Response({'ok': False, 'error': 'item_id is required'}, status=400)
        if 'search_ebooks' in request.GET:
            q = str(request.GET.get('search_ebooks') or '').strip()
            return Response(search_ebooks_for_linking(item_id, query=q))
        inc_hist = str(request.GET.get('include_history') or '1').strip().lower() not in ('0', 'false', 'no')
        return Response(get_pair_sync_status(item_id, include_history=inc_hist))

    def post(self, request):
        from .bookmark_sync import (
            auto_detect_audiobook_ebook_link,
            delete_audiobook_ebook_link,
            execute_bookmark_sync,
            revert_bookmark_sync,
            set_audiobook_ebook_link,
            verify_audio_bookmark_snippet,
        )
        body = request.data or {}
        action = str(body.get('action') or 'sync').strip().lower()
        source_device = str(body.get('source_device') or 'web').strip().lower() or 'web'

        if action == 'revert':
            hist_id = body.get('history_id')
            res = revert_bookmark_sync(hist_id, source_device=source_device)
            return Response(res, status=200 if res.get('ok') else 400)

        item_id = str(body.get('item_id') or '').strip()
        if not item_id:
            return Response({'ok': False, 'error': 'item_id is required'}, status=400)

        if action == 'set_link':
            res = set_audiobook_ebook_link(
                audio_item_id=item_id,
                book_item_id=str(body.get('book_item_id') or '').strip(),
                epub_file_id=str(body.get('epub_file_id') or '').strip(),
                epub_file_name=str(body.get('epub_file_name') or '').strip(),
                moon_po_file=str(body.get('moon_po_file') or '').strip(),
            )
            return Response(res, status=200 if res.get('ok') else 400)

        if action in ('delete_link', 'unlink'):
            res = delete_audiobook_ebook_link(audio_item_id=item_id)
            return Response(res, status=200 if res.get('ok') else 400)

        if action in ('auto_link', 'auto_detect_link'):
            res = auto_detect_audiobook_ebook_link(audio_item_id=item_id)
            return Response(res, status=200 if res.get('ok') else 400)

        if action in ('verify_snippet', 'verify_audio_snippet', 'pinpoint_audio'):
            res = verify_audio_bookmark_snippet(
                item_id=item_id,
                apply_to_ebook=bool(body.get('apply_to_ebook')),
                source_device=source_device,
            )
            return Response(res, status=200 if res.get('ok') else 400)

        mode = str(body.get('mode') or 'furthest').strip().lower()
        res = execute_bookmark_sync(item_id, mode=mode, source_device=source_device)
        return Response(res, status=200 if res.get('ok') else 400)


class ReadToMeAPIView(APIView):
    """
    REST API (`/mylibrary/api/read-to-me/`) for converting an ebook into a
    chapterized Edge Neural TTS MP3 audiobook stored in `/audiobooks/`:
      - `GET ?book_item_id=<uuid>` / `?job_id=<id>` / `?active=1`
      - `POST {action: "start", book_item_id, voice, rate}`
      - `POST {action: "cancel", job_id}`
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .read_to_me import get_read_to_me_status
        book_item_id = str(request.GET.get('book_item_id') or '').strip()
        raw_jid = str(request.GET.get('job_id') or '').strip()
        job_id = int(raw_jid) if raw_jid.isdigit() else None
        active_only = str(request.GET.get('active') or '').strip().lower() in ('1', 'true', 'yes')
        recommend_voice = str(request.GET.get('recommend_voice') or '').strip().lower() in ('1', 'true', 'yes')
        return Response(
            get_read_to_me_status(
                book_item_id=book_item_id,
                job_id=job_id,
                active_only=active_only,
                recommend_voice=recommend_voice,
            )
        )

    def post(self, request):
        from .read_to_me import (
            cancel_read_to_me_job,
            delete_read_to_me_history,
            move_read_to_me_job_to_front,
            start_read_to_me_job,
        )
        body = request.data or {}
        action = str(body.get('action') or 'start').strip().lower()
        if action == 'cancel':
            res = cancel_read_to_me_job(body.get('job_id'))
            return Response(res, status=200 if res.get('ok') else 400)
        if action in ('move_top', 'prioritize', 'move_front'):
            res = move_read_to_me_job_to_front(body.get('job_id'))
            return Response(res, status=200 if res.get('ok') else 400)
        if action in ('delete', 'remove_history'):
            res = delete_read_to_me_history(job_id=body.get('job_id'), scope='single')
            return Response(res, status=200 if res.get('ok') else 400)
        if action in ('clear_failed', 'clear_cancelled', 'clean_history'):
            res = delete_read_to_me_history(scope='failed_cancelled')
            return Response(res, status=200 if res.get('ok') else 400)
        if action in ('clear_history', 'clear_all_history'):
            res = delete_read_to_me_history(scope='all_history')
            return Response(res, status=200 if res.get('ok') else 400)
        book_item_id = str(body.get('book_item_id') or body.get('item_id') or '').strip()
        voice = str(body.get('voice') or 'auto').strip()
        rate = str(body.get('rate') or '+0%').strip()
        res = start_read_to_me_job(book_item_id, voice=voice, rate=rate)
        return Response(res, status=200 if res.get('ok') else 400)


class ArchiveReadToMeAPIView(APIView):
    """
    Explicit Option A user action (`POST /mylibrary/api/read-to-me/archive/`):
    transfers any listening progress to the matching real commercial audiobook,
    moves the `[Read-to-Me]` folder to `/audiobooks/_archived_read_to_me/`, and
    removes its duplicate catalog entry.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        from .read_to_me import archive_read_to_me_audiobook
        body = request.data or {}
        item_id = str(body.get('item_id') or '').strip()
        res = archive_read_to_me_audiobook(item_id)
        return Response(res, status=200 if res.get('ok') else 400)


class BulkCatalogActionAPIView(APIView):
    """
    Batch actions for multi-selected catalog cards (`POST /mylibrary/api/bulk-action/`):
    - `mark_interesting` / `unmark_interesting`
    - `add_tag` / `remove_tag`
    - `queue_read_to_me`
    Capped at 100 items per request.
    """
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        body = request.data or {}
        action = str(body.get('action') or '').strip().lower()
        raw_ids = body.get('item_ids') or []
        if not isinstance(raw_ids, list):
            return Response({'ok': False, 'error': 'item_ids must be a list'}, status=400)
        item_ids = []
        seen = set()
        for x in raw_ids:
            xs = str(x or '').strip()
            if xs and xs not in seen:
                seen.add(xs)
                item_ids.append(xs)
            if len(item_ids) >= 100:
                break
        if not item_ids:
            return Response({'ok': False, 'error': 'No items selected'}, status=400)

        tag = str(body.get('tag') or '').strip()[:80]
        affected = 0
        skipped = 0

        if action in ('mark_interesting', 'unmark_interesting'):
            from .opds import invalidate_audiobook_catalog_cache, set_book_interesting
            target_flag = (action == 'mark_interesting')
            for cid in item_ids:
                r = set_book_interesting(cid, target_flag)
                if r.get('ok'):
                    affected += 1
                else:
                    skipped += 1
            invalidate_audiobook_catalog_cache()
            verb = 'Marked Interesting' if target_flag else 'Removed Interesting from'
            return Response({'ok': True, 'affected': affected, 'skipped': skipped, 'message': f'{verb} {affected} item(s).'})

        if action in ('add_tag', 'remove_tag'):
            if not tag:
                return Response({'ok': False, 'error': 'Tag name is required'}, status=400)
            from .opds import set_audiobook_custom_tag
            from django.db import connection
            is_remove = (action == 'remove_tag')
            items_by_id = {str(ci.id): ci for ci in CatalogItem.objects.filter(id__in=item_ids).only('id', 'item_type')}
            for cid in item_ids:
                ci = items_by_id.get(cid)
                if not ci:
                    skipped += 1
                    continue
                if ci.item_type == 'AUDIOBOOK':
                    r = set_audiobook_custom_tag(cid, tag, remove=is_remove)
                    if r.get('ok'):
                        affected += 1
                    else:
                        skipped += 1
                else:
                    try:
                        with connection.cursor() as cur:
                            cur.execute(
                                """
                                CREATE TABLE IF NOT EXISTS catalog_item_tags (
                                    catalog_item_id VARCHAR(64) NOT NULL,
                                    tag VARCHAR(80) NOT NULL,
                                    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                                    PRIMARY KEY (catalog_item_id, tag)
                                )
                                """
                            )
                            if is_remove:
                                cur.execute(
                                    "DELETE FROM catalog_item_tags WHERE catalog_item_id = %s AND LOWER(tag) = LOWER(%s)",
                                    [cid, tag],
                                )
                            else:
                                cur.execute(
                                    "INSERT INTO catalog_item_tags (catalog_item_id, tag) VALUES (%s, %s) ON CONFLICT (catalog_item_id, tag) DO NOTHING",
                                    [cid, tag],
                                )
                        affected += 1
                    except Exception:
                        skipped += 1
            verb = f'Removed tag "{tag}" from' if is_remove else f'Added tag "{tag}" to'
            return Response({'ok': True, 'affected': affected, 'skipped': skipped, 'message': f'{verb} {affected} item(s).'})

        if action == 'queue_read_to_me':
            from .read_to_me import start_read_to_me_job
            for cid in item_ids:
                r = start_read_to_me_job(cid, voice='auto')
                if r.get('ok'):
                    affected += 1
                else:
                    skipped += 1
            return Response({'ok': True, 'affected': affected, 'skipped': skipped, 'message': f'Queued {affected} book(s) for Read-to-Me ({skipped} skipped).'})

        return Response({'ok': False, 'error': f'Unknown bulk action: {action}'}, status=400)


_HEALTH_ALERTS_CACHE: dict = {'expires_at': 0.0, 'data': None}


class HealthAlertsAPIView(APIView):
    """
    Lightweight cached (`120s`) health alerts endpoint (`GET /mylibrary/api/health-alerts/`).
    Returns an empty `alerts` list when everything is healthy so the header banner stays hidden.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        import shutil
        import time as _t
        from django.db import connection
        from django.urls import reverse
        from .app_options import is_feature_enabled

        if not is_feature_enabled('health_alerts_enabled', True):
            return Response({'ok': True, 'disabled': True, 'alerts': []})

        now_m = _t.monotonic()
        force = str(request.GET.get('refresh') or '').lower() in ('1', 'true', 'yes')
        if not force and _HEALTH_ALERTS_CACHE.get('data') is not None and now_m < float(_HEALTH_ALERTS_CACHE.get('expires_at') or 0.0):
            return Response(_HEALTH_ALERTS_CACHE['data'])

        alerts = []

        # 1. Latest PG 18 backup status
        try:
            b_data = get_backup_activity_data()
            b_sum = b_data.get('summary') if isinstance(b_data, dict) else None
            if isinstance(b_sum, dict) and b_sum.get('configured') and not b_sum.get('is_running'):
                if not b_sum.get('ok', True):
                    alerts.append({
                        'id': 'backup_fail',
                        'level': 'error',
                        'icon': 'fa-shield-halved',
                        'text': f"Backup Alert: {b_sum.get('message') or 'Latest backup needs attention'}",
                        'href': reverse('catalog:backup_activity_dashboard'),
                        'title': 'Open NAS Backup Activity Dashboard',
                    })
                else:
                    age_h = b_sum.get('age_hours')
                    if isinstance(age_h, (int, float)) and age_h > 36:
                        alerts.append({
                            'id': 'backup_stale',
                            'level': 'warn',
                            'icon': 'fa-clock',
                            'text': f"Backup Stale: last verified backup was {round(age_h)}h ago",
                            'href': reverse('catalog:backup_activity_dashboard'),
                            'title': 'Open NAS Backup Activity Dashboard',
                        })
        except Exception:
            pass

        # 2. NAS disk free space (< 10% AND < 500 GB)
        try:
            for probe_p in ('/books', '/volume1', '/'):
                if os.path.exists(probe_p):
                    usage = shutil.disk_usage(probe_p)
                    pct_free = (usage.free / usage.total) * 100.0 if usage.total else 100.0
                    gb_free = usage.free / (1024 ** 3)
                    if pct_free < 10.0 and gb_free < 500.0:
                        alerts.append({
                            'id': 'disk_low',
                            'level': 'error' if pct_free < 5.0 else 'warn',
                            'icon': 'fa-hard-drive',
                            'text': f"Low NAS Space: {gb_free:.0f} GB free ({pct_free:.1f}%)",
                            'href': reverse('catalog:status_dashboard'),
                            'title': 'Check NAS storage and backups',
                        })
                    break
        except Exception:
            pass

        # 3. Failed Read-to-Me jobs in last 24 hours
        try:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM catalog_read_to_me_jobs
                    WHERE status = 'failed'
                      AND updated_at >= CURRENT_TIMESTAMP - INTERVAL '24 hours'
                    """
                )
                fail_cnt = int((cur.fetchone() or [0])[0] or 0)
                if fail_cnt > 0:
                    alerts.append({
                        'id': 'rtm_failed',
                        'level': 'warn',
                        'icon': 'fa-microphone-lines-slash',
                        'text': f"Read-to-Me: {fail_cnt} failed job(s) in last 24h",
                        'href': reverse('catalog:status_dashboard') + '#read-to-me-status-panel',
                        'title': 'Open Read-to-Me Conversion Status Panel',
                    })
        except Exception:
            pass

        payload = {'ok': True, 'alerts': alerts, 'checked_at': _t.strftime('%Y-%m-%d %H:%M:%S')}
        _HEALTH_ALERTS_CACHE['data'] = payload
        _HEALTH_ALERTS_CACHE['expires_at'] = now_m + 120.0
        return Response(payload)


class OptionsDashboardView(_VxSessionDispatchMixin, TemplateView):
    """
    App Options & Feature Switches page (`/mylibrary/options/`).
    """
    template_name = 'catalog/options.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from .app_options import get_app_option_groups, get_app_options
        opts = get_app_options(force_refresh=True)
        groups = get_app_option_groups(opts)
        context['vx_unlocked'] = bool(self.request.session.get('vx_unlocked', False))
        context['app_options'] = opts
        context['app_options_json'] = json.dumps(opts)
        context['option_groups'] = groups
        context['enabled_count'] = sum(1 for v in opts.values() if v)
        context['total_count'] = len(opts)
        return context


class AppOptionsAPIView(APIView):
    """
    GET/POST `/mylibrary/api/options/` — read, update, or reset MyLibrary web feature switches.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .app_options import get_app_option_groups, get_app_options
        opts = get_app_options()
        return Response({
            'ok': True,
            'options': opts,
            'groups': get_app_option_groups(opts),
        })

    def post(self, request):
        from .app_options import get_app_option_groups, reset_app_options, set_app_options
        data = request.data if isinstance(request.data, dict) else {}
        action = str(data.get('action') or '').strip().lower()
        if action == 'reset':
            opts = reset_app_options()
        elif isinstance(data.get('updates'), dict):
            opts = set_app_options(data['updates'])
        elif data.get('key'):
            opts = set_app_options({str(data['key']): data.get('enabled', True)})
        else:
            return Response({'ok': False, 'error': 'Provide action=reset, updates={...}, or key+enabled.'}, status=400)
        return Response({
            'ok': True,
            'options': opts,
            'groups': get_app_option_groups(opts),
        })


def _safe_audio_scene_timeline(audio_item, chapters, total_dur):
    try:
        from .illustrations import get_audio_scene_timeline
        return get_audio_scene_timeline(audio_item, chapters, total_dur)
    except Exception:
        return []


class BookIllustrationsAPIView(APIView):
    """
    REST API (`/mylibrary/api/illustrations/`) for AI Scene Illustrations & Reversible Illustrated EPUB:
      - `GET ?item_id=<uuid>`: status, style options, visual bible, scene list & EPUB download URL.
      - `POST`: `generate`, `regenerate_scene`, `cancel`, `delete`.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .illustrations import get_book_illustrations_status
        item_id = str(request.GET.get('item_id') or '').strip()
        if not item_id:
            return Response({'ok': False, 'error': 'item_id is required'}, status=400)
        return Response(get_book_illustrations_status(item_id))

    def post(self, request):
        from .illustrations import (
            cancel_illustration_job,
            delete_book_illustrations,
            delete_single_scene,
            regenerate_single_scene,
            start_illustration_job,
        )
        body = request.data if isinstance(request.data, dict) else {}
        action = str(body.get('action') or 'generate').strip().lower()
        item_id = str(body.get('item_id') or '').strip()
        if not item_id:
            return Response({'ok': False, 'error': 'item_id is required'}, status=400)
        if action == 'generate':
            raw_hint = body.get('use_cover_hint', True)
            use_hint = raw_hint if isinstance(raw_hint, bool) else str(raw_hint).strip().lower() not in ('0', 'false', 'no')
            res = start_illustration_job(
                item_id=item_id,
                scene_count=int(body.get('scene_count') or 10),
                style_key=str(body.get('style_key') or 'painterly'),
                use_cover_hint=use_hint,
            )
            return Response(res, status=200 if res.get('ok') else 400)
        if action == 'regenerate_scene':
            raw_hint = body.get('use_cover_hint')
            use_hint = None if raw_hint is None else (raw_hint if isinstance(raw_hint, bool) else str(raw_hint).strip().lower() not in ('0', 'false', 'no'))
            res = regenerate_single_scene(
                item_id=item_id,
                scene_id=str(body.get('scene_id') or '').strip(),
                custom_prompt=str(body.get('custom_prompt') or '').strip(),
                use_cover_hint=use_hint,
                new_caption=str(body.get('new_caption') or '').strip(),
                raw_prompt_override=bool(body.get('raw_prompt_override', False)),
            )
            return Response(res, status=200 if res.get('ok') else 400)
        if action in ('delete_scene', 'remove_scene'):
            res = delete_single_scene(
                item_id=item_id,
                scene_id=str(body.get('scene_id') or '').strip(),
            )
            return Response(res, status=200 if res.get('ok') else 400)
        if action == 'cancel':
            res = cancel_illustration_job(item_id)
            return Response(res, status=200 if res.get('ok') else 400)
        if action in ('delete', 'revert'):
            res = delete_book_illustrations(item_id)
            return Response(res, status=200 if res.get('ok') else 400)
        return Response({'ok': False, 'error': f'Unknown action: {action}'}, status=400)


class BookIllustrationImageView(View):
    def get(self, request, item_id, filename):
        import re as _re
        from django.http import FileResponse, Http404
        from .illustrations import get_book_illus_dir

        safe_name = os.path.basename(str(filename or ''))
        if not _re.match(r'^scene_\d{2}\.jpg$', safe_name):
            raise Http404('Invalid scene filename')
        img_path = get_book_illus_dir(str(item_id), create=False) / safe_name
        if not img_path.exists():
            raise Http404('Illustration not found')
        resp = FileResponse(open(img_path, 'rb'), content_type='image/jpeg')
        resp['Cache-Control'] = 'public, max-age=3600'
        return resp


class BookIllustrationEpubDownloadView(View):
    def get(self, request, item_id):
        import urllib.parse
        from django.http import FileResponse, Http404
        from .illustrations import _load_scenes_doc, _safe_epub_filename, get_book_illus_dir

        ep_path = get_book_illus_dir(str(item_id), create=False) / 'illustrated.epub'
        if not ep_path.exists():
            raise Http404('Illustrated EPUB not generated yet')
        doc = _load_scenes_doc(str(item_id))
        dl_name = str(doc.get('illustrated_epub_name') or _safe_epub_filename('Book'))
        resp = FileResponse(open(ep_path, 'rb'), content_type='application/epub+zip')
        enc = urllib.parse.quote(dl_name)
        resp['Content-Disposition'] = f'attachment; filename="{dl_name}"; filename*=UTF-8\'\'{enc}'
        return resp


class BookIllustrationQuickRefPdfDownloadView(View):
    def get(self, request, item_id):
        import urllib.parse
        from django.http import FileResponse, Http404
        from .illustrations import _load_scenes_doc, _safe_quickref_pdf_filename, get_book_illus_dir

        pdf_path = get_book_illus_dir(str(item_id), create=False) / 'quick_reference.pdf'
        if not pdf_path.exists():
            raise Http404('Quick-Reference PDF not generated yet')
        doc = _load_scenes_doc(str(item_id))
        dl_name = str(doc.get('quickref_pdf_name') or _safe_quickref_pdf_filename('Book'))
        disp_mode = 'inline' if str(request.GET.get('inline') or '') in ('1', 'true', 'yes') else 'attachment'
        resp = FileResponse(open(pdf_path, 'rb'), content_type='application/pdf')
        enc = urllib.parse.quote(dl_name)
        resp['Content-Disposition'] = f'{disp_mode}; filename="{dl_name}"; filename*=UTF-8\'\'{enc}'
        return resp


class OpenAccessCatalogAPIView(APIView):
    """
    REST API (`/mylibrary/api/open-access/`) for searching & importing DRM-free books
    from Standard Ebooks, Project Gutenberg, Open Library / Internet Archive, and DOAB / OpenAlex:
      - `GET ?q=<query>&source=<all|standard_ebooks|gutenberg|open_library|doab_oa>`
      - `POST` (`action="import"`): downloads validated `.epub`/`.pdf` to `/books/<dest_folder>/...` and registers in BookDB.
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        from .app_options import is_feature_enabled
        from .open_access import search_open_access_catalogs

        if not is_feature_enabled('open_access_catalog_enabled', True):
            return Response({'ok': False, 'error': 'Open-Access Catalog Discovery is disabled in Options.'}, status=403)
        q = str(request.GET.get('q') or '').strip()
        source = str(request.GET.get('source') or 'all').strip().lower()
        try:
            limit = max(4, min(20, int(request.GET.get('limit') or 10)))
        except ValueError:
            limit = 10
        return Response(search_open_access_catalogs(query=q, source=source, limit_per_source=limit))

    def post(self, request):
        from .app_options import is_feature_enabled
        from .open_access import BrowserVerificationRequiredError, import_open_access_book

        if not is_feature_enabled('open_access_catalog_enabled', True):
            return Response({'ok': False, 'error': 'Open-Access Catalog Discovery is disabled in Options.'}, status=403)
        uploaded_file = request.FILES.get('file')
        uploaded_bytes = None
        if uploaded_file is not None:
            uploaded_bytes = uploaded_file.read()
            raw_meta = request.data.get('metadata')
            body = {}
            if isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    body = json.loads(raw_meta) or {}
                except Exception:
                    body = {}
            elif isinstance(raw_meta, dict):
                body = dict(raw_meta)
            for k in ('title', 'authors', 'publisher', 'isbn', 'description', 'cover_url', 'pub_year', 'dest_folder', 'auto_enrich', 'source_label'):
                if k in request.data and k not in body:
                    body[k] = request.data.get(k)
        else:
            body = request.data if isinstance(request.data, dict) else {}
        try:
            res = import_open_access_book(body, uploaded_bytes=uploaded_bytes)
            return Response(res, status=200 if res.get('ok') else 400)
        except BrowserVerificationRequiredError as exc:
            return Response(
                {
                    'ok': False,
                    'requires_browser_download': True,
                    'error': str(exc)[:300],
                },
                status=400,
            )
        except Exception as exc:
            return Response({'ok': False, 'error': str(exc)[:300]}, status=400)


class VideoPlayerAPIView(APIView):
    """
    REST API endpoint (`/mylibrary/api/video/`) for the Web Video Player & standalone
    `MyLibrary Video` Android app:
      - `GET ?app_update=1` / `GET ?app_apk=1`: OTA self-updater for `MyLibraryVideo.apk`
      - `GET ?webdav_bookmarks=1[&video_key=...]`: Direct HTTP <-> WebDAV JSON bookmark mirror (`Apps/Videos/*.json`)
      - `GET ?shelves=1`: Video shelves, tag/author/publisher counts
      - `GET` / `GET ?list=1&q=...&sort=...`: Searchable paginated video courses & standalone videos
      - `GET ?item_id=<uuid>`: Full course manifest (sections, ordered lessons with stream URLs,
        companion PDFs, resume state, completed lessons, and named timestamp bookmarks + notes)
      - `POST`:
          * `action: "save_position"` — saves current lesson, timestamp, playback rate, optional auto-complete
          * `action: "add_bookmark"` — adds a named timestamp bookmark + optional note
          * `action: "update_bookmark"` — edits label/note on an existing bookmark pin
          * `action: "delete_bookmark"` — deletes a saved bookmark pin by id
          * `action: "toggle_lesson_completed"` — marks/unmarks a lesson completed
          * `action: "put_webdav_bookmark"` — mirrors Android WebDAV JSON bookmark state over HTTP
          * `action: "sync_videos"` — scans `/videos` (`U:\\Media\\Videos`) and registers new courses/videos
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        import json as _json
        import os as _os
        import re as _re
        from django.http import FileResponse
        from .opds import get_interesting_item_ids, resolve_catalog_item_by_id_or_fallback
        from .video_courses import (
            compute_video_webdav_key,
            derive_video_tags,
            get_all_video_custom_tags_map,
            get_video_bookmark,
            get_video_catalog_index,
            get_video_webdav_dir,
            inspect_video_item,
        )

        # 1. OTA update metadata & APK download for standalone MyLibrary Video Android app
        if request.GET.get('app_update') in ('1', 'true', 'yes'):
            dav_dir = get_video_webdav_dir()
            ver_file = (dav_dir / 'version.json') if dav_dir else None
            if not ver_file or not ver_file.exists():
                return Response({'ok': False, 'error': 'No MyLibrary Video version.json published yet'}, status=404)
            try:
                vdata = _json.loads(ver_file.read_text(encoding='utf-8-sig'))
            except Exception as exc:
                return Response({'ok': False, 'error': f'Invalid version.json: {exc}'}, status=500)
            vdata['ok'] = True
            vdata['apk_url'] = '/mylibrary/api/video/?app_apk=1'
            return Response(vdata)

        if request.GET.get('app_apk') in ('1', 'true', 'yes'):
            dav_dir = get_video_webdav_dir()
            apk_file = (dav_dir / 'MyLibraryVideo.apk') if dav_dir else None
            if not apk_file or not apk_file.exists():
                return Response({'ok': False, 'error': 'MyLibraryVideo.apk not found'}, status=404)
            resp = FileResponse(
                open(str(apk_file), 'rb'),
                content_type='application/vnd.android.package-archive',
            )
            resp['Content-Disposition'] = 'attachment; filename="MyLibraryVideo.apk"'
            resp['Content-Length'] = str(apk_file.stat().st_size)
            return resp

        # 2. Direct Server <-> WebDAV JSON bookmark mirror (`/webdav/Apps/Videos/*.json`)
        if request.GET.get('webdav_bookmarks') in ('1', 'true', 'yes'):
            dav_dir = get_video_webdav_dir()
            if not dav_dir or not dav_dir.exists():
                return Response({'ok': True, 'bookmarks': {}, 'count': 0})
            only_key = _re.sub(r'[^a-zA-Z0-9._-]+', '_', str(request.GET.get('video_key') or '').strip()).strip('_')
            if only_key:
                fp = dav_dir / f'{only_key}.json'
                if not fp.exists():
                    return Response({'ok': True, 'video_key': only_key, 'bookmark': None})
                try:
                    obj = _json.loads(fp.read_text(encoding='utf-8-sig'))
                    return Response({'ok': True, 'video_key': only_key, 'bookmark': obj if isinstance(obj, dict) else None})
                except Exception:
                    return Response({'ok': True, 'video_key': only_key, 'bookmark': None})

            bm_map = {}
            try:
                for entry in _os.scandir(dav_dir):
                    if not entry.is_file() or not entry.name.endswith('.json') or entry.name == 'version.json':
                        continue
                    k = entry.name[:-5]
                    try:
                        with open(entry.path, 'r', encoding='utf-8-sig') as fh:
                            obj = _json.load(fh)
                        if isinstance(obj, dict):
                            bm_map[k] = obj
                    except Exception:
                        continue
            except Exception:
                pass
            return Response({'ok': True, 'bookmarks': bm_map, 'count': len(bm_map)})

        item_id = (request.GET.get('item_id') or '').strip()
        if request.GET.get('shelves') in ('1', 'true', 'yes'):
            force_ref = request.GET.get('refresh') in ('1', 'true', 'yes')
            idx = get_video_catalog_index(force_refresh=force_ref)
            return Response({'ok': True, **idx['shelves']})

        # 3. Searchable paginated list of Video Courses & Videos
        if not item_id or request.GET.get('list') in ('1', 'true', 'yes'):
            q = (request.GET.get('q') or '').strip()
            sort_mode = (request.GET.get('sort') or 'recent').strip().lower()
            only_interesting = request.GET.get('interesting') in ('1', 'true', 'yes')
            only_in_progress = request.GET.get('in_progress') in ('1', 'true', 'yes')
            only_completed = request.GET.get('completed') in ('1', 'true', 'yes')
            tag_filter = (request.GET.get('tag') or '').strip()
            author_filter = (request.GET.get('author') or '').strip()
            publisher_filter = (request.GET.get('publisher') or '').strip()
            include_shelves = request.GET.get('include_shelves') in ('1', 'true', 'yes')
            force_ref = request.GET.get('refresh') in ('1', 'true', 'yes')
            try:
                page = max(1, int(request.GET.get('page') or 1))
            except ValueError:
                page = 1
            try:
                per_page = max(1, min(200, int(request.GET.get('per_page') or 60)))
            except ValueError:
                per_page = 60

            idx = get_video_catalog_index(force_refresh=force_ref)
            rows_out = list(idx['rows'])

            if only_interesting:
                rows_out = [r for r in rows_out if r.get('is_interesting')]
            if only_in_progress:
                rows_out = [r for r in rows_out if (0.0 < float(r.get('progress_pct') or 0) < 99.5) or (float(r.get('position_sec') or 0) > 5 and float(r.get('progress_pct') or 0) < 99.5)]
            if only_completed:
                rows_out = [r for r in rows_out if float(r.get('progress_pct') or 0) >= 99.5]
            if tag_filter:
                tf_low = tag_filter.lower()
                rows_out = [r for r in rows_out if any(t.lower() == tf_low for t in (r.get('tags') or []))]
            if author_filter:
                af_low = author_filter.lower()
                rows_out = [r for r in rows_out if af_low in (r.get('authors') or '').lower()]
            if publisher_filter:
                pf_low = publisher_filter.lower()
                rows_out = [r for r in rows_out if pf_low in (r.get('publisher') or '').lower()]
            if q:
                tokens = [t.lower() for t in q.split() if t.strip()]
                rows_out = [
                    r for r in rows_out
                    if all(
                        tok in f"{r.get('title', '')} {r.get('authors', '')} {r.get('publisher', '')} {r.get('isbn', '')} {' '.join(r.get('tags') or [])}".lower()
                        for tok in tokens
                    )
                ]

            if sort_mode == 'added':
                rows_out.sort(key=lambda x: (-float(x.get('added_epoch') or 0.0), x['title'].lower()))
            elif sort_mode == 'recent':
                rows_out.sort(key=lambda x: (-float(x.get('updated_epoch') or 0.0), -float(x.get('added_epoch') or 0.0), x['title'].lower()))
            elif sort_mode == 'author':
                rows_out.sort(key=lambda x: ((x.get('authors') or '').lower(), x['title'].lower()))
            elif sort_mode == 'lessons':
                rows_out.sort(key=lambda x: (-int(x.get('lessons_count') or 0), x['title'].lower()))
            else:
                rows_out.sort(key=lambda x: x['title'].lower())

            total = len(rows_out)
            start_i = (page - 1) * per_page
            page_items = rows_out[start_i : start_i + per_page]
            resp_data = {
                'ok': True,
                'total': total,
                'page': page,
                'per_page': per_page,
                'has_more': (start_i + per_page) < total,
                'items': page_items,
            }
            if include_shelves:
                resp_data['shelves'] = idx['shelves']
            return Response(resp_data)

        # 4. Single Video Course / Item detail
        item = resolve_catalog_item_by_id_or_fallback(item_id)
        if not item:
            return Response({'ok': False, 'error': f'Video item not found: {item_id}'}, status=404)

        f_list = list(item.files.all())
        target_path = ''
        for fl in f_list:
            fp = str(fl.file_path or '')
            if fl.library_name == 'Videos' or fp.startswith('/videos/') or (fl.file_format or '').upper().lstrip('.') in ('MP4', 'MKV', 'WEBM', 'M4V', 'MOV'):
                target_path = fp
                break
        if not target_path and f_list:
            target_path = str(f_list[0].file_path or '')

        info = inspect_video_item(target_path)
        if not info.get('ok'):
            return Response(info, status=404)

        cid_str = str(item.id)
        lessons = [dict(l) for l in (info.get('lessons') or [])]
        for l_obj in lessons:
            l_obj['stream_url'] = f"/mylibrary/api/video/stream/?item_id={cid_str}&lesson={l_obj['index']}"

        companion_pdfs = [dict(p) for p in (info.get('companion_pdfs') or [])]
        for idx_p, p_obj in enumerate(companion_pdfs):
            p_obj['pdf_url'] = f"/mylibrary/api/video/stream/?item_id={cid_str}&pdf={idx_p}"

        canon_path = info.get('canonical_path') or target_path
        bm_state = get_video_bookmark(cid_str, title=item.title or info.get('title') or '', file_path=canon_path, lessons_count=len(lessons))
        comp_set = {int(x) for x in (bm_state.get('completed_lessons') or [])}
        for l_obj in lessons:
            l_obj['is_completed'] = l_obj['index'] in comp_set

        wkey = compute_video_webdav_key(title=item.title or info.get('title') or '', file_path=canon_path, item_id=cid_str)
        is_interesting = cid_str in set(get_interesting_item_ids())
        custom_tags = get_all_video_custom_tags_map().get(cid_str, [])
        pub_val = item.publisher or ('Packt Publishing' if 'packt' in canon_path.lower() else '')
        tags_list = derive_video_tags(
            item.title or info.get('title') or '',
            item.description or info.get('description') or '',
            pub_val,
            custom_tags,
        )
        cover_url = f'/mylibrary/opds/cover/{cid_str}.jpg' if item.cover_thumbnail else (
            item.cover_image_url or f'/mylibrary/opds/cover/{cid_str}.jpg'
        )
        return Response({
            'ok': True,
            'item_id': cid_str,
            'webdav_key': wkey,
            'title': item.title or info.get('title') or '',
            'authors': (item.authors if item.authors and item.authors != 'Unknown Author' else info.get('authors')) or 'Unknown Author',
            'publisher': pub_val,
            'isbn': item.isbn or info.get('isbn') or '',
            'cover_url': cover_url,
            'file_path': canon_path,
            'container_kind': info.get('container_kind') or 'file',
            'is_interesting': is_interesting,
            'tags': tags_list,
            'description': (item.description or info.get('description') or '')[:1800],
            'pub_year': item.pub_date.year if item.pub_date else None,
            'total_size': info.get('total_size') or 0,
            'total_duration_sec': info.get('total_duration_sec') or 0.0,
            'formatted_duration': info.get('formatted_duration') or '',
            'sections_count': info.get('sections_count') or 1,
            'lessons_count': len(lessons),
            'lessons': lessons,
            'companion_pdfs': companion_pdfs,
            'bookmark_state': bm_state,
        })

    def post(self, request):
        import json as _json
        import re as _re
        from .opds import set_book_interesting
        from .video_courses import (
            delete_video_bookmark_pin,
            get_video_webdav_dir,
            invalidate_video_catalog_cache,
            save_video_position,
            set_video_custom_tag,
            sync_nas_videos_to_bookdb,
            toggle_video_lesson_completed,
            update_video_bookmark_pin,
        )

        body = request.data if isinstance(request.data, dict) else {}
        action = str(body.get('action') or 'save_position').strip().lower()

        if action == 'sync_videos':
            force = bool(body.get('force_refresh', False))
            res = sync_nas_videos_to_bookdb(force_refresh=force)
            _MAIN_DASHBOARD_CACHE['expires_at'] = 0.0
            return Response(res)

        if action == 'put_webdav_bookmark':
            dav_dir = get_video_webdav_dir()
            if not dav_dir:
                return Response({'ok': False, 'error': 'WebDAV videos directory not mounted'}, status=500)
            raw_key = str(body.get('video_key') or '').strip()
            bm_obj = body.get('bookmark')
            if not raw_key or not isinstance(bm_obj, dict):
                return Response({'ok': False, 'error': 'video_key and bookmark object are required'}, status=400)
            safe_key = _re.sub(r'[^a-zA-Z0-9._-]+', '_', raw_key).strip('_') or 'video'
            try:
                dav_dir.mkdir(parents=True, exist_ok=True)
                dest = dav_dir / f'{safe_key}.json'
                tmp = dav_dir / f'.{safe_key}.json.tmp'
                tmp.write_text(_json.dumps(bm_obj, indent=2, ensure_ascii=False), encoding='utf-8')
                tmp.replace(dest)
                invalidate_video_catalog_cache()
                return Response({'ok': True, 'video_key': safe_key})
            except Exception as exc:
                return Response({'ok': False, 'error': str(exc)}, status=500)

        item_id = str(body.get('item_id') or '').strip()
        if not item_id:
            return Response({'ok': False, 'error': 'item_id is required'}, status=400)

        if action == 'toggle_interesting':
            raw_state = body.get('is_interesting')
            target_state = None if raw_state is None else (str(raw_state).lower() in ('1', 'true', 'yes'))
            res = set_book_interesting(item_id, target_state)
            invalidate_video_catalog_cache()
            return Response(res, status=200 if res.get('ok') else 400)

        if action == 'add_tag':
            res = set_video_custom_tag(item_id, str(body.get('tag') or ''), remove=False)
            return Response(res, status=200 if res.get('ok') else 400)

        if action == 'remove_tag':
            res = set_video_custom_tag(item_id, str(body.get('tag') or ''), remove=True)
            return Response(res, status=200 if res.get('ok') else 400)

        if action == 'toggle_lesson_completed':
            comp_raw = body.get('completed')
            comp_bool = None if comp_raw is None else (bool(comp_raw) if isinstance(comp_raw, bool) else str(comp_raw).lower() in ('1', 'true', 'yes'))
            res = toggle_video_lesson_completed(
                item_id=item_id,
                lesson_index=int(body.get('lesson_index') or 0),
                completed=comp_bool,
                lessons_count=int(body.get('lessons_count') or 1),
                title=str(body.get('title') or ''),
                file_path=str(body.get('file_path') or ''),
            )
            return Response(res, status=200 if res.get('ok') else 400)

        if action == 'delete_bookmark':
            bm_id = str(body.get('bookmark_id') or '').strip()
            return Response(delete_video_bookmark_pin(item_id, bm_id))

        if action == 'update_bookmark':
            bm_id = str(body.get('bookmark_id') or '').strip()
            return Response(update_video_bookmark_pin(item_id, bm_id, str(body.get('label') or ''), str(body.get('note') or '')))

        label = str(body.get('label') or '').strip()
        note = str(body.get('note') or '').strip()
        if action == 'add_bookmark' and not label and not note:
            label = 'Bookmarked Moment'

        mark_done_raw = body.get('mark_lesson_completed')
        mark_done = None if mark_done_raw is None else bool(mark_done_raw)

        res = save_video_position(
            item_id=item_id,
            title=str(body.get('title') or ''),
            file_path=str(body.get('file_path') or ''),
            lesson_index=int(body.get('lesson_index') or 0),
            lesson_title=str(body.get('lesson_title') or ''),
            section_title=str(body.get('section_title') or ''),
            position_sec=float(body.get('position_sec') or 0.0),
            lesson_duration_sec=float(body.get('lesson_duration_sec') or 0.0),
            lessons_count=int(body.get('lessons_count') or 1),
            playback_rate=float(body.get('playback_rate') or 1.0),
            mark_lesson_completed=mark_done,
            bookmark_label=label,
            bookmark_note=note,
        )
        return Response(res)


class VideoStreamView(View):
    """
    HTTP 206 Byte-Range streaming endpoint (`/mylibrary/api/video/stream/?item_id=<uuid>&lesson=<idx>`)
    for video lessons (including on-demand extraction from Packt Video `.zip` archives) and companion PDFs.
    """

    def get(self, request):
        import urllib.parse
        from django.http import Http404, StreamingHttpResponse
        from .opds import resolve_catalog_item_by_id_or_fallback
        from .video_courses import materialize_video_stream_target

        item_id = (request.GET.get('item_id') or '').strip()
        if not item_id:
            raise Http404('item_id is required.')
        item = resolve_catalog_item_by_id_or_fallback(item_id)
        if not item:
            raise Http404('Video item not found.')

        f_list = list(item.files.all())
        target_path = ''
        for fl in f_list:
            fp = str(fl.file_path or '')
            if fl.library_name == 'Videos' or fp.startswith('/videos/') or (fl.file_format or '').upper().lstrip('.') in ('MP4', 'MKV', 'WEBM', 'M4V', 'MOV'):
                target_path = fp
                break
        if not target_path and f_list:
            target_path = str(f_list[0].file_path or '')

        pdf_idx_str = request.GET.get('pdf')
        if pdf_idx_str is not None and str(pdf_idx_str).isdigit():
            phys_file, content_type, dl_name = materialize_video_stream_target(target_path, pdf_index=int(pdf_idx_str))
        else:
            try:
                lesson_idx = int(request.GET.get('lesson') or 0)
            except (ValueError, TypeError):
                lesson_idx = 0
            phys_file, content_type, dl_name = materialize_video_stream_target(target_path, lesson_index=lesson_idx)

        if not phys_file or not phys_file.exists():
            raise Http404('Video lesson or companion PDF not found on NAS.')

        file_size = phys_file.stat().st_size
        range_header = request.META.get('HTTP_RANGE', '').strip()

        def _file_chunk_iterator(path_obj: Path, offset: int, length: int, chunk_sz: int = 131072):
            with open(str(path_obj), 'rb') as fh:
                fh.seek(offset)
                rem = length
                while rem > 0:
                    data = fh.read(min(chunk_sz, rem))
                    if not data:
                        break
                    rem -= len(data)
                    yield data

        if range_header and range_header.startswith('bytes='):
            try:
                range_spec = range_header.split('=', 1)[1].split(',')[0].strip()
                start_s, end_s = range_spec.split('-', 1)
                if start_s == '':
                    suffix_len = int(end_s)
                    start_b = max(0, file_size - suffix_len)
                    end_b = file_size - 1
                else:
                    start_b = int(start_s)
                    end_b = int(end_s) if end_s else (file_size - 1)
                start_b = max(0, min(start_b, file_size - 1))
                end_b = max(start_b, min(end_b, file_size - 1))
                content_len = (end_b - start_b) + 1
                resp = StreamingHttpResponse(
                    _file_chunk_iterator(phys_file, start_b, content_len),
                    status=206,
                    content_type=content_type,
                )
                resp['Content-Length'] = str(content_len)
                resp['Content-Range'] = f'bytes {start_b}-{end_b}/{file_size}'
                resp['Accept-Ranges'] = 'bytes'
                resp['Cache-Control'] = 'no-cache'
                return resp
            except Exception:
                pass

        resp = StreamingHttpResponse(
            _file_chunk_iterator(phys_file, 0, file_size),
            status=200,
            content_type=content_type,
        )
        resp['Content-Length'] = str(file_size)
        resp['Accept-Ranges'] = 'bytes'
        enc_name = urllib.parse.quote(dl_name or phys_file.name)
        disp = 'attachment' if request.GET.get('download') in ('1', 'true', 'yes') else 'inline'
        resp['Content-Disposition'] = f'{disp}; filename="{dl_name or phys_file.name}"; filename*=UTF-8\'\'{enc_name}'
        return resp


class MusicJukeboxView(_VxSessionDispatchMixin, TemplateView):
    """
    Standalone On-Demand MP3 / Music Web Jukebox (`/mylibrary/music/`).
    Isolated from BookDB so tens of thousands of songs never pollute book/author search or bookmarks.
    """
    template_name = 'catalog/music.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from .mp3_music import get_music_catalog_index

        idx = get_music_catalog_index(force_refresh=False)
        context['music_summary'] = idx.get('summary') or {}
        return context


class MusicPlayerAPIView(APIView):
    """
    REST API endpoint (`/mylibrary/api/music/`) for the Web Music Jukebox & standalone
    `MyLibrary Music` Android app (`com.mylibrary.music`):
      - `GET ?app_update=1` / `GET ?app_apk=1`: OTA self-updater for `MyLibraryMusic.apk`
      - `GET ?summary=1`: Counts & top genres
      - `GET ?album_id=<id>&album_detail=1`: Full album object + ordered tracks list
      - `GET ?mode=tracks|albums|artists&q=...&artist=...&genre=...&album_id=...&sort=...&page=1&per_page=80`
      - `POST`:
          * `action: "refresh"` — force rescan `/mp3s` & `/music`
          * `action: "move_to_audiobooks"` — move/unpack an album folder or `.zip` into `/audiobooks`
    """
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        import json as _json
        import random as _random
        from django.http import FileResponse
        from .mp3_music import get_music_catalog_index, get_music_webdav_dir

        if request.GET.get('app_update') in ('1', 'true', 'yes'):
            dav_dir = get_music_webdav_dir()
            ver_file = (dav_dir / 'version.json') if dav_dir else None
            if not ver_file or not ver_file.exists():
                return Response({'ok': False, 'error': 'No MyLibrary Music version.json published yet'}, status=404)
            try:
                vdata = _json.loads(ver_file.read_text(encoding='utf-8-sig'))
            except Exception as exc:
                return Response({'ok': False, 'error': f'Invalid version.json: {exc}'}, status=500)
            vdata['ok'] = True
            vdata['apk_url'] = '/mylibrary/api/music/?app_apk=1'
            return Response(vdata)

        if request.GET.get('app_apk') in ('1', 'true', 'yes'):
            dav_dir = get_music_webdav_dir()
            apk_file = (dav_dir / 'MyLibraryMusic.apk') if dav_dir else None
            if not apk_file or not apk_file.exists():
                return Response({'ok': False, 'error': 'MyLibraryMusic.apk not found'}, status=404)
            resp = FileResponse(
                open(str(apk_file), 'rb'),
                content_type='application/vnd.android.package-archive',
            )
            resp['Content-Disposition'] = 'attachment; filename="MyLibraryMusic.apk"'
            resp['Content-Length'] = str(apk_file.stat().st_size)
            return resp

        force_ref = request.GET.get('refresh') in ('1', 'true', 'yes')
        idx = get_music_catalog_index(force_refresh=force_ref)
        summary = dict(idx.get('summary') or {})
        if idx.get('building'):
            summary['building'] = True

        if request.GET.get('summary') in ('1', 'true', 'yes'):
            return Response({'ok': True, 'summary': summary})

        album_id = (request.GET.get('album_id') or '').strip()
        mode = (request.GET.get('mode') or '').strip().lower()
        if album_id and (request.GET.get('album_detail') in ('1', 'true', 'yes') or not mode):
            alb = (idx.get('album_by_id') or {}).get(album_id)
            if not alb:
                return Response({'ok': False, 'error': f'Album not found: {album_id}'}, status=404)
            tr_map = idx.get('track_by_id') or {}
            alb_tracks = [tr_map[tid] for tid in (alb.get('track_ids') or []) if tid in tr_map]
            return Response({
                'ok': True,
                'album': alb,
                'tracks': alb_tracks,
                'total': len(alb_tracks),
            })

        mode = mode or 'tracks'
        q = (request.GET.get('q') or '').strip()
        artist_filter = (request.GET.get('artist') or '').strip()
        genre_filter = (request.GET.get('genre') or '').strip()
        container_filter = (request.GET.get('container') or '').strip().lower()
        sort_mode = (request.GET.get('sort') or '').strip().lower()

        try:
            page = max(1, int(request.GET.get('page') or 1))
        except ValueError:
            page = 1
        try:
            per_page = max(1, min(500, int(request.GET.get('per_page') or 80)))
        except ValueError:
            per_page = 80

        tokens = [t.lower() for t in q.split() if t.strip()]

        if mode == 'artists':
            rows = list(idx.get('artists') or [])
            if tokens:
                rows = [r for r in rows if all(tok in r['name'].lower() for tok in tokens)]
            if sort_mode == 'name':
                rows.sort(key=lambda r: r['name'].lower())
            elif sort_mode == 'albums':
                rows.sort(key=lambda r: (-r['albums_count'], -r['tracks_count'], r['name'].lower()))
            total = len(rows)
            start_i = (page - 1) * per_page
            return Response({
                'ok': True,
                'mode': 'artists',
                'total': total,
                'page': page,
                'per_page': per_page,
                'has_more': (start_i + per_page) < total,
                'items': rows[start_i : start_i + per_page],
                'summary': summary if page == 1 else None,
            })

        if mode == 'albums':
            rows = list(idx.get('albums') or [])
            if container_filter in ('zip', 'folder', 'singles'):
                rows = [r for r in rows if r.get('container_kind') == container_filter]
            if artist_filter:
                af_l = artist_filter.lower()
                rows = [r for r in rows if af_l in (r.get('artist') or '').lower()]
            if genre_filter:
                gf_l = genre_filter.lower()
                rows = [r for r in rows if gf_l in (r.get('genre') or '').lower()]
            if tokens:
                rows = [
                    r for r in rows
                    if all(
                        tok in f"{r.get('title', '')} {r.get('artist', '')} {r.get('genre', '')} {r.get('year', '')} {r.get('rel_path', '')}".lower()
                        for tok in tokens
                    )
                ]
            if sort_mode in ('random', 'shuffle'):
                _random.shuffle(rows)
            elif sort_mode == 'artist':
                rows.sort(key=lambda r: (0 if r.get('container_kind') == 'singles' else 1, (r.get('artist') or '').lower(), (r.get('title') or '').lower()))
            elif sort_mode == 'recent':
                rows.sort(key=lambda r: (-float(r.get('mtime') or 0.0), (r.get('title') or '').lower()))
            elif sort_mode == 'tracks':
                rows.sort(key=lambda r: (-int(r.get('tracks_count') or 0), (r.get('title') or '').lower()))
            elif sort_mode == 'year':
                rows.sort(key=lambda r: (0 if r.get('year') else 1, -(int(r['year']) if str(r.get('year') or '').isdigit() else 0), (r.get('title') or '').lower()))
            else:
                rows.sort(key=lambda r: (0 if r.get('container_kind') == 'singles' else 1, (r.get('title') or '').lower()))

            total = len(rows)
            start_i = (page - 1) * per_page
            return Response({
                'ok': True,
                'mode': 'albums',
                'total': total,
                'page': page,
                'per_page': per_page,
                'has_more': (start_i + per_page) < total,
                'items': rows[start_i : start_i + per_page],
                'summary': summary if page == 1 else None,
            })

        # Default: mode == 'tracks'
        rows = list(idx.get('tracks') or [])
        if album_id:
            rows = [r for r in rows if r.get('album_id') == album_id]
        if container_filter in ('zip', 'folder', 'file'):
            rows = [r for r in rows if r.get('container_kind') == container_filter]
        if artist_filter:
            af_l = artist_filter.lower()
            rows = [r for r in rows if af_l == (r.get('artist') or '').lower() or af_l in (r.get('artist') or '').lower()]
        if genre_filter:
            gf_l = genre_filter.lower()
            rows = [r for r in rows if gf_l == (r.get('genre') or '').lower() or gf_l in (r.get('genre') or '').lower()]
        if tokens:
            rows = [
                r for r in rows
                if all(
                    tok in f"{r.get('title', '')} {r.get('artist', '')} {r.get('album', '')} {r.get('genre', '')} {r.get('year', '')}".lower()
                    for tok in tokens
                )
            ]

        if sort_mode in ('random', 'shuffle'):
            _random.shuffle(rows)
        elif sort_mode == 'title':
            rows.sort(key=lambda r: ((r.get('title') or '').lower(), (r.get('artist') or '').lower()))
        elif sort_mode == 'album':
            rows.sort(key=lambda r: ((r.get('album') or '').lower(), int(r.get('track_num') or 0), (r.get('title') or '').lower()))
        elif sort_mode == 'recent':
            rows.sort(key=lambda r: (-float(r.get('mtime') or 0.0), (r.get('artist') or '').lower(), (r.get('title') or '').lower()))
        elif sort_mode == 'year':
            rows.sort(key=lambda r: (0 if r.get('year') else 1, -(int(r['year']) if str(r.get('year') or '').isdigit() else 0), (r.get('artist') or '').lower(), (r.get('title') or '').lower()))
        else:
            # Default: Artist -> Album -> Track# -> Title
            rows.sort(key=lambda r: ((r.get('artist') or '').lower(), (r.get('album') or '').lower(), int(r.get('track_num') or 0), (r.get('title') or '').lower()))

        total = len(rows)
        start_i = (page - 1) * per_page
        return Response({
            'ok': True,
            'mode': 'tracks',
            'total': total,
            'page': page,
            'per_page': per_page,
            'has_more': (start_i + per_page) < total,
            'items': rows[start_i : start_i + per_page],
            'summary': summary if page == 1 else None,
        })

    def post(self, request):
        from .mp3_music import get_music_catalog_index, promote_music_album_to_audiobooks

        body = request.data if isinstance(request.data, dict) else {}
        action = str(body.get('action') or '').strip().lower()

        if action in ('refresh', 'sync', 'rescan'):
            idx = get_music_catalog_index(force_refresh=True)
            return Response({'ok': True, 'summary': idx.get('summary') or {}})

        if action == 'move_to_audiobooks':
            album_id = str(body.get('album_id') or '').strip()
            if not album_id:
                return Response({'ok': False, 'error': 'album_id is required'}, status=400)
            res = promote_music_album_to_audiobooks(album_id)
            return Response(res, status=200 if res.get('ok') else 400)

        return Response({'ok': False, 'error': f'Unknown action: {action}'}, status=400)


class MusicStreamView(View):
    """
    HTTP 206 Byte-Range streaming endpoint (`/mylibrary/api/music/stream/?track_id=<id>`)
    for loose MP3s, album folder tracks, and zero-setup on-demand `.zip` album tracks.
    """

    def get(self, request):
        import urllib.parse
        from django.http import Http404, StreamingHttpResponse
        from .mp3_music import materialize_music_track_stream

        track_id = (request.GET.get('track_id') or '').strip()
        if not track_id:
            raise Http404('track_id is required.')

        phys_file, content_type, dl_name = materialize_music_track_stream(track_id)
        if not phys_file or not phys_file.exists():
            raise Http404('Music track not found on NAS.')

        file_size = phys_file.stat().st_size
        range_header = request.META.get('HTTP_RANGE', '').strip()

        def _file_chunk_iterator(path_obj: Path, offset: int, length: int, chunk_sz: int = 131072):
            with open(str(path_obj), 'rb') as fh:
                fh.seek(offset)
                rem = length
                while rem > 0:
                    data = fh.read(min(chunk_sz, rem))
                    if not data:
                        break
                    rem -= len(data)
                    yield data

        if range_header and range_header.startswith('bytes='):
            try:
                range_spec = range_header.split('=', 1)[1].split(',')[0].strip()
                start_s, end_s = range_spec.split('-', 1)
                if start_s == '':
                    suffix_len = int(end_s)
                    start_b = max(0, file_size - suffix_len)
                    end_b = file_size - 1
                else:
                    start_b = int(start_s)
                    end_b = int(end_s) if end_s else (file_size - 1)
                start_b = max(0, min(start_b, file_size - 1))
                end_b = max(start_b, min(end_b, file_size - 1))
                content_len = (end_b - start_b) + 1
                resp = StreamingHttpResponse(
                    _file_chunk_iterator(phys_file, start_b, content_len),
                    status=206,
                    content_type=content_type,
                )
                resp['Content-Length'] = str(content_len)
                resp['Content-Range'] = f'bytes {start_b}-{end_b}/{file_size}'
                resp['Accept-Ranges'] = 'bytes'
                resp['Cache-Control'] = 'public, max-age=3600'
                return resp
            except Exception:
                pass

        resp = StreamingHttpResponse(
            _file_chunk_iterator(phys_file, 0, file_size),
            status=200,
            content_type=content_type,
        )
        resp['Content-Length'] = str(file_size)
        resp['Accept-Ranges'] = 'bytes'
        safe_dl = re.sub(r'[\r\n"\\]+', '_', dl_name or phys_file.name)
        enc_name = urllib.parse.quote(safe_dl)
        disp = 'attachment' if request.GET.get('download') in ('1', 'true', 'yes') else 'inline'
        resp['Content-Disposition'] = f'{disp}; filename="{safe_dl}"; filename*=UTF-8\'\'{enc_name}'
        return resp


class MusicCoverView(View):
    """
    Album & Track Cover Art endpoint (`/mylibrary/api/music/cover/?album_id=<id>` or `?track_id=<id>`).
    Extracts folder/zip cover images or embedded ID3v2 APIC artwork and caches on disk.
    """

    def get(self, request):
        from django.http import Http404, HttpResponse
        from .mp3_music import extract_music_cover_bytes

        album_id = (request.GET.get('album_id') or '').strip()
        track_id = (request.GET.get('track_id') or '').strip()
        raw = extract_music_cover_bytes(album_id=album_id, track_id=track_id)
        if not raw:
            raise Http404('No cover art available.')

        if raw[:8] == b'\x89PNG\r\n\x1a\n':
            ctype = 'image/png'
        elif raw[:4] == b'RIFF':
            ctype = 'image/webp'
        else:
            ctype = 'image/jpeg'

        resp = HttpResponse(raw, content_type=ctype)
        resp['Cache-Control'] = 'public, max-age=86400'
        return resp









