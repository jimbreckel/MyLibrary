"""
Amazon Kindle+, Kindle+ with Audiobook, and Audible Purchasability Checker
==========================================================================
Checks eligible `BOOK` catalog items (excluding items that are already Kindle+,
Kindle+ with Audiobook, or already an Audiobook / linked to an Audiobook in MyLibrary)
against:
  1. Audible 1.0 Public Catalog API (`api.audible.com/1.0/catalog/products`) for:
     - `is_audible_purchasable` (audiobook available for purchase on Audible, price, runtime, narrator, ASIN)
     - `is_kindle_plus_audio` (`KindleUnlimited` plan active on the Audible product -> Kindle+ with Included Audiobook!)
  2. Amazon Kindle Store (`www.amazon.com/s?i=digital-text`) for:
     - `is_kindle_plus` (`Free with Kindle+ membership` / `apex-kindle-program-badge` / `Kindle Unlimited`)
     - `is_kindle_plus_audio` (`Read and Listen for free`)
     - `amazon_asin` and `amazon_price`

Persists flags in PostgreSQL `catalog_book_availability` and exposes fast partial-indexed
Virtual Bookshelf queries, search keyword filters, on-demand single/page checks, and
throttled background daemon controls (`catalog_book_availability_worker`).
"""

from __future__ import annotations

import datetime
import html as _html
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests
from django.conf import settings
from django.db import connection
from django.utils import timezone

from .models import CatalogItem

_TABLES_READY = False
_SPAWN_GUARD_TS = 0.0

_AVAIL_COUNTS_CACHE: Dict[str, Any] = {
    'expires_at': 0.0,
    'data': {
        'checked_total': 0,
        'ku_only_count': 0,
        'ku_any_count': 0,
        'ku_audio_count': 0,
        'audible_purchasable_count': 0,
        'series_count': 0,
    },
}

_EXCLUSION_CACHE: Dict[str, Any] = {
    'expires_at': 0.0,
    'already_ku_ids': set(),
    'already_ku_audio_ids': set(),
    'already_has_audio_ids': set(),
    'all_excluded_ids': set(),
}

_READ_ITEMS_CACHE: Dict[str, Any] = {
    'expires_at': 0.0,
    'read_ids': set(),
    'refreshing': False,
}
_EXCL_REFRESHING = False

_AUDIO_ONLY_FMTS = {'DIR', 'M4B', 'MP3', 'M4A', 'OPUS', 'OGG', 'FLAC', 'WAV', 'AAC'}


def _get_fast_sets_cache_path() -> Path:
    if Path('/books_bad').exists():
        return Path('/books_bad/.store_avail_fast_sets.json')
    return Path(settings.BASE_DIR) / '.store_avail_fast_sets.json'


def _load_fast_sets_disk_cache() -> Dict[str, Any]:
    p = _get_fast_sets_cache_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding='utf-8')) or {}
    except Exception:
        return {}


def _save_fast_sets_disk_cache(patch: Dict[str, Any]) -> None:
    p = _get_fast_sets_cache_path()
    try:
        cur = _load_fast_sets_disk_cache()
        cur.update(patch)
        cur['saved_at'] = time.time()
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps(cur), encoding='utf-8')
        tmp.replace(p)
    except Exception:
        pass

_DERIVATIVE_SPAM_WORDS = (
    'summary',
    'summaries',
    'study guide',
    'workbook',
    'cliffnotes',
    'cliffsnotes',
    'sparknotes',
    'key takeaways',
    'analysis of',
    'companion to',
    'trivia',
    'bookclub',
    'book club',
)

_STOP_WORDS = {
    'the', 'and', 'for', 'with', 'from', 'into', 'that', 'this', 'your', 'you',
    'novel', 'book', 'edition', 'unabridged', 'abridged', 'audiobook', 'volume', 'vol',
}

_DESKTOP_UAS = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0',
)


