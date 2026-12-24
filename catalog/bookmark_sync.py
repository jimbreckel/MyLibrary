"""
Bidirectional Audio <-> Ebook Bookmark Sync with Revertible History
===================================================================
Supports syncing reading/listening progress between paired MyLibrary Audiobooks
(`catalog_audiobook_bookmarks` + WebDAV `/webdav/Apps/Audiobooks/<slug>.json`)
and Ebooks (Moon+ Reader WebDAV `/webdav/Apps/Books/.Moon+/Cache/<stem>.po`).

Modes:
  - `furthest`: Moves the lagging side forward to match the furthest side.
  - `audio`:    Sets Ebook (Moon+) position to match the Audiobook position.
  - `ebook`:    Sets Audiobook position to match the Ebook (Moon+) position.

Every sync operation stores full before/after snapshots in PostgreSQL
`catalog_bookmark_sync_history` so any sync can be cleanly reverted.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import struct
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from django.db import connection

_HISTORY_TABLE_READY = False
_EPUB_ALIGNMENT_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
_RTM_ANCHORS_CACHE: Dict[Tuple[str, int], Dict[str, Any]] = {}


def _ensure_bookmark_sync_history_table() -> None:
    global _HISTORY_TABLE_READY
    if _HISTORY_TABLE_READY:
        return
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS catalog_bookmark_sync_history (
                    id SERIAL PRIMARY KEY,
                    audio_item_id VARCHAR(64) NOT NULL,
                    book_item_id VARCHAR(64) NOT NULL,
                    mode VARCHAR(32) NOT NULL,
                    source_device VARCHAR(32) DEFAULT 'web',
                    target_pct DOUBLE PRECISION NOT NULL,
                    before_audio_json TEXT NOT NULL,
                    before_ebook_po TEXT DEFAULT '',
                    before_ebook_path TEXT DEFAULT '',
                    before_ebook_pct DOUBLE PRECISION DEFAULT 0.0,
                    after_audio_json TEXT NOT NULL,
                    after_ebook_po TEXT DEFAULT '',
                    after_ebook_pct DOUBLE PRECISION DEFAULT 0.0,
                    summary TEXT DEFAULT '',
                    reverted BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_bm_sync_hist_pair
                ON catalog_bookmark_sync_history (audio_item_id, book_item_id, created_at DESC)
                """
            )
        _HISTORY_TABLE_READY = True
    except Exception:
        pass


def _is_audio_item(item: Any) -> bool:
    if not item:
        return False
    itype = str(getattr(item, 'item_type', '') or '').upper()
    if itype in ('AUDIOBOOK', 'AUDIBLE'):
        return True
    try:
        for fl in item.files.all():
            fp = str(fl.file_path or '')
            fmt = str(fl.file_format or '').upper().lstrip('.')
            if fp.startswith('/audiobooks/') or fmt in ('M4B', 'MP3', 'M4A', 'OPUS', 'OGG', 'FLAC', 'WAV', 'AAC'):
                return True
    except Exception:
        pass
    return False


def _resolve_audiobook_dir(ab_path: str) -> Optional[Path]:
    """Resolve an audiobook folder path (e.g. `/audiobooks/... [Read-to-Me]`) on container, NAS host, or Windows."""
    if not ab_path:
        return None
    try:
        from .opds import _resolve_audiobook_physical_dir
        phys = _resolve_audiobook_physical_dir(ab_path)
        if phys and phys.exists() and phys.is_dir():
            return phys
    except Exception:
        pass
    return None


def _get_item_primary_audio_path(audio_item: Any) -> str:
    if not audio_item:
        return ''
    try:
        for fl in audio_item.files.all():
            fp = str(fl.file_path or '')
            fmt = str(fl.file_format or '').upper().lstrip('.')
            if fp.startswith('/audiobooks/') or fmt in ('M4B', 'MP3', 'M4A', 'DIR', 'OPUS', 'OGG', 'FLAC', 'WAV', 'AAC'):
                return fp
        fl0 = audio_item.files.first()
        if fl0:
            return str(fl0.file_path or '')
    except Exception:
        pass
    return ''


def _resolve_audio_book_pair(item_id: str) -> Tuple[Optional[Any], Optional[Any]]:
    from .opds import lookup_counterpart_for_item, resolve_catalog_item_by_id_or_fallback

    item = resolve_catalog_item_by_id_or_fallback(str(item_id or '').strip())
    if not item:
        return None, None

    is_audio = _is_audio_item(item)
    if is_audio:
        # 1. If this is a Read-to-Me audiobook, prefer its exact `source_book_item_id` from `read_to_me.json`
        try:
            ab_fp = _get_item_primary_audio_path(item)
            phys_dir = _resolve_audiobook_dir(ab_fp)
            rtm_meta_p = (phys_dir / 'read_to_me.json') if phys_dir else None
            if rtm_meta_p and rtm_meta_p.exists():
                rtm_meta = json.loads(rtm_meta_p.read_text(encoding='utf-8')) or {}
                src_bid = str(rtm_meta.get('source_book_item_id') or '').strip()
                if src_bid:
                    src_book = resolve_catalog_item_by_id_or_fallback(src_bid)
                    if src_book:
                        return item, src_book
        except Exception:
            pass

    cp = lookup_counterpart_for_item(item, is_audiobook_override=is_audio)
    cand_ids = [s.strip() for s in str((cp or {}).get('ids') or '').split(',') if s.strip()]
    if not cand_ids:
        cp_id = str((cp or {}).get('primary_id') or '').strip()
        if cp_id:
            cand_ids = [cp_id]
    if not cand_ids:
        return (item, None) if is_audio else (None, item)

    if is_audio and len(cand_ids) > 1:
        # Prefer a sibling book item that has an EPUB file (largest first) so Moon+ chapter calibration is exact
        best_book = None
        best_score = (-1, -1)
        for cid in cand_ids[:8]:
            b_it = resolve_catalog_item_by_id_or_fallback(cid)
            if not b_it:
                continue
            ep_p, _ = _get_best_epub_file_for_book(b_it)
            has_epub = 1 if (ep_p and ep_p.suffix.lower() == '.epub') else 0
            ep_sz = int(ep_p.stat().st_size) if (ep_p and ep_p.exists()) else 0
            sc = (has_epub, ep_sz)
            if sc > best_score:
                best_score = sc
                best_book = b_it
        if best_book:
            return item, best_book

    if not is_audio and len(cand_ids) > 1:
        # If multiple audiobooks match this ebook, prefer one whose `read_to_me.json` directly points to this book
        for cid in cand_ids[:8]:
            a_it = resolve_catalog_item_by_id_or_fallback(cid)
            if not a_it:
                continue
            phys_d = _resolve_audiobook_dir(_get_item_primary_audio_path(a_it))
            rtm_p = (phys_d / 'read_to_me.json') if phys_d else None
            if rtm_p and rtm_p.exists():
                try:
                    meta = json.loads(rtm_p.read_text(encoding='utf-8')) or {}
                    if str(meta.get('source_book_item_id') or '') == str(item.id):
                        return a_it, item
                except Exception:
                    pass

    cp_item = resolve_catalog_item_by_id_or_fallback(cand_ids[0])
    if is_audio:
        return item, cp_item
    return cp_item, item


def _parse_po_text(raw_po: str) -> Dict[str, Any]:
    txt = str(raw_po or '').strip()
    if not txt:
        return {'pct': 0.0, 'chapter': 0, 'split': 0, 'offset': 0, 'has_chapter_pos': False, 'raw': ''}
    m = re.match(r'^(\d+\*)(\d+)@(\d+)#(\d+):([\d.]+)%', txt)
    if m:
        ch_num = int(m.group(2))
        sp_num = int(m.group(3))
        off_num = int(m.group(4))
        pct_num = round(max(0.0, min(100.0, float(m.group(5)))), 2)
        has_ch_pos = (ch_num > 0) or (off_num > 0) or (pct_num <= 1.0)
        return {
            'pct': pct_num,
            'chapter': ch_num,
            'split': sp_num,
            'offset': off_num,
            'has_chapter_pos': has_ch_pos,
            'raw': txt,
        }
    m_pct = re.search(r':([\d.]+)%', txt)
    pct_val = round(max(0.0, min(100.0, float(m_pct.group(1)))), 2) if m_pct else 0.0
    return {'pct': pct_val, 'chapter': 0, 'split': 0, 'offset': 0, 'has_chapter_pos': False, 'raw': txt}


def _refresh_po_device_prefix(raw_po: str) -> str:
    txt = str(raw_po or '').strip()
    if not txt:
        return ''
    new_prefix = f"{int(time.time() * 1000)}*"
    if re.match(r'^\d+\*', txt):
        return re.sub(r'^\d+\*', new_prefix, txt, count=1)
    return txt