def ensure_store_availability_tables() -> None:
    global _TABLES_READY
    if _TABLES_READY:
        return
    try:
        with connection.cursor() as cur:
            # Fast read-only schema check first: avoids acquiring ACCESS EXCLUSIVE locks
            # that would block behind long-running pg_dump backups!
            cur.execute(
                """
                SELECT column_name
                  FROM information_schema.columns
                 WHERE table_schema = 'public'
                   AND table_name = 'catalog_book_availability'
                """
            )
            existing_cols = {r[0] for r in cur.fetchall()}
            cur.execute(
                """
                SELECT 1
                  FROM information_schema.tables
                 WHERE table_schema = 'public'
                   AND table_name = 'catalog_book_availability_worker'
                """
            )
            has_worker_tbl = bool(cur.fetchone())
            if (
                'series_checked' in existing_cols
                and 'is_matchmaker_deal' in existing_cols
                and 'prev_matchmaker_price' in existing_cols
                and 'matchmaker_price_dropped_at' in existing_cols
                and has_worker_tbl
            ):
                _TABLES_READY = True
                return

            cur.execute("SET lock_timeout = '3000ms'")
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS catalog_book_availability (
                        catalog_item_id UUID PRIMARY KEY REFERENCES catalog_catalogitem(id) ON DELETE CASCADE,
                        is_kindle_plus BOOLEAN NOT NULL DEFAULT FALSE,
                        is_kindle_plus_audio BOOLEAN NOT NULL DEFAULT FALSE,
                        is_audible_purchasable BOOLEAN NOT NULL DEFAULT FALSE,
                        amazon_asin VARCHAR(32) NOT NULL DEFAULT '',
                        amazon_price VARCHAR(32) NOT NULL DEFAULT '',
                        audible_asin VARCHAR(32) NOT NULL DEFAULT '',
                        audible_price VARCHAR(32) NOT NULL DEFAULT '',
                        audible_runtime_min INTEGER NOT NULL DEFAULT 0,
                        audible_narrator VARCHAR(256) NOT NULL DEFAULT '',
                        is_matchmaker_deal BOOLEAN NOT NULL DEFAULT FALSE,
                        matchmaker_price VARCHAR(32) NOT NULL DEFAULT '',
                        matchmaker_list_price VARCHAR(32) NOT NULL DEFAULT '',
                        matchmaker_savings VARCHAR(64) NOT NULL DEFAULT '',
                        series_title VARCHAR(256) NOT NULL DEFAULT '',
                        series_position VARCHAR(64) NOT NULL DEFAULT '',
                        series_total INTEGER NOT NULL DEFAULT 0,
                        series_asin VARCHAR(32) NOT NULL DEFAULT '',
                        series_checked BOOLEAN NOT NULL DEFAULT FALSE,
                        amazon_checked BOOLEAN NOT NULL DEFAULT FALSE,
                        audible_checked BOOLEAN NOT NULL DEFAULT FALSE,
                        check_status VARCHAR(32) NOT NULL DEFAULT 'OK',
                        checked_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS series_title VARCHAR(256) NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS series_position VARCHAR(64) NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS series_total INTEGER NOT NULL DEFAULT 0")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS series_asin VARCHAR(32) NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS series_checked BOOLEAN NOT NULL DEFAULT FALSE")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS is_matchmaker_deal BOOLEAN NOT NULL DEFAULT FALSE")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS matchmaker_price VARCHAR(32) NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS matchmaker_list_price VARCHAR(32) NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS matchmaker_savings VARCHAR(64) NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS prev_matchmaker_price VARCHAR(32) NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE catalog_book_availability ADD COLUMN IF NOT EXISTS matchmaker_price_dropped_at TIMESTAMPTZ")
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_book_avail_matchmaker "
                    "ON catalog_book_availability (checked_at DESC) WHERE is_matchmaker_deal = TRUE"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_book_avail_ku "
                    "ON catalog_book_availability (checked_at DESC) WHERE is_kindle_plus = TRUE"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_book_avail_ku_audio "
                    "ON catalog_book_availability (checked_at DESC) WHERE is_kindle_plus_audio = TRUE"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_book_avail_audible "
                    "ON catalog_book_availability (checked_at DESC) WHERE is_audible_purchasable = TRUE"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_book_avail_series "
                    "ON catalog_book_availability (LOWER(series_title)) WHERE series_title <> ''"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_book_avail_series_pending "
                    "ON catalog_book_availability (checked_at ASC) WHERE series_checked = FALSE"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_book_avail_amz_pending "
                    "ON catalog_book_availability (checked_at ASC) WHERE amazon_checked = FALSE"
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS catalog_book_availability_worker (
                        id INTEGER PRIMARY KEY,
                        enabled BOOLEAN NOT NULL DEFAULT TRUE,
                        delay_min_sec DOUBLE PRECISION NOT NULL DEFAULT 3.5,
                        delay_max_sec DOUBLE PRECISION NOT NULL DEFAULT 6.0,
                        worker_pid INTEGER NOT NULL DEFAULT 0,
                        worker_status VARCHAR(32) NOT NULL DEFAULT 'IDLE',
                        current_tier VARCHAR(64) NOT NULL DEFAULT '',
                        current_title TEXT NOT NULL DEFAULT '',
                        amz_cooldown_until TIMESTAMPTZ NULL,
                        checked_session BIGINT NOT NULL DEFAULT 0,
                        last_error TEXT NOT NULL DEFAULT '',
                        heartbeat_at TIMESTAMPTZ NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                cur.execute(
                    """
                    INSERT INTO catalog_book_availability_worker (id, enabled, delay_min_sec, delay_max_sec, worker_status)
                    VALUES (1, TRUE, 3.5, 6.0, 'IDLE')
                    ON CONFLICT (id) DO NOTHING
                    """
                )
                _TABLES_READY = True
            finally:
                cur.execute("SET lock_timeout = '0'")
    except Exception:
        pass


_SERIES_MEMBERS_CACHE: Dict[Tuple[str, ...], Tuple[float, List[Tuple[Any, ...]]]] = {}


def invalidate_store_availability_caches() -> None:
    _AVAIL_COUNTS_CACHE['expires_at'] = 0.0
    _SERIES_MEMBERS_CACHE.clear()


def _rebuild_read_catalog_item_ids_sync() -> Set[str]:
    from django.db import close_old_connections
    from .opds import (
        get_all_audiobook_bookmarks_map,
        get_book_audiobook_crossref_index,
        get_dynamic_amazon_shelf,
        get_dynamic_bookmarked_shelf,
    )
    close_old_connections()
    read_ids: Set[str] = set()
    try:
        bm = get_dynamic_bookmarked_shelf()
        for cid, meta in (bm.get('moon_meta_by_id') or {}).items():
            if float((meta or {}).get('pct_val') or 0.0) >= 98.5:
                read_ids.add(str(cid))
    except Exception:
        pass

    try:
        amz = get_dynamic_amazon_shelf()
        for cid, info in (amz.get('by_item_id') or {}).items():
            if float((info or {}).get('percentage_read') or 0.0) >= 98.5:
                read_ids.add(str(cid))
    except Exception:
        pass

    try:
        ab_map = get_all_audiobook_bookmarks_map()
        xref = get_book_audiobook_crossref_index(allow_blocking=False)
        a2b = xref.get('audio_to_books') or {}
        b2a = xref.get('book_to_audios') or {}
        for aid, ab_info in (ab_map or {}).items():
            if float((ab_info or {}).get('progress_pct') or 0.0) >= 95.0:
                aid_s = str(aid)
                read_ids.add(aid_s)
                for bid in (a2b.get(aid_s) or []):
                    read_ids.add(str(bid))
        for bid_s in list(read_ids):
            for aid in (b2a.get(bid_s) or []):
                read_ids.add(str(aid))
    except Exception:
        pass

    _READ_ITEMS_CACHE['read_ids'] = read_ids
    _READ_ITEMS_CACHE['expires_at'] = time.monotonic() + 60.0
    _save_fast_sets_disk_cache({'read_ids': sorted(read_ids)})
    return read_ids


def get_read_catalog_item_ids_set(force_refresh: bool = False, allow_blocking: bool = False) -> Set[str]:
    """
    Return the set of `CatalogItem` UUID strings finished across Moon+ Reader, Amazon Kindle,
    or MyLibrary Audiobooks (< 1ms from memory/disk cache, async background refresh on web workers).
    """
    now_m = time.monotonic()
    if not force_refresh and now_m < float(_READ_ITEMS_CACHE.get('expires_at') or 0.0):
        return _READ_ITEMS_CACHE['read_ids']

    if not _READ_ITEMS_CACHE['read_ids'] and not force_refresh:
        disk = _load_fast_sets_disk_cache()
        if isinstance(disk.get('read_ids'), list):
            _READ_ITEMS_CACHE['read_ids'] = set(str(x) for x in disk['read_ids'])
            age = max(0.0, time.time() - float(disk.get('saved_at') or 0.0))
            if age < 120.0:
                _READ_ITEMS_CACHE['expires_at'] = now_m + (120.0 - age)
                return _READ_ITEMS_CACHE['read_ids']

    if allow_blocking or force_refresh:
        return _rebuild_read_catalog_item_ids_sync()

    if not _READ_ITEMS_CACHE.get('refreshing'):
        _READ_ITEMS_CACHE['refreshing'] = True
        def _bg():
            try:
                _rebuild_read_catalog_item_ids_sync()
            finally:
                _READ_ITEMS_CACHE['refreshing'] = False
                try:
                    from .pg_scanner_db import close_thread_scanner_db
                    close_thread_scanner_db()
                except Exception:
                    pass
        threading.Thread(target=_bg, name='store-avail-read-set', daemon=True).start()
    return _READ_ITEMS_CACHE['read_ids']


def _parse_series_pos_bounds(raw_pos: str) -> Tuple[Optional[float], Optional[float]]:
    """
    Parse numeric start/end book number from `series_position` (e.g. '1' -> (1.0, 1.0),
    '2.5' -> (2.5, 2.5), '1-3' -> (1.0, 3.0), 'Collection' -> (None, None)).
    """
    s = str(raw_pos or '').strip()
    if not s:
        return None, None
    m_rng = re.match(r'^(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)$', s)
    if m_rng:
        p1, p2 = float(m_rng.group(1)), float(m_rng.group(2))
        return min(p1, p2), max(p1, p2)
    m_one = re.match(r'^(\d+(?:\.\d+)?)$', s)
    if m_one:
        p = float(m_one.group(1))
        return p, p
    return None, None


def compute_series_read_states_for_titles(series_titles: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """
    Given the series titles appearing on a page (or for 1 item), inspect all known books in those
    series in `catalog_book_availability` + `get_read_catalog_item_ids_set()` and determine per
    lowercase `series_title`:
      - `any_read`: whether any book in this series has been read
      - `max_read_pos`: highest read book number in this series (or None)
      - `next_target_pos`: the numeric book position that is NEXT to read (Book 1 if none read,
        or the next book after `max_read_pos` if at least one book in the series was read)
      - `read_positions`: set of numeric positions already read
    """
    import math

    norm_titles = sorted({str(t or '').strip().lower() for t in series_titles if str(t or '').strip()})
    if not norm_titles:
        return {}

    read_ids = get_read_catalog_item_ids_set()
    by_series: Dict[str, List[Tuple[str, Optional[float], Optional[float]]]] = {t: [] for t in norm_titles}
    max_tot_by_series: Dict[str, int] = {t: 0 for t in norm_titles}
    series_cache_key = tuple(norm_titles)
    now_m_ser = time.monotonic()
    cached_ser = _SERIES_MEMBERS_CACHE.get(series_cache_key)
    if cached_ser is not None and now_m_ser < cached_ser[0]:
        ser_rows = cached_ser[1]
    else:
        try:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT LOWER(btrim(series_title)), catalog_item_id, series_position, series_total
                      FROM catalog_book_availability
                     WHERE series_title <> ''
                       AND LOWER(btrim(series_title)) = ANY(%s)
                    """,
                    [norm_titles],
                )
                ser_rows = list(cur.fetchall())
            if len(_SERIES_MEMBERS_CACHE) >= 64:
                _SERIES_MEMBERS_CACHE.clear()
            _SERIES_MEMBERS_CACHE[series_cache_key] = (now_m_ser + 60.0, ser_rows)
        except Exception:
            return {}

    for s_low, pk, s_pos, s_tot in ser_rows:
        if s_low in by_series:
            p_start, p_end = _parse_series_pos_bounds(s_pos or '')
            by_series[s_low].append((str(pk), p_start, p_end))
            t_val = int(s_tot or 0)
            if t_val > max_tot_by_series.get(s_low, 0):
                max_tot_by_series[s_low] = t_val

    summary: Dict[str, Dict[str, Any]] = {}
    for s_low, members in by_series.items():
        any_read = any(cid in read_ids for (cid, _, _) in members)
        read_ends: List[float] = []
        read_pos_set: Set[float] = set()
        for cid, p_start, p_end in members:
            if cid in read_ids:
                if p_end is not None:
                    read_ends.append(p_end)
                    read_pos_set.add(p_end)
                if p_start is not None:
                    read_pos_set.add(p_start)

        max_read: Optional[float] = max(read_ends) if read_ends else None
        next_pos: Optional[float] = None
        if not any_read:
            # None read in this series yet -> Book 1 is the starting book
            next_pos = 1.0
        elif max_read is not None:
            # Find smallest unread book position in (max_read, floor(max_read) + 1.0] (e.g. 2.5 if present, else 3.0 after 2.0)
            upper_bound = math.floor(max_read) + 1.0
            cands = [
                p_start
                for (cid, p_start, _) in members
                if cid not in read_ids
                and p_start is not None
                and p_start not in read_pos_set
                and max_read < p_start <= upper_bound
            ]
            next_pos = min(cands) if cands else upper_bound

        summary[s_low] = {
            'any_read': any_read,
            'max_read_pos': max_read,
            'next_target_pos': next_pos,
            'read_positions': read_pos_set,
            'max_series_total': max_tot_by_series.get(s_low, 0),
        }
    return summary


def resolve_item_series_read_state(
    cid: str,
    series_title: str,
    series_position: str,
    series_summary_map: Dict[str, Dict[str, Any]],
) -> Tuple[str, str]:
    """
    Return `(series_read_state, state_note)` for one item:
      - `'next'`: Next book to read in this series (or Book 1 when none read yet)
      - `'read'`: Already read
      - `''`: Default (other unread book in series or unnumbered)
    """
    s_low = str(series_title or '').strip().lower()
    if not s_low:
        return '', ''
    info = series_summary_map.get(s_low)
    read_ids = get_read_catalog_item_ids_set()
    p_start, p_end = _parse_series_pos_bounds(series_position)

    if cid in read_ids:
        return 'read', 'Already read'
    if info:
        read_pos_set = info.get('read_positions') or set()
        if p_start is not None and p_end is not None and p_start == p_end and p_start in read_pos_set:
            return 'read', 'Already read'
        next_pos = info.get('next_target_pos')
        if next_pos is not None and p_start is not None and abs(p_start - next_pos) < 1e-6:
            if info.get('any_read'):
                mr = info.get('max_read_pos')
                mr_lbl = str(int(mr)) if (mr is not None and float(mr).is_integer()) else str(mr)
                return 'next', f"Up Next in series (after Book {mr_lbl})"
            return 'next', 'Up Next — Book 1 (none read in series yet)'
    elif p_start is not None and abs(p_start - 1.0) < 1e-6:
        return 'next', 'Up Next — Book 1 (none read in series yet)'
    return '', ''


def _evaluate_item_book_and_audio_presence(it: CatalogItem, cid: str, excl: Dict[str, Set[str]]) -> Tuple[bool, bool]:
    """
    Return `(has_book_copy, has_audio_copy)` for `it`:
      - Detects merged book+audiobook `CatalogItem`s (where both ebook files and `/audiobooks/` `DIR`/audio
        files live on the same `CatalogItem`), pure audiobook items mis-typed as `BOOK`, and separate
        `BOOK` <-> `AUDIOBOOK` counterpart pairs / Audible ownership.
    """
    try:
        f_list = list(it.files.all())
    except Exception:
        f_list = []
    has_audio_file = any(
        '[read-to-me]' not in str(f.file_path or '').lower()
        and (
            str(f.file_path or '').startswith('/audiobooks/')
            or (f.file_format or '').upper().lstrip('.') in _AUDIO_ONLY_FMTS
        )
        for f in f_list
    )
    has_ebook_file = any(
        not str(f.file_path or '').startswith('/audiobooks/')
        and (f.file_format or '').upper().lstrip('.') not in _AUDIO_ONLY_FMTS
        for f in f_list
    )
    cp = getattr(it, 'counterpart_info', None) or {}
    cp_kind = str(cp.get('kind') or '').lower()
    cp_is_rtm_only = bool(cp.get('is_read_to_me_only'))
    aud_own = getattr(it, 'audible_ownership_info', None)
    has_book = bool(has_ebook_file or cp_kind == 'book' or (it.item_type == 'BOOK' and not f_list))
    has_audio = bool(
        has_audio_file
        or (getattr(it, 'is_audiobook', False) and 'read-to-me' not in str(getattr(it, 'publisher', '') or '').lower())
        or (cp_kind == 'audiobook' and not cp_is_rtm_only)
        or bool(aud_own)
        or cid in (excl.get('already_has_audio_ids') or set())
    )
    return has_book, has_audio


def _rebuild_exclusion_sets_sync() -> Dict[str, Any]:
    from django.db import close_old_connections
    from .opds import (
        get_book_audiobook_crossref_index,
        get_dynamic_amazon_shelf,
        get_dynamic_ku_history_shelf,
    )
    close_old_connections()
    already_ku: Set[str] = set()
    already_ku_audio: Set[str] = set()
    already_audio: Set[str] = set()

    try:
        amz = get_dynamic_amazon_shelf()
        for x in (amz.get('kindle_plus_ids') or []):
            already_ku.add(str(x))
        for x in (amz.get('audible_ids') or []):
            already_audio.add(str(x))
    except Exception:
        pass

    try:
        ku = get_dynamic_ku_history_shelf()
        for x in (ku.get('ku_matched_ids') or []):
            already_ku.add(str(x))
        for x in (ku.get('ku_audio_matched_ids') or []):
            already_ku_audio.add(str(x))
            already_ku.add(str(x))
    except Exception:
        pass

    try:
        xref = get_book_audiobook_crossref_index(allow_blocking=False)
        real_audio_book_ids = xref.get('matched_real_audio_book_ids')
        if real_audio_book_ids is None:
            real_audio_book_ids = [
                bid for bid, alist in (xref.get('book_to_audios') or {}).items()
                if any(not a.get('is_read_to_me') for a in (alist or []))
            ]
        for x in real_audio_book_ids:
            already_audio.add(str(x))
        for x in (xref.get('matched_audio_ids') or []):
            already_audio.add(str(x))
    except Exception:
        pass

    all_excl = already_ku | already_ku_audio
    _EXCLUSION_CACHE.update({
        'expires_at': time.monotonic() + 120.0,
        'already_ku_ids': already_ku,
        'already_ku_audio_ids': already_ku_audio,
        'already_has_audio_ids': already_audio,
        'all_excluded_ids': all_excl,
    })
    _save_fast_sets_disk_cache({
        'already_ku_ids': sorted(already_ku),
        'already_ku_audio_ids': sorted(already_ku_audio),
        'already_has_audio_ids': sorted(already_audio),
    })
    return _EXCLUSION_CACHE


def get_already_ku_or_audio_exclusion_sets(
    force_refresh: bool = False,
    allow_blocking: bool = False,
) -> Dict[str, Set[str]]:
    """
    Return sets of CatalogItem UUID strings that are ALREADY Kindle+, Kindle+ w/ Audio,
    or linked to an Audiobook (< 1ms from memory/disk cache on web workers, async background refresh).
    """
    global _EXCL_REFRESHING
    now_m = time.monotonic()
    if not force_refresh and now_m < float(_EXCLUSION_CACHE.get('expires_at') or 0.0):
        return _EXCLUSION_CACHE

    if not _EXCLUSION_CACHE['already_ku_ids'] and not _EXCLUSION_CACHE['already_has_audio_ids'] and not force_refresh:
        disk = _load_fast_sets_disk_cache()
        if isinstance(disk.get('already_ku_ids'), list):
            ku_s = set(str(x) for x in (disk.get('already_ku_ids') or []))
            kua_s = set(str(x) for x in (disk.get('already_ku_audio_ids') or []))
            aud_s = set(str(x) for x in (disk.get('already_has_audio_ids') or []))
            age = max(0.0, time.time() - float(disk.get('saved_at') or 0.0))
            _EXCLUSION_CACHE.update({
                'expires_at': now_m + max(0.0, 180.0 - age),
                'already_ku_ids': ku_s,
                'already_ku_audio_ids': kua_s,
                'already_has_audio_ids': aud_s,
                'all_excluded_ids': ku_s | kua_s,
            })
            if age < 180.0:
                return _EXCLUSION_CACHE

    if allow_blocking or force_refresh:
        return _rebuild_exclusion_sets_sync()

    if not _EXCL_REFRESHING:
        _EXCL_REFRESHING = True
        def _bg():
            global _EXCL_REFRESHING
            try:
                _rebuild_exclusion_sets_sync()
            finally:
                _EXCL_REFRESHING = False
                try:
                    from .pg_scanner_db import close_thread_scanner_db
                    close_thread_scanner_db()
                except Exception:
                    pass
        threading.Thread(target=_bg, name='store-avail-excl-set', daemon=True).start()
    return _EXCLUSION_CACHE


def _norm_base_title(raw: str) -> str:
    s = str(raw or '').strip()
    if not s:
        return ''
    # Strip file extensions or parenthetical edition/series tags
    s = re.sub(r'\.(?:epub|pdf|mobi|azw3?|m4b|mp3)$', '', s, flags=re.I)
    s = re.split(r'\s*(?::|—|–|\s-\s|\|)\s*', s, maxsplit=1)[0].strip()
    s = re.sub(r'\s*[\(\[][^\)\]]*[\)\]]\s*', ' ', s)
    s = re.sub(r'[^a-z0-9]+', ' ', s.lower()).strip()
    return re.sub(r'\s+', ' ', s)


def _extract_author_surnames(raw_authors: str) -> Set[str]:
    s = re.sub(r'^by\s+', '', str(raw_authors or '').strip(), flags=re.I)
    if not s or s.lower() in ('unknown', 'unknown author', 'various', 'various authors'):
        return set()
    skip = {'jr', 'sr', 'ii', 'iii', 'iv', 'phd', 'md', 'dr', 'ed', 'editor', 'translator', 'et', 'al', 'llc', 'inc'}
    out: Set[str] = set()
    for seg in re.split(r'\s*(?:;|,|\band\b|&)\s*', s, flags=re.I):
        toks = [w for w in re.findall(r'[a-z0-9]{2,}', seg.lower()) if w not in skip]
        if toks:
            out.add(toks[-1])
            if len(toks[0]) >= 3:
                out.add(toks[0])
    return out


_FOREIGN_EDITION_MARKERS = (
    'german edition',
    'spanish edition',
    'french edition',
    'italian edition',
    'portuguese edition',
    'dutch edition',
    'japanese edition',
    'chinese edition',
    'russian edition',
    'polish edition',
    'arabic edition',
    'hindi edition',
    'korean edition',
    'swedish edition',
    'turkish edition',
    'deutsche ausgabe',
    'edición en español',
    'edicion en espanol',
    'édition française',
    'edition francaise',
    'edizione italiana',
    'edição em português',
    'edicao em portugues',
)


def _is_strict_book_match(want_title: str, want_authors: str, cand_title: str, cand_authors: str = '') -> bool:
    if not want_title or not cand_title:
        return False
    wt_low = want_title.lower()
    ct_low = cand_title.lower()
    for spam in _DERIVATIVE_SPAM_WORDS:
        if spam in ct_low and spam not in wt_low:
            return False
    for f_ed in _FOREIGN_EDITION_MARKERS:
        if f_ed in ct_low and f_ed not in wt_low:
            return False

    w_base = _norm_base_title(want_title)
    c_base = _norm_base_title(cand_title)
    if not w_base or not c_base:
        return False

    w_toks = [t for t in w_base.split() if len(t) >= 3 and t not in _STOP_WORDS]
    if not w_toks:
        w_toks = [t for t in w_base.split() if t]
    c_all_toks = set(re.findall(r'[a-z0-9]+', ct_low))
    c_base_toks = set(c_base.split())

    if w_base != c_base:
        overlap = sum(1 for t in w_toks if t in c_base_toks or t in c_all_toks)
        needed = len(w_toks) if len(w_toks) <= 2 else max(2, int(round(len(w_toks) * 0.75)))
        if overlap < needed:
            return False
        # Guard single-word short titles (like "China" or "Heat") from matching long unrelated titles
        if len(w_toks) == 1 and len(c_base_toks) > 3:
            return False

    w_surnames = _extract_author_surnames(want_authors)
    c_surnames = _extract_author_surnames(cand_authors)
    if w_surnames and c_surnames:
        if not (w_surnames & c_surnames):
            return False
    elif w_surnames and not c_surnames and len(w_toks) <= 2:
        # For short 1-2 word titles, require author confirmation
        return False
    return True


def _format_runtime_hm(minutes: int) -> str:
    m = int(minutes or 0)
    if m <= 0:
        return ''
    h, rem = divmod(m, 60)
    return f"{h}h {rem}m" if h > 0 else f"{rem}m"


def _normalize_series_position(raw_pos: str) -> str:
    s = str(raw_pos or '').strip()
    if not s:
        return ''
    s = re.sub(r'^(?:books?|volumes?|vols?\.?|part|#)\s*#?', '', s, flags=re.I).strip()
    s = re.sub(r'\s*[-–—]\s*', '-', s)
    return s[:64]


def _clean_series_title(raw_series: str) -> str:
    s = _html.unescape(str(raw_series or '')).strip(' :|-–—,\t\r\n')
    s = re.sub(r'\s+', ' ', s)
    # Strip trailing '(9 books)' if present
    s = re.sub(r'\s*\(\d+\s+books?\)\s*$', '', s, flags=re.I).strip()
    return s[:250]


def _extract_series_from_parenthetical_title(cand_title: str) -> Tuple[str, str, int]:
    """
    Fallback parser when series position appears in title parentheses, e.g.:
      'Leviathan Wakes (The Expanse Book 1)' -> ('The Expanse', '1', 0)
      'Night School (Jack Reacher, #21)' -> ('Jack Reacher', '21', 0)
    """
    for grp in re.findall(r'\(([^()]{3,110})\)', str(cand_title or '')):
        m = re.match(
            r'^(.{2,85}?)(?:,|\s+[-–—]|\s+)\s*(?:Book|Vol\.?|Volume|#)\s*#?(\d+(?:\.\d+)?(?:\s*[-–]\s*\d+)?)(?:\s+of\s+(\d+))?\s*$',
            grp.strip(),
            flags=re.I,
        )
        if m:
            st = _clean_series_title(m.group(1))
            sp = _normalize_series_position(m.group(2))
            tot = int(m.group(3) or 0) if m.group(3) else 0
            if st and st.lower() not in ('unabridged', 'abridged', 'edition', 'illustrated'):
                return st, sp, tot
    return '', '', 0


def _parse_amazon_series_from_card(block_html: str, card_txt: str, cand_title: str) -> Dict[str, Any]:
    """
    Extract `series_title`, `series_position` (which book in the series), `series_total`, and `series_asin`
    from an Amazon `s-search-result` HTML block.
    """
    series_asin = ''
    anchor_texts: List[str] = []

    # 1. Dedicated Amazon series anchor (`dbs_s_ks_series` / `/dp/<SERIES_ASIN>?binding=kindle_edition`)
    for m_a in re.finditer(
        r'<a[^>]+href="([^"]*?(?:dbs_s_ks_series|series)[^"]*)"[^>]*>(.*?)</a>',
        block_html,
        flags=re.S | re.I,
    ):
        href = _html.unescape(m_a.group(1))
        txt = _html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', m_a.group(2))).strip())
        if txt:
            anchor_texts.append(txt)
            m_dp = re.search(r'/dp/([A-Z0-9]{10})', href)
            if m_dp and not series_asin:
                series_asin = m_dp.group(1)

    for txt in anchor_texts:
        # e.g. 'Book 1 of 9: The Expanse' or 'Books 1-3 of 9: ...'
        m_bk = re.match(
            r'^Books?\s+(\d+(?:\.\d+)?(?:\s*[-–]\s*\d+)?)\s+of\s+(\d+)\s*:\s*(.+)$',
            txt,
            flags=re.I,
        )
        if m_bk:
            return {
                'series_title': _clean_series_title(m_bk.group(3)),
                'series_position': _normalize_series_position(m_bk.group(1)),
                'series_total': int(m_bk.group(2) or 0),
                'series_asin': series_asin,
            }
        m_bk_notot = re.match(
            r'^Books?\s+(\d+(?:\.\d+)?(?:\s*[-–]\s*\d+)?)\s*:\s*(.+)$',
            txt,
            flags=re.I,
        )
        if m_bk_notot:
            return {
                'series_title': _clean_series_title(m_bk_notot.group(2)),
                'series_position': _normalize_series_position(m_bk_notot.group(1)),
                'series_total': 0,
                'series_asin': series_asin,
            }
        # e.g. 'Part of: The Culture (10 books)'
        m_part = re.match(
            r'^Part\s+of\s*:\s*(.+?)(?:\s*\((\d+)\s+books?\))?\s*$',
            txt,
            flags=re.I,
        )
        if m_part:
            st = _clean_series_title(m_part.group(1))
            _, par_pos, _ = _extract_series_from_parenthetical_title(cand_title)
            return {
                'series_title': st,
                'series_position': par_pos,
                'series_total': int(m_part.group(2) or 0) if m_part.group(2) else 0,
                'series_asin': series_asin,
            }
        # e.g. 'Collects books from: Dune'
        m_col = re.match(r'^Collects\s+books\s+from\s*:\s*(.+)$', txt, flags=re.I)
        if m_col:
            return {
                'series_title': _clean_series_title(m_col.group(1)),
                'series_position': 'Collection',
                'series_total': 0,
                'series_asin': series_asin,
            }

    # 2. Fallback on stripped card text right before `| by <Author>`
    m_txt_bk = re.search(
        r'\bBooks?\s+(\d+(?:\.\d+)?(?:\s*[-–]\s*\d+)?)\s+of\s+(\d+)\s*:\s*([^|]{2,120}?)(?=\s*\||\s+by\s)',
        card_txt,
        flags=re.I,
    )
    if m_txt_bk:
        return {
            'series_title': _clean_series_title(m_txt_bk.group(3)),
            'series_position': _normalize_series_position(m_txt_bk.group(1)),
            'series_total': int(m_txt_bk.group(2) or 0),
            'series_asin': series_asin,
        }
    m_txt_part = re.search(
        r'\bPart\s+of\s*:\s*([^|(]{2,120}?)(?:\s*\((\d+)\s+books?\))?(?=\s*\||\s+by\s)',
        card_txt,
        flags=re.I,
    )
    if m_txt_part:
        _, par_pos, _ = _extract_series_from_parenthetical_title(cand_title)
        return {
            'series_title': _clean_series_title(m_txt_part.group(1)),
            'series_position': par_pos,
            'series_total': int(m_txt_part.group(2) or 0) if m_txt_part.group(2) else 0,
            'series_asin': series_asin,
        }

    # 3. Parenthetical in Amazon title (e.g. 'Leviathan Wakes (The Expanse Book 1)')
    st_p, sp_p, tot_p = _extract_series_from_parenthetical_title(cand_title)
    if st_p:
        return {
            'series_title': st_p,
            'series_position': sp_p,
            'series_total': tot_p,
            'series_asin': series_asin,
        }

    return {'series_title': '', 'series_position': '', 'series_total': 0, 'series_asin': ''}


def probe_audible_for_book(
    title: str,
    authors: str,
    asin: str = '',
    isbn: str = '',
    session: Optional[requests.Session] = None,
) -> Dict[str, Any]:
    """
    Query Audible 1.0 Public Catalog API for audiobook purchasability AND active KindleUnlimited audio plan.
    """
    http = session or requests
    resp_groups = 'contributors,media,price,product_attrs,product_desc,product_plan_details,product_plans,series'
    base_title = re.split(r'\s*(?::|—|–|\()\s*', str(title or '').strip(), maxsplit=1)[0].strip()
    search_title = base_title if len(base_title) >= 3 else str(title or '').strip()
    clean_auth = re.sub(r'^by\s+', '', str(authors or '').strip(), flags=re.I)
    first_auth = ''
    if clean_auth and clean_auth.lower() not in ('unknown', 'unknown author', 'various'):
        first_auth = re.split(r'\s*(?:;|,|\band\b|&)\s*', clean_auth, maxsplit=1)[0].strip()

    candidates: List[Dict[str, Any]] = []
    clean_asin = str(asin or '').strip().upper()
    if re.match(r'^B0[A-Z0-9]{8}$', clean_asin):
        try:
            r_direct = http.get(
                f'https://api.audible.com/1.0/catalog/products/{urllib.parse.quote(clean_asin)}?response_groups={resp_groups}',
                timeout=(3.0, 5.0),
                headers={'User-Agent': 'Mozilla/5.0'},
            )
            if r_direct.status_code == 200:
                p_dir = (r_direct.json() or {}).get('product') or {}
                if p_dir.get('asin') and p_dir.get('title'):
                    candidates.append(p_dir)
        except Exception:
            pass

    if not candidates and search_title:
        params: Dict[str, str] = {
            'title': search_title[:100],
            'num_results': '5',
            'products_sort_by': 'Relevance',
            'response_groups': resp_groups,
        }
        if first_auth:
            params['author'] = first_auth[:60]
        try:
            r_search = http.get(
                f'https://api.audible.com/1.0/catalog/products?{urllib.parse.urlencode(params)}',
                timeout=(3.0, 5.5),
                headers={'User-Agent': 'Mozilla/5.0'},
            )
            if r_search.status_code == 200:
                candidates.extend(((r_search.json() or {}).get('products') or [])[:5])
        except Exception:
            return {'ok': False, 'matched': False}

    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
    for prod in candidates:
        p_title = str(prod.get('title') or '').strip()
        p_authors = ', '.join(a.get('name', '').strip() for a in (prod.get('authors') or []) if a.get('name'))
        if not p_title or not _is_strict_book_match(title, authors, p_title, p_authors):
            continue

        is_listenable = bool(prod.get('is_listenable', True))
        is_suppressed = bool(prod.get('is_purchasability_suppressed', False))
        purchasable = bool(is_listenable and not is_suppressed)

        has_ku_plan = False
        for pl in (prod.get('plans') or []):
            pname = str(pl.get('plan_name') or '').strip().lower()
            end_d = str(pl.get('end_date') or '')[:10]
            if 'kindleunlimited' in pname or pname in ('ku', 'aycl_ku'):
                if not end_d or end_d >= now_iso:
                    has_ku_plan = True
                    break

        price_str = ''
        pr_obj = prod.get('price') or {}
        low_p = (pr_obj.get('lowest_price') or pr_obj.get('list_price') or {}).get('base')
        if isinstance(low_p, (int, float)) and low_p > 0:
            price_str = f"${float(low_p):.2f}"

        narrators = ', '.join(n.get('name', '').strip() for n in (prod.get('narrators') or []) if n.get('name'))[:250]
        runtime_min = int(prod.get('runtime_length_min') or 0)

        aud_series_title = ''
        aud_series_pos = ''
        aud_series_asin = ''
        ser_list = prod.get('series') or []
        if isinstance(ser_list, list) and ser_list:
            s0 = ser_list[0] or {}
            aud_series_title = _clean_series_title(s0.get('title') or '')
            aud_series_pos = _normalize_series_position(s0.get('sequence') or '')
            aud_series_asin = str(s0.get('asin') or '').strip()[:32]
        if not aud_series_title:
            sub_t = str(prod.get('subtitle') or '').strip()
            st_sub, sp_sub, _ = _extract_series_from_parenthetical_title(f"({sub_t})") if sub_t else ('', '', 0)
            if st_sub:
                aud_series_title, aud_series_pos = st_sub, sp_sub

        return {
            'ok': True,
            'matched': True,
            'audible_asin': str(prod.get('asin') or '').strip()[:32],
            'is_audible_purchasable': purchasable,
            'is_kindle_plus_audio': has_ku_plan,
            'audible_price': price_str[:32],
            'audible_runtime_min': runtime_min,
            'audible_narrator': narrators,
            'series_title': aud_series_title,
            'series_position': aud_series_pos,
            'series_asin': aud_series_asin,
        }

    return {
        'ok': True,
        'matched': False,
        'audible_asin': '',
        'is_audible_purchasable': False,
        'is_kindle_plus_audio': False,
        'audible_price': '',
        'audible_runtime_min': 0,
        'audible_narrator': '',
        'series_title': '',
        'series_position': '',
        'series_asin': '',
    }


def probe_amazon_kindle_plus_for_book(
    title: str,
    authors: str,
    asin: str = '',
    session: Optional[requests.Session] = None,
) -> Dict[str, Any]:
    """
    Search Amazon's Kindle Store (`i=digital-text`) for the book to check whether it is
    included in Kindle+ (`Free with Kindle+ membership` / `apex-kindle-program-badge`) or
    Kindle+ with Audiobook (`Read and Listen for free`).
    Never attempts to solve or bypass any anti-bot/CAPTCHA page; immediately reports `throttled=True`
    if Amazon returns 429/503 or a challenge page so the background worker enters polite cooldown.
    """
    http = session or requests
    base_title = re.split(r'\s*(?::|—|–|\()\s*', str(title or '').strip(), maxsplit=1)[0].strip()
    q_title = base_title if len(base_title) >= 4 else str(title or '').strip()
    clean_auth = re.sub(r'^by\s+', '', str(authors or '').strip(), flags=re.I)
    first_auth = ''
    if clean_auth and clean_auth.lower() not in ('unknown', 'unknown author', 'various'):
        first_auth = re.split(r'\s*(?:;|,|\band\b|&)\s*', clean_auth, maxsplit=1)[0].strip()

    query_k = f"{q_title} {first_auth}".strip()
    if not query_k:
        return {'ok': True, 'matched': False, 'throttled': False}

    url = 'https://www.amazon.com/s?' + urllib.parse.urlencode({'k': query_k[:110], 'i': 'digital-text'})
    headers = {
        'User-Agent': random.choice(_DESKTOP_UAS),
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
        'Accept-Encoding': 'gzip, deflate',
        'Upgrade-Insecure-Requests': '1',
    }
    try:
        resp = http.get(url, timeout=(4.0, 8.0), headers=headers)
    except Exception as exc:
        return {'ok': False, 'matched': False, 'throttled': False, 'error': str(exc)}

    if resp.status_code in (429, 503):
        return {'ok': False, 'matched': False, 'throttled': True, 'error': f'HTTP {resp.status_code}'}
    if resp.status_code != 200:
        return {'ok': False, 'matched': False, 'throttled': False, 'error': f'HTTP {resp.status_code}'}

    raw_html = resp.text or ''
    if (
        'validateCaptcha' in raw_html
        or 'api-services-support@amazon.com' in raw_html
        or ('Type the characters you see in this image' in raw_html)
    ):
        return {'ok': False, 'matched': False, 'throttled': True, 'error': 'Amazon rate-limit challenge detected'}

    blocks = re.split(r'(?=<div[^>]+data-component-type="s-search-result")', raw_html)
    for b in blocks[1:7]:
        m_asin = re.search(r'data-asin="([A-Z0-9]{10})"', b)
        cand_asin = m_asin.group(1) if m_asin else ''
        if not cand_asin:
            continue
        # Skip sponsored ads unless they strictly match title + author
        m_h2 = re.search(r'<h2[^>]*>(.*?)</h2>', b, flags=re.S | re.I)
        if not m_h2:
            continue
        cand_title = _html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', m_h2.group(1))).strip())
        b_no_style = re.sub(r'<style[^>]*>.*?</style>|<script[^>]*>.*?</script>', ' ', b, flags=re.S | re.I)
        card_txt = _html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', b_no_style)).strip())
        m_by = re.search(
            r'\bby\s+([^|]{2,110}?)(?:\s*\||\s+\d\.\d\s+out\s+of\s+5|\s+Kindle\s+Edition|\s+Audible\s+Audiobook)',
            card_txt,
        )
        cand_auth = m_by.group(1).strip() if m_by else ''

        if not _is_strict_book_match(title, authors, cand_title, cand_auth):
            continue

        is_ku = bool(
            re.search(r'apex-kindle-program-badge|a-icon-kindle-unlimited', b, flags=re.I)
            or re.search(
                r'Free\s+with\s+Kindle(?:\+|\s+Unlimited)\s+membership|Read\s+for\s+free|Read\s+and\s+Listen\s+for\s+free',
                card_txt,
                flags=re.I,
            )
        )
        is_ku_audio = bool(
            re.search(r'Read\s+and\s+Listen\s+for\s+free|with\s+Audible\s+narration\s+included', card_txt, flags=re.I)
        )
        m_pr = re.search(
            r'(?:Or\s+(\$\d+\.\d{2})\s+to\s+buy|Kindle\s+Edition\s+Price,\s+product\s+page\s+(\$\d+\.\d{2}))',
            card_txt,
        )
        amz_price = ''
        if m_pr:
            amz_price = (m_pr.group(1) or m_pr.group(2) or '').strip()

        amz_series = _parse_amazon_series_from_card(b, card_txt, cand_title)

        return {
            'ok': True,
            'matched': True,
            'throttled': False,
            'amazon_asin': cand_asin,
            'amazon_price': amz_price[:32],
            'is_kindle_plus': bool(is_ku or is_ku_audio),
            'is_kindle_plus_audio': is_ku_audio,
            'series_title': amz_series.get('series_title') or '',
            'series_position': amz_series.get('series_position') or '',
            'series_total': int(amz_series.get('series_total') or 0),
            'series_asin': amz_series.get('series_asin') or '',
        }

    return {
        'ok': True,
        'matched': False,
        'throttled': False,
        'amazon_asin': '',
        'amazon_price': '',
        'is_kindle_plus': False,
        'is_kindle_plus_audio': False,
        'series_title': '',
        'series_position': '',
        'series_total': 0,
        'series_asin': '',
    }


def check_and_save_item_store_availability(
    item: CatalogItem,
    check_amazon: bool = True,
    session: Optional[requests.Session] = None,
    force_even_if_owned: bool = False,
) -> Dict[str, Any]:
    """
    Check a single `CatalogItem` against Audible and Amazon Kindle Store, save the flags in
    `catalog_book_availability`, and return the resulting availability record + throttle status.
    """
    ensure_store_availability_tables()
    cid = str(item.id)
    excl = get_already_ku_or_audio_exclusion_sets()

    if not force_even_if_owned and (item.item_type != 'BOOK' or cid in excl['all_excluded_ids']):
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO catalog_book_availability (
                    catalog_item_id, is_kindle_plus, is_kindle_plus_audio, is_audible_purchasable,
                    amazon_checked, audible_checked, check_status, checked_at
                )
                VALUES (%s, FALSE, FALSE, FALSE, TRUE, TRUE, 'SKIPPED_ALREADY_OWNED', CURRENT_TIMESTAMP)
                ON CONFLICT (catalog_item_id) DO UPDATE SET
                    check_status = 'SKIPPED_ALREADY_OWNED',
                    checked_at = CURRENT_TIMESTAMP
                """,
                [cid],
            )
        invalidate_store_availability_caches()
        return {'ok': True, 'skipped': True, 'item_id': cid, 'throttled': False}

    title = (item.title or '').strip()
    authors = (item.authors or '').strip()
    asin = (item.asin or '').strip()
    isbn = (item.isbn or '').strip()

    aud_res = probe_audible_for_book(title, authors, asin=asin, isbn=isbn, session=session)
    amz_res: Dict[str, Any] = {'ok': False, 'matched': False, 'throttled': False}
    if check_amazon:
        amz_res = probe_amazon_kindle_plus_for_book(title, authors, asin=asin, session=session)

    throttled = bool(amz_res.get('throttled'))
    amz_checked = bool(check_amazon and amz_res.get('ok') and not throttled)
    aud_checked = bool(aud_res.get('ok'))

    is_ku_audio = bool(aud_res.get('is_kindle_plus_audio') or amz_res.get('is_kindle_plus_audio'))
    is_ku = bool(is_ku_audio or amz_res.get('is_kindle_plus'))
    is_audible_buy = bool(aud_res.get('is_audible_purchasable'))

    # Suppress flags the user ALREADY owns/borrowed so we never duplicate badges
    if cid in excl['already_ku_ids'] or cid in excl['already_ku_audio_ids']:
        is_ku = False
        is_ku_audio = False
    if cid in excl['already_has_audio_ids']:
        is_audible_buy = False

    amazon_asin = str(amz_res.get('amazon_asin') or '').strip()[:32]
    amazon_price = str(amz_res.get('amazon_price') or '').strip()[:32]
    audible_asin = str(aud_res.get('audible_asin') or '').strip()[:32]
    audible_price = str(aud_res.get('audible_price') or '').strip()[:32]
    audible_rt = int(aud_res.get('audible_runtime_min') or 0)
    audible_narr = str(aud_res.get('audible_narrator') or '').strip()[:256]

    # Merge Series metadata from Amazon + Audible + local title fallback
    amz_ser_title = str(amz_res.get('series_title') or '').strip()
    amz_ser_pos = str(amz_res.get('series_position') or '').strip()
    amz_ser_tot = int(amz_res.get('series_total') or 0)
    amz_ser_asin = str(amz_res.get('series_asin') or '').strip()

    aud_ser_title = str(aud_res.get('series_title') or '').strip()
    aud_ser_pos = str(aud_res.get('series_position') or '').strip()
    aud_ser_asin = str(aud_res.get('series_asin') or '').strip()

    loc_ser_title, loc_ser_pos, loc_ser_tot = _extract_series_from_parenthetical_title(title)

    series_title = (amz_ser_title or aud_ser_title or loc_ser_title)[:256]
    series_position = (amz_ser_pos or aud_ser_pos or loc_ser_pos)[:64]
    series_total = amz_ser_tot or loc_ser_tot or 0
    series_asin = (amz_ser_asin or aud_ser_asin)[:32]
    series_checked = bool(amz_checked or aud_checked)

    status_code = (
        'AMZ_COOLDOWN_PARTIAL'
        if (throttled or not amz_checked)
        else ('OK' if (amz_res.get('matched') or aud_res.get('matched')) else 'NO_MATCH')
    )

    with connection.cursor() as cur:
        cur.execute(
            """
            INSERT INTO catalog_book_availability (
                catalog_item_id, is_kindle_plus, is_kindle_plus_audio, is_audible_purchasable,
                amazon_asin, amazon_price, audible_asin, audible_price,
                audible_runtime_min, audible_narrator,
                series_title, series_position, series_total, series_asin, series_checked,
                amazon_checked, audible_checked, check_status, checked_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (catalog_item_id) DO UPDATE SET
                is_kindle_plus = CASE
                    WHEN EXCLUDED.amazon_checked OR EXCLUDED.is_kindle_plus THEN EXCLUDED.is_kindle_plus
                    ELSE catalog_book_availability.is_kindle_plus
                END,
                is_kindle_plus_audio = CASE
                    WHEN EXCLUDED.audible_checked OR EXCLUDED.is_kindle_plus_audio THEN EXCLUDED.is_kindle_plus_audio
                    ELSE catalog_book_availability.is_kindle_plus_audio
                END,
                is_audible_purchasable = CASE
                    WHEN EXCLUDED.audible_checked THEN EXCLUDED.is_audible_purchasable
                    ELSE catalog_book_availability.is_audible_purchasable
                END,
                amazon_asin = CASE WHEN EXCLUDED.amazon_asin <> '' THEN EXCLUDED.amazon_asin ELSE catalog_book_availability.amazon_asin END,
                amazon_price = CASE WHEN EXCLUDED.amazon_price <> '' THEN EXCLUDED.amazon_price ELSE catalog_book_availability.amazon_price END,
                audible_asin = CASE WHEN EXCLUDED.audible_asin <> '' THEN EXCLUDED.audible_asin ELSE catalog_book_availability.audible_asin END,
                audible_price = CASE WHEN EXCLUDED.audible_price <> '' THEN EXCLUDED.audible_price ELSE catalog_book_availability.audible_price END,
                audible_runtime_min = CASE WHEN EXCLUDED.audible_runtime_min > 0 THEN EXCLUDED.audible_runtime_min ELSE catalog_book_availability.audible_runtime_min END,
                audible_narrator = CASE WHEN EXCLUDED.audible_narrator <> '' THEN EXCLUDED.audible_narrator ELSE catalog_book_availability.audible_narrator END,
                series_title = CASE WHEN EXCLUDED.series_title <> '' THEN EXCLUDED.series_title ELSE catalog_book_availability.series_title END,
                series_position = CASE WHEN EXCLUDED.series_position <> '' THEN EXCLUDED.series_position ELSE catalog_book_availability.series_position END,
                series_total = CASE WHEN EXCLUDED.series_total > 0 THEN EXCLUDED.series_total ELSE catalog_book_availability.series_total END,
                series_asin = CASE WHEN EXCLUDED.series_asin <> '' THEN EXCLUDED.series_asin ELSE catalog_book_availability.series_asin END,
                series_checked = catalog_book_availability.series_checked OR EXCLUDED.series_checked,
                amazon_checked = catalog_book_availability.amazon_checked OR EXCLUDED.amazon_checked,
                audible_checked = catalog_book_availability.audible_checked OR EXCLUDED.audible_checked,
                check_status = EXCLUDED.check_status,
                checked_at = CURRENT_TIMESTAMP
            """,
            [
                cid, is_ku, is_ku_audio, is_audible_buy,
                amazon_asin, amazon_price, audible_asin, audible_price,
                audible_rt, audible_narr,
                series_title, series_position, series_total, series_asin, series_checked,
                amz_checked, aud_checked, status_code,
            ],
        )

    has_book_now, has_audio_now = _evaluate_item_book_and_audio_presence(item, cid, excl)
    if has_audio_now and not has_book_now:
        is_ku = False
        is_ku_audio = False
    if has_audio_now:
        is_audible_buy = False
    ku_greyed = bool((is_ku or is_ku_audio) and has_book_now and has_audio_now)
    ser_sum = compute_series_read_states_for_titles([series_title]) if series_title else {}
    ser_state, ser_note = resolve_item_series_read_state(cid, series_title, series_position, ser_sum)

    invalidate_store_availability_caches()
    info = format_availability_badge_dict(
        cid=cid,
        title=title,
        is_ku=is_ku,
        is_ku_audio=is_ku_audio,
        is_audible_buy=is_audible_buy,
        amazon_asin=amazon_asin,
        amazon_price=amazon_price,
        audible_asin=audible_asin,
        audible_price=audible_price,
        audible_runtime_min=audible_rt,
        audible_narrator=audible_narr,
        series_title=series_title,
        series_position=series_position,
        series_total=series_total,
        series_asin=series_asin,
        ku_greyed_out=ku_greyed,
        series_read_state=ser_state,
        series_state_note=ser_note,
        checked=True,
    )
    return {
        'ok': True,
        'throttled': throttled,
        'item_id': cid,
        'availability': info,
    }


def format_availability_badge_dict(
    cid: str,
    title: str,
    is_ku: bool,
    is_ku_audio: bool,
    is_audible_buy: bool,
    amazon_asin: str = '',
    amazon_price: str = '',
    audible_asin: str = '',
    audible_price: str = '',
    audible_runtime_min: int = 0,
    audible_narrator: str = '',
    is_matchmaker_deal: bool = False,
    matchmaker_price: str = '',
    matchmaker_list_price: str = '',
    matchmaker_savings: str = '',
    prev_matchmaker_price: str = '',
    price_dropped: bool = False,
    series_title: str = '',
    series_position: str = '',
    series_total: int = 0,
    series_asin: str = '',
    ku_greyed_out: bool = False,
    series_read_state: str = '',
    series_state_note: str = '',
    checked: bool = True,
) -> Dict[str, Any]:
    q_enc = urllib.parse.quote(str(title or '')[:90])
    amazon_url = f"https://www.amazon.com/dp/{amazon_asin}" if amazon_asin else f"https://www.amazon.com/s?k={q_enc}&i=digital-text"
    is_mm = bool(is_matchmaker_deal and is_audible_buy)
    if is_mm:
        audible_url = f"https://www.amazon.com/dp/{audible_asin}" if audible_asin else "https://www.amazon.com/hz/audible/matchmaker"
    else:
        audible_url = f"https://www.audible.com/pd/{audible_asin}" if audible_asin else f"https://www.audible.com/search?keywords={q_enc}"
    rt_lbl = _format_runtime_hm(audible_runtime_min)
    eff_price = matchmaker_price if (is_mm and matchmaker_price) else audible_price
    if is_mm:
        mm_bits = [p for p in (
            f"Upgrade {matchmaker_price}" if matchmaker_price else '',
            f"List {matchmaker_list_price}" if (matchmaker_list_price and matchmaker_list_price != matchmaker_price) else '',
            f"Save {matchmaker_savings}" if matchmaker_savings else '',
            f"↓ Was {prev_matchmaker_price}" if (price_dropped and prev_matchmaker_price) else '',
            rt_lbl,
            f"Narrated by {audible_narrator}" if audible_narrator else '',
        ) if p]
        aud_tooltip = "Amazon Audible Matchmaker Discount" + (f" ({' • '.join(mm_bits)})" if mm_bits else '')
    else:
        aud_meta_parts = [p for p in (audible_price, rt_lbl, f"Narrated by {audible_narrator}" if audible_narrator else '') if p]
        aud_tooltip = "Available for purchase on Audible" + (f" ({' • '.join(aud_meta_parts)})" if aud_meta_parts else '')
    if audible_asin:
        aud_tooltip += f" — ASIN: {audible_asin}"
    ku_tooltip = (
        "Available on Amazon Kindle+ WITH Included Audible Audiobook"
        if is_ku_audio
        else "Available on Amazon Kindle+ (Kindle Unlimited)"
    )
    if amazon_price:
        ku_tooltip += f" (or {amazon_price} to buy)"
    if amazon_asin:
        ku_tooltip += f" — ASIN: {amazon_asin}"
    if ku_greyed_out:
        ku_tooltip += " • Greyed out because you already have both the Book and Audiobook in MyLibrary"

    s_title = str(series_title or '').strip()
    s_pos = str(series_position or '').strip()
    s_tot = int(series_total or 0)
    s_asin = str(series_asin or '').strip()
    series_badge = ''
    series_tooltip = ''
    series_search_q = ''
    series_amazon_url = f"https://www.amazon.com/dp/{s_asin}" if s_asin.startswith('B0') else ''
    if s_title:
        clean_q_title = s_title.replace('"', '')
        series_search_q = f'series:"{clean_q_title}"'
        if s_pos:
            if s_pos.lower() in ('collection', 'omnibus'):
                series_badge = f"{s_title} ({s_pos})"
                series_tooltip = f"Series Collection: {s_title} — Click to view all books in this series in MyLibrary"
            elif s_tot > 0:
                series_badge = f"{s_title} • Book {s_pos} of {s_tot}"
                series_tooltip = f"Book {s_pos} of {s_tot} in the '{s_title}' series — Click to view all books in this series in MyLibrary"
            else:
                series_badge = f"{s_title} • Book {s_pos}"
                series_tooltip = f"Book {s_pos} in the '{s_title}' series — Click to view all books in this series in MyLibrary"
        elif s_tot > 0:
            series_badge = f"{s_title} ({s_tot} books)"
            series_tooltip = f"Part of the '{s_title}' series ({s_tot} books) — Click to view all books in this series in MyLibrary"
        else:
            series_badge = f"Series: {s_title}"
            series_tooltip = f"Part of the '{s_title}' series — Click to view all books in this series in MyLibrary"
        if series_state_note:
            series_tooltip = f"{series_state_note} • {series_tooltip}"

    return {
        'checked': checked,
        'is_kindle_plus': bool(is_ku),
        'is_kindle_plus_audio': bool(is_ku_audio),
        'ku_greyed_out': bool(ku_greyed_out),
        'is_audible_purchasable': bool(is_audible_buy),
        'amazon_asin': amazon_asin,
        'amazon_price': amazon_price,
        'amazon_url': amazon_url,
        'ku_tooltip': ku_tooltip,
        'audible_asin': audible_asin,
        'audible_price': eff_price,
        'is_matchmaker_deal': is_mm,
        'matchmaker_price': matchmaker_price if is_mm else '',
        'matchmaker_list_price': matchmaker_list_price if (is_mm and matchmaker_list_price != matchmaker_price) else '',
        'matchmaker_savings': matchmaker_savings if is_mm else '',
        'prev_matchmaker_price': prev_matchmaker_price if (is_mm and price_dropped) else '',
        'price_dropped': bool(is_mm and price_dropped),
        'audible_runtime_min': int(audible_runtime_min or 0),
        'audible_runtime_label': rt_lbl,
        'audible_narrator': audible_narrator,
        'audible_url': audible_url,
        'audible_tooltip': aud_tooltip,
        'series_title': s_title,
        'series_position': s_pos,
        'series_total': s_tot,
        'series_asin': s_asin,
        'series_badge': series_badge,
        'series_tooltip': series_tooltip,
        'series_search_q': series_search_q,
        'series_amazon_url': series_amazon_url,
        'series_read_state': series_read_state,
    }


def _extract_item_fallback_series(it: CatalogItem) -> Tuple[str, str, int]:
    """
    Extract parenthetical series title & book number directly from `it.title` (or attached ebook filenames)
    so series badges appear immediately even before the background crawler visits the item!
    Also handles 'Book 7 in the Changed Course series' subtitles.
    """
    candidates = [str(getattr(it, 'title', '') or '')]
    try:
        for f in it.files.all():
            if f.file_name and not str(f.file_path or '').startswith('/audiobooks/'):
                candidates.append(str(f.file_name))
    except Exception:
        pass

    for txt in candidates:
        st, sp, tot = _extract_series_from_parenthetical_title(txt)
        if st:
            return st, sp, tot
        m_in = re.search(
            r'\bBook\s+(\d+(?:\.\d+)?)\s+(?:in|of)\s+(?:the\s+)?([A-Z0-9][^_.,:;()]{2,80}?)\s+series\b',
            txt,
            flags=re.I,
        )
        if m_in:
            return _clean_series_title(m_in.group(2)), _normalize_series_position(m_in.group(1)), 0
    return '', '', 0


def get_availability_map_for_items(items: Iterable[CatalogItem]) -> Dict[str, Dict[str, Any]]:
    """
    Batch-load `catalog_book_availability` flags for a page of `CatalogItem` objects in 1 indexed query (< 2ms),
    automatically greying out `Kindle+` when both Book & Audiobook exist, resolving series next-to-read state,
    and falling back to parenthetical series info in titles for items not yet checked by the crawler.
    """
    item_list = [it for it in items if getattr(it, 'item_type', '') in ('BOOK', 'AUDIOBOOK')]
    if not item_list:
        return {}
    ensure_store_availability_tables()
    excl = get_already_ku_or_audio_exclusion_sets()

    id_map = {str(it.id): it for it in item_list}
    uuid_list = [it.id for it in item_list]
    out: Dict[str, Dict[str, Any]] = {}
    rows = []
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT catalog_item_id, is_kindle_plus, is_kindle_plus_audio, is_audible_purchasable,
                       amazon_asin, amazon_price, audible_asin, audible_price,
                       audible_runtime_min, audible_narrator,
                       series_title, series_position, series_total, series_asin, check_status,
                       is_matchmaker_deal, matchmaker_price, matchmaker_list_price, matchmaker_savings,
                       prev_matchmaker_price, matchmaker_price_dropped_at
                  FROM catalog_book_availability
                 WHERE catalog_item_id = ANY(%s)
                """,
                [uuid_list],
            )
            rows = cur.fetchall()
    except Exception:
        rows = []

    row_by_cid: Dict[str, Tuple[Any, ...]] = {str(r[0]): r for r in rows}
    fallback_series_by_cid: Dict[str, Tuple[str, str, int]] = {}
    all_page_series_titles: List[str] = []

    for cid, it in id_map.items():
        r = row_by_cid.get(cid)
        s_t = str(r[10] or '').strip() if r else ''
        if not s_t:
            fb_t, fb_p, fb_tot = _extract_item_fallback_series(it)
            if fb_t:
                fallback_series_by_cid[cid] = (fb_t, fb_p, fb_tot)
                s_t = fb_t
        if s_t:
            all_page_series_titles.append(s_t)

    series_summary_map = compute_series_read_states_for_titles(all_page_series_titles) if all_page_series_titles else {}

    for cid, it in id_map.items():
        r = row_by_cid.get(cid)
        fb = fallback_series_by_cid.get(cid)
        if not r and not fb:
            continue

        if r:
            (
                _, is_ku, is_ku_audio, is_aud_buy,
                amz_asin, amz_price, aud_asin, aud_price, aud_rt, aud_narr,
                ser_title, ser_pos, ser_tot, ser_asin, chk_st,
                is_mm_deal, mm_price, mm_list_price, mm_savings,
                prev_mm_price, mm_dropped_at,
            ) = r
            is_checked = (chk_st != 'SKIPPED_ALREADY_OWNED')
        else:
            is_ku = is_ku_audio = is_aud_buy = is_mm_deal = False
            amz_asin = amz_price = aud_asin = aud_price = aud_narr = ser_asin = ''
            mm_price = mm_list_price = mm_savings = prev_mm_price = ''
            mm_dropped_at = None
            aud_rt = 0
            ser_title, ser_pos, ser_tot = '', '', 0
            is_checked = False

        if not ser_title and fb:
            ser_title, ser_pos, ser_tot = fb

        if ser_title and not int(ser_tot or 0):
            s_info = series_summary_map.get(ser_title.strip().lower()) or {}
            if s_info.get('max_series_total'):
                ser_tot = int(s_info['max_series_total'])

        has_book_copy, has_audio_copy = _evaluate_item_book_and_audio_presence(it, cid, excl)
        if cid in excl['already_ku_ids'] or cid in excl['already_ku_audio_ids'] or (has_audio_copy and not has_book_copy):
            is_ku = False
            is_ku_audio = False
        if has_audio_copy or not has_book_copy:
            is_aud_buy = False
            is_mm_deal = False
        if is_ku_audio:
            is_mm_deal = False
        ku_greyed = bool((is_ku or is_ku_audio) and has_book_copy and has_audio_copy)
        ser_state, ser_note = resolve_item_series_read_state(
            cid, ser_title or '', ser_pos or '', series_summary_map
        )
        out[cid] = format_availability_badge_dict(
            cid=cid,
            title=it.title or '',
            is_ku=bool(is_ku),
            is_ku_audio=bool(is_ku_audio),
            is_audible_buy=bool(is_aud_buy),
            amazon_asin=amz_asin or '',
            amazon_price=amz_price or '',
            audible_asin=aud_asin or '',
            audible_price=aud_price or '',
            audible_runtime_min=int(aud_rt or 0),
            audible_narrator=aud_narr or '',
            is_matchmaker_deal=bool(is_mm_deal),
            matchmaker_price=mm_price or '',
            matchmaker_list_price=mm_list_price or '',
            matchmaker_savings=mm_savings or '',
            prev_matchmaker_price=prev_mm_price or '',
            price_dropped=bool(prev_mm_price and mm_dropped_at is not None),
            series_title=ser_title or '',
            series_position=ser_pos or '',
            series_total=int(ser_tot or 0),
            series_asin=ser_asin or '',
            ku_greyed_out=ku_greyed,
            series_read_state=ser_state,
            series_state_note=ser_note,
            checked=is_checked,
        )
    return out


def get_next_up_in_series_shelf_ids(force_refresh: bool = False) -> List[str]:
    """
    Return ordered `CatalogItem` IDs representing the NEXT unread installment for every
    series where at least one book has already been read.
    """
    now_m = time.monotonic()
    cached = _AVAIL_SHELF_IDS_CACHE.get('next_in_series')
    if not force_refresh and cached is not None and now_m < cached[0]:
        return cached[1]

    ensure_store_availability_tables()
    read_ids = get_read_catalog_item_ids_set()
    if not read_ids:
        _AVAIL_SHELF_IDS_CACHE['next_in_series'] = (now_m + 60.0, [])
        return []

    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT catalog_item_id, series_title, series_position, series_total
                  FROM catalog_book_availability
                 WHERE series_title <> ''
                """
            )
            rows = cur.fetchall()
    except Exception:
        return []

    by_series: Dict[str, List[Tuple[str, str, Optional[float], Optional[float]]]] = {}
    for cid_raw, s_title, s_pos, _s_tot in rows:
        st_clean = str(s_title or '').strip()
        if not st_clean:
            continue
        s_low = st_clean.lower()
        p_start, p_end = _parse_series_pos_bounds(s_pos or '')
        by_series.setdefault(s_low, []).append((str(cid_raw), st_clean, p_start, p_end))

    picked: List[Tuple[str, float, str]] = []
    for s_low, members in by_series.items():
        if not any(cid in read_ids for (cid, _, _, _) in members):
            continue
        read_ends = [p_end for (cid, _, _, p_end) in members if cid in read_ids and p_end is not None]
        read_pos_set = set()
        for cid, _, p_start, p_end in members:
            if cid in read_ids:
                if p_start is not None:
                    read_pos_set.add(p_start)
                if p_end is not None:
                    read_pos_set.add(p_end)

        unread = [
            (cid, st_lbl, p_start)
            for (cid, st_lbl, p_start, _) in members
            if cid not in read_ids and not (p_start is not None and p_start in read_pos_set)
        ]
        if not unread:
            continue

        max_read = max(read_ends) if read_ends else None
        after_max = [u for u in unread if u[2] is not None and (max_read is None or u[2] > max_read)]
        if after_max:
            best = min(after_max, key=lambda u: u[2] if u[2] is not None else 99999.0)
        else:
            best = min(unread, key=lambda u: u[2] if u[2] is not None else 99999.0)
        picked.append((s_low, best[2] if best[2] is not None else 99999.0, best[0]))

    picked.sort(key=lambda x: (x[0], x[1]))
    out_ids = [x[2] for x in picked]
    _AVAIL_SHELF_IDS_CACHE['next_in_series'] = (now_m + 60.0, out_ids)
    return out_ids


def get_store_availability_counts(force_refresh: bool = False) -> Dict[str, int]:
    """
    Fast (< 3ms) partial-index count of flagged books for left-sidebar Virtual Bookshelves,
    subtracting any IDs that subsequently became owned/borrowed Kindle+ or NAS Audiobooks.
    """
    now_m = time.monotonic()
    exp_at = float(_AVAIL_COUNTS_CACHE.get('expires_at') or 0.0)
    if not force_refresh and now_m < exp_at:
        return _AVAIL_COUNTS_CACHE['data']

    if not force_refresh and exp_at == 0.0:
        disk = _load_fast_sets_disk_cache()
        disk_cnts = disk.get('avail_counts')
        if isinstance(disk_cnts, dict) and 'ku_any_count' in disk_cnts:
            age = max(0.0, time.time() - float(disk.get('avail_counts_saved_at') or disk.get('saved_at') or 0.0))
            _AVAIL_COUNTS_CACHE['data'] = dict(disk_cnts)
            if age < 180.0:
                _AVAIL_COUNTS_CACHE['expires_at'] = now_m + (180.0 - age)
                return _AVAIL_COUNTS_CACHE['data']
            exp_at = 1.0  # Trigger async stale-while-revalidate below

    if not force_refresh and exp_at > 0.0 and _AVAIL_COUNTS_CACHE.get('data'):
        if not _AVAIL_COUNTS_CACHE.get('_refreshing'):
            _AVAIL_COUNTS_CACHE['_refreshing'] = True

            def _bg_refresh_avail_counts():
                try:
                    get_store_availability_counts(force_refresh=True)
                except Exception:
                    pass
                finally:
                    _AVAIL_COUNTS_CACHE['_refreshing'] = False
                    try:
                        from .pg_scanner_db import close_thread_scanner_db
                        close_thread_scanner_db()
                    except Exception:
                        pass

            threading.Thread(target=_bg_refresh_avail_counts, daemon=True).start()
        return _AVAIL_COUNTS_CACHE['data']

    ensure_store_availability_tables()
    excl = get_already_ku_or_audio_exclusion_sets()
    ku_excl = excl['already_ku_ids'] | excl['already_ku_audio_ids']
    aud_excl = excl['already_has_audio_ids'] | ku_excl

    import uuid as _uuid_cnt

    def _to_uuid_list(str_set: Set[str]) -> List[_uuid_cnt.UUID]:
        res_u: List[_uuid_cnt.UUID] = []
        for s in str_set:
            try:
                res_u.append(_uuid_cnt.UUID(str(s)))
            except ValueError:
                continue
        return res_u

    ku_excl_u = _to_uuid_list(ku_excl)
    aud_excl_u = _to_uuid_list(aud_excl)

    checked_total = 0
    ku_any_cnt = 0
    ku_only_cnt = 0
    ku_audio_cnt = 0
    aud_cnt = 0
    mm_cnt = 0
    series_cnt = 0
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM catalog_book_availability")
            r0 = cur.fetchone()
            checked_total = int(r0[0] or 0) if r0 else 0

            cur.execute(
                "SELECT COUNT(*) FROM catalog_book_availability "
                "WHERE is_kindle_plus = TRUE AND NOT (catalog_item_id = ANY(%s))",
                [aud_excl_u],
            )
            ku_any_cnt = int((cur.fetchone() or [0])[0] or 0)

            cur.execute(
                "SELECT COUNT(*) FROM catalog_book_availability "
                "WHERE is_kindle_plus_audio = TRUE AND NOT (catalog_item_id = ANY(%s))",
                [aud_excl_u],
            )
            ku_audio_cnt = int((cur.fetchone() or [0])[0] or 0)

            cur.execute(
                "SELECT COUNT(*) FROM catalog_book_availability "
                "WHERE is_kindle_plus = TRUE AND is_kindle_plus_audio = FALSE AND NOT (catalog_item_id = ANY(%s))",
                [aud_excl_u],
            )
            ku_only_cnt = int((cur.fetchone() or [0])[0] or 0)

            cur.execute(
                "SELECT COUNT(*) FROM catalog_book_availability "
                "WHERE is_audible_purchasable = TRUE AND NOT (catalog_item_id = ANY(%s))",
                [aud_excl_u],
            )
            aud_cnt = int((cur.fetchone() or [0])[0] or 0)

            cur.execute(
                "SELECT COUNT(*) FROM catalog_book_availability "
                "WHERE is_matchmaker_deal = TRUE AND is_kindle_plus_audio = FALSE AND NOT (catalog_item_id = ANY(%s))",
                [aud_excl_u],
            )
            mm_cnt = int((cur.fetchone() or [0])[0] or 0)

            cur.execute("SELECT COUNT(*) FROM catalog_book_availability WHERE series_title <> ''")
            series_cnt = int((cur.fetchone() or [0])[0] or 0)
    except Exception:
        pass

    try:
        next_in_series_cnt = len(get_next_up_in_series_shelf_ids(force_refresh=force_refresh))
    except Exception:
        next_in_series_cnt = 0

    data = {
        'checked_total': checked_total,
        'ku_any_count': ku_any_cnt,
        'ku_only_count': ku_only_cnt,
        'ku_audio_count': ku_audio_cnt,
        'audible_purchasable_count': aud_cnt,
        'matchmaker_count': mm_cnt,
        'series_count': series_cnt,
        'next_in_series_count': next_in_series_cnt,
    }
    _AVAIL_COUNTS_CACHE['expires_at'] = now_m + 180.0
    _AVAIL_COUNTS_CACHE['data'] = data
    _save_fast_sets_disk_cache({
        'avail_counts': data,
        'avail_counts_saved_at': time.time(),
    })
    return data