def _list_attached_ebook_files(book_item: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not book_item:
        return out
    try:
        files = list(book_item.files.all())
        files.sort(
            key=lambda fl: (
                0 if str(fl.file_format or fl.file_name or '').lower().endswith('epub') else 1,
                -int(getattr(fl, 'file_size', 0) or 0),
                str(fl.id),
            )
        )
        for fl in files:
            fmt = str(fl.file_format or Path(str(fl.file_name or '')).suffix).upper().lstrip('.')
            if fmt in ('M4B', 'MP3', 'M4A', 'OPUS', 'OGG', 'FLAC', 'WAV', 'AAC', 'DIR'):
                continue
            sz = int(getattr(fl, 'file_size', 0) or 0)
            out.append({
                'file_id': str(fl.id),
                'file_name': str(fl.file_name or Path(str(fl.file_path or '')).name),
                'file_path': str(fl.file_path or ''),
                'file_format': fmt or 'EPUB',
                'file_size': sz,
                'file_size_mb': round(sz / (1024.0 * 1024.0), 2) if sz > 0 else 0.0,
            })
    except Exception:
        pass
    return out


def _get_best_epub_file_record_for_book(
    book_item: Any,
    preferred_file_name: str = '',
    preferred_file_id: str = '',
) -> Tuple[Optional[Path], str, str, str]:
    """Return `(physical_path, file_name, file_id, file_path)` for the best/linked ebook file."""
    from .opds import _resolve_physical_file_path

    if not book_item:
        return None, '', '', ''
    pref_id = str(preferred_file_id or '').strip().lower()
    pref_low = str(preferred_file_name or '').strip().lower()
    best_loc = None
    best_phys = None
    try:
        files = list(book_item.files.all())
        files.sort(
            key=lambda fl: (
                0 if (pref_id and str(fl.id).strip().lower() == pref_id) else 1,
                0 if (pref_low and (str(fl.file_name or '').strip().lower() == pref_low or Path(str(fl.file_path or '')).name.lower() == pref_low)) else 1,
                0 if str(fl.file_format or fl.file_name or '').lower().endswith('epub') else 1,
                -int(getattr(fl, 'file_size', 0) or 0),
                str(fl.id),
            )
        )
        for fl in files:
            p = _resolve_physical_file_path(fl.file_path)
            if p and p.exists():
                if not best_phys:
                    best_phys = p
                    best_loc = fl
                if pref_id and str(fl.id).strip().lower() == pref_id:
                    return p, str(fl.file_name or p.name), str(fl.id), str(fl.file_path or '')
                if pref_low and (str(fl.file_name or '').strip().lower() == pref_low or p.name.lower() == pref_low):
                    return p, str(fl.file_name or p.name), str(fl.id), str(fl.file_path or '')
                if p.suffix.lower() == '.epub':
                    return p, str(fl.file_name or p.name), str(fl.id), str(fl.file_path or '')
        if best_phys and best_loc:
            return best_phys, str(best_loc.file_name or best_phys.name), str(best_loc.id), str(best_loc.file_path or '')
    except Exception:
        pass
    return None, '', '', ''


def _get_best_epub_file_for_book(
    book_item: Any,
    preferred_file_name: str = '',
    preferred_file_id: str = '',
) -> Tuple[Optional[Path], str]:
    p, fn, _, _ = _get_best_epub_file_record_for_book(
        book_item,
        preferred_file_name=preferred_file_name,
        preferred_file_id=preferred_file_id,
    )
    return p, fn


def _moon_sanitize_stem_local(name: str) -> str:
    try:
        from .opds import _moon_sanitize_stem
        return _moon_sanitize_stem(name)
    except Exception:
        return re.sub(r'[\\/:*?"<>|]+', '_', str(name or '')).strip()


_MOON_PO_DIR_CACHE: Dict[str, Any] = {
    'mtime_ns': -1,
    'expires_at': 0.0,
    'names': [],
}


def _extract_title_variants_norm(raw_title: str) -> set:
    from .opds import _norm_lookup_str

    out = set()
    t0 = str(raw_title or '').strip()
    if not t0:
        return out
    n_full = _norm_lookup_str(t0)
    if n_full:
        out.add(n_full)

    # Strip trailing parenthetical/bracketed series info & _nodrm
    no_parens = re.sub(r'\s*[\(\[][^\)\]]*[\)\]]\s*', ' ', t0)
    no_parens = re.sub(r'[_\-\s]*\bnodrm\b', '', no_parens, flags=re.I).strip()
    n_np = _norm_lookup_str(no_parens)
    if n_np and len(n_np) >= 3:
        out.add(n_np)

    # Strip subtitle after ':', '_', ' — ', ' – ', ' - ', or ' -- '
    for src in (no_parens, t0):
        base_part = re.split(r'\s*(?::|_|--|—|–|\s-\s)\s*', src, maxsplit=1)[0].strip()
        n_base = _norm_lookup_str(base_part)
        if n_base and len(n_base) >= 4:
            out.add(n_base)
    return out


def _list_cached_moon_po_filenames(cache_dir: Path) -> List[str]:
    now_m = time.monotonic()
    try:
        mtime_ns = cache_dir.stat().st_mtime_ns
        if (
            mtime_ns == _MOON_PO_DIR_CACHE['mtime_ns']
            and now_m < _MOON_PO_DIR_CACHE['expires_at']
            and _MOON_PO_DIR_CACHE['names']
        ):
            return _MOON_PO_DIR_CACHE['names']
        names = [
            e.name for e in os.scandir(cache_dir)
            if e.is_file() and e.name.endswith('.po')
        ]
        _MOON_PO_DIR_CACHE['mtime_ns'] = mtime_ns
        _MOON_PO_DIR_CACHE['expires_at'] = now_m + 60.0
        _MOON_PO_DIR_CACHE['names'] = names
        return names
    except Exception:
        return []


def _find_moon_po_files_for_book(
    book_item: Any,
    preferred_file_name: str = '',
    preferred_po_file: str = '',
) -> Tuple[List[Dict[str, Any]], Optional[Path]]:
    """
    Locate all Moon+ Reader `.po` files in `/webdav/Apps/Books/.Moon+/Cache` matching `book_item`
    (including OPDS/Calibre base-title stems without subtitles or series suffixes).
    Returns `(matched_po_entries, fallback_po_path)` where each entry is:
      `{path: Path, stem: str, raw: str, parsed: dict, mtime: float}`.
    """
    from .opds import _get_moon_cache_dir, _norm_lookup_str, get_dynamic_bookmarked_shelf

    cache_dir = _get_moon_cache_dir()
    if not cache_dir or not book_item:
        return [], None

    epub_phys, epub_fname = _get_best_epub_file_for_book(book_item, preferred_file_name=preferred_file_name)
    first_auth = (book_item.authors or '').split(',')[0].strip()
    raw_book_title = str(book_item.title or '').strip()
    base_book_title = re.split(r'\s*(?::|—|–|\s-\s)\s*', re.sub(r'\s*[\(\[][^\)\]]*[\)\]]\s*', ' ', raw_book_title), maxsplit=1)[0].strip()

    fallback_stem = ''
    if base_book_title and first_auth:
        fallback_stem = _moon_sanitize_stem_local(f"{base_book_title} - {first_auth}.epub")
    elif epub_fname:
        fallback_stem = _moon_sanitize_stem_local(epub_fname)
    elif raw_book_title:
        base = f"{raw_book_title} - {first_auth}.epub" if first_auth else f"{raw_book_title}.epub"
        fallback_stem = _moon_sanitize_stem_local(base)
    fallback_path = (cache_dir / f"{fallback_stem}.po") if fallback_stem else None

    target_stems_low = set()
    try:
        for fl in book_item.files.all():
            fn = str(fl.file_name or '').strip()
            if fn:
                target_stems_low.add(fn.lower())
                target_stems_low.add(_moon_sanitize_stem_local(fn).lower())
    except Exception:
        pass
    for title_cand in (raw_book_title, base_book_title):
        if title_cand:
            for ext in ('.epub', '.pdf', '.mobi', ''):
                if first_auth:
                    s1 = f"{title_cand} - {first_auth}{ext}"
                    target_stems_low.add(s1.lower())
                    target_stems_low.add(_moon_sanitize_stem_local(s1).lower())
                s2 = f"{title_cand}{ext}"
                target_stems_low.add(s2.lower())
                target_stems_low.add(_moon_sanitize_stem_local(s2).lower())
    if fallback_stem:
        target_stems_low.add(fallback_stem.lower())

    norm_full_title = _norm_lookup_str(raw_book_title)
    book_title_norms = _extract_title_variants_norm(raw_book_title)
    auth_tokens = {t for t in _norm_lookup_str(book_item.authors or '').split() if len(t) >= 2}

    matched_paths: Dict[str, Path] = {}
    try:
        bm_shelf = get_dynamic_bookmarked_shelf(force_refresh=False)
        bm_meta = (bm_shelf.get('moon_meta_by_id') or {}).get(str(book_item.id)) or {}
        if bm_meta.get('moon_stem') and not bm_meta.get('is_audiobook'):
            cand = cache_dir / f"{bm_meta['moon_stem']}.po"
            if cand.exists():
                matched_paths[str(cand)] = cand
    except Exception:
        pass

    for po_name in _list_cached_moon_po_filenames(cache_dir):
        cand_stem = po_name[:-3]
        cand_low = cand_stem.lower()
        is_hit = cand_low in target_stems_low
        if not is_hit and book_title_norms:
            stem_no_ext = re.sub(r'\.(epub|pdf|mobi|azw3|txt|fb2)$', '', cand_stem, flags=re.I)
            stem_no_ext = re.sub(r'[_\-\s]*\bnodrm\b$', '', stem_no_ext, flags=re.I).strip()
            split_pairs: List[Tuple[str, str]] = []
            if ' -- ' in stem_no_ext:
                parts_dd = [p.strip() for p in stem_no_ext.split(' -- ') if p.strip()]
                if len(parts_dd) >= 2:
                    split_pairs.append((parts_dd[0], parts_dd[1]))
            if ' - ' in stem_no_ext:
                t_r, a_r = stem_no_ext.rsplit(' - ', 1)
                split_pairs.append((t_r, a_r))
                a_l, t_l = stem_no_ext.split(' - ', 1)
                if (t_l, a_l) != (t_r, a_r):
                    split_pairs.append((t_l, a_l))
            elif '-' in stem_no_ext and ',' in stem_no_ext.split('-', 1)[0]:
                # e.g. "Mesbahi, Farzad-Abundance or Collapse_..."
                a_l, t_l = stem_no_ext.split('-', 1)
                split_pairs.append((t_l, a_l))
            else:
                split_pairs.append((stem_no_ext, ''))

            for t_part, a_part in split_pairs:
                cand_t_norms = _extract_title_variants_norm(t_part)
                if not (cand_t_norms & book_title_norms):
                    continue
                if not auth_tokens:
                    is_hit = True
                    break
                if a_part and (set(_norm_lookup_str(a_part).split()) & auth_tokens):
                    is_hit = True
                    break
                if not a_part and norm_full_title and _norm_lookup_str(t_part) == norm_full_title:
                    is_hit = True
                    break
        if is_hit:
            p_full = cache_dir / po_name
            matched_paths[str(p_full)] = p_full

    results: List[Dict[str, Any]] = []
    for p in matched_paths.values():
        try:
            raw = p.read_text(encoding='utf-8', errors='replace').strip()
            st = p.stat()
            results.append({
                'path': p,
                'stem': p.name[:-3],
                'raw': raw,
                'parsed': _parse_po_text(raw),
                'mtime': float(st.st_mtime),
            })
        except Exception:
            continue

    results.sort(key=lambda r: (float(r['parsed'].get('pct') or 0.0), float(r['mtime'])), reverse=True)
    pref_po_clean = Path(str(preferred_po_file or '').strip()).name
    if pref_po_clean:
        if not pref_po_clean.lower().endswith('.po'):
            pref_po_clean += '.po'
        pref_po_path = cache_dir / pref_po_clean
        fallback_path = pref_po_path
        if pref_po_path.exists():
            results = [r for r in results if r['path'].name.lower() != pref_po_clean.lower()]
            try:
                raw_p = pref_po_path.read_text(encoding='utf-8', errors='replace').strip()
                st_p = pref_po_path.stat()
                results.insert(0, {
                    'path': pref_po_path,
                    'stem': pref_po_path.name[:-3],
                    'raw': raw_p,
                    'parsed': _parse_po_text(raw_p),
                    'mtime': float(st_p.st_mtime),
                })
            except Exception:
                pass
    return results, fallback_path


def _split_long_chapter_for_alignment(title: str, text: str, max_chars: int = 35000) -> List[Dict[str, str]]:
    """Identical deterministic splitter to `catalog.read_to_me._split_long_chapter`."""
    if len(text) <= max_chars:
        return [{'title': title, 'text': text}]
    parts: List[Dict[str, str]] = []
    paras = text.split('\n\n')
    buf = ''
    idx = 1
    for p in paras:
        if buf and len(buf) + len(p) + 2 > max_chars:
            parts.append({'title': f'{title} (Part {idx})', 'text': buf.strip()})
            idx += 1
            buf = p
        else:
            buf = f'{buf}\n\n{p}' if buf else p
    if buf.strip():
        parts.append({'title': f'{title} (Part {idx})' if idx > 1 else title, 'text': buf.strip()})
    return parts


def _humanize_epub_chapter_title(raw_title: str, href: str = '') -> str:
    t = re.sub(r'\s+', ' ', str(raw_title or '')).strip()
    if re.fullmatch(r'\d{1,3}', t):
        return f"Chapter {int(t)}"
    if t:
        return t[:80]
    stem = Path(str(href or '')).stem
    m = re.search(r'(?:ch(?:apter)?)[_\-\s]*0*(\d+)', stem, flags=re.I)
    if m:
        return f"Chapter {int(m.group(1))}"
    return stem[:60] if stem else ''


def _build_epub_alignment(epub_path: Optional[Path]) -> Optional[Dict[str, Any]]:
    """
    Parse an EPUB once (cached by `(path, mtime_ns, size)`) to produce:
      - `spine_items`: ordered OPF spine list with exact Moon+ character lengths (`moon_len`, `moon_cum_start`),
        human chapter titles, and `rtm_indices` generated from each spine file.
      - `rtm_chapters`: exact planned Read-to-Me chapters (`0 .. R-1`) with `spine_index`,
        `moon_start_offset`, `moon_end_offset`, `full_book_start_pct`, and `full_book_end_pct`.
      - `total_moon_chars`: total Moon+ stripped character count across the EPUB spine.
    """
    if not epub_path or not epub_path.exists() or epub_path.suffix.lower() != '.epub':
        return None
    try:
        st = epub_path.stat()
        cache_key = (str(epub_path), int(st.st_mtime_ns), int(st.st_size))
    except Exception:
        return None

    cached = _EPUB_ALIGNMENT_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        from bs4 import BeautifulSoup

        with zipfile.ZipFile(epub_path, 'r') as zf:
            names = zf.namelist()
            names_set = set(names)
            opfs = [n for n in names if n.lower().endswith('.opf')]
            spine_files: List[str] = []
            toc_titles: Dict[str, str] = {}
            manifest_href_by_id: Dict[str, str] = {}
            nav_files: List[str] = []

            if opfs:
                root = ET.fromstring(zf.read(opfs[0]))
                opf_dir = os.path.dirname(opfs[0])
                for item in root.findall('.//{*}manifest/{*}item'):
                    iid = item.attrib.get('id') or ''
                    href = urllib.parse.unquote(item.attrib.get('href') or '')
                    full_h = (f"{opf_dir}/{href}".lstrip('/') if opf_dir else href)
                    manifest_href_by_id[iid] = full_h
                    props = str(item.attrib.get('properties') or '').lower()
                    if 'nav' in props.split() and full_h in names_set:
                        nav_files.append(full_h)

                for itemref in root.findall('.//{*}spine/{*}itemref'):
                    h = manifest_href_by_id.get(itemref.attrib.get('idref') or '', '')
                    if h and h in names_set:
                        spine_files.append(h)

                for n in names:
                    if n.lower().endswith('.ncx'):
                        try:
                            ncx_root = ET.fromstring(zf.read(n))
                            ncx_dir = os.path.dirname(n)
                            for np in ncx_root.findall('.//{*}navPoint'):
                                lbl_el = np.find('.//{*}navLabel/{*}text')
                                cnt_el = np.find('.//{*}content')
                                if lbl_el is not None and cnt_el is not None and lbl_el.text:
                                    src = urllib.parse.unquote(str(cnt_el.attrib.get('src') or '').split('#')[0])
                                    full_s = (f"{ncx_dir}/{src}".lstrip('/') if ncx_dir else src)
                                    if full_s not in toc_titles:
                                        toc_titles[full_s] = lbl_el.text.strip()
                        except Exception:
                            pass

                for nf in nav_files:
                    try:
                        nav_dir = os.path.dirname(nf)
                        nav_soup = BeautifulSoup(zf.read(nf).decode('utf-8', errors='ignore'), 'html.parser')
                        for a_el in nav_soup.find_all('a', href=True):
                            lbl = a_el.get_text(' ', strip=True)
                            src = urllib.parse.unquote(str(a_el.get('href') or '').split('#')[0])
                            if lbl and src:
                                full_s = os.path.normpath(f"{nav_dir}/{src}" if nav_dir else src).replace('\\', '/').lstrip('/')
                                if full_s not in toc_titles:
                                    toc_titles[full_s] = lbl
                    except Exception:
                        pass

            if not spine_files:
                spine_files = sorted(n for n in names if n.lower().endswith(('.xhtml', '.html', '.htm')))
            if not spine_files:
                return None

            raw_entries: List[Dict[str, Any]] = []
            for s_idx, sf in enumerate(spine_files):
                try:
                    raw_html = zf.read(sf).decode('utf-8', errors='ignore')
                except Exception:
                    raw_html = ''
                moon_txt = re.sub(
                    r'<[^>]+>',
                    '',
                    re.sub(r'<(head|style|script)[^>]*>.*?</\1>', '', raw_html, flags=re.S | re.I),
                )
                raw_entries.append({
                    'spine_index': s_idx,
                    'href': sf,
                    'raw_html': raw_html,
                    'moon_text': moon_txt,
                    'moon_len': len(moon_txt),
                })

            total_moon_chars = sum(int(e['moon_len']) for e in raw_entries)
            if total_moon_chars <= 0:
                return None

            spine_items: List[Dict[str, Any]] = []
            rtm_chapters: List[Dict[str, Any]] = []
            moon_cum = 0

            for entry in raw_entries:
                s_idx = int(entry['spine_index'])
                sf = str(entry['href'])
                raw_html = str(entry['raw_html'])
                moon_len = int(entry['moon_len'])
                cur_cum_start = moon_cum
                moon_cum += moon_len

                sp_record: Dict[str, Any] = {
                    'spine_index': s_idx,
                    'href': sf,
                    'title': _humanize_epub_chapter_title(toc_titles.get(sf, ''), sf),
                    'raw_title': str(toc_titles.get(sf, '') or ''),
                    'moon_len': moon_len,
                    'moon_text': str(entry.get('moon_text') or ''),
                    'moon_cum_start': cur_cum_start,
                    'start_pct': round((cur_cum_start / total_moon_chars) * 100.0, 4),
                    'end_pct': round(((cur_cum_start + moon_len) / total_moon_chars) * 100.0, 4),
                    'rtm_indices': [],
                }
                spine_items.append(sp_record)

                if not raw_html:
                    continue

                soup = BeautifulSoup(raw_html, 'html.parser')
                for bad in soup(['script', 'style', 'head', 'nav']):
                    bad.decompose()
                heading = soup.find(['h1', 'h2', 'h3'])
                h_txt = heading.get_text(' ', strip=True) if heading else ''
                raw_title = (toc_titles.get(sf) or h_txt or '').strip()
                if raw_title and not sp_record['raw_title']:
                    sp_record['raw_title'] = raw_title
                    sp_record['title'] = _humanize_epub_chapter_title(raw_title, sf)

                link_cnt = len(soup.find_all('a'))
                text = soup.get_text('\n', strip=True)
                text = re.sub(r'\s+', ' ', text).strip()
                if len(text) < 40:
                    continue
                if raw_title.lower() in ('contents', 'table of contents', 'toc') and (link_cnt >= 6 or len(text) < 3500):
                    continue

                p_texts = [p.get_text(' ', strip=True) for p in soup.find_all(['p', 'h1', 'h2', 'h3', 'li', 'blockquote'])]
                joined = '\n\n'.join(t for t in p_texts if t)
                final_text = joined if len(joined) >= int(len(text) * 0.65) else text
                ch_title = (raw_title or f'Chapter {len(rtm_chapters) + 1}')[:120]
                split_parts = _split_long_chapter_for_alignment(ch_title, final_text, max_chars=35000)

                tot_part_chars = max(1, sum(len(pt.get('text') or '') for pt in split_parts))
                part_cum = 0
                for p_i, pt in enumerate(split_parts):
                    p_len = len(pt.get('text') or '')
                    f_start = part_cum / tot_part_chars
                    f_end = (part_cum + p_len) / tot_part_chars
                    part_cum += p_len
                    m_start = int(round(f_start * moon_len))
                    m_end = int(round(f_end * moon_len))
                    rtm_idx = len(rtm_chapters)
                    sp_record['rtm_indices'].append(rtm_idx)
                    rtm_chapters.append({
                        'rtm_index': rtm_idx,
                        'spine_index': s_idx,
                        'title': str(pt.get('title') or ch_title),
                        'display_title': _humanize_epub_chapter_title(str(pt.get('title') or ch_title), sf),
                        'part_index': p_i,
                        'part_count': len(split_parts),
                        'moon_start_offset': m_start,
                        'moon_end_offset': m_end,
                        'full_book_start_pct': round(((cur_cum_start + m_start) / total_moon_chars) * 100.0, 4),
                        'full_book_end_pct': round(((cur_cum_start + m_end) / total_moon_chars) * 100.0, 4),
                    })

            result = {
                'spine_items': spine_items,
                'rtm_chapters': rtm_chapters,
                'total_moon_chars': total_moon_chars,
            }
            if len(_EPUB_ALIGNMENT_CACHE) >= 16:
                _EPUB_ALIGNMENT_CACHE.clear()
            _EPUB_ALIGNMENT_CACHE[cache_key] = result
            return result
    except Exception:
        return None


# ── Exact Text-Anchored Sync: Normalization, Fuzzy EPUB Matching & Audio Clip Pinpoint ──

_ADTS_SAMPLE_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]


def _normalize_words(text: str) -> List[str]:
    if not text:
        return []
    cleaned = str(text).lower().replace("\u2019", "'").replace("\u2018", "'").replace("'", "")
    return re.findall(r'[a-z0-9]+', cleaned)


def _word_fingerprint(words: List[str]) -> str:
    if not words:
        return ''
    return hashlib.sha1(' '.join(words[:12]).encode('utf-8')).hexdigest()[:12]


def _shingles(words: List[str], n: int = 3) -> set:
    if len(words) < n:
        return set()
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def _extract_epub_snippet(
    epub_align: Optional[Dict[str, Any]],
    spine_index: int,
    char_offset: int,
    max_words: int = 16,
) -> Dict[str, Any]:
    empty = {'snippet': '', 'words': [], 'word_hash': ''}
    if not epub_align:
        return empty
    spine_items = epub_align.get('spine_items') or []
    if not spine_items:
        return empty
    s_idx = max(0, min(int(spine_index), len(spine_items) - 1))
    raw_txt = str(spine_items[s_idx].get('moon_text') or '')
    if not raw_txt:
        return empty
    off = max(0, min(int(char_offset or 0), max(0, len(raw_txt) - 1)))
    win_start = max(0, off - 40)
    win_end = min(len(raw_txt), off + 240)
    chunk = raw_txt[win_start:win_end]
    # Snap start slightly forward if we cut mid-word (unless right at beginning)
    if win_start > 0 and chunk:
        sp = chunk.find(' ')
        if 0 < sp < 20:
            chunk = chunk[sp + 1:]
    chunk = re.sub(r'\s+', ' ', chunk).strip()
    raw_tokens = chunk.split()
    snippet = ' '.join(raw_tokens[:max_words])[:140]
    norm_w = _normalize_words(snippet)
    return {
        'snippet': snippet,
        'words': norm_w,
        'word_hash': _word_fingerprint(norm_w),
    }


def _compare_snippets(words_a: List[str], words_b: List[str]) -> Dict[str, Any]:
    if not words_a or not words_b:
        return {'score': 0.0, 'shared_shingles': 0, 'state': 'unknown'}
    sh_a = _shingles(words_a, 3)
    sh_b = _shingles(words_b, 3)
    shared_sh = len(sh_a & sh_b) if (sh_a and sh_b) else 0
    sh_score = (2.0 * shared_sh / (len(sh_a) + len(sh_b))) if (sh_a and sh_b) else 0.0

    tok_a = {w for w in words_a if len(w) > 1 or len(words_a) <= 4}
    tok_b = {w for w in words_b if len(w) > 1 or len(words_b) <= 4}
    dice = (2.0 * len(tok_a & tok_b) / (len(tok_a) + len(tok_b))) if (tok_a and tok_b) else 0.0
    score = round(max(dice, sh_score * 1.15), 3)

    if shared_sh >= 2 or score >= 0.45:
        state = 'verified_match'
    elif shared_sh >= 1 or score >= 0.24:
        state = 'close'
    else:
        state = 'different'
    return {
        'score': min(1.0, score),
        'shared_shingles': shared_sh,
        'state': state,
    }