_AVAIL_SHELF_IDS_CACHE: Dict[str, Tuple[float, List[str]]] = {}


def build_store_availability_q_filter(mode: str):
    """
    Build a fast primary-key `Q` filter on `CatalogItem` using pre-filtered eligible UUIDs
    from `catalog_book_availability` so PostgreSQL drives a Bitmap Index Scan on `catalog_catalogitem_pkey`
    in < 5ms instead of scanning 979,000+ rows.
    """
    from django.db.models import Q
    ids = get_store_availability_shelf_ids(mode)
    if not ids:
        return Q(pk__in=[])
    return Q(item_type='BOOK', id__in=ids)


def get_store_availability_shelf_ids(mode: str, force_refresh: bool = False, mm_filter: str = '') -> List[str]:
    """
    Return ordered eligible `CatalogItem` IDs for:
      - `avail_ku`: Available on Kindle+ (excluding items already owned/borrowed on Kindle+)
      - `avail_ku_audio`: Available on Kindle+ WITH Included Audiobook
      - `matchmaker_deals`: Kindle Matchmaker discounted Audible deals (`mm_filter`: '', 'under4', 'under8', 'dropped')
      - `avail_audible`: Audiobook Available for Purchase on Audible
      - `book_series`: Books part of a named book series
    """
    m = (mode or '').strip().lower()
    mmf = (mm_filter or '').strip().lower() if m == 'matchmaker_deals' else ''
    if m == 'next_in_series':
        return get_next_up_in_series_shelf_ids(force_refresh=force_refresh)
    cache_key = f"{m}:{mmf}" if mmf else m
    now_m = time.monotonic()
    cached = _AVAIL_SHELF_IDS_CACHE.get(cache_key)
    if not force_refresh and cached is not None and now_m < cached[0]:
        return cached[1]

    ensure_store_availability_tables()
    excl = get_already_ku_or_audio_exclusion_sets()
    ku_excl = excl['already_ku_ids'] | excl['already_ku_audio_ids']
    aud_excl = excl['already_has_audio_ids'] | ku_excl

    if m in ('book_series', 'has_series', 'series'):
        where_sql = "series_title <> ''"
        order_sql = "LOWER(series_title) ASC, NULLIF(substring(series_position from '^[0-9]+(?:\\.[0-9]+)?'), '')::numeric ASC NULLS LAST, checked_at DESC"
        drop_set: Set[str] = set()
    elif m == 'avail_ku_audio':
        where_sql = 'is_kindle_plus_audio = TRUE'
        order_sql = 'checked_at DESC'
        drop_set = aud_excl
    elif m == 'matchmaker_deals':
        price_num_expr = "NULLIF(substring(matchmaker_price from '[0-9]+(?:\\.[0-9]+)?'), '')::numeric"
        where_sql = 'is_matchmaker_deal = TRUE AND is_kindle_plus_audio = FALSE'
        if mmf == 'under4':
            where_sql += f" AND {price_num_expr} IS NOT NULL AND {price_num_expr} <= 3.99"
        elif mmf == 'under8':
            where_sql += f" AND {price_num_expr} IS NOT NULL AND {price_num_expr} <= 7.49"
        elif mmf == 'dropped':
            where_sql += " AND prev_matchmaker_price <> '' AND matchmaker_price_dropped_at IS NOT NULL"
        order_sql = f"{price_num_expr} ASC NULLS LAST, checked_at DESC"
        drop_set = aud_excl
    elif m == 'avail_audible':
        where_sql = 'is_audible_purchasable = TRUE'
        order_sql = 'checked_at DESC'
        drop_set = aud_excl
    else:
        where_sql = 'is_kindle_plus = TRUE'
        order_sql = 'checked_at DESC'
        drop_set = aud_excl

    try:
        with connection.cursor() as cur:
            cur.execute(
                f"SELECT catalog_item_id FROM catalog_book_availability "
                f"WHERE {where_sql} ORDER BY {order_sql}"
            )
            out_ids = [str(r[0]) for r in cur.fetchall() if str(r[0]) not in drop_set]
        _AVAIL_SHELF_IDS_CACHE[cache_key] = (now_m + 15.0, out_ids)
        return out_ids
    except Exception:
        return []