def find_snippet_in_epub(
    epub_align: Optional[Dict[str, Any]],
    spoken_text: str,
    hint_pct: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """
    Fuzzy-locate a normalized spoken-word snippet inside an EPUB's spine items.
    Searches within ±20% of `hint_pct` first, then falls back to the entire book if needed.
    """
    if not epub_align:
        return None
    q_words = _normalize_words(spoken_text)
    if len(q_words) < 5:
        return None
    spine_items = epub_align.get('spine_items') or []
    tot_chars = int(epub_align.get('total_moon_chars') or 0)
    if not spine_items or tot_chars <= 0:
        return None

    q_sh3 = _shingles(q_words, 3)
    q_sh2 = _shingles(q_words, 2)
    q_rare = {w for w in q_words if len(w) >= 6}
    q_set = {w for w in q_words if len(w) > 1 or len(q_words) <= 5}
    q_len = len(q_words)

    def _search_spines(candidates: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], float]:
        best_res: Optional[Dict[str, Any]] = None
        best_score = 0.0
        best_loc = (-1, -1)
        second_score = 0.0

        for sp in candidates:
            raw_txt = str(sp.get('moon_text') or '')
            if len(raw_txt) < 30:
                continue
            s_idx = int(sp['spine_index'])
            cum_s = int(sp.get('moon_cum_start') or 0)

            tokens: List[str] = []
            offsets: List[int] = []
            for m in re.finditer(r"[A-Za-z0-9\u2019\u2018']+", raw_txt):
                w = m.group(0).lower().replace("\u2019", "").replace("\u2018", "").replace("'", "")
                if w:
                    tokens.append(w)
                    offsets.append(m.start())
            n_tok = len(tokens)
            if n_tok < 4:
                continue

            cand_positions: set = set()
            for i in range(max(0, n_tok - 2)):
                if q_sh3 and (tokens[i], tokens[i + 1], tokens[i + 2]) in q_sh3:
                    cand_positions.add(i)
            if not cand_positions and q_sh2:
                for i in range(max(0, n_tok - 1)):
                    if (tokens[i], tokens[i + 1]) in q_sh2:
                        cand_positions.add(i)
            if not cand_positions and q_rare:
                for i, t in enumerate(tokens):
                    if t in q_rare:
                        cand_positions.add(i)
            if not cand_positions:
                continue

            # Deduplicate nearby starting offsets within 4 words so we score distinct spots
            sorted_pos = sorted(cand_positions)
            eval_starts: List[int] = []
            for pos in sorted_pos:
                w_start = max(0, pos - 4)
                if not eval_starts or w_start - eval_starts[-1] >= 4:
                    eval_starts.append(w_start)

            # Cap per-spine evaluations to keep worst-case latency tiny
            if len(eval_starts) > 120:
                eval_starts = eval_starts[:120]

            win_len = min(n_tok, q_len + 6)
            for ws in eval_starts:
                we = min(n_tok, ws + win_len)
                w_tokens = tokens[ws:we]
                if not w_tokens:
                    continue
                w_sh3 = _shingles(w_tokens, 3)
                shared_sh3 = len(q_sh3 & w_sh3) if q_sh3 else 0
                sh_ratio = (shared_sh3 / max(1, min(len(q_sh3), len(w_sh3)))) if (q_sh3 and w_sh3) else 0.0
                w_set = {w for w in w_tokens if len(w) > 1 or len(w_tokens) <= 5}
                dice = (2.0 * len(q_set & w_set) / (len(q_set) + len(w_set))) if (q_set and w_set) else 0.0
                raw_conf = 0.55 * dice + 0.45 * sh_ratio
                if shared_sh3 >= 2:
                    raw_conf = max(raw_conf, min(1.0, 0.55 + 0.08 * shared_sh3))
                char_off = offsets[ws]
                est_pct = max(0.0, min(100.0, ((cum_s + char_off) / tot_chars) * 100.0))
                if hint_pct is not None:
                    prox = max(0.0, 0.04 * (1.0 - min(1.0, abs(est_pct - float(hint_pct)) / 25.0)))
                else:
                    prox = 0.0
                rank_score = raw_conf + prox

                if rank_score > best_score:
                    if best_loc != (-1, -1) and (best_loc[0] != s_idx or abs(best_loc[1] - char_off) > 250):
                        second_score = best_score
                    best_score = rank_score
                    best_loc = (s_idx, char_off)
                    snip_obj = _extract_epub_snippet(epub_align, s_idx, char_off, max_words=min(18, max(12, q_len)))
                    best_res = {
                        'spine_index': s_idx,
                        'char_offset': int(char_off),
                        'true_book_pct': round(est_pct, 2),
                        'matched_snippet': snip_obj.get('snippet') or '',
                        'confidence': round(min(1.0, raw_conf), 3),
                        'shared_shingles': int(shared_sh3),
                        'word_hash': _word_fingerprint(q_words),
                    }
                elif rank_score > second_score:
                    if best_loc[0] != s_idx or abs(best_loc[1] - char_off) > 250:
                        second_score = rank_score

        return best_res, second_score

    if hint_pct is not None:
        hp = float(hint_pct)
        near = [
            sp for sp in spine_items
            if float(sp.get('end_pct') or 0.0) >= hp - 20.0 and float(sp.get('start_pct') or 0.0) <= hp + 20.0
        ]
        hit, sec = _search_spines(near)
        if hit and float(hit['confidence']) >= 0.42:
            return hit
    else:
        hit, sec = None, 0.0

    hit_all, sec_all = _search_spines(spine_items)
    if hit_all:
        conf = float(hit_all['confidence'])
        if conf >= 0.45 or (conf >= 0.36 and (conf - max(0.0, sec_all - 0.04)) >= 0.10):
            return hit_all
    if hit and float(hit['confidence']) >= 0.36:
        return hit
    return None