def get_next_avail_ku_audio_candidates(
    limit: int = 35,
    mode: str = 'avail_ku_audio',
    prefer_item_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Return the next `limit` books from the `avail_ku_audio` (`kindle+ Audio Available`) or
    `avail_ku` (`kindle+ Available`) shelf that have a valid Amazon `B0...` ASIN and are NOT
    already in `/audiobooks` (excluding TTS `[Read-to-Me]` copies) or `ku_history`, prioritizing:
      0. Interesting books (kept in Interesting after checkout),
      1. Currently Reading (`0% < progress < 99%` across Moon+, Kindle, or Audiobook),
      2. Converted Read-to-Me TTS audiobooks (to upgrade to real narrations),
      3. Any `prefer_item_ids` currently displayed on the user's filtered/sorted page,
      4. Remaining eligible shelf items (`checked_at DESC`).
    """
    ensure_store_availability_tables()
    excl = get_already_ku_or_audio_exclusion_sets(force_refresh=True, allow_blocking=True)
    drop_set = excl['already_has_audio_ids'] | excl['already_ku_ids'] | excl['already_ku_audio_ids']

    try:
        from .opds import get_ku_priority_item_id_sets
        prio = get_ku_priority_item_id_sets()
    except Exception:
        prio = {
            'interesting_ids': set(),
            'reading_ids': set(),
            'converted_rtm_ids': set(),
            'interesting_asins': set(),
            'reading_asins': set(),
            'converted_rtm_asins': set(),
        }

    prefer_rank: Dict[str, int] = {}
    for idx, pid in enumerate(prefer_item_ids or []):
        ps = str(pid or '').strip()
        if ps and ps not in prefer_rank:
            prefer_rank[ps] = idx

    where_col = 'a.is_kindle_plus = TRUE' if str(mode or '').strip().lower() == 'avail_ku' else 'a.is_kindle_plus_audio = TRUE'
    raw_rows: List[Tuple[Any, ...]] = []
    active_ku_asins: Set[str] = set()
    try:
        with connection.cursor() as cur:
            cur.execute(
                f"""
                SELECT a.catalog_item_id, a.amazon_asin, a.audible_asin, a.series_title, c.title, c.authors, a.is_kindle_plus_audio, a.checked_at
                FROM catalog_book_availability a
                JOIN catalog_catalogitem c ON c.id = a.catalog_item_id
                WHERE {where_col}
                  AND a.amazon_asin ~ '^B[0-9A-Z]{{9}}$'
                ORDER BY a.checked_at DESC
                """
            )
            raw_rows = cur.fetchall()
            try:
                cur.execute("SELECT UPPER(asin) FROM catalog_ku_borrowed_items WHERE in_mylibrary_audiobook = TRUE OR status = 'Current'")
                active_ku_asins = {str(r[0] or '').strip().upper() for r in cur.fetchall() if r[0]}
            except Exception:
                active_ku_asins = set()
    except Exception:
        raw_rows = []

    nas_audio_codes: Set[str] = set()
    nas_audio_norm_pairs: List[Tuple[str, Set[str]]] = []
    try:
        from .opds import _build_local_nas_only_audio_lookup
        nas_lk = _build_local_nas_only_audio_lookup(exclude_read_to_me=True)
        code_map = nas_lk.get('audio_by_code') or nas_lk.get('by_code') or {}
        norm_map = nas_lk.get('audio_by_norm') or nas_lk.get('by_norm') or {}
        nas_audio_codes = {str(k or '').strip().upper() for k in code_map.keys() if k}
        for nt_k, entries_l in norm_map.items():
            for ent in (entries_l or []):
                if isinstance(ent, (tuple, list)) and len(ent) >= 2:
                    nas_audio_norm_pairs.append((nt_k, set(ent[1] or set())))
    except Exception:
        pass
    nas_by_norm_map: Dict[str, List[Set[str]]] = {}
    for nt_k, s_set in nas_audio_norm_pairs:
        nas_by_norm_map.setdefault(nt_k, []).append(s_set)

    eligible: List[Dict[str, Any]] = []
    seen_asins: Set[str] = set()
    for cid_val, amz_asin, aud_asin, ser_title, title, authors, has_aud, _chk_at in raw_rows:
        cid_s = str(cid_val)
        if cid_s in drop_set:
            continue
        asin_u = str(amz_asin or '').strip().upper()
        aud_asin_u = str(aud_asin or '').strip().upper()
        if not asin_u or asin_u in seen_asins or asin_u in active_ku_asins:
            continue
        if asin_u in nas_audio_codes or (aud_asin_u and aud_asin_u in nas_audio_codes):
            continue
        ser_t_low = str(ser_title or '').lower()
        t_low = str(title or '').lower()
        if any((f_ed in ser_t_low and f_ed not in t_low) for f_ed in _FOREIGN_EDITION_MARKERS):
            continue
        # Belt-and-suspenders title + author surname check against real local /audiobooks
        b_norm = _norm_base_title(title)
        if b_norm and b_norm in nas_by_norm_map:
            b_surn = _extract_author_surnames(authors)
            if any((not b_surn or not a_s or bool(b_surn & a_s)) for a_s in nas_by_norm_map[b_norm]):
                continue
        seen_asins.add(asin_u)
        is_intr = bool(cid_s in prio['interesting_ids'] or asin_u in prio['interesting_asins'])
        is_read = bool(cid_s in prio['reading_ids'] or asin_u in prio['reading_asins'])
        is_rtm = bool(cid_s in prio['converted_rtm_ids'] or asin_u in prio['converted_rtm_asins'])
        tier = 0 if is_intr else (1 if is_read else (2 if is_rtm else 3))
        prio_reason = 'interesting' if is_intr else ('reading' if is_read else ('read_to_me' if is_rtm else ''))
        eligible.append({
            'catalog_item_id': cid_s,
            'asin': asin_u,
            'title': str(title or '').strip(),
            'author': str(authors or '').strip(),
            'has_audiobook': bool(has_aud),
            'is_interesting': is_intr,
            'is_reading': is_read,
            'is_converted_read_to_me': is_rtm,
            'priority_reason': prio_reason,
            '_tier': tier,
            '_pref': prefer_rank.get(cid_s, 999999),
            '_ord': len(eligible),
        })

    eligible.sort(key=lambda r: (r['_tier'], r['_pref'], r['_ord']))
    lim = max(1, min(int(limit or 35), 200))
    out_items = [
        {
            'asin': r['asin'],
            'title': r['title'],
            'author': r['author'],
            'has_audiobook': r['has_audiobook'],
            'catalog_item_id': r['catalog_item_id'],
            'is_interesting': r['is_interesting'],
            'is_reading': r['is_reading'],
            'is_converted_read_to_me': r['is_converted_read_to_me'],
            'priority_reason': r['priority_reason'],
        }
        for r in eligible[:lim]
    ]
    return {
        'ok': True,
        'source': mode,
        'total_missing_audio': len(eligible),
        'interesting_count': sum(1 for r in eligible if r['is_interesting']),
        'reading_count': sum(1 for r in eligible if r['is_reading']),
        'converted_read_to_me_count': sum(1 for r in eligible if r['is_converted_read_to_me']),
        'count': len(out_items),
        'items': out_items,
    }


def save_matchmaker_deals_to_availability(
    deals: List[Dict[str, Any]],
    reset_existing: bool = False,
    is_final_chunk: bool = True,
) -> Dict[str, Any]:
    """
    Link scraped Amazon Audible Matchmaker discounted upgrade offers to `CatalogItem(item_type='BOOK')`
    rows in `bookdb` and upsert `catalog_book_availability` (`is_matchmaker_deal`, `matchmaker_price`,
    `matchmaker_list_price`, `matchmaker_savings`, `audible_asin`, `audible_narrator`).
    """
    import json as _json_mm
    import uuid as _uuid_mm
    from django.db.models.functions import Upper
    from .opds import _get_amazon_state_file_path, _norm_lookup_str

    ensure_store_availability_tables()

    if reset_existing:
        try:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM catalog_book_availability
                     WHERE is_matchmaker_deal = TRUE
                       AND amazon_checked = FALSE
                    """
                )
                cur.execute(
                    """
                    UPDATE catalog_book_availability
                       SET audible_asin = CASE WHEN audible_price = matchmaker_price THEN '' ELSE audible_asin END,
                           audible_price = CASE WHEN audible_price = matchmaker_price THEN '' ELSE audible_price END,
                           is_audible_purchasable = CASE WHEN audible_price = matchmaker_price THEN FALSE ELSE is_audible_purchasable END,
                           is_matchmaker_deal = FALSE,
                           matchmaker_price = '',
                           matchmaker_list_price = '',
                           matchmaker_savings = ''
                     WHERE is_matchmaker_deal = TRUE
                    """
                )
        except Exception:
            pass

    if not deals:
        invalidate_store_availability_caches()
        cnts = get_store_availability_counts(force_refresh=True)
        return {
            'ok': True,
            'total_offers': 0,
            'matched_catalog_books': 0,
            'active_matchmaker_deals': cnts.get('matchmaker_count', 0),
            'already_have_audio': 0,
            'free_in_ku_audio': 0,
        }

    # 1. Collect candidate ASINs, synced Amazon state CatalogItem UUIDs, and upper titles
    all_codes: Set[str] = set()
    upper_titles: Set[str] = set()
    parsed_deals: List[Dict[str, Any]] = []

    for d in deals:
        if not isinstance(d, dict):
            continue
        asin = re.sub(r'[^A-Za-z0-9]', '', str(d.get('asin') or '')).upper()
        alt_list = [
            re.sub(r'[^A-Za-z0-9]', '', str(x or '')).upper()
            for x in (d.get('alt_asins') or [])
            if x
        ]
        codes = {c for c in ([asin] + alt_list) if c}
        all_codes.update(codes)
        title = str(d.get('title') or '').strip()
        if not title:
            continue
        title_no_ellip = re.sub(r'\.{2,}\s*$', '', title).strip()
        base_t = re.split(r'[:(\[\-–—]', title_no_ellip, maxsplit=1)[0].strip()
        for t_cand in (title, title_no_ellip, base_t):
            if len(t_cand) >= 3:
                upper_titles.add(t_cand.upper())
        author = str(d.get('author') or d.get('authors') or '').strip()
        if author.lower() in ('unknown author', 'unknown'):
            author = ''
        raw_sav = re.sub(r'\s+', ' ', str(d.get('savings') or '')).strip()
        parsed_deals.append({
            'asin': asin,
            'codes': codes,
            'title': title,
            'title_prefix_norm': _norm_lookup_str(title_no_ellip),
            'is_truncated': title.endswith('...'),
            'norm_full': _norm_lookup_str(title_no_ellip),
            'norm_base': _norm_base_title(title_no_ellip),
            'author': author,
            'surnames': _extract_author_surnames(author),
            'narrator': re.sub(r'\s+', ' ', str(d.get('narrator') or '')).strip()[:250],
            'upgrade_price': re.sub(r'\s+', ' ', str(d.get('upgrade_price') or '')).strip()[:30],
            'list_price': re.sub(r'\s+', ' ', str(d.get('list_price') or '')).strip()[:30],
            'savings': raw_sav[:60],
        })

    # Load synced Amazon Kindle state & KU history to map Kindle titles/ASINs -> real Author + CatalogItem UUIDs
    amz_recs_by_norm: Dict[str, List[Dict[str, str]]] = {}
    amz_cids_by_asin: Dict[str, str] = {}
    cand_uuids: Set[_uuid_mm.UUID] = set()
    try:
        st_p = _get_amazon_state_file_path()
        if st_p.exists():
            for rec in (_json_mm.loads(st_p.read_text(encoding='utf-8')) or []):
                if not isinstance(rec, dict) or rec.get('is_missing_owned'):
                    continue
                rcid = str(rec.get('catalog_item_id') or '').strip()
                ra = str(rec.get('asin') or '').strip().upper()
                rt = str(rec.get('title') or '').strip()
                rauth = str(rec.get('authors') or rec.get('author') or '').strip()
                if ra and rcid:
                    amz_cids_by_asin[ra] = rcid
                    if ra in all_codes:
                        try:
                            cand_uuids.add(_uuid_mm.UUID(rcid))
                        except ValueError:
                            pass
                rnt = _norm_base_title(rt)
                if rnt:
                    amz_recs_by_norm.setdefault(rnt, []).append({
                        'cid': rcid,
                        'asin': ra,
                        'title_norm': _norm_lookup_str(rt),
                        'author': rauth,
                    })
    except Exception:
        pass

    # Also consult catalog_ku_borrowed_items for Kindle+ borrowed books eligible for Matchmaker
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT UPPER(asin), title, author FROM catalog_ku_borrowed_items")
            for k_asin, k_title, k_auth in cur.fetchall():
                knt = _norm_base_title(k_title or '')
                if knt:
                    amz_recs_by_norm.setdefault(knt, []).append({
                        'cid': '',
                        'asin': str(k_asin or '').strip().upper(),
                        'title_norm': _norm_lookup_str(k_title or ''),
                        'author': str(k_auth or '').strip(),
                    })
    except Exception:
        pass

    for pd in parsed_deals:
        direct_cids: List[str] = []
        for cd in list(pd['codes']):
            if cd in amz_cids_by_asin:
                direct_cids.append(amz_cids_by_asin[cd])
        for rec in (amz_recs_by_norm.get(pd['norm_base']) or []):
            t_pre = pd['title_prefix_norm']
            r_tn = rec['title_norm']
            r_surn = _extract_author_surnames(rec['author'])
            if pd['surnames']:
                if r_surn and not (pd['surnames'] & r_surn):
                    continue
                if t_pre and r_tn and not (r_tn == t_pre or r_tn.startswith(t_pre) or pd['norm_base'] == _norm_base_title(rec['title_norm'])):
                    continue
            else:
                # Author unknown on Matchmaker record: require full title match or truncated prefix match (never short r_tn prefix of long t_pre!)
                if not t_pre or not r_tn:
                    continue
                if not (r_tn == t_pre or (pd['is_truncated'] and len(t_pre) >= 12 and r_tn.startswith(t_pre))):
                    continue
            if not pd['author'] and rec['author'] and rec['author'].lower() not in ('unknown author', 'unknown'):
                pd['author'] = rec['author']
                pd['surnames'] = r_surn
            if rec['asin']:
                pd['codes'].add(rec['asin'])
                all_codes.add(rec['asin'])
            if rec['cid']:
                direct_cids.append(rec['cid'])
                try:
                    cand_uuids.add(_uuid_mm.UUID(rec['cid']))
                except ValueError:
                    pass
        pd['direct_amz_cids'] = direct_cids

    books_by_id: Dict[str, CatalogItem] = {}
    books_by_code: Dict[str, List[CatalogItem]] = {}
    books_by_base: Dict[str, List[CatalogItem]] = {}

    def _idx_book(it_b: CatalogItem) -> None:
        if it_b.item_type != 'BOOK':
            return
        cid_s = str(it_b.id)
        if cid_s in books_by_id:
            return
        books_by_id[cid_s] = it_b
        for cd in (it_b.asin, it_b.isbn):
            cu = re.sub(r'[^A-Za-z0-9]', '', str(cd or '')).upper()
            if cu:
                books_by_code.setdefault(cu, []).append(it_b)
        nb = _norm_base_title(it_b.title or '')
        if nb:
            books_by_base.setdefault(nb, []).append(it_b)

    only_cols = ('id', 'item_type', 'title', 'authors', 'asin', 'isbn')
    if cand_uuids:
        u_list = list(cand_uuids)
        for i in range(0, len(u_list), 500):
            for it_b in CatalogItem.objects.filter(id__in=u_list[i : i + 500], item_type='BOOK').only(*only_cols).order_by():
                _idx_book(it_b)

    if all_codes:
        c_list = list(all_codes)
        for i in range(0, len(c_list), 500):
            chk = c_list[i : i + 500]
            for it_b in CatalogItem.objects.filter(asin__in=chk, item_type='BOOK').only(*only_cols).order_by():
                _idx_book(it_b)
            for it_b in CatalogItem.objects.filter(isbn__in=chk, item_type='BOOK').only(*only_cols).order_by():
                _idx_book(it_b)

    # Also match via catalog_book_availability.audible_asin or amazon_asin
    if all_codes:
        try:
            with connection.cursor() as cur:
                c_list = list(all_codes)
                cur.execute(
                    """
                    SELECT catalog_item_id, UPPER(amazon_asin), UPPER(audible_asin)
                      FROM catalog_book_availability
                     WHERE UPPER(amazon_asin) = ANY(%s) OR UPPER(audible_asin) = ANY(%s)
                    """,
                    [c_list, c_list],
                )
                av_rows = cur.fetchall()
            av_uuids = [r[0] for r in av_rows]
            for i in range(0, len(av_uuids), 500):
                for it_b in CatalogItem.objects.filter(id__in=av_uuids[i : i + 500], item_type='BOOK').only(*only_cols).order_by():
                    _idx_book(it_b)
            for cid_u, a_amz, a_aud in av_rows:
                it_b = books_by_id.get(str(cid_u))
                if it_b:
                    if a_amz:
                        books_by_code.setdefault(a_amz, []).append(it_b)
                    if a_aud:
                        books_by_code.setdefault(a_aud, []).append(it_b)
        except Exception:
            pass

    if upper_titles:
        ut_list = list(upper_titles)
        for i in range(0, len(ut_list), 400):
            chunk_ut = ut_list[i : i + 400]
            for it_b in (
                CatalogItem.objects.annotate(_up_t=Upper('title'))
                .filter(item_type='BOOK', _up_t__in=chunk_ut)
                .only(*only_cols)
                .order_by()[:400]
            ):
                _idx_book(it_b)
            try:
                for it_b in (
                    CatalogItem.objects.filter(item_type='BOOK')
                    .extra(
                        where=["UPPER(TRIM(SPLIT_PART(SPLIT_PART(title, ':', 1), ' (', 1))) = ANY(%s)"],
                        params=[chunk_ut],
                    )
                    .only(*only_cols)
                    .order_by()[:400]
                ):
                    _idx_book(it_b)
            except Exception:
                pass

    upsert_rows: List[List[Any]] = []
    matched_cids: Set[str] = set()

    for pd in parsed_deals:
        hits: List[CatalogItem] = []
        seen_h: Set[str] = set()
        for dcid in (pd.get('direct_amz_cids') or []):
            it_b = books_by_id.get(dcid)
            if it_b and dcid not in seen_h:
                seen_h.add(dcid)
                hits.append(it_b)
        for cd in pd['codes']:
            for it_b in (books_by_code.get(cd) or []):
                cs = str(it_b.id)
                if cs not in seen_h:
                    seen_h.add(cs)
                    hits.append(it_b)

        if not hits and pd['norm_base']:
            clean_mm_t = re.sub(r'\.{2,}\s*$', '', pd['title']).strip()
            for it_b in (books_by_base.get(pd['norm_base']) or []):
                cs = str(it_b.id)
                if cs in seen_h:
                    continue
                cand_t = it_b.title or ''
                if pd['surnames']:
                    # If Matchmaker's <h4> title was truncated with '...', compare against prefix or strict base+author
                    cand_norm = _norm_lookup_str(cand_t)
                    pre_norm = pd['title_prefix_norm']
                    c_surn = _extract_author_surnames(it_b.authors or '')
                    if pd['is_truncated'] and pre_norm and cand_norm.startswith(pre_norm) and (not c_surn or bool(pd['surnames'] & c_surn)):
                        seen_h.add(cs)
                        hits.append(it_b)
                    elif _is_strict_book_match(clean_mm_t, pd['author'], cand_t, it_b.authors or ''):
                        seen_h.add(cs)
                        hits.append(it_b)
                else:
                    # Without author surname, require unambiguous full-title or long truncated-prefix match (>= 20 chars)
                    cand_norm = _norm_lookup_str(cand_t)
                    pre_norm = pd['title_prefix_norm']
                    if pre_norm and (cand_norm == pre_norm or (len(pre_norm) >= 20 and cand_norm.startswith(pre_norm))):
                        seen_h.add(cs)
                        hits.append(it_b)

        for it_b in hits:
            cs = str(it_b.id)
            matched_cids.add(cs)
            upsert_rows.append([
                it_b.id,
                pd['asin'][:32],
                pd['upgrade_price'][:32],
                pd['narrator'][:256],
                pd['upgrade_price'][:32],
                pd['list_price'][:32],
                pd['savings'][:64],
            ])

    if upsert_rows:
        with connection.cursor() as cur:
            cur.executemany(
                r"""
                INSERT INTO catalog_book_availability (
                    catalog_item_id, is_audible_purchasable, audible_asin, audible_price,
                    audible_narrator, is_matchmaker_deal, matchmaker_price, matchmaker_list_price,
                    matchmaker_savings, audible_checked, check_status, checked_at
                )
                VALUES (%s, TRUE, %s, %s, %s, TRUE, %s, %s, %s, TRUE, 'OK', CURRENT_TIMESTAMP)
                ON CONFLICT (catalog_item_id) DO UPDATE SET
                    is_audible_purchasable = TRUE,
                    audible_asin = CASE WHEN EXCLUDED.audible_asin <> '' THEN EXCLUDED.audible_asin ELSE catalog_book_availability.audible_asin END,
                    audible_price = CASE WHEN EXCLUDED.audible_price <> '' THEN EXCLUDED.audible_price ELSE catalog_book_availability.audible_price END,
                    audible_narrator = CASE WHEN catalog_book_availability.audible_narrator = '' AND EXCLUDED.audible_narrator <> '' THEN EXCLUDED.audible_narrator ELSE catalog_book_availability.audible_narrator END,
                    is_matchmaker_deal = TRUE,
                    prev_matchmaker_price = CASE
                        WHEN NULLIF(substring(catalog_book_availability.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric IS NOT NULL
                         AND NULLIF(substring(EXCLUDED.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric IS NOT NULL
                         AND NULLIF(substring(EXCLUDED.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric
                           < NULLIF(substring(catalog_book_availability.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric
                        THEN catalog_book_availability.matchmaker_price
                        ELSE catalog_book_availability.prev_matchmaker_price
                    END,
                    matchmaker_price_dropped_at = CASE
                        WHEN NULLIF(substring(catalog_book_availability.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric IS NOT NULL
                         AND NULLIF(substring(EXCLUDED.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric IS NOT NULL
                         AND NULLIF(substring(EXCLUDED.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric
                           < NULLIF(substring(catalog_book_availability.matchmaker_price from '[0-9]+(?:\.[0-9]+)?'), '')::numeric
                        THEN CURRENT_TIMESTAMP
                        ELSE catalog_book_availability.matchmaker_price_dropped_at
                    END,
                    matchmaker_price = EXCLUDED.matchmaker_price,
                    matchmaker_list_price = EXCLUDED.matchmaker_list_price,
                    matchmaker_savings = EXCLUDED.matchmaker_savings,
                    audible_checked = TRUE,
                    checked_at = CURRENT_TIMESTAMP
                """,
                upsert_rows,
            )

    already_have_audio = 0
    free_in_ku_audio = 0
    if is_final_chunk:
        invalidate_store_availability_caches()
        excl = get_already_ku_or_audio_exclusion_sets(force_refresh=True, allow_blocking=True)
        aud_ids = excl['already_has_audio_ids']
        already_have_audio = sum(1 for cs in matched_cids if cs in aud_ids)
        if matched_cids:
            try:
                with connection.cursor() as cur:
                    cur.execute(
                        "SELECT COUNT(*) FROM catalog_book_availability "
                        "WHERE catalog_item_id::text = ANY(%s) AND is_kindle_plus_audio = TRUE",
                        [list(matched_cids)],
                    )
                    free_in_ku_audio = int((cur.fetchone() or [0])[0] or 0)
            except Exception:
                pass
        cnts = get_store_availability_counts(force_refresh=True)
        active_mm = cnts.get('matchmaker_count', 0)
    else:
        active_mm = len(matched_cids)

    return {
        'ok': True,
        'total_offers': len(parsed_deals),
        'matched_catalog_books': len(matched_cids),
        'active_matchmaker_deals': active_mm,
        'already_have_audio': already_have_audio,
        'free_in_ku_audio': free_in_ku_audio,
    }