def _load_rtm_sync_anchors(rtm_info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    phys_dir = rtm_info.get('phys_dir')
    if not rtm_info.get('is_rtm') or not phys_dir:
        return None
    sa_path = Path(phys_dir) / 'sync_anchors.json'
    if not sa_path.exists():
        return None
    try:
        st = sa_path.stat()
        key = (str(sa_path), int(st.st_mtime_ns))
        cached = _RTM_ANCHORS_CACHE.get(key)
        if cached is not None:
            return cached
        data = json.loads(sa_path.read_text(encoding='utf-8')) or {}
        if not isinstance(data, dict) or not isinstance(data.get('chapters'), dict):
            return None
        if len(_RTM_ANCHORS_CACHE) >= 24:
            _RTM_ANCHORS_CACHE.clear()
        _RTM_ANCHORS_CACHE[key] = data
        return data
    except Exception:
        return None


def _rtm_audio_to_epub_anchor(
    rtm_anchors: Optional[Dict[str, Any]],
    ch_idx: int,
    pos_sec: float,
) -> Optional[Dict[str, Any]]:
    if not rtm_anchors:
        return None
    ch_doc = (rtm_anchors.get('chapters') or {}).get(str(int(ch_idx)))
    if not isinstance(ch_doc, dict):
        return None
    pts = ch_doc.get('anchors') or []
    if not pts:
        return None
    t = max(0.0, float(pos_sec or 0.0))
    s_idx = int(ch_doc.get('spine_index', 0))
    if t <= float(pts[0][0]) or len(pts) == 1:
        return {'spine_index': s_idx, 'offset': int(pts[0][1]), 'snippet': str(pts[0][2] or '')}
    for i in range(len(pts) - 1):
        t0, o0, sn0 = float(pts[i][0]), int(pts[i][1]), str(pts[i][2] or '')
        t1, o1, _ = float(pts[i + 1][0]), int(pts[i + 1][1]), str(pts[i + 1][2] or '')
        if t <= t1:
            frac = ((t - t0) / max(0.01, t1 - t0)) if t1 > t0 else 0.0
            interp_off = int(round(o0 + frac * (o1 - o0)))
            return {'spine_index': s_idx, 'offset': max(0, interp_off), 'snippet': sn0}
    last = pts[-1]
    return {'spine_index': s_idx, 'offset': int(last[1]), 'snippet': str(last[2] or '')}


def _rtm_epub_to_audio_anchor(
    rtm_anchors: Optional[Dict[str, Any]],
    spine_index: int,
    char_offset: int,
) -> Optional[Dict[str, Any]]:
    if not rtm_anchors:
        return None
    target_sp = int(spine_index)
    target_off = max(0, int(char_offset or 0))
    matching_ch: List[Tuple[int, int, int, List[List[Any]]]] = []
    for k, ch_doc in (rtm_anchors.get('chapters') or {}).items():
        if not isinstance(ch_doc, dict) or int(ch_doc.get('spine_index', -1)) != target_sp:
            continue
        pts = ch_doc.get('anchors') or []
        if not pts:
            continue
        matching_ch.append((int(pts[0][1]), int(pts[-1][1]), int(k), pts))
    if not matching_ch:
        return None
    matching_ch.sort(key=lambda x: x[0])

    chosen = matching_ch[-1]
    for entry in matching_ch:
        min_o, max_o, _, _ = entry
        if target_off <= max_o:
            chosen = entry
            break
    _, _, ch_idx, pts = chosen
    if target_off <= int(pts[0][1]) or len(pts) == 1:
        return {'chapter_index': ch_idx, 'position_sec': round(max(0.0, float(pts[0][0])), 2), 'snippet': str(pts[0][2] or '')}
    for i in range(len(pts) - 1):
        t0, o0, sn0 = float(pts[i][0]), int(pts[i][1]), str(pts[i][2] or '')
        t1, o1, _ = float(pts[i + 1][0]), int(pts[i + 1][1]), str(pts[i + 1][2] or '')
        if target_off <= o1:
            frac = ((target_off - o0) / max(1, o1 - o0)) if o1 > o0 else 0.0
            interp_t = round(max(0.0, t0 + frac * (t1 - t0)), 2)
            return {'chapter_index': ch_idx, 'position_sec': interp_t, 'snippet': sn0}
    last = pts[-1]
    return {'chapter_index': ch_idx, 'position_sec': round(max(0.0, float(last[0])), 2), 'snippet': str(last[2] or '')}


# ── Pure-Python 14-Second Audio Clip Extractor (.mp3 & .m4b/.m4a ADTS AAC) ──

def _iter_mp4_boxes(f: Any, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            break
        size, btype = struct.unpack('>I4s', hdr)
        hdr_len = 8
        if size == 1:
            ext = f.read(8)
            if len(ext) < 8:
                break
            size = struct.unpack('>Q', ext)[0]
            hdr_len = 16
        elif size == 0:
            size = end - pos
        if size < hdr_len or pos + size > end:
            break
        yield btype.decode('latin-1', errors='replace'), pos + hdr_len, pos + size
        pos += size


def _parse_esds_aac_config(data: bytes) -> Tuple[int, int, int]:
    """Return `(audio_object_type, sample_rate_idx, channel_config)` from an MP4 `esds` atom payload."""
    pos = 4  # skip version + flags
    end = len(data)

    def _read_len(p: int) -> Tuple[int, int]:
        val = 0
        for _ in range(4):
            if p >= end:
                break
            b = data[p]
            p += 1
            val = (val << 7) | (b & 0x7F)
            if not (b & 0x80):
                break
        return val, p

    while pos < end:
        tag = data[pos]
        pos += 1
        dlen, pos = _read_len(pos)
        if tag == 0x03:  # ES_Descriptor
            if pos + 3 > end:
                break
            pos += 2  # ES_ID
            flags = data[pos]
            pos += 1
            if flags & 0x80:
                pos += 2
            if flags & 0x40 and pos < end:
                pos += 1 + data[pos]
            if flags & 0x20:
                pos += 2
        elif tag == 0x04:  # DecoderConfigDescriptor
            if pos + 13 > end:
                break
            pos += 13
        elif tag == 0x05:  # DecoderSpecificInfo (AudioSpecificConfig)
            if pos + 2 <= end:
                b0, b1 = data[pos], data[pos + 1]
                aot = (b0 >> 3) & 0x1F
                sr_idx = ((b0 & 0x07) << 1) | ((b1 >> 7) & 0x01)
                ch_cfg = (b1 >> 3) & 0x0F
                if aot == 5:  # SBR/HE-AAC: base profile for ADTS header is LC (2)
                    aot = 2
                return (aot or 2), (sr_idx if 0 <= sr_idx < len(_ADTS_SAMPLE_RATES) else 3), (ch_cfg or 1)
            break
        else:
            pos += dlen
    return 2, 3, 1  # Safe fallback: AAC-LC, 48kHz, mono


def _make_adts_header(frame_len: int, aot: int, sr_idx: int, ch_cfg: int) -> bytes:
    full_len = frame_len + 7
    profile = max(0, min(3, aot - 1))
    b0 = 0xFF
    b1 = 0xF1  # MPEG-4, Layer 0, no CRC
    b2 = ((profile & 0x03) << 6) | ((sr_idx & 0x0F) << 2) | ((ch_cfg >> 2) & 0x01)
    b3 = ((ch_cfg & 0x03) << 6) | ((full_len >> 11) & 0x03)
    b4 = (full_len >> 3) & 0xFF
    b5 = ((full_len & 0x07) << 5) | 0x1F
    b6 = 0xFC
    return bytes((b0, b1, b2, b3, b4, b5, b6))


def _extract_m4b_aac_clip(file_path: Path, pos_sec: float, window_sec: float = 14.0, max_bytes: int = 600_000) -> Tuple[Optional[bytes], str, str]:
    file_size = int(file_path.stat().st_size)
    t_start = max(0.0, float(pos_sec) - (window_sec / 2.0))
    t_end = t_start + window_sec

    with file_path.open('rb') as f:
        moov_range = None
        for btype, ds, de in _iter_mp4_boxes(f, 0, file_size):
            if btype == 'moov':
                moov_range = (ds, de)
                break
        if not moov_range:
            return None, '', 'M4B missing moov atom'

        audio_stbl = None
        timescale = 0
        for btype, ts, te in _iter_mp4_boxes(f, moov_range[0], moov_range[1]):
            if btype != 'trak':
                continue
            mdia_r = None
            for mt, ms, me in _iter_mp4_boxes(f, ts, te):
                if mt == 'mdia':
                    mdia_r = (ms, me)
                    break
            if not mdia_r:
                continue
            is_soun = False
            cur_ts = 0
            cur_stbl = None
            for dt, ds, de in _iter_mp4_boxes(f, mdia_r[0], mdia_r[1]):
                if dt == 'hdlr':
                    f.seek(ds)
                    hb = f.read(12)
                    if len(hb) >= 12 and hb[8:12] == b'soun':
                        is_soun = True
                elif dt == 'mdhd':
                    f.seek(ds)
                    ver_b = f.read(1)
                    if ver_b == b'\x01':
                        f.seek(ds + 20)
                        tb = f.read(4)
                    else:
                        f.seek(ds + 12)
                        tb = f.read(4)
                    if len(tb) == 4:
                        cur_ts = struct.unpack('>I', tb)[0]
                elif dt == 'minf':
                    for nt, ns, ne in _iter_mp4_boxes(f, ds, de):
                        if nt == 'stbl':
                            cur_stbl = (ns, ne)
                            break
            if is_soun and cur_stbl and cur_ts > 0:
                audio_stbl = cur_stbl
                timescale = cur_ts
                break

        if not audio_stbl or timescale <= 0:
            return None, '', 'No AAC audio track found in M4B'

        stts_entries: List[Tuple[int, int]] = []
        stsc_entries: List[Tuple[int, int, int]] = []
        chunk_offsets: List[int] = []
        sample_size_const = 0
        sample_sizes: List[int] = []
        aot, sr_idx, ch_cfg = 2, 3, 1
        found_mp4a = False

        for st_t, ss, se in _iter_mp4_boxes(f, audio_stbl[0], audio_stbl[1]):
            if st_t == 'stsd':
                f.seek(ss)
                hdr = f.read(8)
                if len(hdr) == 8:
                    for et, es, ee in _iter_mp4_boxes(f, ss + 8, se):
                        if et == 'mp4a':
                            found_mp4a = True
                            # AudioSampleEntry fixed header = 28 bytes
                            if es + 28 <= ee:
                                f.seek(es + 16)
                                ch_cnt, _, _, _, sr_fixed = struct.unpack('>HHHH I', f.read(12))
                                sr_hz = sr_fixed >> 16
                                if sr_hz in _ADTS_SAMPLE_RATES:
                                    sr_idx = _ADTS_SAMPLE_RATES.index(sr_hz)
                                if ch_cnt in (1, 2):
                                    ch_cfg = ch_cnt
                                for ct, cs, ce in _iter_mp4_boxes(f, es + 28, ee):
                                    if ct == 'esds':
                                        f.seek(cs)
                                        aot, sr_idx, ch_cfg = _parse_esds_aac_config(f.read(min(512, ce - cs)))
                                        break
                            break
            elif st_t == 'stts':
                f.seek(ss)
                _, cnt = struct.unpack('>II', f.read(8))
                raw = f.read(cnt * 8)
                stts_entries = [struct.unpack('>II', raw[i:i + 8]) for i in range(0, min(len(raw), cnt * 8), 8)]
            elif st_t == 'stsz':
                f.seek(ss)
                _, sample_size_const, cnt = struct.unpack('>III', f.read(12))
                if sample_size_const == 0:
                    raw = f.read(cnt * 4)
                    sample_sizes = list(struct.unpack(f'>{len(raw) // 4}I', raw))
            elif st_t == 'stsc':
                f.seek(ss)
                _, cnt = struct.unpack('>II', f.read(8))
                raw = f.read(cnt * 12)
                stsc_entries = [struct.unpack('>III', raw[i:i + 12]) for i in range(0, min(len(raw), cnt * 12), 12)]
            elif st_t == 'stco':
                f.seek(ss)
                _, cnt = struct.unpack('>II', f.read(8))
                raw = f.read(cnt * 4)
                chunk_offsets = list(struct.unpack(f'>{len(raw) // 4}I', raw))
            elif st_t == 'co64':
                f.seek(ss)
                _, cnt = struct.unpack('>II', f.read(8))
                raw = f.read(cnt * 8)
                chunk_offsets = list(struct.unpack(f'>{len(raw) // 8}Q', raw))

        if not found_mp4a or not stts_entries or not stsc_entries or not chunk_offsets:
            return None, '', 'Unsupported or incomplete AAC sample table in M4B'

        target_tick_start = int(t_start * timescale)
        target_tick_end = int(t_end * timescale)
        cur_tick = 0
        cur_sample = 0
        s_start = -1
        s_end = -1
        for scnt, sdur in stts_entries:
            seg_end_tick = cur_tick + scnt * sdur
            if s_start < 0 and seg_end_tick >= target_tick_start:
                s_start = cur_sample + (max(0, target_tick_start - cur_tick) // max(1, sdur))
            if s_end < 0 and seg_end_tick >= target_tick_end:
                s_end = cur_sample + (max(0, target_tick_end - cur_tick) // max(1, sdur))
                break
            cur_tick = seg_end_tick
            cur_sample += scnt
        total_samples = len(sample_sizes) if sample_size_const == 0 else sum(c for c, _ in stts_entries)
        if s_start < 0:
            s_start = max(0, total_samples - 300)
        if s_end < 0 or s_end <= s_start:
            s_end = min(total_samples - 1, s_start + 700)
        s_start = max(0, min(s_start, total_samples - 1))
        s_end = max(s_start, min(s_end, total_samples - 1))

        # Walk stsc runs to map sample range [s_start, s_end] -> (offset, size)
        out_adts = bytearray()
        num_chunks = len(chunk_offsets)
        sample_cursor = 0
        for run_idx, (first_ch_1b, spc, _) in enumerate(stsc_entries):
            c_start = first_ch_1b - 1
            c_end = (stsc_entries[run_idx + 1][0] - 1) if (run_idx + 1 < len(stsc_entries)) else num_chunks
            for ch_i in range(c_start, min(c_end, num_chunks)):
                ch_first_s = sample_cursor
                ch_last_s = sample_cursor + spc - 1
                sample_cursor += spc
                if ch_last_s < s_start:
                    continue
                if ch_first_s > s_end:
                    break
                cur_off = chunk_offsets[ch_i]
                for si in range(ch_first_s, ch_last_s + 1):
                    sz = sample_size_const if sample_size_const > 0 else (sample_sizes[si] if si < len(sample_sizes) else 0)
                    if s_start <= si <= s_end and sz > 0:
                        f.seek(cur_off)
                        frame = f.read(sz)
                        if len(frame) == sz:
                            out_adts.extend(_make_adts_header(sz, aot, sr_idx, ch_cfg))
                            out_adts.extend(frame)
                            if len(out_adts) >= max_bytes:
                                return bytes(out_adts), 'audio/aac', ''
                    cur_off += sz
            if sample_cursor > s_end:
                break

        if not out_adts:
            return None, '', 'No AAC frames extracted at bookmark position'
        return bytes(out_adts), 'audio/aac', ''


def _extract_audio_clip_bytes(
    file_path: Path,
    pos_sec: float,
    window_sec: float = 14.0,
    chapter_dur_sec: float = 0.0,
    max_bytes: int = 600_000,
) -> Tuple[Optional[bytes], str, str]:
    """Extract a short (~14s) audio clip around `pos_sec` from `.mp3` or `.m4b`/`.m4a` with zero ffmpeg dependency."""
    if not file_path or not file_path.exists():
        return None, '', 'Audiobook chapter file not found on disk'
    ext = file_path.suffix.lower()
    if ext in ('.m4b', '.m4a', '.mp4'):
        try:
            return _extract_m4b_aac_clip(file_path, pos_sec, window_sec=window_sec, max_bytes=max_bytes)
        except Exception as exc:
            return None, '', f'M4B clip extraction error: {exc}'
    if ext == '.mp3':
        try:
            sz = int(file_path.stat().st_size)
            with file_path.open('rb') as f:
                hdr = f.read(10)
                id3_skip = 0
                if len(hdr) == 10 and hdr[:3] == b'ID3':
                    tag_sz = ((hdr[6] & 0x7F) << 21) | ((hdr[7] & 0x7F) << 14) | ((hdr[8] & 0x7F) << 7) | (hdr[9] & 0x7F)
                    id3_skip = 10 + tag_sz
                audio_bytes = max(0, sz - id3_skip)
                bps = (audio_bytes / chapter_dur_sec) if (chapter_dur_sec and chapter_dur_sec > 0.5) else 6000.0
                t_start = max(0.0, float(pos_sec) - (window_sec / 2.0))
                off_start = id3_skip + int(t_start * bps)
                read_len = min(max_bytes, max(16384, int(window_sec * bps) + 4096))
                off_start = max(id3_skip, min(off_start, max(id3_skip, sz - read_len)))
                f.seek(off_start)
                buf = f.read(read_len)
            # Align start to first MP3 frame sync (0xFF followed by 0xE0 mask)
            sync_at = 0
            for i in range(max(0, min(len(buf) - 2, 4096))):
                if buf[i] == 0xFF and (buf[i + 1] & 0xE0) == 0xE0:
                    sync_at = i
                    break
            clip = buf[sync_at:]
            if len(clip) < 2048:
                return None, '', 'Extracted MP3 clip was too short'
            return clip, 'audio/mpeg', ''
        except Exception as exc:
            return None, '', f'MP3 clip extraction error: {exc}'
    return None, '', f'Unsupported audio format for clip extraction: {ext}'


def build_moon_po_for_pct(target_pct: float, epub_path: Optional[Path]) -> str:
    """
    Build a Moon+ Reader `.po` line (`<dev_ms>*<chap>@0#<char_off>:<pct>%`) calibrated
    to the EPUB's spine text lengths so Moon+ opens at the matching chapter & offset.
    """
    pct = max(0.0, min(100.0, float(target_pct or 0.0)))
    new_prefix = f"{int(time.time() * 1000)}*"
    if pct <= 0.0 or not epub_path or not epub_path.exists() or epub_path.suffix.lower() != '.epub':
        return f"{new_prefix}0@0#0:{pct:.1f}%"

    align = _build_epub_alignment(epub_path)
    if align and align.get('total_moon_chars', 0) > 0:
        tot = int(align['total_moon_chars'])
        spine_items = align['spine_items']
        target_pos = int(round((pct / 100.0) * tot))
        for sp in spine_items:
            ch = int(sp['spine_index'])
            cum = int(sp['moon_cum_start'])
            tl = int(sp['moon_len'])
            if cum + tl >= target_pos or ch == len(spine_items) - 1:
                new_off = max(0, min(max(0, tl - 1), target_pos - cum))
                return f"{new_prefix}{ch}@0#{new_off}:{pct:.1f}%"

    return f"{new_prefix}0@0#0:{pct:.1f}%"


def _get_audio_chapters_and_duration(audio_item: Any) -> Tuple[List[Dict[str, Any]], float, str]:
    from .opds import inspect_audiobook_directory

    target_path = _get_item_primary_audio_path(audio_item)
    if not target_path:
        return [], 0.0, ''
    info = inspect_audiobook_directory(target_path, include_cover=False, parse_all_chapters=True)
    if not info.get('ok'):
        return [], 0.0, target_path
    return (
        list(info.get('chapters') or []),
        float(info.get('total_duration_sec') or 0.0),
        str(info.get('dir_path') or target_path),
    )


def pct_to_audiobook_position(
    chapters: List[Dict[str, Any]],
    total_duration_sec: float,
    target_pct: float,
) -> Tuple[int, str, float, float]:
    """
    Map an overall percentage (0–100) to `(chapter_index, chapter_title, position_sec, total_elapsed_sec)`.
    """
    pct = max(0.0, min(100.0, float(target_pct or 0.0)))
    if not chapters or total_duration_sec <= 0.0:
        return 0, (chapters[0].get('title', 'Chapter 1') if chapters else ''), 0.0, 0.0

    target_elapsed = round((pct / 100.0) * total_duration_sec, 2)
    for idx, ch in enumerate(chapters):
        start_s = float(ch.get('start_offset_sec') or 0.0)
        dur_s = float(ch.get('duration_sec') or 0.0)
        end_s = start_s + dur_s
        if target_elapsed <= end_s or idx == len(chapters) - 1:
            pos_in_ch = max(0.0, min(max(0.0, dur_s - 0.5) if dur_s > 1.0 else dur_s, target_elapsed - start_s))
            return int(ch.get('index', idx)), str(ch.get('title') or f'Chapter {idx + 1}'), round(pos_in_ch, 2), target_elapsed
    last_ch = chapters[-1]
    return int(last_ch.get('index', len(chapters) - 1)), str(last_ch.get('title') or ''), 0.0, target_elapsed


def _format_hms_short(seconds: float) -> str:
    tot = max(0, int(round(seconds or 0.0)))
    hh, rem = divmod(tot, 3600)
    mm, ss = divmod(rem, 60)
    return f"{hh}:{mm:02d}:{ss:02d}" if hh > 0 else f"{mm}:{ss:02d}"


def _fetch_sync_history(audio_item_id: str, book_item_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    _ensure_bookmark_sync_history_table()
    rows_out: List[Dict[str, Any]] = []
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT id, mode, source_device, target_pct,
                       before_audio_json, before_ebook_pct,
                       after_audio_json, after_ebook_pct,
                       summary, reverted, created_at
                FROM catalog_bookmark_sync_history
                WHERE audio_item_id = %s AND book_item_id = %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                [str(audio_item_id), str(book_item_id), max(1, min(int(limit or 20), 50))],
            )
            for r in cur.fetchall():
                try:
                    ba = json.loads(r[4] or '{}')
                except Exception:
                    ba = {}
                try:
                    aa = json.loads(r[6] or '{}')
                except Exception:
                    aa = {}
                created_dt = r[10]
                created_str = created_dt.strftime('%Y-%m-%d %H:%M') if hasattr(created_dt, 'strftime') else str(created_dt or '')
                b_pct = ba.get('true_book_pct') if ba.get('true_book_pct') is not None else ba.get('progress_pct')
                a_pct = aa.get('true_book_pct') if aa.get('true_book_pct') is not None else aa.get('progress_pct')
                rows_out.append({
                    'id': int(r[0]),
                    'mode': str(r[1] or ''),
                    'source_device': str(r[2] or 'web'),
                    'target_pct': round(float(r[3] or 0.0), 1),
                    'before_audio_pct': round(float(b_pct or 0.0), 1),
                    'before_ebook_pct': round(float(r[5] or 0.0), 1),
                    'after_audio_pct': round(float(a_pct or 0.0), 1),
                    'after_ebook_pct': round(float(r[7] or 0.0), 1),
                    'summary': str(r[8] or ''),
                    'reverted': bool(r[9]),
                    'created_at': created_str,
                })
    except Exception:
        pass
    return rows_out


def _get_read_to_me_info(ab_dir_path: str) -> Dict[str, Any]:
    """
    Inspect `ab_dir_path` for `read_to_me.json` and `.mp3` chapter files using directory-safe
    `_resolve_audiobook_dir()`.
    """
    empty = {
        'is_rtm': False,
        'phys_dir': None,
        'meta': {},
        'built_count': 0,
        'planned_count': 0,
        'source_file_name': '',
        'mp3_files': [],
    }
    if not ab_dir_path:
        return empty
    phys = _resolve_audiobook_dir(ab_dir_path)
    if not phys or not phys.is_dir():
        return empty
    try:
        rtm_p = phys / 'read_to_me.json'
        is_rtm_folder = '[read-to-me]' in phys.name.lower() or rtm_p.exists()
        if not is_rtm_folder:
            return empty
        meta: Dict[str, Any] = {}
        if rtm_p.exists():
            try:
                meta = json.loads(rtm_p.read_text(encoding='utf-8')) or {}
            except Exception:
                meta = {}
        mp3_files = sorted(
            (Path(e.path) for e in os.scandir(phys) if e.is_file() and e.name.lower().endswith('.mp3') and e.stat().st_size > 1024),
            key=lambda p: p.name.lower(),
        )
        built = len(mp3_files)
        planned = int(meta.get('chapters_count') or 0)
        return {
            'is_rtm': True,
            'phys_dir': phys,
            'meta': meta,
            'built_count': built,
            'planned_count': planned,
            'source_file_name': str(meta.get('source_file_name') or '').strip(),
            'mp3_files': mp3_files,
        }
    except Exception:
        return empty


def _get_read_to_me_chapter_plan_counts(ab_dir_path: str) -> Tuple[int, int]:
    info = _get_read_to_me_info(ab_dir_path)
    if not info.get('is_rtm'):
        return 0, 0
    return int(info.get('built_count') or 0), int(info.get('planned_count') or 0)


def _estimate_single_rtm_mp3_duration_sec(rtm_info: Dict[str, Any], chapter_index: int) -> float:
    """
    Fast O(1) duration estimate for a single Read-to-Me MP3 chapter (`audio-24khz-48kbitrate-mono-mp3`
    = 6,000 bytes/sec CBR) so `get_pair_sync_status` doesn't need to parse every MP3 on disk.
    """
    mp3s: List[Path] = rtm_info.get('mp3_files') or []
    if chapter_index < 0 or chapter_index >= len(mp3s):
        return 0.0
    p = mp3s[chapter_index]
    try:
        sz = int(p.stat().st_size)
        id3_skip = 0
        with p.open('rb') as fh:
            hdr = fh.read(10)
            if len(hdr) == 10 and hdr[:3] == b'ID3':
                tag_sz = ((hdr[6] & 0x7F) << 21) | ((hdr[7] & 0x7F) << 14) | ((hdr[8] & 0x7F) << 7) | (hdr[9] & 0x7F)
                id3_skip = 10 + tag_sz
        audio_bytes = max(0, sz - id3_skip)
        return round(audio_bytes / 6000.0, 2)
    except Exception:
        return 0.0


def _compute_true_audio_book_pct(
    ab_bm: Dict[str, Any],
    rtm_info: Dict[str, Any],
    epub_align: Optional[Dict[str, Any]],
    chapters: Optional[List[Dict[str, Any]]] = None,
) -> float:
    """
    Return the audiobook's true full-book progress percentage (`0.0..100.0`) on the exact same
    character-weighted scale as Moon+ Reader's EPUB percentage.
    """
    raw_audio_pct = max(0.0, min(100.0, float(ab_bm.get('progress_pct') or 0.0)))
    ch_idx = int(ab_bm.get('chapter_index') or 0)
    pos_sec = max(0.0, float(ab_bm.get('position_sec') or 0.0))

    if raw_audio_pct <= 0.0 and ch_idx <= 0 and pos_sec <= 0.0:
        return 0.0

    if rtm_info.get('is_rtm'):
        built_cnt = int(rtm_info.get('built_count') or 0)
        planned_cnt = int(rtm_info.get('planned_count') or 0)
        is_partial = planned_cnt > 0 and 0 < built_cnt < planned_cnt

        rtm_anchors = _load_rtm_sync_anchors(rtm_info)
        anch = _rtm_audio_to_epub_anchor(rtm_anchors, ch_idx, pos_sec) if rtm_anchors else None
        if anch and epub_align and epub_align.get('total_moon_chars', 0) > 0:
            s_items = epub_align.get('spine_items') or []
            s_idx = max(0, min(int(anch['spine_index']), len(s_items) - 1))
            cum_s = int(s_items[s_idx].get('moon_cum_start') or 0)
            tot_c = int(epub_align['total_moon_chars'])
            exact_pct = round(max(0.0, min(100.0, ((cum_s + int(anch['offset'])) / tot_c) * 100.0)), 2)
            return exact_pct

        rtm_chapters = (epub_align or {}).get('rtm_chapters') or []
        if rtm_chapters and (planned_cnt <= 0 or len(rtm_chapters) == planned_cnt or ch_idx < len(rtm_chapters)):
            if not is_partial and raw_audio_pct >= 99.5 and ch_idx >= len(rtm_chapters) - 1:
                return 100.0
            clamped_idx = max(0, min(ch_idx, len(rtm_chapters) - 1))
            rc = rtm_chapters[clamped_idx]
            ch_dur = 0.0
            if chapters and clamped_idx < len(chapters):
                ch_dur = float(chapters[clamped_idx].get('duration_sec') or 0.0)
            if ch_dur <= 0.0:
                ch_dur = _estimate_single_rtm_mp3_duration_sec(rtm_info, clamped_idx)
            frac = max(0.0, min(1.0, pos_sec / ch_dur)) if ch_dur > 0.0 else 0.0
            s_pct = float(rc['full_book_start_pct'])
            e_pct = float(rc['full_book_end_pct'])
            return round(max(0.0, min(100.0, s_pct + frac * (e_pct - s_pct))), 2)

        coverage_ratio = (built_cnt / planned_cnt) if is_partial else 1.0
        return round(raw_audio_pct * coverage_ratio, 2)

    return round(raw_audio_pct, 2)


def _resolve_calibrated_spine_position(
    best_po: Optional[Dict[str, Any]],
    epub_align: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """
    Calibrate a Moon+ `.po` `(chapter, offset, pct)` against `epub_align` (`spine_items`, `total_moon_chars`).
    Automatically corrects spine-index offsets caused by:
      1) EPUB3 `nav.xhtml` / `linear="no"` front-matter items skipped by Moon+ Reader's chapter numbering, or
      2) Multi-edition EPUBs attached to the same catalog book (e.g. Moon+ opened an OPDS edition with 3
         front-matter files while Read-to-Me converted an edition with 5 front-matter files).
    Returns `{'spine_index': int, 'offset': int, 'struct_pct': float, 'spine_shift': int}`.
    """
    if not best_po or not epub_align:
        return None
    parsed = best_po.get('parsed') or {}
    if not parsed.get('has_chapter_pos'):
        return None
    spine_items = epub_align.get('spine_items') or []
    tot_chars = int(epub_align.get('total_moon_chars') or 0)
    if not spine_items or tot_chars <= 0:
        return None

    raw_ch = int(parsed.get('chapter') or 0)
    raw_off = max(0, int(parsed.get('offset') or 0))
    po_pct = max(0.0, min(100.0, float(parsed.get('pct') or 0.0)))

    s_direct = max(0, min(raw_ch, len(spine_items) - 1))
    sp_direct = spine_items[s_direct]
    len_direct = max(0, int(sp_direct.get('moon_len') or 0))
    off_direct = min(raw_off, len_direct)
    pct_direct = round(max(0.0, min(100.0, ((int(sp_direct.get('moon_cum_start') or 0) + off_direct) / tot_chars) * 100.0)), 2)

    # 1. Direct spine index already matches Moon+'s reported book % within 1.5%
    if raw_off <= len_direct + 60 and abs(pct_direct - po_pct) <= 1.5:
        return {
            'spine_index': s_direct,
            'offset': off_direct,
            'struct_pct': pct_direct,
            'spine_shift': raw_ch - s_direct,
        }

    # 2. Front-matter / edition spine shift: find the spine item where `raw_off` matches `po_pct` within 1.5%
    best_cand: Optional[Tuple[float, int, int, float]] = None
    for idx, sp in enumerate(spine_items):
        m_len = max(0, int(sp.get('moon_len') or 0))
        if m_len < max(40, raw_off - 120):
            continue
        eff_off = min(raw_off, m_len)
        cand_pct = max(0.0, min(100.0, ((int(sp.get('moon_cum_start') or 0) + eff_off) / tot_chars) * 100.0))
        pct_err = abs(cand_pct - po_pct)
        if pct_err <= 1.5:
            score = pct_err + 0.04 * abs(idx - raw_ch)
            if best_cand is None or score < best_cand[0]:
                best_cand = (score, idx, eff_off, round(cand_pct, 2))

    if best_cand is not None:
        _, chosen_idx, chosen_off, chosen_pct = best_cand
        return {
            'spine_index': chosen_idx,
            'offset': chosen_off,
            'struct_pct': chosen_pct,
            'spine_shift': raw_ch - chosen_idx,
        }

    # 3. Different chapter splitting across editions: map by character-weighted `po_pct` across `total_moon_chars`
    target_char = int(round((po_pct / 100.0) * tot_chars))
    for idx, sp in enumerate(spine_items):
        cum_s = int(sp.get('moon_cum_start') or 0)
        m_len = max(0, int(sp.get('moon_len') or 0))
        if cum_s + m_len >= target_char or idx == len(spine_items) - 1:
            eff_off = max(0, min(max(0, m_len - 1), target_char - cum_s))
            cand_pct = round(max(0.0, min(100.0, ((cum_s + eff_off) / tot_chars) * 100.0)), 2)
            return {
                'spine_index': idx,
                'offset': eff_off,
                'struct_pct': cand_pct,
                'spine_shift': raw_ch - idx,
            }

    return {
        'spine_index': s_direct,
        'offset': off_direct,
        'struct_pct': pct_direct,
        'spine_shift': 0,
    }


def _compute_structural_ebook_pct(
    best_po: Optional[Dict[str, Any]],
    epub_align: Optional[Dict[str, Any]],
) -> Optional[float]:
    cal = _resolve_calibrated_spine_position(best_po, epub_align)
    return float(cal['struct_pct']) if cal is not None else None


def _extract_chapter_number_or_key(title: str) -> Tuple[Optional[int], str]:
    """
    Extract an explicit chapter number (if present) or normalized heading key (e.g. 'prologue', 'epilogue')
    for unambiguous commercial-audiobook chapter matching.
    """
    t = str(title or '').strip()
    if not t:
        return None, ''
    # Strip leading 3-digit track prefix like "025 - Chapter 23" -> "Chapter 23"
    t_no_trk = re.sub(r'^\d{2,3}\s*[-–—.:]\s*', '', t).strip()
    if re.fullmatch(r'\d{1,3}', t_no_trk):
        return int(t_no_trk), ''
    m_ch = re.match(r'^(?:chapter|ch\.?)\s*0*(\d{1,3})\b', t_no_trk, flags=re.I)
    if m_ch:
        return int(m_ch.group(1)), ''
    norm = re.sub(r'[^a-z0-9]+', ' ', t_no_trk.lower()).strip()
    if norm in ('prologue', 'epilogue', 'introduction', 'foreword', 'afterword', 'preface'):
        return None, norm
    return None, norm


def _map_ebook_to_audio_position(
    best_po: Optional[Dict[str, Any]],
    target_pct: float,
    epub_align: Optional[Dict[str, Any]],
    chapters: List[Dict[str, Any]],
    total_dur: float,
    rtm_info: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Map an Ebook Moon+ `.po` position (`best_po`, `target_pct`) to an exact audiobook
    `(chapter_index, chapter_title, position_sec, total_elapsed_sec)`.
    """
    parsed = (best_po or {}).get('parsed') or {}
    has_ch_pos = bool(parsed.get('has_chapter_pos'))
    cal_pos = _resolve_calibrated_spine_position(best_po, epub_align) if (best_po and has_ch_pos) else None
    spine_ch = int(cal_pos['spine_index']) if cal_pos is not None else int(parsed.get('chapter') or 0)
    char_off = int(cal_pos['offset']) if cal_pos is not None else max(0, int(parsed.get('offset') or 0))

    # 1. Exact Structural Alignment for Read-to-Me Audiobooks
    rtm_chapters: List[Dict[str, Any]] = list((epub_align or {}).get('rtm_chapters') or [])
    spine_items: List[Dict[str, Any]] = list((epub_align or {}).get('spine_items') or [])
    if rtm_info.get('is_rtm') and best_po and has_ch_pos:
        rtm_anchors = _load_rtm_sync_anchors(rtm_info)
        anch_a = _rtm_epub_to_audio_anchor(rtm_anchors, spine_ch, char_off) if rtm_anchors else None
        if anch_a:
            a_ch_idx = int(anch_a['chapter_index'])
            if 0 <= a_ch_idx < len(chapters):
                ch_obj = chapters[a_ch_idx]
                dur_s = float(ch_obj.get('duration_sec') or 0.0)
                start_s = float(ch_obj.get('start_offset_sec') or 0.0)
                max_pos = max(0.0, dur_s - 0.5) if dur_s > 1.0 else dur_s
                pos_s = round(max(0.0, min(max_pos, float(anch_a['position_sec']))), 2)
                return {
                    'ok': True,
                    'chapter_index': int(ch_obj.get('index', a_ch_idx)),
                    'chapter_title': str(ch_obj.get('title') or f'Chapter {a_ch_idx + 1}'),
                    'position_sec': pos_s,
                    'total_elapsed_sec': round(start_s + pos_s, 2),
                    'anchor_used': 'rtm_sentence_anchors',
                }
    if rtm_info.get('is_rtm') and rtm_chapters and spine_items:
        planned_cnt = int(rtm_info.get('planned_count') or len(rtm_chapters))
        if planned_cnt <= 0 or len(rtm_chapters) == planned_cnt:
            rtm_idx = 0
            frac_in_ch = 0.0

            if best_po and has_ch_pos:
                s_idx = max(0, min(spine_ch, len(spine_items) - 1))
                sp = spine_items[s_idx]
                r_indices: List[int] = list(sp.get('rtm_indices') or [])
                if r_indices:
                    chosen_rtm = r_indices[-1]
                    for cand_r in r_indices:
                        rc_cand = rtm_chapters[cand_r]
                        if char_off <= int(rc_cand['moon_end_offset']) or cand_r == r_indices[-1]:
                            chosen_rtm = cand_r
                            break
                    rtm_idx = chosen_rtm
                    rc = rtm_chapters[rtm_idx]
                    if char_off <= 25 and int(rc.get('part_index') or 0) == 0:
                        frac_in_ch = 0.0
                    else:
                        span = max(1, int(rc['moon_end_offset']) - int(rc['moon_start_offset']))
                        frac_in_ch = max(0.0, min(1.0, (char_off - int(rc['moon_start_offset'])) / span))
                else:
                    # Skipped `<40`-char divider / TOC / cover spine item -> advance to next spoken chapter
                    found_fwd = False
                    for s2 in range(s_idx + 1, len(spine_items)):
                        fwd_r = spine_items[s2].get('rtm_indices') or []
                        if fwd_r:
                            rtm_idx = int(fwd_r[0])
                            frac_in_ch = 0.0
                            found_fwd = True
                            break
                    if not found_fwd:
                        for s2 in range(s_idx - 1, -1, -1):
                            bwd_r = spine_items[s2].get('rtm_indices') or []
                            if bwd_r:
                                rtm_idx = int(bwd_r[-1])
                                frac_in_ch = 1.0
                                break
            else:
                # Percentage-only `.po` fallback: map via character-weighted `full_book_start_pct..end_pct`
                rtm_idx = len(rtm_chapters) - 1
                for rc in rtm_chapters:
                    if target_pct <= float(rc['full_book_end_pct']) or rc['rtm_index'] == len(rtm_chapters) - 1:
                        rtm_idx = int(rc['rtm_index'])
                        span_pct = max(0.0001, float(rc['full_book_end_pct']) - float(rc['full_book_start_pct']))
                        frac_in_ch = max(0.0, min(1.0, (target_pct - float(rc['full_book_start_pct'])) / span_pct))
                        break

            built_len = len(chapters)
            if rtm_idx >= built_len:
                max_built_pct = (
                    float(rtm_chapters[built_len - 1]['full_book_end_pct'])
                    if 0 < built_len <= len(rtm_chapters)
                    else 0.0
                )
                want_title = rtm_chapters[rtm_idx].get('display_title') or rtm_chapters[rtm_idx].get('title') or f'Chapter {rtm_idx + 1}'
                return {
                    'ok': False,
                    'not_built_yet': True,
                    'error': (
                        f"Read-to-Me has generated {built_len}/{len(rtm_chapters)} audio tracks (~{max_built_pct:.1f}% of the book) so far, "
                        f"and your ebook is on Track {rtm_idx + 1} ({want_title}, {target_pct:.1f}%). "
                        f"Wait until synthesis passes Track {rtm_idx + 1} before syncing audio."
                    ),
                }

            ch = chapters[rtm_idx]
            dur_s = float(ch.get('duration_sec') or 0.0)
            start_s = float(ch.get('start_offset_sec') or 0.0)
            max_pos = max(0.0, dur_s - 0.5) if dur_s > 1.0 else dur_s
            pos_sec = round(max(0.0, min(max_pos, frac_in_ch * dur_s)), 2)
            tot_el = round(start_s + pos_sec, 2)
            return {
                'ok': True,
                'chapter_index': int(ch.get('index', rtm_idx)),
                'chapter_title': str(ch.get('title') or f'Chapter {rtm_idx + 1}'),
                'position_sec': pos_sec,
                'total_elapsed_sec': tot_el,
            }

    # 2. Commercial / Standard Audiobook Chapter-Title Alignment (when unambiguous within ±10% of book)
    if not rtm_info.get('is_rtm') and best_po and has_ch_pos and spine_items and chapters and total_dur > 0.0:
        s_idx = max(0, min(spine_ch, len(spine_items) - 1))
        sp = spine_items[s_idx]
        ep_num, ep_key = _extract_chapter_number_or_key(sp.get('raw_title') or sp.get('title') or '')
        if ep_num is not None or (ep_key and len(ep_key) >= 5):
            # Check if audio tracks merely have synthetic "Chapter 1..N" labels with differing track counts
            generic_seq_count = sum(
                1 for idx, c in enumerate(chapters)
                if str(c.get('title') or '').strip().lower() in (f'chapter {idx + 1}', f'track {idx + 1}', f'part {idx + 1}')
            )
            content_spines = sum(1 for x in spine_items if x.get('rtm_indices'))
            allow_num_match = (generic_seq_count < int(len(chapters) * 0.85)) or (abs(len(chapters) - content_spines) <= 4)

            cands: List[Tuple[float, int, Dict[str, Any]]] = []
            for idx, c in enumerate(chapters):
                ab_num, ab_key = _extract_chapter_number_or_key(str(c.get('title') or ''))
                matched = False
                if ep_num is not None and allow_num_match and ab_num == ep_num:
                    matched = True
                elif ep_num is None and ep_key and ab_key == ep_key:
                    matched = True
                if matched:
                    ab_start_pct = (float(c.get('start_offset_sec') or 0.0) / total_dur) * 100.0
                    pct_delta = abs(ab_start_pct - target_pct)
                    if pct_delta <= 10.0:
                        cands.append((pct_delta, idx, c))
            if len(cands) == 1:
                _, m_idx, m_ch = cands[0]
                dur_s = float(m_ch.get('duration_sec') or 0.0)
                start_s = float(m_ch.get('start_offset_sec') or 0.0)
                moon_len = max(1, int(sp.get('moon_len') or 1))
                frac = 0.0 if char_off <= 25 else max(0.0, min(1.0, char_off / moon_len))
                max_pos = max(0.0, dur_s - 0.5) if dur_s > 1.0 else dur_s
                pos_sec = round(max(0.0, min(max_pos, frac * dur_s)), 2)
                return {
                    'ok': True,
                    'chapter_index': int(m_ch.get('index', m_idx)),
                    'chapter_title': str(m_ch.get('title') or f'Chapter {m_idx + 1}'),
                    'position_sec': pos_sec,
                    'total_elapsed_sec': round(start_s + pos_sec, 2),
                }

    # 3. Fallback: Partial-Read-to-Me Non-EPUB (PDF/TXT) or Generic Percentage Mapping
    built_cnt = int(rtm_info.get('built_count') or 0)
    planned_cnt = int(rtm_info.get('planned_count') or 0)
    is_partial_rtm = rtm_info.get('is_rtm') and planned_cnt > 0 and 0 < built_cnt < planned_cnt
    coverage_ratio = (built_cnt / planned_cnt) if is_partial_rtm else 1.0
    max_built_pct = round(coverage_ratio * 100.0, 1)
    if is_partial_rtm and target_pct > max_built_pct:
        return {
            'ok': False,
            'not_built_yet': True,
            'error': (
                f"Read-to-Me has generated {built_cnt}/{planned_cnt} chapters (~{max_built_pct:.1f}% of the book) so far. "
                f"Wait until synthesis passes {target_pct:.1f}% before syncing audio to your ebook point."
            ),
        }
    effective_disk_pct = (target_pct / coverage_ratio) if (is_partial_rtm and coverage_ratio > 0) else target_pct
    ch_idx, ch_title, pos_sec, tot_el = pct_to_audiobook_position(chapters, total_dur, effective_disk_pct)
    return {
        'ok': True,
        'chapter_index': ch_idx,
        'chapter_title': ch_title,
        'position_sec': pos_sec,
        'total_elapsed_sec': tot_el,
    }


def _build_moon_po_from_audio_position(
    audio_ch_idx: int,
    audio_pos_sec: float,
    target_pct: float,
    chapters: List[Dict[str, Any]],
    epub_path: Optional[Path],
    epub_align: Optional[Dict[str, Any]],
    rtm_info: Dict[str, Any],
    existing_po: Optional[Dict[str, Any]] = None,
) -> Tuple[str, float]:
    """
    Build an exact Moon+ `.po` line (`<dev_ms>*<spine_idx>@0#<char_off>:<true_pct>%`) from an
    audiobook `(chapter_index, position_sec)`, returning `(po_line, final_ebook_pct)`.
    Preserves any detected Moon+ spine-index shift (e.g. skipped EPUB3 `nav` or alternate edition).
    """
    new_prefix = f"{int(time.time() * 1000)}*"
    rtm_chapters: List[Dict[str, Any]] = list((epub_align or {}).get('rtm_chapters') or [])
    spine_items: List[Dict[str, Any]] = list((epub_align or {}).get('spine_items') or [])
    planned_cnt = int(rtm_info.get('planned_count') or len(rtm_chapters))
    cal_existing = _resolve_calibrated_spine_position(existing_po, epub_align) if existing_po else None
    spine_shift = int(cal_existing['spine_shift']) if cal_existing is not None else 0

    if rtm_info.get('is_rtm') and spine_items:
        rtm_anchors = _load_rtm_sync_anchors(rtm_info)
        anch_e = _rtm_audio_to_epub_anchor(rtm_anchors, audio_ch_idx, audio_pos_sec) if rtm_anchors else None
        tot_moon_c = int((epub_align or {}).get('total_moon_chars') or 0)
        if anch_e and tot_moon_c > 0:
            s_idx = max(0, min(int(anch_e['spine_index']), len(spine_items) - 1))
            out_s_idx = max(0, s_idx + spine_shift)
            sp = spine_items[s_idx]
            moon_len = int(sp.get('moon_len') or 0)
            new_off = max(0, min(max(0, moon_len - 1), int(anch_e['offset'])))
            true_pct = round(max(0.0, min(100.0, ((int(sp.get('moon_cum_start') or 0) + new_off) / tot_moon_c) * 100.0)), 2)
            return f"{new_prefix}{out_s_idx}@0#{new_off}:{true_pct:.1f}%", true_pct

    if rtm_info.get('is_rtm') and rtm_chapters and spine_items and (planned_cnt <= 0 or len(rtm_chapters) == planned_cnt):
        clamped_idx = max(0, min(audio_ch_idx, len(rtm_chapters) - 1))
        rc = rtm_chapters[clamped_idx]
        ch_dur = 0.0
        if chapters and clamped_idx < len(chapters):
            ch_dur = float(chapters[clamped_idx].get('duration_sec') or 0.0)
        if ch_dur <= 0.0:
            ch_dur = _estimate_single_rtm_mp3_duration_sec(rtm_info, clamped_idx)
        frac = 0.0 if audio_pos_sec <= 2.0 else (max(0.0, min(1.0, audio_pos_sec / ch_dur)) if ch_dur > 0.0 else 0.0)
        s_idx = int(rc['spine_index'])
        out_s_idx = max(0, s_idx + spine_shift)
        sp = spine_items[s_idx]
        moon_len = int(sp.get('moon_len') or 0)
        m_start = int(rc['moon_start_offset'])
        m_end = int(rc['moon_end_offset'])
        raw_off = int(round(m_start + frac * (m_end - m_start)))
        new_off = max(0, min(max(0, moon_len - 1), raw_off))
        true_pct = round(
            max(0.0, min(100.0, float(rc['full_book_start_pct']) + frac * (float(rc['full_book_end_pct']) - float(rc['full_book_start_pct'])))),
            2,
        )
        return f"{new_prefix}{out_s_idx}@0#{new_off}:{true_pct:.1f}%", true_pct

    po_line = build_moon_po_for_pct(target_pct, epub_path)
    return po_line, round(target_pct, 2)


def _format_audio_chapter_short(ch_idx: int, ch_title: str) -> str:
    clean = re.sub(r'^\d{2,3}\s*[-–—.:]\s*', '', str(ch_title or '')).strip()
    if re.fullmatch(r'\d{1,3}', clean):
        clean = f"Chapter {int(clean)}"
    if clean and clean.lower() not in (f"chapter {ch_idx + 1}", f"ch. {ch_idx + 1}", f"track {ch_idx + 1}"):
        return f"Ch.{ch_idx + 1} · {clean[:34]}"
    return f"Ch.{ch_idx + 1}"


def _build_linked_ebook_payload(
    book_item: Any,
    mode: str = 'auto',
    preferred_file_id: str = '',
    preferred_file_name: str = '',
    moon_po_file: str = '',
) -> Dict[str, Any]:
    _, ep_fn, ep_fid, ep_fp = _get_best_epub_file_record_for_book(
        book_item,
        preferred_file_name=preferred_file_name,
        preferred_file_id=preferred_file_id,
    )
    if not moon_po_file:
        po_m, fb_p = _find_moon_po_files_for_book(book_item, preferred_file_name=ep_fn)
        if po_m:
            moon_po_file = po_m[0]['path'].name
        elif fb_p:
            moon_po_file = fb_p.name
    now_ep = round(time.time(), 3)
    return {
        'unlinked': False,
        'mode': 'manual' if mode == 'manual' else 'auto',
        'book_item_id': str(book_item.id),
        'book_title': str(book_item.title or ''),
        'book_authors': str(book_item.authors or ''),
        'epub_file_id': ep_fid,
        'epub_file_name': ep_fn,
        'epub_file_path': ep_fp,
        'moon_po_file': str(moon_po_file or ''),
        'linked_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'linked_epoch': now_ep,
    }


def _resolve_pair_and_saved_link(
    item_id: str,
    auto_persist: bool = True,
) -> Tuple[Optional[Any], Optional[Any], Optional[Dict[str, Any]], Dict[str, Any]]:
    """
    Resolve `(audio_item, book_item, saved_link_dict, audio_bookmark_dict)`.
    1) Checks the audiobook's own saved bookmark JSON (`linked_ebook`) first for `<2ms` O(1) resolution
       and respects explicit user `unlinked: true` or `mode: "manual"` EPUB/Moon+ `.po` links.
    2) If no saved link exists yet, runs auto-detection once and persists the link inside the
       audiobook's bookmark JSON (`/webdav/Apps/Audiobooks/<slug>.json` + PostgreSQL).
    """
    from .opds import get_audiobook_bookmark, resolve_catalog_item_by_id_or_fallback, save_audiobook_linked_ebook

    item = resolve_catalog_item_by_id_or_fallback(str(item_id or '').strip())
    if not item:
        return None, None, None, {}

    if _is_audio_item(item):
        ab_fp = _get_item_primary_audio_path(item)
        ab_bm = get_audiobook_bookmark(str(item.id), title=item.title or '', file_path=ab_fp) or {}
        saved_link = ab_bm.get('linked_ebook') if isinstance(ab_bm.get('linked_ebook'), dict) else None
        if saved_link:
            if saved_link.get('unlinked'):
                return item, None, saved_link, ab_bm
            saved_bid = str(saved_link.get('book_item_id') or '').strip()
            if saved_bid:
                linked_book = resolve_catalog_item_by_id_or_fallback(saved_bid)
                if linked_book:
                    return item, linked_book, saved_link, ab_bm

        audio_item, book_item = _resolve_audio_book_pair(item_id)
        if audio_item and book_item and auto_persist:
            rtm_info = _get_read_to_me_info(ab_fp)
            new_link = _build_linked_ebook_payload(
                book_item,
                mode='auto',
                preferred_file_name=rtm_info.get('source_file_name') or '',
            )
            save_audiobook_linked_ebook(
                str(audio_item.id),
                new_link,
                title=audio_item.title or '',
                authors=audio_item.authors or '',
                file_path=ab_fp,
            )
            ab_bm = dict(ab_bm)
            ab_bm['linked_ebook'] = new_link
            return audio_item, book_item, new_link, ab_bm
        return audio_item, book_item, saved_link, ab_bm

    # Caller passed an ebook ID rather than an audiobook ID
    audio_item, book_item = _resolve_audio_book_pair(item_id)
    if audio_item:
        ab_fp = _get_item_primary_audio_path(audio_item)
        ab_bm = get_audiobook_bookmark(str(audio_item.id), title=audio_item.title or '', file_path=ab_fp) or {}
        saved_link = ab_bm.get('linked_ebook') if isinstance(ab_bm.get('linked_ebook'), dict) else None
        if saved_link and saved_link.get('unlinked'):
            return audio_item, None, saved_link, ab_bm
        if saved_link and saved_link.get('book_item_id'):
            lb = resolve_catalog_item_by_id_or_fallback(str(saved_link['book_item_id']))
            if lb:
                return audio_item, lb, saved_link, ab_bm
        return audio_item, book_item, saved_link, ab_bm
    return None, book_item, None, {}


def get_pair_sync_status(item_id: str, include_history: bool = True) -> Dict[str, Any]:
    audio_item, book_item, saved_link, ab_bm = _resolve_pair_and_saved_link(item_id, auto_persist=True)
    is_unlinked = bool(saved_link and saved_link.get('unlinked'))
    if not audio_item or not book_item:
        return {
            'ok': True,
            'has_pair': False,
            'is_unlinked': is_unlinked,
            'audio_item_id': str(audio_item.id) if audio_item else '',
            'audio_title': str(audio_item.title or '') if audio_item else '',
            'linked_ebook': saved_link,
            'attached_files': [],
            'candidate_po_files': [],
            'moon_is_ahead': False,
            'audio_is_ahead': False,
            'diff_pct': 0.0,
            'furthest_source': 'none',
            'furthest_pct': 0.0,
            'history': [],
        }

    audio_id_s = str(audio_item.id)
    book_id_s = str(book_item.id)
    ab_fp = _get_item_primary_audio_path(audio_item)

    rtm_info = _get_read_to_me_info(ab_fp)
    built_ch_cnt = int(rtm_info.get('built_count') or 0)
    planned_ch_cnt = int(rtm_info.get('planned_count') or 0)

    pref_fid = str((saved_link or {}).get('epub_file_id') or '')
    pref_fname = str((saved_link or {}).get('epub_file_name') or rtm_info.get('source_file_name') or '')
    pref_po = str((saved_link or {}).get('moon_po_file') or '')

    epub_phys, chosen_ep_name, chosen_ep_id, chosen_ep_path = _get_best_epub_file_record_for_book(
        book_item,
        preferred_file_name=pref_fname,
        preferred_file_id=pref_fid,
    )
    epub_align = _build_epub_alignment(epub_phys) if epub_phys else None
    if rtm_info.get('is_rtm') and planned_ch_cnt <= 0 and epub_align and epub_align.get('rtm_chapters'):
        planned_ch_cnt = len(epub_align['rtm_chapters'])
        rtm_info['planned_count'] = planned_ch_cnt

    is_partial_rtm = planned_ch_cnt > 0 and 0 < built_ch_cnt < planned_ch_cnt

    audio_struct_pct = _compute_true_audio_book_pct(ab_bm, rtm_info, epub_align)
    audio_pct = audio_struct_pct
    audio_ch_idx = int(ab_bm.get('chapter_index') or 0)
    audio_pos_sec = float(ab_bm.get('position_sec') or 0.0)
    audio_ch_title = str(ab_bm.get('chapter_title') or '')
    audio_tot_dur = float(ab_bm.get('total_duration_sec') or 0.0)
    audio_tot_el = float(ab_bm.get('total_elapsed_sec') or 0.0)

    po_matches, fallback_po = _find_moon_po_files_for_book(
        book_item,
        preferred_file_name=chosen_ep_name or pref_fname,
        preferred_po_file=pref_po,
    )
    best_po = po_matches[0] if po_matches else None
    ebook_pct = round(float(best_po['parsed']['pct']) if best_po else 0.0, 2)
    cal_po = _resolve_calibrated_spine_position(best_po, epub_align)
    ebook_struct_pct = float(cal_po['struct_pct']) if cal_po is not None else None
    ebook_cmp_pct = ebook_struct_pct if ebook_struct_pct is not None else ebook_pct
    ebook_ch = int(best_po['parsed']['chapter']) if best_po else 0
    ebook_display_spine = int(cal_po['spine_index']) if cal_po is not None else ebook_ch
    ebook_off = int(best_po['parsed']['offset']) if best_po else 0
    ebook_po_file = best_po['path'].name if best_po else (fallback_po.name if fallback_po else '')
    ebook_mtime = float(best_po['mtime']) if best_po else 0.0

    # If Audio & Moon+ are structurally at the same spot (within 0.35% of plain-text length),
    # align displayed audio_pct with Moon+'s displayed percentage so both sides agree cleanly.
    if best_po and ebook_struct_pct is not None and abs(ebook_struct_pct - audio_struct_pct) <= 0.35 and (audio_ch_idx > 0 or audio_pos_sec > 0 or ebook_pct <= 0.5):
        audio_pct = ebook_pct
        ebook_cmp_pct = audio_struct_pct

    # Exact text-anchored snippets & passage verification
    from .app_options import is_feature_enabled
    text_anchor_on = is_feature_enabled('text_anchor_sync_enabled', True)
    audio_snippet = ''
    audio_snippet_source = ''
    ebook_snippet = ''
    text_verification: Dict[str, Any] = {'enabled': False, 'can_verify_clip': False}
    rtm_anchors = _load_rtm_sync_anchors(rtm_info) if rtm_info.get('is_rtm') else None

    if text_anchor_on and epub_align:
        eb_snip_obj = _extract_epub_snippet(epub_align, ebook_display_spine, ebook_off) if best_po else {'snippet': '', 'words': []}
        ebook_snippet = eb_snip_obj.get('snippet') or ''
        ab_words: List[str] = []

        saved_ta = (saved_link or {}).get('text_anchor') if isinstance((saved_link or {}).get('text_anchor'), dict) else None
        if (
            saved_ta
            and int(saved_ta.get('chapter_index', -1)) == audio_ch_idx
            and abs(float(saved_ta.get('position_sec', -999.0)) - audio_pos_sec) <= 20.0
            and (saved_ta.get('matched_snippet') or saved_ta.get('spoken_snippet'))
        ):
            audio_snippet = str(saved_ta.get('matched_snippet') or saved_ta.get('spoken_snippet') or '')
            audio_snippet_source = 'verified_audio_clip'
            ab_words = _normalize_words(audio_snippet)
            if saved_ta.get('true_book_pct') is not None:
                audio_struct_pct = round(float(saved_ta['true_book_pct']), 2)
                audio_pct = audio_struct_pct
        elif rtm_anchors:
            anch_a = _rtm_audio_to_epub_anchor(rtm_anchors, audio_ch_idx, audio_pos_sec)
            if anch_a:
                audio_snippet = str(anch_a.get('snippet') or '')
                if not audio_snippet:
                    audio_snippet = _extract_epub_snippet(epub_align, int(anch_a['spine_index']), int(anch_a['offset'])).get('snippet') or ''
                audio_snippet_source = 'rtm_sentence_anchors'
                ab_words = _normalize_words(audio_snippet)
        if not audio_snippet and (audio_struct_pct > 0 or audio_ch_idx > 0 or audio_pos_sec > 0):
            try:
                est_po = build_moon_po_for_pct(audio_struct_pct, epub_phys)
                est_p = _parse_po_text(est_po)
                ab_snip_obj = _extract_epub_snippet(epub_align, int(est_p.get('chapter') or 0), int(est_p.get('offset') or 0))
                audio_snippet = ab_snip_obj.get('snippet') or ''
                audio_snippet_source = 'estimated_epub_map'
                ab_words = list(ab_snip_obj.get('words') or [])
            except Exception:
                pass

        cmp_res = _compare_snippets(ab_words, list(eb_snip_obj.get('words') or []))
        v_state = cmp_res['state']
        v_label = {
            'verified_match': 'Same Passage',
            'close': 'Nearby Passage',
            'different': 'Different Passage',
        }.get(v_state, 'Ready to Compare')
        text_verification = {
            'enabled': True,
            'state': v_state,
            'score': cmp_res['score'],
            'shared_shingles': cmp_res['shared_shingles'],
            'label': v_label,
            'source': audio_snippet_source,
            'can_verify_clip': bool(not rtm_info.get('is_rtm') or not rtm_anchors),
        }

    if audio_pct > 0 or audio_pos_sec > 0 or audio_ch_idx > 0:
        rtm_note = f" • {built_ch_cnt}/{planned_ch_cnt} built" if is_partial_rtm else ""
        ch_short = _format_audio_chapter_short(audio_ch_idx, audio_ch_title)
        audio_label = f"{audio_pct:.1f}% ({ch_short} @ {_format_hms_short(audio_pos_sec)}{rtm_note})"
    else:
        audio_label = f"0.0% ({built_ch_cnt}/{planned_ch_cnt} built)" if is_partial_rtm else "0.0% (Not started)"

    if best_po and (ebook_pct > 0 or ebook_ch > 0):
        ep_ch_lbl = f"Ch.{ebook_display_spine + 1}"
        spine_items = (epub_align or {}).get('spine_items') or []
        if 0 <= ebook_display_spine < len(spine_items):
            sp_t = str(spine_items[ebook_display_spine].get('title') or '').strip()
            if sp_t:
                ep_ch_lbl = sp_t[:36]
        ebook_label = f"{ebook_pct:.1f}% ({ep_ch_lbl})"
    elif not best_po:
        ebook_label = "0.0% (No Moon+ progress)"
    else:
        ebook_label = "0.0%"

    moon_is_ahead = ebook_cmp_pct > audio_struct_pct + 0.35
    audio_is_ahead = audio_struct_pct > ebook_cmp_pct + 0.35
    diff_pct = round(abs(ebook_pct - audio_pct), 1)
    if ebook_cmp_pct > audio_struct_pct + 0.15:
        furthest_source = 'ebook'
        furthest_pct = ebook_pct
    elif audio_struct_pct > ebook_cmp_pct + 0.15:
        furthest_source = 'audio'
        furthest_pct = audio_pct
    else:
        furthest_source = 'equal'
        furthest_pct = max(audio_pct, ebook_pct)

    history = _fetch_sync_history(audio_id_s, book_id_s) if include_history else []
    attached_files = _list_attached_ebook_files(book_item)
    cand_po_files = [
        {
            'po_file': m['path'].name,
            'pct': round(float(m['parsed'].get('pct') or 0.0), 1),
        }
        for m in po_matches[:8]
    ]
    effective_link = dict(saved_link) if isinstance(saved_link, dict) else {
        'unlinked': False,
        'mode': 'auto',
        'book_item_id': book_id_s,
        'book_title': str(book_item.title or ''),
        'book_authors': str(book_item.authors or ''),
        'epub_file_id': chosen_ep_id,
        'epub_file_name': chosen_ep_name,
        'epub_file_path': chosen_ep_path,
        'moon_po_file': ebook_po_file,
        'linked_at': '',
        'linked_epoch': 0.0,
    }
    if not effective_link.get('epub_file_name') and chosen_ep_name:
        effective_link['epub_file_id'] = chosen_ep_id
        effective_link['epub_file_name'] = chosen_ep_name
        effective_link['epub_file_path'] = chosen_ep_path
    if not effective_link.get('moon_po_file') and ebook_po_file:
        effective_link['moon_po_file'] = ebook_po_file

    return {
        'ok': True,
        'has_pair': True,
        'is_unlinked': False,
        'audio_item_id': audio_id_s,
        'book_item_id': book_id_s,
        'audio_title': str(audio_item.title or ''),
        'book_title': str(book_item.title or ''),
        'book_authors': str(book_item.authors or ''),
        'linked_ebook': effective_link,
        'attached_files': attached_files,
        'candidate_po_files': cand_po_files,
        'audio': {
            'pct': audio_pct,
            'chapter_index': audio_ch_idx,
            'chapter_title': audio_ch_title,
            'position_sec': audio_pos_sec,
            'total_elapsed_sec': audio_tot_el,
            'total_duration_sec': audio_tot_dur,
            'label': audio_label,
            'updated_epoch': float(ab_bm.get('updated_epoch') or 0.0),
            'snippet': audio_snippet,
            'snippet_source': audio_snippet_source,
        },
        'ebook': {
            'pct': ebook_pct,
            'chapter': ebook_ch,
            'offset': ebook_off,
            'po_file': ebook_po_file,
            'has_po': bool(best_po),
            'label': ebook_label,
            'mtime': ebook_mtime,
            'snippet': ebook_snippet,
        },
        'text_verification': text_verification,
        'moon_is_ahead': moon_is_ahead,
        'audio_is_ahead': audio_is_ahead,
        'diff_pct': diff_pct,
        'furthest_source': furthest_source,
        'furthest_pct': round(furthest_pct, 1),
        'history': history,
    }


def _invalidate_moon_cache() -> None:
    _MOON_PO_DIR_CACHE['expires_at'] = 0.0
    try:
        from .opds import _BOOKMARKED_SHELF_CACHE
        _BOOKMARKED_SHELF_CACHE['expires_at'] = 0.0
    except Exception:
        pass


def execute_bookmark_sync(
    item_id: str,
    mode: str = 'furthest',
    source_device: str = 'web',
) -> Dict[str, Any]:
    from .opds import get_audiobook_bookmark, save_audiobook_position

    mode_clean = str(mode or 'furthest').strip().lower()
    if mode_clean not in ('furthest', 'audio', 'ebook'):
        return {'ok': False, 'error': f"Invalid sync mode '{mode_clean}'. Use furthest, audio, or ebook."}

    _ensure_bookmark_sync_history_table()
    audio_item, book_item, saved_link, _ = _resolve_pair_and_saved_link(item_id, auto_persist=True)
    if not audio_item or not book_item:
        if saved_link and saved_link.get('unlinked'):
            return {'ok': False, 'error': 'This audiobook was manually unlinked from its ebook — tap Auto-Detect or Link Ebook first.'}
        return {'ok': False, 'error': 'No paired Audiobook <-> Ebook found for this item.'}

    audio_id_s = str(audio_item.id)
    book_id_s = str(book_item.id)
    chapters, total_dur, ab_dir = _get_audio_chapters_and_duration(audio_item)
    rtm_info = _get_read_to_me_info(ab_dir)
    pref_fid = str((saved_link or {}).get('epub_file_id') or '')
    pref_fname = str((saved_link or {}).get('epub_file_name') or rtm_info.get('source_file_name') or '')
    pref_po = str((saved_link or {}).get('moon_po_file') or '')
    epub_phys, chosen_ep_name = _get_best_epub_file_for_book(
        book_item,
        preferred_file_name=pref_fname,
        preferred_file_id=pref_fid,
    )
    epub_align = _build_epub_alignment(epub_phys) if epub_phys else None
    if rtm_info.get('is_rtm') and int(rtm_info.get('planned_count') or 0) <= 0 and epub_align and epub_align.get('rtm_chapters'):
        rtm_info['planned_count'] = len(epub_align['rtm_chapters'])

    before_audio = dict(get_audiobook_bookmark(audio_id_s, title=audio_item.title or '', file_path=ab_dir) or {})
    before_audio_pct = _compute_true_audio_book_pct(before_audio, rtm_info, epub_align, chapters=chapters)
    before_audio['true_book_pct'] = before_audio_pct

    po_matches, fallback_po = _find_moon_po_files_for_book(
        book_item,
        preferred_file_name=chosen_ep_name or pref_fname,
        preferred_po_file=pref_po,
    )
    best_po = po_matches[0] if po_matches else None
    before_ebook_po = best_po['raw'] if best_po else ''
    before_ebook_path = str(best_po['path']) if best_po else (str(fallback_po) if fallback_po else '')
    before_ebook_pct = round(float(best_po['parsed']['pct']) if best_po else 0.0, 2)
    ebook_struct_pct = _compute_structural_ebook_pct(best_po, epub_align)
    ebook_cmp_pct = ebook_struct_pct if ebook_struct_pct is not None else before_ebook_pct

    if mode_clean == 'ebook' and not best_po:
        return {
            'ok': False,
            'error': 'No Moon+ Reader bookmark (.po) was found on WebDAV for this book yet — open the book in Moon+ with WebDAV sync enabled first.',
            'status': get_pair_sync_status(audio_id_s, include_history=True),
        }

    if mode_clean == 'furthest':
        target_pct = before_ebook_pct if ebook_cmp_pct >= before_audio_pct else before_audio_pct
    elif mode_clean == 'audio':
        target_pct = before_audio_pct
    else:
        target_pct = before_ebook_pct

    update_audio = (mode_clean == 'ebook') or (mode_clean == 'furthest' and ebook_cmp_pct > before_audio_pct + 0.15)
    update_ebook = (mode_clean == 'audio') or (mode_clean == 'furthest' and before_audio_pct > ebook_cmp_pct + 0.15)

    moved_audio = False
    old_ch_idx = int(before_audio.get('chapter_index') or 0)
    old_pos_sec = float(before_audio.get('position_sec') or 0.0)
    new_ch_idx = old_ch_idx
    new_pos_sec = old_pos_sec
    new_ch_title = str(before_audio.get('chapter_title') or '')
    after_audio = dict(before_audio)

    if update_audio:
        if total_dur <= 0.0:
            total_dur = float(before_audio.get('total_duration_sec') or 0.0)
        mapped = _map_ebook_to_audio_position(
            best_po=best_po,
            target_pct=target_pct,
            epub_align=epub_align,
            chapters=chapters,
            total_dur=total_dur,
            rtm_info=rtm_info,
        )
        if not mapped.get('ok'):
            err_msg = str(mapped.get('error') or 'Could not map ebook position to audiobook.')
            if mapped.get('not_built_yet') and book_id_s:
                try:
                    from .read_to_me import get_read_to_me_status, start_read_to_me_job
                    rtm_st = get_read_to_me_status(book_item_id=book_id_s)
                    latest_job = rtm_st.get('job') or {}
                    cur_status = str(latest_job.get('status') or '')
                    if cur_status not in ('queued', 'extracting', 'synthesizing'):
                        j_voice = str(latest_job.get('voice') or rtm_info.get('voice') or 'en-US-AndrewNeural')
                        j_rate = str(latest_job.get('rate') or rtm_info.get('rate') or '+0%')
                        res_start = start_read_to_me_job(book_item_id=book_id_s, voice=j_voice, rate=j_rate)
                        if res_start.get('ok'):
                            err_msg += " (Auto-resumed Read-to-Me synthesis in the background!)"
                except Exception:
                    pass
            return {
                'ok': False,
                'error': err_msg,
                'status': get_pair_sync_status(audio_id_s, include_history=True),
            }

        ch_idx = int(mapped['chapter_index'])
        ch_title = str(mapped['chapter_title'])
        pos_sec = float(mapped['position_sec'])
        tot_el = float(mapped['total_elapsed_sec'])
        new_ch_idx = ch_idx
        new_pos_sec = pos_sec
        new_ch_title = ch_title

        if ch_idx != old_ch_idx or abs(pos_sec - old_pos_sec) >= 1.5:
            res_ab = save_audiobook_position(
                item_id=audio_id_s,
                chapter_index=ch_idx,
                chapter_title=ch_title,
                position_sec=pos_sec,
                total_elapsed_sec=tot_el,
                total_duration_sec=total_dur,
                playback_rate=float(before_audio.get('playback_rate') or 1.0),
                sleep_timer_minutes=int(before_audio.get('sleep_timer_minutes') or 30),
                file_path=ab_dir,
                auto_bookmark_label=f"🔄 Synced from Ebook ({target_pct:.1f}%)",
            )
            if res_ab.get('ok'):
                moved_audio = True
                new_ch_idx = ch_idx
                new_pos_sec = pos_sec
                new_ch_title = ch_title
                after_audio = dict(res_ab.get('bookmark_state') or after_audio)
                after_audio['true_book_pct'] = round(target_pct, 2)
            else:
                return {'ok': False, 'error': f"Failed to update audiobook bookmark: {res_ab.get('error')}"}

    moved_ebook = False
    after_ebook_po = before_ebook_po
    after_ebook_pct = before_ebook_pct
    if update_ebook:
        target_paths: List[Path] = [m['path'] for m in po_matches] if po_matches else ([fallback_po] if fallback_po else [])
        if not target_paths:
            return {'ok': False, 'error': 'Moon+ Reader WebDAV cache directory is not accessible.'}
        saved_ta = (saved_link or {}).get('text_anchor') if isinstance((saved_link or {}).get('text_anchor'), dict) else None
        if (
            saved_ta
            and saved_ta.get('spine_index') is not None
            and saved_ta.get('char_offset') is not None
            and int(saved_ta.get('chapter_index', -1)) == old_ch_idx
            and abs(float(saved_ta.get('position_sec', -999.0)) - old_pos_sec) <= 20.0
        ):
            cal_existing = _resolve_calibrated_spine_position(best_po, epub_align) if best_po else None
            spine_shift = int(cal_existing['spine_shift']) if cal_existing is not None else 0
            out_s_idx = max(0, int(saved_ta['spine_index']) + spine_shift)
            calibrated_pct = round(float(saved_ta.get('true_book_pct') or target_pct), 2)
            new_po_line = f"{int(time.time() * 1000)}*{out_s_idx}@0#{int(saved_ta['char_offset'])}:{calibrated_pct:.1f}%"
        else:
            new_po_line, calibrated_pct = _build_moon_po_from_audio_position(
                audio_ch_idx=old_ch_idx,
                audio_pos_sec=old_pos_sec,
                target_pct=target_pct,
                chapters=chapters,
                epub_path=epub_phys,
                epub_align=epub_align,
                rtm_info=rtm_info,
                existing_po=best_po,
            )
        for tp in target_paths:
            try:
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_text(new_po_line, encoding='utf-8')
                moved_ebook = True
            except Exception as exc:
                return {'ok': False, 'error': f"Failed to write Moon+ .po file: {exc}"}
        after_ebook_po = new_po_line
        after_ebook_pct = round(calibrated_pct, 2)
        target_pct = after_ebook_pct
        if not before_ebook_path:
            before_ebook_path = str(target_paths[0])
        _invalidate_moon_cache()

    if not moved_audio and not moved_ebook:
        return {
            'ok': True,
            'history_id': None,
            'moved_audio': False,
            'moved_ebook': False,
            'new_chapter_index': new_ch_idx,
            'new_position_sec': new_pos_sec,
            'target_pct': round(target_pct, 1),
            'message': f"Already in sync at {target_pct:.1f}%.",
            'status': get_pair_sync_status(audio_id_s, include_history=True),
        }

    parts = []
    if moved_audio:
        ch_short = _format_audio_chapter_short(new_ch_idx, new_ch_title)
        parts.append(f"Audio {before_audio_pct:.1f}% → {target_pct:.1f}% ({ch_short} @ {_format_hms_short(new_pos_sec)})")
    if moved_ebook:
        parts.append(f"Ebook {before_ebook_pct:.1f}% → {target_pct:.1f}%")
    summary = f"[{mode_clean.upper()}] " + " | ".join(parts)

    history_id = None
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO catalog_bookmark_sync_history (
                    audio_item_id, book_item_id, mode, source_device, target_pct,
                    before_audio_json, before_ebook_po, before_ebook_path, before_ebook_pct,
                    after_audio_json, after_ebook_po, after_ebook_pct, summary, reverted
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
                RETURNING id
                """,
                [
                    audio_id_s,
                    book_id_s,
                    mode_clean,
                    str(source_device or 'web')[:32],
                    round(float(target_pct), 2),
                    json.dumps(before_audio, ensure_ascii=False),
                    before_ebook_po,
                    before_ebook_path,
                    before_ebook_pct,
                    json.dumps(after_audio, ensure_ascii=False),
                    after_ebook_po,
                    after_ebook_pct,
                    summary[:500],
                ],
            )
            r = cur.fetchone()
            history_id = int(r[0]) if r else None
    except Exception:
        pass

    return {
        'ok': True,
        'history_id': history_id,
        'moved_audio': moved_audio,
        'new_chapter_index': new_ch_idx,
        'new_position_sec': new_pos_sec,
        'moved_ebook': moved_ebook,
        'target_pct': round(target_pct, 1),
        'message': f"Synced! {' • '.join(parts)}",
        'status': get_pair_sync_status(audio_id_s, include_history=True),
    }


def revert_bookmark_sync(history_id: int, source_device: str = 'web') -> Dict[str, Any]:
    from .opds import get_audiobook_bookmark, resolve_catalog_item_by_id_or_fallback, save_audiobook_position

    _ensure_bookmark_sync_history_table()
    try:
        hid = int(history_id)
    except (ValueError, TypeError):
        return {'ok': False, 'error': 'Invalid history_id.'}

    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT id, audio_item_id, book_item_id, mode, target_pct,
                   before_audio_json, before_ebook_po, before_ebook_path, before_ebook_pct,
                   after_audio_json, after_ebook_pct, reverted
            FROM catalog_bookmark_sync_history
            WHERE id = %s
            """,
            [hid],
        )
        row = cur.fetchone()

    if not row:
        return {'ok': False, 'error': f'Sync history entry #{hid} not found.'}

    _, audio_id_s, book_id_s, orig_mode, orig_target, before_ab_json, before_eb_po, before_eb_path, before_eb_pct, after_ab_json, after_eb_pct, already_rev = row
    audio_id_s = str(audio_id_s)
    book_id_s = str(book_id_s)

    try:
        before_ab = json.loads(before_ab_json or '{}')
    except Exception:
        before_ab = {}
    try:
        after_ab = json.loads(after_ab_json or '{}')
    except Exception:
        after_ab = {}

    cur_ab = get_audiobook_bookmark(audio_id_s) or {}
    audio_item = resolve_catalog_item_by_id_or_fallback(audio_id_s)
    ab_fp = _get_item_primary_audio_path(audio_item) if audio_item else ''

    moved_audio = False
    new_ch_idx = int(before_ab.get('chapter_index') or 0)
    new_pos_sec = float(before_ab.get('position_sec') or 0.0)
    if before_ab_json:
        res_ab = save_audiobook_position(
            item_id=audio_id_s,
            chapter_index=new_ch_idx,
            chapter_title=str(before_ab.get('chapter_title') or ''),
            position_sec=new_pos_sec,
            total_elapsed_sec=float(before_ab.get('total_elapsed_sec') or 0.0),
            total_duration_sec=float(before_ab.get('total_duration_sec') or cur_ab.get('total_duration_sec') or 0.0),
            playback_rate=float(before_ab.get('playback_rate') or 1.0),
            sleep_timer_minutes=int(before_ab.get('sleep_timer_minutes') or 30),
            file_path=ab_fp,
            auto_bookmark_label=f"↩ Reverted Sync #{hid}",
        )
        moved_audio = bool(res_ab.get('ok'))

    moved_ebook = False
    if before_eb_path:
        p = Path(before_eb_path)
        restore_paths: List[Path] = [p]
        book_item_rev = resolve_catalog_item_by_id_or_fallback(book_id_s)
        if book_item_rev:
            extra_matches, _ = _find_moon_po_files_for_book(book_item_rev)
            for em in extra_matches:
                if em['path'] not in restore_paths:
                    restore_paths.append(em['path'])
        refreshed_po = _refresh_po_device_prefix(before_eb_po) if before_eb_po else ''
        for rp in restore_paths:
            try:
                if refreshed_po:
                    rp.parent.mkdir(parents=True, exist_ok=True)
                    rp.write_text(refreshed_po, encoding='utf-8')
                    moved_ebook = True
                elif rp == p and rp.exists():
                    rp.unlink()
                    moved_ebook = True
            except Exception:
                pass
        if moved_ebook:
            _invalidate_moon_cache()

    b_raw_pct = before_ab.get('true_book_pct') if before_ab.get('true_book_pct') is not None else before_ab.get('progress_pct')
    a_raw_pct = after_ab.get('true_book_pct') if after_ab.get('true_book_pct') is not None else after_ab.get('progress_pct')
    b_ab_pct = round(float(b_raw_pct or 0.0), 1)
    a_ab_pct = round(float(a_raw_pct or 0.0), 1)
    summary = f"[REVERT #{hid}] Audio {a_ab_pct:.1f}% → {b_ab_pct:.1f}% | Ebook {float(after_eb_pct or 0.0):.1f}% → {float(before_eb_pct or 0.0):.1f}%"

    try:
        with connection.cursor() as cur:
            cur.execute("UPDATE catalog_bookmark_sync_history SET reverted = TRUE WHERE id = %s", [hid])
            cur.execute(
                """
                INSERT INTO catalog_bookmark_sync_history (
                    audio_item_id, book_item_id, mode, source_device, target_pct,
                    before_audio_json, before_ebook_po, before_ebook_path, before_ebook_pct,
                    after_audio_json, after_ebook_po, after_ebook_pct, summary, reverted
                )
                VALUES (%s, %s, 'revert', %s, %s, %s, '', %s, %s, %s, %s, %s, %s, FALSE)
                """,
                [
                    audio_id_s,
                    book_id_s,
                    str(source_device or 'web')[:32],
                    b_ab_pct,
                    json.dumps(after_ab, ensure_ascii=False),
                    before_eb_path or '',
                    float(after_eb_pct or 0.0),
                    json.dumps(before_ab, ensure_ascii=False),
                    before_eb_po or '',
                    float(before_eb_pct or 0.0),
                    summary[:500],
                ],
            )
    except Exception:
        pass

    return {
        'ok': True,
        'moved_audio': moved_audio,
        'moved_ebook': moved_ebook,
        'new_chapter_index': new_ch_idx,
        'new_position_sec': new_pos_sec,
        'message': f"Reverted sync #{hid} (Audio → {b_ab_pct:.1f}%, Ebook → {float(before_eb_pct or 0.0):.1f}%).",
        'status': get_pair_sync_status(audio_id_s, include_history=True),
    }


def search_ebooks_for_linking(audio_item_id: str, query: str = '') -> Dict[str, Any]:
    """
    Search MyLibrary ebooks (`BOOK` / `KINDLE`) and Moon+ `.po` files so the user can view,
    choose, or change which Ebook, attached EPUB file, and Moon+ `.po` bookmark are saved inside
    the audiobook's bookmark JSON.
    """
    from django.db.models import Q
    from .models import CatalogItem
    from .opds import _get_moon_cache_dir, resolve_catalog_item_by_id_or_fallback

    audio_item = resolve_catalog_item_by_id_or_fallback(str(audio_item_id or '').strip())
    q_clean = str(query or '').strip()
    if q_clean in ('', '__auto__') and audio_item:
        raw_t = re.sub(r'\s*\[read-to-me\]\s*', ' ', str(audio_item.title or ''), flags=re.I)
        raw_t = re.sub(r'\s*[\(\[][^\)\]]*[\)\]]\s*', ' ', raw_t)
        q_clean = re.split(r'\s*(?::|—|–|\s-\s)\s*', raw_t, maxsplit=1)[0].strip()

    tokens = [t for t in re.split(r'\s+', q_clean) if len(t) >= 2][:6]
    qs = CatalogItem.objects.exclude(item_type__in=('AUDIOBOOK', 'AUDIBLE', 'MAGAZINE'))
    if tokens:
        cond = Q()
        for tok in tokens:
            cond &= (Q(title__icontains=tok) | Q(authors__icontains=tok))
        matches = list(qs.filter(cond).prefetch_related('files').order_by('-updated_at')[:15])
        if not matches and len(tokens) > 1:
            or_cond = Q()
            for tok in tokens[:3]:
                or_cond |= Q(title__icontains=tok)
            matches = list(qs.filter(or_cond).prefetch_related('files').order_by('-updated_at')[:15])
    else:
        matches = []

    candidates: List[Dict[str, Any]] = []
    for b in matches:
        files_out = _list_attached_ebook_files(b)
        if not files_out:
            continue
        po_m, fb_p = _find_moon_po_files_for_book(b)
        po_opts = [
            {
                'po_file': m['path'].name,
                'pct': round(float(m['parsed'].get('pct') or 0.0), 1),
            }
            for m in po_m[:6]
        ]
        candidates.append({
            'book_item_id': str(b.id),
            'title': str(b.title or ''),
            'authors': str(b.authors or ''),
            'files': files_out,
            'matched_po_files': po_opts,
            'default_po_file': po_opts[0]['po_file'] if po_opts else (fb_p.name if fb_p else ''),
        })

    cache_dir = _get_moon_cache_dir()
    po_search_hits: List[Dict[str, Any]] = []
    if cache_dir:
        q_low_tokens = [t.lower() for t in tokens]
        for po_name in _list_cached_moon_po_filenames(cache_dir):
            low_n = po_name.lower()
            if not q_low_tokens or all(tk in low_n for tk in q_low_tokens):
                try:
                    raw = (cache_dir / po_name).read_text(encoding='utf-8', errors='replace').strip()
                    pct_v = round(float(_parse_po_text(raw).get('pct') or 0.0), 1)
                except Exception:
                    pct_v = 0.0
                po_search_hits.append({'po_file': po_name, 'pct': pct_v})
                if len(po_search_hits) >= 12:
                    break

    return {
        'ok': True,
        'query': q_clean,
        'candidates': candidates,
        'moon_po_files': po_search_hits,
    }


def set_audiobook_ebook_link(
    audio_item_id: str,
    book_item_id: str,
    epub_file_id: str = '',
    epub_file_name: str = '',
    moon_po_file: str = '',
) -> Dict[str, Any]:
    """Save an explicit Ebook + EPUB + Moon+ `.po` link directly inside the audiobook's bookmark."""
    from .opds import resolve_catalog_item_by_id_or_fallback, save_audiobook_linked_ebook

    audio_item = resolve_catalog_item_by_id_or_fallback(str(audio_item_id or '').strip())
    if not audio_item:
        return {'ok': False, 'error': 'Audiobook not found.'}
    book_item = resolve_catalog_item_by_id_or_fallback(str(book_item_id or '').strip())
    if not book_item:
        return {'ok': False, 'error': 'Target ebook not found in MyLibrary.'}

    ab_fp = _get_item_primary_audio_path(audio_item)
    link_payload = _build_linked_ebook_payload(
        book_item,
        mode='manual',
        preferred_file_id=epub_file_id,
        preferred_file_name=epub_file_name,
        moon_po_file=moon_po_file,
    )
    save_audiobook_linked_ebook(
        str(audio_item.id),
        link_payload,
        title=audio_item.title or '',
        authors=audio_item.authors or '',
        file_path=ab_fp,
    )
    ep_disp = link_payload.get('epub_file_name') or book_item.title
    return {
        'ok': True,
        'message': f"Saved link in bookmark: {ep_disp}",
        'linked_ebook': link_payload,
        'status': get_pair_sync_status(str(audio_item.id), include_history=True),
    }


def delete_audiobook_ebook_link(audio_item_id: str) -> Dict[str, Any]:
    """Unlink / delete the Ebook & EPUB association from the audiobook's bookmark."""
    from .opds import resolve_catalog_item_by_id_or_fallback, save_audiobook_linked_ebook

    audio_item = resolve_catalog_item_by_id_or_fallback(str(audio_item_id or '').strip())
    if not audio_item:
        return {'ok': False, 'error': 'Audiobook not found.'}
    ab_fp = _get_item_primary_audio_path(audio_item)
    unlinked_payload = {
        'unlinked': True,
        'mode': 'unlinked',
        'book_item_id': '',
        'book_title': '',
        'book_authors': '',
        'epub_file_id': '',
        'epub_file_name': '',
        'epub_file_path': '',
        'moon_po_file': '',
        'linked_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'linked_epoch': round(time.time(), 3),
    }
    save_audiobook_linked_ebook(
        str(audio_item.id),
        unlinked_payload,
        title=audio_item.title or '',
        authors=audio_item.authors or '',
        file_path=ab_fp,
    )
    return {
        'ok': True,
        'message': 'Deleted ebook/EPUB link from audiobook bookmark.',
        'linked_ebook': unlinked_payload,
        'status': get_pair_sync_status(str(audio_item.id), include_history=True),
    }


def auto_detect_audiobook_ebook_link(audio_item_id: str) -> Dict[str, Any]:
    """Re-run automatic Ebook + EPUB + Moon+ `.po` detection and save it into the audiobook's bookmark."""
    from .opds import resolve_catalog_item_by_id_or_fallback, save_audiobook_linked_ebook

    audio_item = resolve_catalog_item_by_id_or_fallback(str(audio_item_id or '').strip())
    if not audio_item:
        return {'ok': False, 'error': 'Audiobook not found.'}
    ab_fp = _get_item_primary_audio_path(audio_item)
    _, book_item = _resolve_audio_book_pair(str(audio_item.id))
    if not book_item:
        save_audiobook_linked_ebook(
            str(audio_item.id),
            None,
            title=audio_item.title or '',
            authors=audio_item.authors or '',
            file_path=ab_fp,
        )
        return {
            'ok': False,
            'error': 'No matching ebook was automatically found — use Search & Link Ebook to choose one.',
            'status': get_pair_sync_status(str(audio_item.id), include_history=True),
        }

    rtm_info = _get_read_to_me_info(ab_fp)
    new_link = _build_linked_ebook_payload(
        book_item,
        mode='auto',
        preferred_file_name=rtm_info.get('source_file_name') or '',
    )
    save_audiobook_linked_ebook(
        str(audio_item.id),
        new_link,
        title=audio_item.title or '',
        authors=audio_item.authors or '',
        file_path=ab_fp,
    )
    return {
        'ok': True,
        'message': f"Auto-linked to {new_link.get('epub_file_name') or book_item.title}",
        'linked_ebook': new_link,
        'status': get_pair_sync_status(str(audio_item.id), include_history=True),
    }


def verify_audio_bookmark_snippet(
    item_id: str,
    apply_to_ebook: bool = False,
    source_device: str = 'web',
) -> Dict[str, Any]:
    """
    On-demand spoken-word pinpoint verifier for paired audiobooks (`.m4b` / `.mp3`):
    1. Extracts a tiny ~14-second audio clip directly around the current audiobook bookmark (pure Python, no ffmpeg).
    2. Transcribes the verbatim spoken words via Gemini (`google.genai`).
    3. Fuzzy-matches the normalized words against the linked EPUB spine (`find_snippet_in_epub`).
    4. Persists the verified `text_anchor` inside `linked_ebook`, and optionally updates the Moon+ `.po` file.
    """
    from .app_options import is_feature_enabled
    from .opds import (
        _load_scanner_epubmeta_config,
        _resolve_audiobook_physical_dir,
        get_audiobook_bookmark,
        is_ai_suspended_now,
        record_ai_usage_event,
        save_audiobook_linked_ebook,
    )

    if not is_feature_enabled('text_anchor_sync_enabled', True):
        return {'ok': False, 'error': 'Exact Text-Anchored Bookmark Sync is disabled in Options.'}
    if is_ai_suspended_now(is_manual=True):
        return {'ok': False, 'error': 'Gemini AI is currently suspended in AI Usage settings.'}

    audio_item, book_item, saved_link, ab_bm = _resolve_pair_and_saved_link(item_id, auto_persist=True)
    if not audio_item or not book_item:
        return {'ok': False, 'error': 'No paired Audiobook <-> Ebook found for this item.'}

    audio_id_s = str(audio_item.id)
    book_id_s = str(book_item.id)
    chapters, total_dur, ab_dir = _get_audio_chapters_and_duration(audio_item)
    if not chapters:
        return {'ok': False, 'error': 'Could not read audiobook chapter files.'}

    rtm_info = _get_read_to_me_info(ab_dir)
    pref_fid = str((saved_link or {}).get('epub_file_id') or '')
    pref_fname = str((saved_link or {}).get('epub_file_name') or rtm_info.get('source_file_name') or '')
    pref_po = str((saved_link or {}).get('moon_po_file') or '')
    epub_phys, chosen_ep_name = _get_best_epub_file_for_book(
        book_item,
        preferred_file_name=pref_fname,
        preferred_file_id=pref_fid,
    )
    epub_align = _build_epub_alignment(epub_phys) if epub_phys else None
    if not epub_align:
        return {'ok': False, 'error': 'Linked book does not have a readable EPUB file for text matching.'}

    ch_idx = max(0, min(int(ab_bm.get('chapter_index') or 0), len(chapters) - 1))
    pos_sec = max(0.0, float(ab_bm.get('position_sec') or 0.0))
    ch_obj = chapters[ch_idx]
    ch_dur = float(ch_obj.get('duration_sec') or 0.0)
    ch_fp = str(ch_obj.get('file_path') or '')
    ch_phys = _resolve_audiobook_physical_dir(ch_fp)
    if not ch_phys or not ch_phys.exists():
        base_d = _resolve_audiobook_dir(ab_dir)
        ch_phys = (base_d / str(ch_obj.get('file_name') or '')) if base_d else None
    if not ch_phys or not ch_phys.exists():
        return {'ok': False, 'error': f'Audio file for chapter {ch_idx + 1} is not accessible on disk.'}

    clip_bytes, mime_type, clip_err = _extract_audio_clip_bytes(
        ch_phys,
        pos_sec=pos_sec,
        window_sec=14.0,
        chapter_dur_sec=ch_dur,
    )
    if not clip_bytes:
        return {'ok': False, 'error': clip_err or 'Could not extract audio clip for pinpoint verification.'}

    cfg = _load_scanner_epubmeta_config() or {}
    gemini_key = str(cfg.get('gemini_api_key') or os.environ.get('GEMINI_API_KEY') or '').strip()
    if not gemini_key:
        return {'ok': False, 'error': 'Gemini API key is not configured.'}
    raw_model = str(cfg.get('gemini_model') or os.environ.get('GEMINI_MODEL') or 'gemini-2.5-flash').strip()
    model_map = {
        'gemini-2.5-flash-lite': 'gemini-3.5-flash-lite',
        'gemini-2.5-flash': 'gemini-3.5-flash',
        'gemini-3.8-flash': 'gemini-3.5-flash',
    }
    gemini_model = model_map.get(raw_model.lower(), raw_model)

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=gemini_key)
        prompt = (
            "Transcribe ONLY the verbatim spoken words from this short audiobook clip as plain text on one line. "
            "Do not add timestamps, labels, quotation marks, or commentary."
        )
        resp = client.models.generate_content(
            model=gemini_model,
            contents=[
                types.Part.from_bytes(data=clip_bytes, mime_type=mime_type),
                prompt,
            ],
        )
        transcript = re.sub(r'\s+', ' ', str(getattr(resp, 'text', '') or '')).strip()
        usage = getattr(resp, 'usage_metadata', None)
        in_tok = int(getattr(usage, 'prompt_token_count', 0) or 0)
        out_tok = int(getattr(usage, 'candidates_token_count', 0) or 0)
        record_ai_usage_event(
            source='bookmark_snippet_pinpoint',
            trigger_type='manual',
            model=gemini_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=round((in_tok * 0.0000003) + (out_tok * 0.0000025), 6),
            status='ok',
            detail=f"{audio_item.title[:60]} Ch.{ch_idx + 1} @{_format_hms_short(pos_sec)}",
            also_record_daily=True,
        )
    except Exception as exc:
        record_ai_usage_event(
            source='bookmark_snippet_pinpoint',
            trigger_type='manual',
            model=gemini_model,
            status='error',
            detail=str(exc)[:200],
        )
        return {'ok': False, 'error': f'Audio transcription failed: {exc}'}

    if not transcript or len(_normalize_words(transcript)) < 4:
        return {
            'ok': True,
            'matched': False,
            'transcript': transcript,
            'message': 'No clear speech heard around this bookmark (possibly silence, music, or transition).',
            'status': get_pair_sync_status(audio_id_s, include_history=True),
        }

    hint_pct = _compute_true_audio_book_pct(ab_bm, rtm_info, epub_align, chapters=chapters)
    match = find_snippet_in_epub(epub_align, transcript, hint_pct=hint_pct if hint_pct > 0 else None)
    if not match:
        return {
            'ok': True,
            'matched': False,
            'transcript': transcript,
            'message': f'Heard: "{transcript[:120]}" — could not uniquely match inside EPUB (may be intro/credits).',
            'status': get_pair_sync_status(audio_id_s, include_history=True),
        }

    # Save verified anchor inside linked_ebook JSON
    next_link = dict(saved_link) if isinstance(saved_link, dict) else _build_linked_ebook_payload(
        book_item,
        mode='auto',
        preferred_file_name=chosen_ep_name or pref_fname,
        moon_po_file=pref_po,
    )
    anchor_payload = {
        'chapter_index': ch_idx,
        'position_sec': round(pos_sec, 1),
        'spoken_snippet': transcript[:220],
        'matched_snippet': match['matched_snippet'],
        'word_hash': match['word_hash'],
        'spine_index': match['spine_index'],
        'char_offset': match['char_offset'],
        'true_book_pct': match['true_book_pct'],
        'confidence': match['confidence'],
        'verified_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    next_link['text_anchor'] = anchor_payload
    save_audiobook_linked_ebook(
        audio_id_s,
        next_link,
        title=audio_item.title or '',
        authors=audio_item.authors or '',
        file_path=ab_dir,
    )

    moved_ebook = False
    if apply_to_ebook:
        _ensure_bookmark_sync_history_table()
        po_matches, fallback_po = _find_moon_po_files_for_book(
            book_item,
            preferred_file_name=chosen_ep_name or pref_fname,
            preferred_po_file=pref_po,
        )
        best_po = po_matches[0] if po_matches else None
        before_eb_po = best_po['raw'] if best_po else ''
        before_eb_path = str(best_po['path']) if best_po else (str(fallback_po) if fallback_po else '')
        before_eb_pct = round(float(best_po['parsed']['pct']) if best_po else 0.0, 2)
        cal_existing = _resolve_calibrated_spine_position(best_po, epub_align) if best_po else None
        spine_shift = int(cal_existing['spine_shift']) if cal_existing is not None else 0
        out_s_idx = max(0, int(match['spine_index']) + spine_shift)
        new_po = f"{int(time.time() * 1000)}*{out_s_idx}@0#{int(match['char_offset'])}:{float(match['true_book_pct']):.1f}%"
        target_paths = [m['path'] for m in po_matches] if po_matches else ([fallback_po] if fallback_po else [])
        for tp in target_paths:
            try:
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_text(new_po, encoding='utf-8')
                moved_ebook = True
            except Exception:
                pass
        if moved_ebook:
            _invalidate_moon_cache()
            before_audio = dict(get_audiobook_bookmark(audio_id_s, title=audio_item.title or '', file_path=ab_dir) or {})
            before_audio['true_book_pct'] = hint_pct
            after_audio = dict(before_audio)
            after_audio['true_book_pct'] = match['true_book_pct']
            summary = f"[PINPOINT] Ebook {before_eb_pct:.1f}% → {match['true_book_pct']:.1f}% (conf {int(match['confidence'] * 100)}%)"
            try:
                with connection.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO catalog_bookmark_sync_history (
                            audio_item_id, book_item_id, mode, source_device, target_pct,
                            before_audio_json, before_ebook_po, before_ebook_path, before_ebook_pct,
                            after_audio_json, after_ebook_po, after_ebook_pct, summary, reverted
                        )
                        VALUES (%s, %s, 'pinpoint', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
                        """,
                        [
                            audio_id_s,
                            book_id_s,
                            str(source_device or 'web')[:32],
                            float(match['true_book_pct']),
                            json.dumps(before_audio, ensure_ascii=False),
                            before_eb_po,
                            before_eb_path,
                            before_eb_pct,
                            json.dumps(after_audio, ensure_ascii=False),
                            new_po,
                            float(match['true_book_pct']),
                            summary[:500],
                        ],
                    )
            except Exception:
                pass

    conf_pct = int(round(float(match['confidence']) * 100))
    msg = (
        f"🎯 Pinpointed at {match['true_book_pct']:.1f}% ({conf_pct}% match): "
        f"“{match['matched_snippet']}”"
        + (" • Updated Moon+ bookmark!" if moved_ebook else "")
    )
    return {
        'ok': True,
        'matched': True,
        'transcript': transcript,
        'match': match,
        'moved_ebook': moved_ebook,
        'message': msg,
        'status': get_pair_sync_status(audio_id_s, include_history=True),
    }