def select_next_unchecked_books_batch(limit: int = 20, require_amazon_unchecked: bool = False) -> Tuple[str, List[CatalogItem]]:
    """
    Select the next `limit` eligible `BOOK` items not yet checked, in priority order:
      1. Interesting Books
      2. Bookmarked & Reading Books (Moon+ & Amazon Bookmarked)
      3. Recently Added Books
      4. All Remaining Catalog `BOOK` entries (clean authors/titles first, newest pub_date first)
    """
    import uuid as _uuid_mod
    from .opds import (
        get_dynamic_amazon_shelf,
        get_dynamic_bookmarked_shelf,
        get_interesting_item_ids,
        get_recently_added_books_shelf_ids,
    )

    ensure_store_availability_tables()
    excl = get_already_ku_or_audio_exclusion_sets(allow_blocking=True)
    excluded_all = excl['all_excluded_ids']

    def _filter_unchecked_uuids(cand_ids: Iterable[Any]) -> List[_uuid_mod.UUID]:
        uuids: List[_uuid_mod.UUID] = []
        seen: Set[str] = set()
        for raw_id in cand_ids:
            s = str(raw_id or '').strip()
            if not s or s in seen or s in excluded_all:
                continue
            try:
                u = _uuid_mod.UUID(s)
                seen.add(s)
                uuids.append(u)
            except ValueError:
                continue
        if not uuids:
            return []
        already_done: Set[str] = set()
        with connection.cursor() as cur:
            for i in range(0, len(uuids), 500):
                chunk = uuids[i : i + 500]
                if require_amazon_unchecked:
                    cur.execute(
                        "SELECT catalog_item_id FROM catalog_book_availability "
                        "WHERE catalog_item_id = ANY(%s) AND amazon_checked = TRUE",
                        [chunk],
                    )
                else:
                    cur.execute(
                        "SELECT catalog_item_id FROM catalog_book_availability "
                        "WHERE catalog_item_id = ANY(%s) AND audible_checked = TRUE AND series_checked = TRUE "
                        "AND amazon_checked = TRUE AND check_status <> 'SKIPPED_ALREADY_OWNED'",
                        [chunk],
                    )
                for r in cur.fetchall():
                    already_done.add(str(r[0]))
        return [u for u in uuids if str(u) not in already_done]

    def _load_valid_books(u_list: List[_uuid_mod.UUID]) -> List[CatalogItem]:
        if not u_list:
            return []
        target = u_list[: limit * 2]
        cand_items = list(
            CatalogItem.objects.prefetch_related('files')
            .filter(id__in=target, item_type='BOOK')
            .exclude(files__file_path__startswith='/periodicals/')
            .exclude(files__file_path__startswith='/xAdult/')
        )
        by_id = {}
        for it in cand_items:
            has_bk, has_au = _evaluate_item_book_and_audio_presence(it, str(it.id), excl)
            # Keep items that have an ebook file (including merged Book+Audiobook items!), exclude pure audiobooks
            if has_bk or not has_au:
                by_id[it.id] = it
        ordered = [by_id[u] for u in target if u in by_id]
        return ordered[:limit]

    # Tier 1: Interesting Books
    try:
        int_unchecked = _filter_unchecked_uuids(get_interesting_item_ids())
        items = _load_valid_books(int_unchecked)
        if items:
            return 'Interesting Books', items
    except Exception:
        pass

    # Tier 2: Bookmarked & Reading Books
    try:
        bm = get_dynamic_bookmarked_shelf()
        amz = get_dynamic_amazon_shelf()
        bm_ids = list(bm.get('item_ids') or []) + list(amz.get('kindle_bookmarked_ids') or [])
        bm_unchecked = _filter_unchecked_uuids(bm_ids)
        items = _load_valid_books(bm_unchecked)
        if items:
            return 'Bookmarked & Reading', items
    except Exception:
        pass

    # Tier 3: Recently Added Books
    try:
        rec_ids = get_recently_added_books_shelf_ids(limit=1200)
        rec_unchecked = _filter_unchecked_uuids(rec_ids)
        items = _load_valid_books(rec_unchecked)
        if items:
            return 'Recently Added', items
    except Exception:
        pass

    excluded_uuids: List[_uuid_mod.UUID] = []
    for raw_ex in excluded_all:
        try:
            excluded_uuids.append(_uuid_mod.UUID(str(raw_ex)))
        except ValueError:
            continue

    # Tier 3.5: Backfill series info on rows checked before `series_checked` existed (or book+audio rows previously skipped)
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT a.catalog_item_id
              FROM catalog_book_availability a
             WHERE (a.series_checked = FALSE OR a.check_status = 'SKIPPED_ALREADY_OWNED')
               AND NOT (a.catalog_item_id = ANY(%s))
             ORDER BY a.checked_at ASC
             LIMIT %s
            """,
            [excluded_uuids, limit * 2],
        )
        backfill_rows = [_uuid_mod.UUID(str(r[0])) for r in cur.fetchall()]
    if backfill_rows:
        bf_items = _load_valid_books(backfill_rows)
        if bf_items:
            return 'Series Backfill', bf_items

    # Tier 4: Remaining Catalog Books (index anti-join, clean authors first; allows merged book+audio items)
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT c.id
              FROM catalog_catalogitem c
              LEFT JOIN catalog_book_availability a ON a.catalog_item_id = c.id
             WHERE c.item_type = 'BOOK'
               AND a.catalog_item_id IS NULL
               AND NOT (c.id = ANY(%s))
               AND c.authors IS NOT NULL
               AND c.authors NOT IN ('', 'Unknown Author', 'Unknown')
               AND NOT EXISTS (
                   SELECT 1 FROM catalog_filelocation fl
                    WHERE fl.catalog_item_id = c.id
                      AND (
                          (fl.file_path >= '/periodicals/' AND fl.file_path < '/periodicals0')
                          OR (fl.file_path >= '/xAdult/' AND fl.file_path < '/xAdult0')
                      )
               )
             ORDER BY c.pub_date DESC NULLS LAST, c.created_at DESC
             LIMIT %s
            """,
            [excluded_uuids, limit * 4],
        )
        cand_rows = [str(r[0]) for r in cur.fetchall()]

    if not cand_rows:
        # Fallback to remaining books with Unknown Author or partial Amazon-cooldown checks
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT c.id
                  FROM catalog_catalogitem c
                  LEFT JOIN catalog_book_availability a ON a.catalog_item_id = c.id
                 WHERE c.item_type = 'BOOK'
                   AND (a.catalog_item_id IS NULL OR a.amazon_checked = FALSE)
                   AND NOT (c.id = ANY(%s))
                   AND NOT EXISTS (
                       SELECT 1 FROM catalog_filelocation fl
                        WHERE fl.catalog_item_id = c.id
                          AND (
                              (fl.file_path >= '/periodicals/' AND fl.file_path < '/periodicals0')
                              OR (fl.file_path >= '/xAdult/' AND fl.file_path < '/xAdult0')
                          )
                   )
                 ORDER BY c.created_at DESC
                 LIMIT %s
                """,
                [excluded_uuids, limit * 4],
            )
            cand_rows = [str(r[0]) for r in cur.fetchall()]

    if not cand_rows:
        return 'Completed', []

    target_uuids = [_uuid_mod.UUID(x) for x in cand_rows[: limit * 2]]
    items = _load_valid_books(target_uuids)
    if not items:
        return 'Completed', []
    return 'All Catalog Books', items


def get_worker_status_snapshot(auto_ensure: bool = True) -> Dict[str, Any]:
    ensure_store_availability_tables()
    if auto_ensure:
        ensure_store_availability_daemon_running()

    counts = get_store_availability_counts()
    now_utc = timezone.now()
    row = None
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT enabled, delay_min_sec, delay_max_sec, worker_pid, worker_status,
                       current_tier, current_title, amz_cooldown_until, checked_session,
                       last_error, heartbeat_at, updated_at
                  FROM catalog_book_availability_worker
                 WHERE id = 1
                """
            )
            row = cur.fetchone()
    except Exception:
        row = None

    if not row:
        return {'ok': True, 'enabled': True, 'worker_status': 'IDLE', 'counts': counts}

    (
        enabled, d_min, d_max, pid, w_status, tier, cur_title,
        cooldown_until, checked_sess, last_err, hb_at, upd_at
    ) = row
    alive = bool(hb_at and (now_utc - hb_at).total_seconds() < 90.0)
    in_cooldown = bool(cooldown_until and cooldown_until > now_utc)
    cooldown_rem_sec = max(0, int((cooldown_until - now_utc).total_seconds())) if in_cooldown else 0
    eff_status = (
        'PAUSED' if not enabled
        else ('AMZ_COOLDOWN' if in_cooldown else (w_status if alive else 'STARTING'))
    )
    return {
        'ok': True,
        'enabled': bool(enabled),
        'alive': alive,
        'worker_pid': int(pid or 0),
        'worker_status': eff_status,
        'delay_min_sec': float(d_min or 3.5),
        'delay_max_sec': float(d_max or 6.0),
        'current_tier': tier or '',
        'current_title': cur_title or '',
        'in_amazon_cooldown': in_cooldown,
        'amazon_cooldown_remaining_sec': cooldown_rem_sec,
        'checked_session': int(checked_sess or 0),
        'last_error': last_err or '',
        'heartbeat_age_sec': int((now_utc - hb_at).total_seconds()) if hb_at else None,
        'counts': counts,
    }


def set_worker_control(
    enabled: Optional[bool] = None,
    delay_min_sec: Optional[float] = None,
    delay_max_sec: Optional[float] = None,
    clear_cooldown: bool = False,
) -> Dict[str, Any]:
    ensure_store_availability_tables()
    sets: List[str] = ['updated_at = CURRENT_TIMESTAMP']
    params: List[Any] = []
    if enabled is not None:
        sets.append('enabled = %s')
        params.append(bool(enabled))
        if not enabled:
            sets.append("worker_status = 'PAUSED'")
    if delay_min_sec is not None:
        sets.append('delay_min_sec = %s')
        params.append(max(1.5, min(60.0, float(delay_min_sec))))
    if delay_max_sec is not None:
        sets.append('delay_max_sec = %s')
        params.append(max(2.0, min(120.0, float(delay_max_sec))))
    if clear_cooldown:
        sets.append('amz_cooldown_until = NULL')
        sets.append("last_error = ''")

    with connection.cursor() as cur:
        cur.execute(
            f"UPDATE catalog_book_availability_worker SET {', '.join(sets)} WHERE id = 1",
            params,
        )
    if enabled:
        ensure_store_availability_daemon_running(force_check=True)
    return get_worker_status_snapshot(auto_ensure=bool(enabled))


def ensure_store_availability_daemon_running(force_check: bool = False) -> bool:
    """
    Ensure a single detached `manage.py check_store_availability --daemon` background worker
    is running when `enabled = TRUE` and we are inside the NAS Docker web container (`/books` mounted).
    """
    global _SPAWN_GUARD_TS
    now_m = time.monotonic()
    if not force_check and (now_m - _SPAWN_GUARD_TS) < 30.0:
        return False
    _SPAWN_GUARD_TS = now_m

    # Only auto-spawn on the Linux NAS server where /books is mounted (not during local Windows py_compile/tests)
    if os.name == 'nt' or not Path('/books').exists():
        return False

    ensure_store_availability_tables()
    try:
        now_utc = timezone.now()
        with connection.cursor() as cur:
            cur.execute("SELECT enabled, heartbeat_at, worker_pid FROM catalog_book_availability_worker WHERE id = 1")
            r = cur.fetchone()
        if not r:
            return False
        enabled, hb_at, pid = bool(r[0]), r[1], int(r[2] or 0)
        if not enabled:
            return False
        if hb_at and (now_utc - hb_at).total_seconds() < 75.0:
            return True
        if pid > 0 and Path(f'/proc/{pid}').exists():
            return True

        manage_py = Path(settings.BASE_DIR) / 'manage.py'
        if not manage_py.exists():
            return False

        log_path = Path('/books_bad/store_availability_worker.log') if Path('/books_bad').exists() else Path('/tmp/store_availability_worker.log')
        log_fh = open(log_path, 'a', encoding='utf-8')
        subprocess.Popen(
            [sys.executable, '-u', str(manage_py), 'check_store_availability', '--daemon'],
            cwd=str(settings.BASE_DIR),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
        return True
    except Exception:
        return False
