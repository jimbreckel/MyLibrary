"""
AI Scene Illustrations & Reversible Illustrated EPUB Engine
===========================================================
Generates consistent, story-grounded scene illustrations for any EPUB book in MyLibrary
WITHOUT EVER MODIFYING the original EPUB file:
  - All sidecar artifacts (`scenes.json`, `scene_01.jpg`..., and derived `illustrated.epub`)
    live under `/books_bad/illustrated_books/<book_item_id>/` (local fallback `<BASE_DIR>/.illustrated_books/`).
  - Pass 1 (Gemini text): builds a Visual & Character Bible and picks `N` key visual scenes
    with verbatim 10-15 word EPUB quotes.
  - Anchor locking: uses `bookmark_sync.find_snippet_in_epub()` to pin each quote to exact
    `(spine_index, char_offset, book_pct)`.
  - Pass 2 (Gemini native image): generates consistent 3:4 JPEG bookplate illustrations
    (`768x1024`) with automatic atmospheric safety-retry.
  - Pass 3 (Reversible EPUB builder): writes a separate `[Illustrated].epub` copy injecting
    `<figure class="mylib-scene-illus">` with `alt=""` (preserving Moon+ Reader character offsets!).
  - Audiobook Companion: maps every scene's `(spine_index, char_offset, book_pct)` onto the
    paired audiobook's `(chapter_index, position_sec, total_elapsed_sec)` timeline.
"""

from __future__ import annotations

import base64
import datetime
import html as _html
import io
import json
import os
import posixpath
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.db import close_old_connections

_ILLUSTRATIONS_LOCK = threading.Lock()
_ACTIVE_JOBS: Dict[str, Dict[str, Any]] = {}
_ILLUS_INDEX_CACHE: Dict[str, Any] = {
    'expires_at': 0.0,
    'by_book_id': {},
}
_ILLUS_ALL_IDS_CACHE: Dict[bool, Tuple[float, List[str]]] = {}
_ILLUS_ALL_IDS_REFRESHING: Dict[bool, bool] = {}

ILLUSTRATION_STYLES: List[Dict[str, str]] = [
    {
        'key': 'painterly',
        'label': 'Painterly Oil',
        'prompt_suffix': 'Classical fine-art oil painting bookplate illustration, warm painterly brushwork, dramatic chiaroscuro lighting, rich natural texture, no text or watermarks',
    },
    {
        'key': 'cinematic',
        'label': 'Cinematic Concept Art',
        'prompt_suffix': 'Cinematic atmospheric concept art, moody volumetric lighting, detailed realistic environments, film still composition, no text or watermarks',
    },
    {
        'key': 'watercolor',
        'label': 'Watercolor & Ink',
        'prompt_suffix': 'Delicate literary watercolor and fine pen-and-ink book illustration, expressive washes, gentle paper grain, timeless storybook elegance, no text or watermarks',
    },
    {
        'key': 'woodcut',
        'label': 'Vintage Engraving',
        'prompt_suffix': 'Classic 19th-century woodcut etching and copperplate book engraving illustration, fine crosshatching, high-contrast sepia-tinted ink on warm parchment, no text or watermarks',
    },
    {
        'key': 'graphic_novel',
        'label': 'Graphic Novel',
        'prompt_suffix': 'Bold illustrated graphic novel panel art, crisp ink linework, vivid cinematic color grading, expressive framing, no speech bubbles or text',
    },
    {
        'key': 'editorial',
        'label': 'Modern Gouache',
        'prompt_suffix': 'Refined contemporary editorial gouache book illustration, rich matte pigments, evocative silhouettes and atmospheric depth, no text or watermarks',
    },
    {
        'key': 'tech_quickref',
        'label': '📐 Technical Quick-Reference & Diagrams',
        'prompt_suffix': 'High-DPI vector technical quick-reference cards, architecture flow diagrams, CLI/syntax cheat sheets, and tradeoff matrices + searchable Quick-Reference PDF',
    },
]

_TECH_PUBLISHERS = (
    'packt', "o'reilly", 'oreilly', 'manning', 'no starch', 'apress', 'springer',
    'addison-wesley', 'pragmatic', 'wiley', 'mit press', 'pearson', 'crc press',
    'elsevier', 'mcgraw-hill', 'mcgrawhill', 'sams', 'sybex', 'leanpub', 'bpb',
    'academic press', 'cambridge university press', 'morgan kaufmann', 'artech',
)
_TECH_TITLE_REGEX = re.compile(
    r'\b(python|rust|golang|java|kotlin|swift|javascript|typescript|c\+\+|csharp|c#|'
    r'sql|postgresql|postgres|mysql|sqlite|mongodb|redis|kafka|spark|snowflake|'
    r'docker|kubernetes|k8s|linux|ubuntu|bash|powershell|devops|terraform|ansible|'
    r'aws|azure|gcp|cloud|microservices|distributed\s+systems|system\s+design|architecture|'
    r'machine\s+learning|deep\s+learning|neural\s+network|llm|generative\s+ai|rag|pytorch|tensorflow|'
    r'data\s+science|data\s+engineering|algorithms?|cybersecurity|penetration\s+testing|'
    r'networking|tcp/ip|embedded|robotics|fpga|arduino|raspberry\s+pi|react|nextjs|django|fastapi|'
    r'programming|software\s+engineering|API|CLI|Git|compiler|operating\s+systems?)\b',
    re.IGNORECASE,
)


def is_likely_technical_book(book_item: Optional[Any]) -> bool:
    """Heuristic check for technical/programming/engineering books to auto-suggest Quick-Reference mode."""
    if not book_item:
        return False
    pub = str(getattr(book_item, 'publisher', '') or '').lower()
    if pub and any(tp in pub for tp in _TECH_PUBLISHERS):
        return True
    title = str(getattr(book_item, 'title', '') or '')
    if _TECH_TITLE_REGEX.search(title):
        return True
    try:
        for f in book_item.files.all():
            fp = str(getattr(f, 'file_path', '') or '').lower()
            if any(seg in fp for seg in ('/packt', '/programming', '/tech/', '/computer', '/engineering', '/coding', '/devops', '/ai/', '/data/')):
                return True
    except Exception:
        pass
    desc = str(getattr(book_item, 'description', '') or '')[:800]
    if len(_TECH_TITLE_REGEX.findall(desc)) >= 2:
        return True
    return False

_STYLE_BY_KEY: Dict[str, Dict[str, str]] = {s['key']: s for s in ILLUSTRATION_STYLES}


def _get_illus_root() -> Path:
    if Path('/books_bad').exists():
        root = Path('/books_bad/illustrated_books')
    else:
        root = Path(getattr(settings, 'BASE_DIR', '.')) / '.illustrated_books'
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_item_key(item_id: str) -> str:
    return re.sub(r'[^a-zA-Z0-9_-]+', '_', str(item_id or '').strip()) or 'unknown'


def get_book_illus_dir(book_item_id: str, create: bool = False) -> Path:
    p = _get_illus_root() / _safe_item_key(book_item_id)
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def _load_scenes_doc(book_item_id: str) -> Dict[str, Any]:
    p = get_book_illus_dir(book_item_id, create=False) / 'scenes.json'
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding='utf-8')) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_scenes_doc(book_item_id: str, doc: Dict[str, Any]) -> None:
    d = get_book_illus_dir(book_item_id, create=True)
    p = d / 'scenes.json'
    tmp = d / 'scenes.json.tmp'
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding='utf-8')
    tmp.replace(p)
    _ILLUS_INDEX_CACHE['expires_at'] = 0.0
    _ILLUS_ALL_IDS_CACHE.clear()


def get_illustrated_books_index(force_refresh: bool = False) -> Dict[str, Dict[str, Any]]:
    """
    Fast 20s-cached index of every book that has at least 1 rendered scene illustration on disk.
    Returns `{book_id: {'book_item_id', 'scene_count', 'style_key', 'style_label', 'status', 'epub_ready', 'epub_size', 'epub_name', 'updated_epoch'}}`.
    """
    now_m = time.monotonic()
    if not force_refresh and now_m < float(_ILLUS_INDEX_CACHE.get('expires_at') or 0.0):
        return dict(_ILLUS_INDEX_CACHE.get('by_book_id') or {})

    root = _get_illus_root()
    out: Dict[str, Dict[str, Any]] = {}
    try:
        for entry in os.scandir(root):
            if not entry.is_dir():
                continue
            d_path = Path(entry.path)
            s_path = d_path / 'scenes.json'
            if not s_path.exists():
                continue
            try:
                doc = json.loads(s_path.read_text(encoding='utf-8')) or {}
            except Exception:
                continue
            scenes = doc.get('scenes') or []
            ready_cnt = 0
            for sc in scenes:
                img_f = str(sc.get('image_file') or '') if isinstance(sc, dict) else ''
                if img_f and (d_path / img_f).exists():
                    try:
                        if (d_path / img_f).stat().st_size > 512:
                            ready_cnt += 1
                    except Exception:
                        pass
            if ready_cnt <= 0:
                continue
            bid = entry.name
            ep_p = d_path / 'illustrated.epub'
            ep_ready = False
            ep_sz = 0
            if ep_p.exists():
                try:
                    ep_sz = int(ep_p.stat().st_size)
                    ep_ready = ep_sz > 1024
                except Exception:
                    pass
            pdf_p = d_path / 'quick_reference.pdf'
            pdf_ready = False
            pdf_sz = 0
            if pdf_p.exists():
                try:
                    pdf_sz = int(pdf_p.stat().st_size)
                    pdf_ready = pdf_sz > 1024
                except Exception:
                    pass
            st_key = str(doc.get('style_key') or 'painterly')
            st_lbl = (_STYLE_BY_KEY.get(st_key) or {}).get('label') or st_key.title()
            out[bid] = {
                'book_item_id': bid,
                'scene_count': ready_cnt,
                'style_key': st_key,
                'style_label': st_lbl,
                'is_technical': st_key == 'tech_quickref',
                'status': str(doc.get('status') or 'completed'),
                'epub_ready': ep_ready,
                'epub_size': ep_sz,
                'epub_name': str(doc.get('illustrated_epub_name') or ''),
                'pdf_ready': pdf_ready,
                'pdf_size': pdf_sz,
                'pdf_name': str(doc.get('quickref_pdf_name') or ''),
                'updated_epoch': int(doc.get('updated_epoch') or 0),
            }
    except Exception:
        pass

    _ILLUS_INDEX_CACHE['by_book_id'] = dict(out)
    _ILLUS_INDEX_CACHE['expires_at'] = now_m + 20.0
    return out


def find_illustrated_book_id_for_item(
    item: Any,
    illus_idx: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[Optional[str], bool]:
    """
    Return `(source_book_id, inherited)`. Checks the item directly first, then ALL counterpart
    IDs (`ids` CSV + `primary_id`) and any saved `linked_ebook` ID so audiobooks paired with
    multiple copies of the same book always inherit the illustrated copy.
    """
    if not item:
        return None, False
    idx = illus_idx if illus_idx is not None else get_illustrated_books_index()
    if not idx:
        return None, False
    own_id = str(item.id)
    if own_id in idx:
        return own_id, False

    cand_ids: List[str] = []
    cp = getattr(item, 'counterpart_info', None)
    if cp is None:
        try:
            from .opds import lookup_counterpart_for_item
            cp = lookup_counterpart_for_item(item)
        except Exception:
            cp = None
    if isinstance(cp, dict):
        for s in str(cp.get('ids') or '').split(','):
            sc = s.strip()
            if sc and sc not in cand_ids:
                cand_ids.append(sc)
        pid = str(cp.get('primary_id') or '').strip()
        if pid and pid not in cand_ids:
            cand_ids.append(pid)

    for cid in cand_ids:
        if cid in idx:
            return cid, True

    # Fallback: check saved linked_ebook on audiobook bookmarks
    try:
        from .bookmark_sync import _is_audio_item, _resolve_pair_and_saved_link
        if _is_audio_item(item):
            _, bk_it, saved_lk, _ = _resolve_pair_and_saved_link(own_id, auto_persist=False)
            lk_bid = str((saved_lk or {}).get('book_item_id') or (bk_it.id if bk_it else '') or '').strip()
            if lk_bid and lk_bid in idx:
                return lk_bid, True
    except Exception:
        pass
    return None, False


def resolve_illustration_badge_for_item(
    item: Any,
    illus_idx: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    idx = illus_idx if illus_idx is not None else get_illustrated_books_index()
    if not idx:
        return None
    src_bid, inherited = find_illustrated_book_id_for_item(item, idx)
    if not src_bid or src_bid not in idx:
        return None
    info = dict(idx[src_bid])
    info['inherited'] = inherited
    info['source_book_id'] = src_bid
    return info


def _compute_all_illustrated_item_ids(include_inherited_audiobooks: bool = True) -> List[str]:
    idx = get_illustrated_books_index()
    if not idx:
        return []
    ordered_books = sorted(
        idx.values(),
        key=lambda x: int(x.get('updated_epoch') or 0),
        reverse=True,
    )
    out: List[str] = []
    seen = set()
    book_ids = [str(x['book_item_id']) for x in ordered_books]
    if not include_inherited_audiobooks or not book_ids:
        for bid in book_ids:
            if bid not in seen:
                seen.add(bid)
                out.append(bid)
        return out

    try:
        from .models import CatalogItem
        from .opds import lookup_counterpart_for_item

        books_by_id = {
            str(bk.id): bk
            for bk in CatalogItem.objects.filter(id__in=book_ids).prefetch_related('files')
        }
        candidate_aids_by_book: Dict[str, List[str]] = {}
        all_cand_aids: List[str] = []
        for bid in book_ids:
            bk = books_by_id.get(bid)
            if not bk:
                continue
            cp = lookup_counterpart_for_item(bk, is_audiobook_override=False)
            if isinstance(cp, dict) and cp.get('kind') == 'audiobook':
                aids = [
                    a.strip()
                    for a in str(cp.get('ids') or cp.get('primary_id') or '').split(',')
                    if a.strip()
                ]
                candidate_aids_by_book.setdefault(bid, []).extend(aids)
                all_cand_aids.extend(aids)

        # Also include physical-file-backed Read-to-Me audiobooks generated from these illustrated books
        try:
            from django.db import connection
            with connection.cursor() as cur:
                placeholders = ','.join(['%s'] * len(book_ids))
                cur.execute(
                    f"SELECT DISTINCT book_item_id, audiobook_item_id FROM catalog_read_to_me_jobs "
                    f"WHERE book_item_id IN ({placeholders}) AND audiobook_item_id IS NOT NULL AND audiobook_item_id != ''",
                    book_ids,
                )
                for r_bid, r_aid in cur.fetchall():
                    sb = str(r_bid or '').strip()
                    sa = str(r_aid or '').strip()
                    if sb and sa:
                        candidate_aids_by_book.setdefault(sb, []).append(sa)
                        all_cand_aids.append(sa)
        except Exception:
            pass

        valid_audio_ids = set()
        if all_cand_aids:
            valid_audio_ids = {
                str(pk)
                for pk in CatalogItem.objects.filter(
                    id__in=list(set(all_cand_aids)),
                    files__isnull=False,
                ).values_list('id', flat=True)
            }

        for bid in book_ids:
            if bid not in seen:
                seen.add(bid)
                out.append(bid)
            for aid in candidate_aids_by_book.get(bid, []):
                if aid in valid_audio_ids and aid not in seen:
                    seen.add(aid)
                    out.append(aid)
    except Exception:
        for bid in book_ids:
            if bid not in seen:
                seen.add(bid)
                out.append(bid)
    return out


def get_all_illustrated_item_ids(include_inherited_audiobooks: bool = True) -> List[str]:
    """Return cached ordered list of all illustrated book IDs plus their real (physical-file-backed) matching audiobook IDs."""
    key = bool(include_inherited_audiobooks)
    now_m = time.monotonic()
    cached = _ILLUS_ALL_IDS_CACHE.get(key)
    if cached is not None and now_m < cached[0]:
        return list(cached[1])
    if cached is not None:
        if not _ILLUS_ALL_IDS_REFRESHING.get(key):
            _ILLUS_ALL_IDS_REFRESHING[key] = True

            def _bg_illus_ids():
                try:
                    ids = _compute_all_illustrated_item_ids(include_inherited_audiobooks=key)
                    _ILLUS_ALL_IDS_CACHE[key] = (time.monotonic() + 120.0, ids)
                except Exception:
                    pass
                finally:
                    _ILLUS_ALL_IDS_REFRESHING[key] = False
                    try:
                        from .pg_scanner_db import close_thread_scanner_db
                        close_thread_scanner_db()
                    except Exception:
                        pass

            threading.Thread(target=_bg_illus_ids, daemon=True).start()
        return list(cached[1])

    ids = _compute_all_illustrated_item_ids(include_inherited_audiobooks=key)
    _ILLUS_ALL_IDS_CACHE[key] = (now_m + 120.0, ids)
    return list(ids)


def _safe_epub_filename(title: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', ' ', str(title or 'Book')).strip()
    clean = re.sub(r'\s+', ' ', clean)[:90].strip() or 'Book'
    return f"{clean} [Illustrated].epub"


def _safe_quickref_pdf_filename(title: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', ' ', str(title or 'Book')).strip()
    clean = re.sub(r'\s+', ' ', clean)[:86].strip() or 'Book'
    return f"{clean} [Quick-Reference].pdf"


def _resolve_target_book_item(item_id: str) -> Tuple[Optional[Any], Optional[Any], Optional[Path], str]:
    """
    Resolve `(book_item, paired_audio_item, epub_phys_path, epub_file_name)` whether caller passes
    a BOOK item ID or an AUDIOBOOK item ID.
    """
    from .bookmark_sync import _get_best_epub_file_for_book, _is_audio_item, _resolve_pair_and_saved_link
    from .opds import resolve_catalog_item_by_id_or_fallback

    item = resolve_catalog_item_by_id_or_fallback(str(item_id or '').strip())
    if not item:
        return None, None, None, ''

    if _is_audio_item(item):
        # First check if ANY matching counterpart book already has illustrations!
        inh_bid, _ = find_illustrated_book_id_for_item(item)
        if inh_bid:
            inh_book = resolve_catalog_item_by_id_or_fallback(inh_bid)
            if inh_book:
                ep_p, ep_fn = _get_best_epub_file_for_book(inh_book)
                return inh_book, item, (ep_p if ep_p and ep_p.suffix.lower() == '.epub' else None), ep_fn
        audio_item, book_item, saved_link, _ = _resolve_pair_and_saved_link(str(item.id), auto_persist=False)
        if not book_item:
            return None, audio_item, None, ''
        pref_fid = str((saved_link or {}).get('epub_file_id') or '')
        pref_fn = str((saved_link or {}).get('epub_file_name') or '')
        ep_p, ep_fn = _get_best_epub_file_for_book(book_item, preferred_file_name=pref_fn, preferred_file_id=pref_fid)
        return book_item, audio_item, (ep_p if ep_p and ep_p.suffix.lower() == '.epub' else None), ep_fn

    ep_p, ep_fn = _get_best_epub_file_for_book(item)
    return item, None, (ep_p if ep_p and ep_p.suffix.lower() == '.epub' else None), ep_fn


def _build_status_payload(book_item: Optional[Any], has_epub: bool, doc: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(book_item.id) if book_item else ''
    d_path = get_book_illus_dir(bid, create=False) if bid else None
    ep_path = (d_path / 'illustrated.epub') if d_path else None
    ep_ready = bool(ep_path and ep_path.exists() and ep_path.stat().st_size > 1024)
    pdf_path = (d_path / 'quick_reference.pdf') if d_path else None
    pdf_ready = bool(pdf_path and pdf_path.exists() and pdf_path.stat().st_size > 1024)
    ts_ver = int(doc.get('updated_epoch') or time.time())
    is_tech_book = is_likely_technical_book(book_item)
    rec_style = 'tech_quickref' if is_tech_book else 'painterly'

    scenes_out: List[Dict[str, Any]] = []
    for s in (doc.get('scenes') or []):
        if not isinstance(s, dict):
            continue
        img_file = str(s.get('image_file') or '')
        img_exists = bool(d_path and img_file and (d_path / img_file).exists() and (d_path / img_file).stat().st_size > 512)
        sc_copy = dict(s)
        sc_copy['ready'] = img_exists
        sc_copy['image_url'] = (
            f"/mylibrary/api/illustrations/image/{bid}/{img_file}/?v={int(s.get('regen_v') or ts_ver)}"
            if (img_exists and bid)
            else ''
        )
        scenes_out.append(sc_copy)

    with _ILLUSTRATIONS_LOCK:
        active_entry = _ACTIVE_JOBS.get(bid)
    cur_status = str(doc.get('status') or 'idle')
    if active_entry and active_entry.get('running') and cur_status not in ('planning', 'generating'):
        cur_status = 'generating'

    saved_style = str(doc.get('style_key') or '').strip()
    effective_style = saved_style if saved_style in _STYLE_BY_KEY else rec_style

    return {
        'ok': True,
        'book_item_id': bid,
        'book_title': str(book_item.title or '') if book_item else '',
        'has_epub': bool(has_epub),
        'is_technical_book': is_tech_book,
        'recommended_style_key': rec_style,
        'styles': ILLUSTRATION_STYLES,
        'status': cur_status,
        'style_key': effective_style,
        'scene_count_requested': int(doc.get('scene_count_requested') or (12 if effective_style == 'tech_quickref' else 10)),
        'progress_done': int(doc.get('progress_done') or 0),
        'progress_total': int(doc.get('progress_total') or len(scenes_out)),
        'progress_message': str(doc.get('progress_message') or ''),
        'error': str(doc.get('error') or ''),
        'use_cover_hint': bool(doc.get('use_cover_hint', True)),
        'cover_has_visual_reference': bool(doc.get('cover_has_visual_reference', False)),
        'cover_reference_note': str(doc.get('cover_reference_note') or ''),
        'visual_bible': str(doc.get('visual_bible') or ''),
        'scenes': scenes_out,
        'illustrated_epub_ready': ep_ready,
        'illustrated_epub_url': f"/mylibrary/api/illustrations/epub/{bid}/" if (ep_ready and bid) else '',
        'illustrated_epub_name': str(doc.get('illustrated_epub_name') or _safe_epub_filename(book_item.title if book_item else 'Book')),
        'illustrated_epub_size': int(ep_path.stat().st_size) if ep_ready else 0,
        'quickref_pdf_ready': pdf_ready,
        'quickref_pdf_url': f"/mylibrary/api/illustrations/pdf/{bid}/" if (pdf_ready and bid) else '',
        'quickref_pdf_name': str(doc.get('quickref_pdf_name') or _safe_quickref_pdf_filename(book_item.title if book_item else 'Book')),
        'quickref_pdf_size': int(pdf_path.stat().st_size) if pdf_ready else 0,
        'updated_at': str(doc.get('updated_at') or ''),
    }


def get_book_illustrations_status(item_id: str) -> Dict[str, Any]:
    book_item, _, epub_phys, _ = _resolve_target_book_item(item_id)
    if not book_item:
        return {'ok': False, 'error': 'Book not found for illustrations.'}
    doc = _load_scenes_doc(str(book_item.id))
    return _build_status_payload(book_item, epub_phys is not None, doc)


def _get_gemini_key_and_text_model() -> Tuple[str, str]:
    from .opds import _load_scanner_epubmeta_config

    cfg = _load_scanner_epubmeta_config() or {}
    gemini_key = str(cfg.get('gemini_api_key') or os.environ.get('GEMINI_API_KEY') or '').strip()
    raw_model = str(cfg.get('gemini_model') or os.environ.get('GEMINI_MODEL') or 'gemini-2.5-flash').strip()
    model_map = {
        'gemini-2.5-flash-lite': 'gemini-3.5-flash-lite',
        'gemini-2.5-flash': 'gemini-3.5-flash',
        'gemini-3.8-flash': 'gemini-3.5-flash',
    }
    return gemini_key, model_map.get(raw_model.lower(), raw_model)


def _plan_technical_quickref_with_gemini(
    book_item: Any,
    epub_align: Dict[str, Any],
    card_count: int,
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Extract `card_count` structured Technical Quick-Reference & Architecture Diagram cards
    from `epub_align` using Gemini text JSON generation, anchored to exact EPUB positions.
    """
    from google import genai
    from google.genai import types
    from .bookmark_sync import find_snippet_in_epub
    from .opds import record_ai_usage_event

    gemini_key, text_model = _get_gemini_key_and_text_model()
    if not gemini_key:
        raise RuntimeError('Gemini API key is not configured.')

    spine_items = list(epub_align.get('spine_items') or [])
    content_spines = [sp for sp in spine_items if int(sp.get('moon_len') or 0) >= 500]
    if len(content_spines) < 2:
        content_spines = [sp for sp in spine_items if int(sp.get('moon_len') or 0) >= 180]
    if not content_spines:
        raise RuntimeError('No readable chapter text found in EPUB.')

    sample_n = min(len(content_spines), max(card_count + 4, 16))
    step = max(1, len(content_spines) - 1) / max(1, sample_n - 1) if sample_n > 1 else 0
    picked_indices = sorted({int(round(i * step)) for i in range(sample_n)})
    sampled = [content_spines[min(idx, len(content_spines) - 1)] for idx in picked_indices]

    excerpts_lines: List[str] = []
    for sp in sampled:
        raw_txt = str(sp.get('moon_text') or '')
        txt = re.sub(r'[ \t]+', ' ', raw_txt).strip()
        # Capture both the start of the chapter (headings/overview) and a core body slice (commands/patterns)
        head_part = txt[:1250]
        mid_off = min(max(1300, len(txt) // 3), max(0, len(txt) - 1100))
        mid_part = txt[mid_off:mid_off + 1050] if len(txt) > 1600 else ''
        combined = f"{head_part}\n...\n{mid_part}" if mid_part else head_part
        sp_title = str(sp.get('title') or f"Section {sp['spine_index']}")[:70]
        excerpts_lines.append(
            f"[SPINE {sp['spine_index']} | ~{sp['start_pct']:.1f}% | {sp_title}]\n{combined}"
        )

    prompt = (
        f"You are a Staff Principal Engineer creating a visual Quick-Reference & Architecture Deck for the book "
        f"\"{book_item.title}\" by {book_item.authors or 'Unknown'}.\n"
        f"1. Write `visual_bible` (2-3 crisp sentences): an executive overview of the book's tech stack, core architecture, and key mental models.\n"
        f"2. Create exactly {card_count} chronological Quick-Reference Cards spread across the excerpts below so a reader or audiobook listener gets an instant cheat sheet for each major chapter/topic.\n"
        f"Choose the best `card_type` per card from: `\"architecture\"` (pipelines/workflows), `\"cheatsheet\"` (commands/syntax/APIs), `\"comparison\"` (tradeoffs/when-to-use), or `\"concepts\"` (core mental models).\n"
        "For each card return:\n"
        "  - `spine_index`: integer matching `[SPINE N]`\n"
        "  - `anchor_quote`: 10 to 15 EXACT verbatim consecutive words copied near the beginning of that topic in the excerpt\n"
        "  - `card_type`: one of `\"architecture\"`, `\"cheatsheet\"`, `\"comparison\"`, `\"concepts\"`\n"
        "  - `category_tag`: short 1-3 word UPPERCASE badge (e.g. `\"PIPELINE FLOW\"`, `\"CLI CHEAT SHEET\"`, `\"TRADEOFF MATRIX\"`, `\"CORE PATTERN\"`)\n"
        "  - `caption`: crisp 4-8 word card title (no chapter numbers unless helpful)\n"
        "  - `summary`: 1-2 concise sentences explaining the core mental model (max 210 chars)\n"
        "  - `flow_steps`: array of 3 to 4 ordered pipeline/architecture nodes `[{\"step\": \"1. Ingest\", \"detail\": \"Parse & chunk docs\"}, ...]` when illustrating a process/flow (or `[]` if pure reference table)\n"
        "  - `key_points`: array of 3 to 5 high-signal reference items `[{\"term\": \"...\", \"detail\": \"...\"}]` (keep `term` <= 28 chars, `detail` <= 95 chars)\n"
        "  - `code_title`: optional short label like `\"Essential Syntax / Commands\"` (or `\"\"`)\n"
        "  - `code_snippet`: optional 2 to 5 lines of exact CLI flags, code pattern, SQL, formula, or config (max 54 chars per line; use `\"\"` if non-coding topic)\n"
        "  - `takeaway`: 1 punchy golden rule or common pitfall to remember (max 140 chars)\n\n"
        "Return STRICT JSON with keys `visual_bible` (string) and `cards` (array).\n\n"
        + "\n\n---\n\n".join(excerpts_lines)
    )

    client = genai.Client(api_key=gemini_key)
    resp = client.models.generate_content(
        model=text_model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type='application/json',
            temperature=0.35,
        ),
    )
    raw_json = str(getattr(resp, 'text', '') or '').strip()
    usage = getattr(resp, 'usage_metadata', None)
    in_tok = int(getattr(usage, 'prompt_token_count', 0) or 0)
    out_tok = int(getattr(usage, 'candidates_token_count', 0) or 0)
    record_ai_usage_event(
        source='tech_quickref_plan',
        trigger_type='manual',
        model=text_model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cost_usd=round((in_tok * 0.0000003) + (out_tok * 0.0000025), 6),
        status='ok',
        detail=f"QuickRef {card_count} cards: {str(book_item.title or '')[:55]}",
        also_record_daily=True,
    )

    parsed = json.loads(raw_json)
    visual_bible = re.sub(r'\s+', ' ', str(parsed.get('visual_bible') or '')).strip()[:900]
    raw_cards = parsed.get('cards') if isinstance(parsed.get('cards'), list) else (parsed.get('scenes') or [])
    if not raw_cards:
        raise RuntimeError('Gemini did not return any quick-reference cards.')

    sp_by_idx = {int(sp['spine_index']): sp for sp in spine_items}
    tot_chars = max(1, int(epub_align.get('total_moon_chars') or 1))
    anchored: List[Dict[str, Any]] = []
    for raw_c in raw_cards[:card_count]:
        if not isinstance(raw_c, dict):
            continue
        req_sp = int(raw_c.get('spine_index') or 0)
        sp_obj = sp_by_idx.get(req_sp) or content_spines[min(len(anchored), len(content_spines) - 1)]
        hint_pct = (float(sp_obj.get('start_pct') or 0.0) + float(sp_obj.get('end_pct') or 0.0)) / 2.0
        quote = str(raw_c.get('anchor_quote') or '').strip()
        hit = find_snippet_in_epub(epub_align, quote, hint_pct=hint_pct) if quote else None
        if hit:
            s_idx = int(hit['spine_index'])
            char_off = max(0, int(hit['char_offset']))
            b_pct = float(hit['true_book_pct'])
        else:
            # Place at start of chapter so audiobook listeners see the cheat sheet right as the chapter begins
            s_idx = int(sp_obj['spine_index'])
            char_off = min(120, int(sp_obj.get('moon_len') or 0) // 10)
            b_pct = round(max(0.0, min(100.0, ((int(sp_obj.get('moon_cum_start') or 0) + char_off) / tot_chars) * 100.0)), 2)

        ctype = str(raw_c.get('card_type') or 'concepts').strip().lower()
        if ctype not in ('architecture', 'cheatsheet', 'comparison', 'concepts'):
            ctype = 'concepts'

        flow_clean = []
        for fs in (raw_c.get('flow_steps') or [])[:4]:
            if isinstance(fs, dict) and (fs.get('step') or fs.get('detail')):
                flow_clean.append({
                    'step': re.sub(r'\s+', ' ', str(fs.get('step') or '')).strip()[:32],
                    'detail': re.sub(r'\s+', ' ', str(fs.get('detail') or '')).strip()[:56],
                })

        kp_clean = []
        for kp in (raw_c.get('key_points') or [])[:5]:
            if isinstance(kp, dict) and (kp.get('term') or kp.get('detail')):
                kp_clean.append({
                    'term': re.sub(r'\s+', ' ', str(kp.get('term') or '')).strip()[:40],
                    'detail': re.sub(r'\s+', ' ', str(kp.get('detail') or '')).strip()[:130],
                })

        raw_code = str(raw_c.get('code_snippet') or '').replace('\r\n', '\n').strip()
        code_lines = [ln[:62] for ln in raw_code.split('\n')[:6] if ln.strip()]
        clean_code = '\n'.join(code_lines)

        anchored.append({
            'spine_index': s_idx,
            'char_offset': char_off,
            'book_pct': round(b_pct, 2),
            'card_type': ctype,
            'category_tag': re.sub(r'\s+', ' ', str(raw_c.get('category_tag') or ctype.upper())).strip().upper()[:28],
            'caption': re.sub(r'\s+', ' ', str(raw_c.get('caption') or 'Quick Reference')).strip()[:110],
            'anchor_quote': re.sub(r'\s+', ' ', quote).strip()[:220],
            'summary': re.sub(r'\s+', ' ', str(raw_c.get('summary') or '')).strip()[:260],
            'flow_steps': flow_clean,
            'key_points': kp_clean,
            'code_title': re.sub(r'\s+', ' ', str(raw_c.get('code_title') or '')).strip()[:48],
            'code_snippet': clean_code,
            'takeaway': re.sub(r'\s+', ' ', str(raw_c.get('takeaway') or '')).strip()[:180],
            'image_prompt': re.sub(r'\s+', ' ', str(raw_c.get('summary') or raw_c.get('caption') or '')).strip()[:400],
        })

    anchored.sort(key=lambda x: (int(x['spine_index']), int(x['char_offset'])))
    final_cards: List[Dict[str, Any]] = []
    for i, sc in enumerate(anchored, 1):
        sc['id'] = f"scene_{i:02d}"
        sc['order'] = i
        sc['image_file'] = f"scene_{i:02d}.jpg"
        final_cards.append(sc)
    return visual_bible, final_cards


_CARD_ACCENTS: Dict[str, Tuple[str, Tuple[float, float, float], str]] = {
    'architecture': ('#38bdf8', (0.22, 0.74, 0.97), 'ARCHITECTURE & FLOW'),
    'cheatsheet': ('#34d399', (0.20, 0.83, 0.60), 'SYNTAX & CLI CHEAT SHEET'),
    'comparison': ('#fbbf24', (0.98, 0.75, 0.14), 'DECISION & TRADEOFFS'),
    'concepts': ('#a78bfa', (0.65, 0.55, 0.98), 'CORE MENTAL MODEL'),
}


def _render_technical_card_pdf_and_jpeg(
    book_title: str,
    card: Dict[str, Any],
    total_cards: int,
) -> Tuple[bytes, bytes]:
    """
    Deterministically render a structured Technical Quick-Reference Card into:
      1. Single-page vector PDF bytes (`450 x 600 pt`)
      2. High-DPI `900 x 1200` RGB JPEG bytes (`dpi=144`)
    """
    import pymupdf
    from PIL import Image

    W, H = 450.0, 600.0
    ctype = str(card.get('card_type') or 'concepts').lower()
    accent_hex, accent_rgb, default_tag = _CARD_ACCENTS.get(ctype, _CARD_ACCENTS['concepts'])
    cat_tag = _html.escape(str(card.get('category_tag') or default_tag))
    order_num = int(card.get('order') or 1)
    pct_str = f"{float(card.get('book_pct') or 0.0):.0f}%"
    short_book = _html.escape((str(book_title or 'Quick Reference')[:52]).strip())
    title_esc = _html.escape(str(card.get('caption') or 'Quick Reference'))
    summary_esc = _html.escape(str(card.get('summary') or ''))
    flow_steps = list(card.get('flow_steps') or [])[:4]
    key_points = list(card.get('key_points') or [])[:5]
    code_snippet = str(card.get('code_snippet') or '').strip()
    code_title = _html.escape(str(card.get('code_title') or 'Syntax / Commands'))
    takeaway = _html.escape(str(card.get('takeaway') or ''))

    # Draw dark engineering blueprint background & optional vector flow diagram on base PDF page
    base_doc = pymupdf.open()
    page = base_doc.new_page(width=W, height=H)
    page.draw_rect(pymupdf.Rect(0, 0, W, H), color=None, fill=(0.043, 0.067, 0.125))  # #0b1120

    # Subtle blueprint grid lines
    grid_col = (0.086, 0.125, 0.20)
    for gx in range(30, int(W), 30):
        page.draw_line(pymupdf.Point(gx, 0), pymupdf.Point(gx, H), color=grid_col, width=0.35)
    for gy in range(30, int(H), 30):
        page.draw_line(pymupdf.Point(0, gy), pymupdf.Point(W, gy), color=grid_col, width=0.35)

    # Outer card border & top accent bar
    page.draw_rect(pymupdf.Rect(10, 10, W - 10, H - 10), color=accent_rgb, fill=(0.059, 0.090, 0.165), width=1.4)
    page.draw_rect(pymupdf.Rect(10, 10, W - 10, 36), color=None, fill=(0.09, 0.14, 0.24))
    page.draw_line(pymupdf.Point(10, 36), pymupdf.Point(W - 10, 36), color=accent_rgb, width=1.2)

    header_left = f"CARD #{order_num:02d}/{max(1, total_cards):02d}  •  {str(card.get('category_tag') or default_tag)[:26]}  •  {pct_str}"
    page.insert_text(pymupdf.Point(20, 27), header_left, fontsize=8.0, fontname='helv', color=accent_rgb)
    right_bk = (str(book_title or '')[:28] + ('…' if len(str(book_title or '')) > 28 else ''))
    page.insert_text(pymupdf.Point(W - 20 - (len(right_bk) * 3.9), 27), right_bk, fontsize=7.5, fontname='helv', color=(0.58, 0.64, 0.72))

    # Build adaptive Story HTML for main body (title, summary, vector-styled flow table, key points, code, takeaway)
    story_top = 44.0
    story_rect = pymupdf.Rect(20, story_top, W - 20, H - 18)

    def _build_html(scale: float) -> str:
        h1_pt = round(14.5 * scale, 2)
        sum_pt = round(8.8 * scale, 2)
        tbl_pt = round(8.2 * scale, 2)
        code_pt = round(7.6 * scale, 2)
        tk_pt = round(8.2 * scale, 2)
        pad_pt = max(3, int(round(5 * scale)))

        parts = [
            f'<div style="font-family:sans-serif; color:#f1f5f9;">',
            f'<div style="font-size:{h1_pt}pt; font-weight:bold; color:#ffffff; margin-bottom:4pt; line-height:1.2;">{title_esc}</div>',
        ]
        if summary_esc:
            parts.append(
                f'<div style="font-size:{sum_pt}pt; color:#cbd5e1; margin-bottom:7pt; line-height:1.32;">{summary_esc}</div>'
            )

        if flow_steps:
            cells = []
            for idx_f, fs in enumerate(flow_steps):
                st_lbl = _html.escape(fs.get('step') or f'Step {idx_f + 1}')
                dt_lbl = _html.escape(fs.get('detail') or '')
                cells.append(
                    f'<td style="background-color:#132038; border:1pt solid {accent_hex}; padding:{pad_pt}pt;">'
                    f'<div style="font-size:{round(7.6 * scale, 2)}pt; font-weight:bold; color:{accent_hex};">{st_lbl}</div>'
                    f'<div style="font-size:{round(7.0 * scale, 2)}pt; color:#e2e8f0; margin-top:2pt;">{dt_lbl}</div>'
                    f'</td>'
                )
                if idx_f < len(flow_steps) - 1:
                    cells.append(
                        f'<td style="width:12pt; text-align:center; vertical-align:middle; color:{accent_hex}; font-weight:bold; font-size:{round(9.5 * scale, 2)}pt;">&#9654;</td>'
                    )
            parts.append(
                f'<table width="100%" cellspacing="0" cellpadding="2" style="margin-bottom:8pt;"><tr>{"".join(cells)}</tr></table>'
            )

        if key_points:
            rows_html = []
            for idx_k, kp in enumerate(key_points):
                bg = '#111c30' if idx_k % 2 == 0 else '#16243d'
                t_esc = _html.escape(kp.get('term') or '')
                d_esc = _html.escape(kp.get('detail') or '')
                rows_html.append(
                    f'<tr style="background-color:{bg};">'
                    f'<td width="33%" style="padding:{pad_pt}pt; border-bottom:0.5pt solid #26354d; font-weight:bold; color:{accent_hex}; font-size:{tbl_pt}pt; vertical-align:top;">{t_esc}</td>'
                    f'<td width="67%" style="padding:{pad_pt}pt; border-bottom:0.5pt solid #26354d; color:#f1f5f9; font-size:{tbl_pt}pt; vertical-align:top;">{d_esc}</td>'
                    f'</tr>'
                )
            parts.append(
                f'<table width="100%" cellspacing="0" cellpadding="3" style="border:0.7pt solid #293b56; margin-bottom:8pt;">'
                f'{"".join(rows_html)}</table>'
            )

        if code_snippet:
            code_esc = _html.escape(code_snippet)
            parts.append(
                f'<div style="background-color:#090e1a; border:0.8pt solid #334155; padding:{pad_pt}pt; margin-bottom:8pt;">'
                f'<div style="font-size:{round(7.0 * scale, 2)}pt; font-weight:bold; color:#94a3b8; margin-bottom:3pt; text-transform:uppercase;">{code_title}</div>'
                f'<pre style="font-family:monospace; font-size:{code_pt}pt; color:#6ee7b7; margin:0; line-height:1.28;">{code_esc}</pre>'
                f'</div>'
            )

        if takeaway:
            parts.append(
                f'<div style="background-color:#17253b; border-left:3pt solid {accent_hex}; padding:{pad_pt}pt 7pt; margin-top:4pt;">'
                f'<span style="font-weight:bold; color:{accent_hex}; font-size:{tk_pt}pt;">KEY TAKEAWAY: </span>'
                f'<span style="color:#fef3c7; font-size:{tk_pt}pt;">{takeaway}</span>'
                f'</div>'
            )

        parts.append('</div>')
        return ''.join(parts)

    chosen_story_pdf = b''
    for sc_factor in (1.0, 0.91, 0.83, 0.75, 0.68):
        s_buf = io.BytesIO()
        writer = pymupdf.DocumentWriter(s_buf)
        story = pymupdf.Story(html=_build_html(sc_factor))
        dev = writer.begin_page(pymupdf.Rect(0, 0, W, H))
        more, _ = story.place(story_rect)
        story.draw(dev)
        writer.end_page()
        writer.close()
        chosen_story_pdf = s_buf.getvalue()
        if more == 0:
            break

    story_doc = pymupdf.open('pdf', chosen_story_pdf)
    page.show_pdf_page(pymupdf.Rect(0, 0, W, H), story_doc, 0)
    story_doc.close()

    single_pdf_bytes = base_doc.tobytes(deflate=True)
    pix = page.get_pixmap(dpi=144, alpha=False)
    im = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
    jbuf = io.BytesIO()
    im.save(jbuf, format='JPEG', quality=90, optimize=True)
    base_doc.close()
    return single_pdf_bytes, jbuf.getvalue()


def build_quick_reference_pdf(
    book_item_id: str,
    book_title: str,
    book_authors: str,
    visual_bible: str,
    cards: List[Dict[str, Any]],
    card_pdf_pages: Optional[List[bytes]] = None,
) -> Optional[Path]:
    """
    Compile a vector, text-searchable multi-page `<Title> [Quick-Reference].pdf` starting with
    an Executive Overview & Master Card Index cover sheet followed by every Quick-Reference Card.
    """
    import pymupdf

    if not cards:
        return None
    out_dir = get_book_illus_dir(book_item_id, create=True)
    W, H = 450.0, 600.0
    full_doc = pymupdf.open()

    # Page 1: Cover & Master Quick-Reference Index
    cov = full_doc.new_page(width=W, height=H)
    cov.draw_rect(pymupdf.Rect(0, 0, W, H), color=None, fill=(0.043, 0.067, 0.125))
    cov.draw_rect(pymupdf.Rect(10, 10, W - 10, H - 10), color=(0.22, 0.74, 0.97), fill=(0.059, 0.090, 0.165), width=1.5)
    cov.draw_rect(pymupdf.Rect(10, 10, W - 10, 38), color=None, fill=(0.09, 0.14, 0.24))
    cov.insert_text(pymupdf.Point(20, 28), f"TECHNICAL QUICK-REFERENCE & DIAGRAM DECK  •  {len(cards)} CARDS", fontsize=8.5, fontname='helv', color=(0.22, 0.74, 0.97))

    idx_rows = []
    for c in cards:
        o = int(c.get('order') or 1)
        cap = _html.escape(str(c.get('caption') or 'Card'))
        tag = _html.escape(str(c.get('category_tag') or c.get('card_type') or 'REF').upper()[:20])
        pct = f"{float(c.get('book_pct') or 0.0):.0f}%"
        acc = (_CARD_ACCENTS.get(str(c.get('card_type') or '').lower()) or _CARD_ACCENTS['concepts'])[0]
        idx_rows.append(
            f'<tr>'
            f'<td width="10%" style="padding:3pt; color:#94a3b8; font-family:monospace; font-size:7.6pt;">#{o:02d}</td>'
            f'<td width="60%" style="padding:3pt; color:#f8fafc; font-weight:bold; font-size:7.8pt;">{cap}</td>'
            f'<td width="20%" style="padding:3pt; color:{acc}; font-size:6.8pt; font-weight:bold;">{tag}</td>'
            f'<td width="10%" style="padding:3pt; color:#cbd5e1; font-size:7.2pt; text-align:right;">{pct}</td>'
            f'</tr>'
        )
    cov_html = (
        f'<div style="font-family:sans-serif; color:#f1f5f9;">'
        f'<div style="font-size:15pt; font-weight:bold; color:#ffffff; margin-bottom:3pt;">{_html.escape(str(book_title or "Book"))}</div>'
        f'<div style="font-size:9pt; color:#38bdf8; margin-bottom:8pt;">by {_html.escape(str(book_authors or "Unknown Author"))}</div>'
        + (
            f'<div style="background-color:#111c30; border-left:3pt solid #38bdf8; padding:6pt 8pt; font-size:8.2pt; color:#cbd5e1; margin-bottom:10pt; line-height:1.35;">'
            f'<b style="color:#ffffff;">Executive Overview:</b> {_html.escape(visual_bible)}</div>'
            if visual_bible else ''
        )
        + f'<div style="font-size:8pt; font-weight:bold; color:#94a3b8; margin-bottom:4pt; text-transform:uppercase;">Quick-Reference Card Index</div>'
        + f'<table width="100%" cellspacing="0" cellpadding="2" style="border-top:0.6pt solid #293b56;">{"".join(idx_rows)}</table>'
        + '</div>'
    )
    for sc_f in (1.0, 0.9, 0.8, 0.72):
        cbuf = io.BytesIO()
        cw = pymupdf.DocumentWriter(cbuf)
        cst = pymupdf.Story(html=cov_html if sc_f == 1.0 else cov_html.replace('7.8pt', f'{round(7.8*sc_f,1)}pt').replace('8.2pt', f'{round(8.2*sc_f,1)}pt'))
        cdev = cw.begin_page(pymupdf.Rect(0, 0, W, H))
        cmore, _ = cst.place(pymupdf.Rect(20, 48, W - 20, H - 18))
        cst.draw(cdev)
        cw.end_page()
        cw.close()
        cov_story_bytes = cbuf.getvalue()
        if cmore == 0:
            break
    cdoc = pymupdf.open('pdf', cov_story_bytes)
    cov.show_pdf_page(pymupdf.Rect(0, 0, W, H), cdoc, 0)
    cdoc.close()

    # Append each Quick-Reference Card vector page
    for idx_c, c in enumerate(cards):
        p_bytes = (
            card_pdf_pages[idx_c]
            if (card_pdf_pages and idx_c < len(card_pdf_pages) and card_pdf_pages[idx_c])
            else _render_technical_card_pdf_and_jpeg(book_title, c, len(cards))[0]
        )
        pdoc = pymupdf.open('pdf', p_bytes)
        full_doc.insert_pdf(pdoc)
        pdoc.close()

    dest_pdf = out_dir / 'quick_reference.pdf'
    tmp_pdf = out_dir / 'quick_reference.pdf.tmp'
    full_doc.save(str(tmp_pdf), deflate=True, garbage=3)
    full_doc.close()
    tmp_pdf.replace(dest_pdf)
    return dest_pdf


def _regenerate_technical_card_with_gemini(
    book_item: Any,
    visual_bible: str,
    card: Dict[str, Any],
    total_cards: int,
    custom_prompt: str = '',
) -> Tuple[bytes, bytes]:
    """Refine or regenerate a single Technical Quick-Reference Card and return `(pdf_bytes, jpeg_bytes)`."""
    from google import genai
    from google.genai import types
    from .opds import record_ai_usage_event

    gemini_key, text_model = _get_gemini_key_and_text_model()
    if gemini_key:
        try:
            prompt = (
                f"Refine this Technical Quick-Reference Card for \"{book_item.title}\" by {book_item.authors or 'Unknown'}.\n"
                f"Book Context: {visual_bible}\n"
                f"Current Card JSON: {json.dumps({k: card.get(k) for k in ('card_type', 'category_tag', 'caption', 'summary', 'flow_steps', 'key_points', 'code_title', 'code_snippet', 'takeaway')}, ensure_ascii=False)}\n"
                + (f"User Focus Instruction: {custom_prompt}\n" if custom_prompt else "Make the diagram flow, reference table terms, CLI/code example, and key takeaway even sharper and higher-signal.\n")
                + "Return STRICT JSON with keys: `card_type`, `category_tag`, `caption`, `summary`, `flow_steps`, `key_points`, `code_title`, `code_snippet`, `takeaway`."
            )
            client = genai.Client(api_key=gemini_key)
            resp = client.models.generate_content(
                model=text_model,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type='application/json', temperature=0.4),
            )
            upd = json.loads(str(getattr(resp, 'text', '') or '{}'))
            if isinstance(upd, dict):
                for k in ('card_type', 'category_tag', 'caption', 'summary', 'code_title', 'takeaway'):
                    if upd.get(k):
                        card[k] = re.sub(r'\s+', ' ', str(upd[k])).strip()
                if isinstance(upd.get('flow_steps'), list):
                    card['flow_steps'] = [
                        {'step': str(x.get('step') or '')[:32], 'detail': str(x.get('detail') or '')[:56]}
                        for x in upd['flow_steps'][:4] if isinstance(x, dict)
                    ]
                if isinstance(upd.get('key_points'), list) and upd['key_points']:
                    card['key_points'] = [
                        {'term': str(x.get('term') or '')[:40], 'detail': str(x.get('detail') or '')[:130]}
                        for x in upd['key_points'][:5] if isinstance(x, dict)
                    ]
                if 'code_snippet' in upd and upd['code_snippet'] is not None:
                    card['code_snippet'] = '\n'.join(ln[:62] for ln in str(upd['code_snippet']).splitlines()[:6] if ln.strip())
                usage = getattr(resp, 'usage_metadata', None)
                in_tok = int(getattr(usage, 'prompt_token_count', 0) or 0)
                out_tok = int(getattr(usage, 'candidates_token_count', 0) or 0)
                record_ai_usage_event(
                    source='tech_quickref_regen',
                    trigger_type='manual',
                    model=text_model,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cost_usd=round((in_tok * 0.0000003) + (out_tok * 0.0000025), 6),
                    status='ok',
                    detail=f"Regen QuickRef {card.get('id')}: {str(book_item.title or '')[:45]}",
                    also_record_daily=True,
                )
        except Exception:
            pass

    return _render_technical_card_pdf_and_jpeg(str(book_item.title or 'Book'), card, total_cards)


def _extract_book_cover_jpeg_bytes(book_item: Any) -> Optional[bytes]:
    """
    Extract a compact RGB JPEG (`<= 512x768`) of `book_item`'s cover art to pass as a multimodal
    visual reference hint for protagonist, companion, attire, and setting continuity.
    """
    if not book_item:
        return None
    from PIL import Image

    raw_bytes: Optional[bytes] = None
    thumb_uri = str(getattr(book_item, 'cover_thumbnail', '') or '').strip()
    if thumb_uri.startswith('data:image') and ',' in thumb_uri:
        try:
            raw_bytes = base64.b64decode(thumb_uri.split(',', 1)[1])
        except Exception:
            raw_bytes = None

    if not raw_bytes:
        try:
            from .opds import extract_original_cover_for_item
            orig_uri = extract_original_cover_for_item(book_item)
            if orig_uri and orig_uri.startswith('data:image') and ',' in orig_uri:
                raw_bytes = base64.b64decode(orig_uri.split(',', 1)[1])
        except Exception:
            raw_bytes = None

    if not raw_bytes:
        cov_url = str(getattr(book_item, 'cover_image_url', '') or '').strip()
        if cov_url.startswith(('http://', 'https://')):
            try:
                import requests
                r = requests.get(cov_url, timeout=6.0)
                if r.status_code == 200 and r.content:
                    raw_bytes = r.content
            except Exception:
                raw_bytes = None

    if not raw_bytes:
        return None

    try:
        im = Image.open(io.BytesIO(raw_bytes)).convert('RGB')
        if im.width < 64 or im.height < 64:
            return None
        im.thumbnail((512, 768), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format='JPEG', quality=85, optimize=True)
        return buf.getvalue()
    except Exception:
        return None


def _plan_book_scenes_with_gemini(
    book_item: Any,
    epub_align: Dict[str, Any],
    scene_count: int,
    style_def: Dict[str, str],
    cover_jpeg: Optional[bytes] = None,
) -> Tuple[str, List[Dict[str, Any]], bool, str]:
    from google import genai
    from google.genai import types
    from .bookmark_sync import find_snippet_in_epub
    from .opds import record_ai_usage_event

    gemini_key, text_model = _get_gemini_key_and_text_model()
    if not gemini_key:
        raise RuntimeError('Gemini API key is not configured.')

    spine_items = list(epub_align.get('spine_items') or [])
    content_spines = [sp for sp in spine_items if int(sp.get('moon_len') or 0) >= 600]
    if len(content_spines) < 2:
        content_spines = [sp for sp in spine_items if int(sp.get('moon_len') or 0) >= 200]
    if not content_spines:
        raise RuntimeError('No readable chapter text found in EPUB.')

    sample_n = min(len(content_spines), max(scene_count * 2, 14))
    step = max(1, len(content_spines) - 1) / max(1, sample_n - 1) if sample_n > 1 else 0
    picked_indices = sorted({int(round(i * step)) for i in range(sample_n)})
    sampled = [content_spines[min(idx, len(content_spines) - 1)] for idx in picked_indices]

    excerpts_lines: List[str] = []
    for sp in sampled:
        txt = re.sub(r'\s+', ' ', str(sp.get('moon_text') or '')).strip()
        # Include chapter opening context (who is physically present) + main scene slice
        opening = txt[:360]
        start_at = min(max(0, len(txt) // 5), max(0, len(txt) - 1400))
        excerpt = txt[start_at:start_at + 1300]
        sp_title = str(sp.get('title') or f"Spine {sp['spine_index']}")[:60]
        if start_at > 380:
            excerpts_lines.append(
                f"[SPINE {sp['spine_index']} | ~{sp['start_pct']:.1f}% | {sp_title}]\n"
                f"[CHAPTER OPENING CONTEXT: {opening} ...]\n{excerpt}"
            )
        else:
            excerpts_lines.append(
                f"[SPINE {sp['spine_index']} | ~{sp['start_pct']:.1f}% | {sp_title}]\n{txt[:1600]}"
            )

    cover_hint_instructions = (
        "COVER VISUAL REFERENCE HINT: The attached image is this book's official cover art. "
        "Inspect it carefully for any depicted protagonist(s), supporting characters, animals/pets, costumes, "
        "signature vehicles/buildings, lighting mood, or color palette (completely ignoring cover title/author text). "
        "Cross-reference what appears on the cover with the story excerpts below, incorporate those visual traits "
        "directly into `visual_bible` and relevant `image_prompt`s for continuity, set `cover_has_visual_reference` "
        "to `true` if the cover depicts characters/creatures/objects/scenes (or `false` if purely typographic/abstract), "
        "and summarize what visual cues you took from the cover in `cover_reference_note` (1 short sentence).\n"
        if cover_jpeg else ""
    )

    prompt = (
        f"You are an art director illustrating the book \"{book_item.title}\" by {book_item.authors or 'Unknown'}.\n"
        f"Target illustration style: {style_def['label']} ({style_def['prompt_suffix']}).\n"
        + cover_hint_instructions
        + f"1. Write a concise `visual_bible` (2-4 sentences) locking down main characters' appearance, gender, approximate age, era, clothing, setting/architecture, and color palette for visual consistency across all plates.\n"
        f"2. Pick exactly {scene_count} distinct, visually striking moments spread chronologically across the excerpts below.\n"
        f"CRITICAL SCENE & CHARACTER ACCURACY: Carefully distinguish characters who are physically present in the scene from people merely mentioned in dialogue, memories, or conversation. In every `image_prompt`, NEVER refer to a character generically as 'a visitor', 'a friend', 'a figure', or 'someone' — ALWAYS explicitly describe each physically present character's gender, age, build, hair, and clothing matching your `visual_bible`.\n"
        f"For each scene return:\n"
        f"  - `spine_index`: integer matching the [SPINE N] header it came from\n"
        f"  - `caption`: short 4-8 word spoiler-free illustration caption\n"
        f"  - `anchor_quote`: 10 to 15 EXACT verbatim consecutive words copied directly from that excerpt where the moment occurs\n"
        f"  - `image_prompt`: vivid, concrete visual description (no text/letters/speech bubbles, no graphic violence)\n\n"
        f"Return STRICT JSON with keys `visual_bible` (string), `cover_has_visual_reference` (boolean), `cover_reference_note` (string), and `scenes` (array).\n\n"
        + "\n\n---\n\n".join(excerpts_lines)
    )

    client = genai.Client(api_key=gemini_key)
    req_contents: Any = (
        [types.Part.from_bytes(data=cover_jpeg, mime_type='image/jpeg'), prompt]
        if cover_jpeg else prompt
    )
    resp = client.models.generate_content(
        model=text_model,
        contents=req_contents,
        config=types.GenerateContentConfig(
            response_mime_type='application/json',
            temperature=0.5,
        ),
    )
    raw_json = str(getattr(resp, 'text', '') or '').strip()
    usage = getattr(resp, 'usage_metadata', None)
    in_tok = int(getattr(usage, 'prompt_token_count', 0) or 0)
    out_tok = int(getattr(usage, 'candidates_token_count', 0) or 0)
    record_ai_usage_event(
        source='scene_illus_plan',
        trigger_type='manual',
        model=text_model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cost_usd=round((in_tok * 0.0000003) + (out_tok * 0.0000025), 6),
        status='ok',
        detail=f"Plan {scene_count} scenes: {str(book_item.title or '')[:60]}",
        also_record_daily=True,
    )

    parsed = json.loads(raw_json)
    visual_bible = re.sub(r'\s+', ' ', str(parsed.get('visual_bible') or '')).strip()[:900]
    cover_has_ref = bool(cover_jpeg and parsed.get('cover_has_visual_reference', True))
    cover_ref_note = re.sub(r'\s+', ' ', str(parsed.get('cover_reference_note') or '')).strip()[:280] if cover_jpeg else ''
    raw_scenes = parsed.get('scenes') if isinstance(parsed.get('scenes'), list) else []
    if not raw_scenes:
        raise RuntimeError('Gemini did not return any scenes to illustrate.')

    sp_by_idx = {int(sp['spine_index']): sp for sp in spine_items}
    tot_chars = max(1, int(epub_align.get('total_moon_chars') or 1))
    anchored: List[Dict[str, Any]] = []
    for raw_s in raw_scenes[:scene_count]:
        if not isinstance(raw_s, dict):
            continue
        req_sp = int(raw_s.get('spine_index') or 0)
        sp_obj = sp_by_idx.get(req_sp) or content_spines[min(len(anchored), len(content_spines) - 1)]
        hint_pct = (float(sp_obj.get('start_pct') or 0.0) + float(sp_obj.get('end_pct') or 0.0)) / 2.0
        quote = str(raw_s.get('anchor_quote') or '').strip()
        hit = find_snippet_in_epub(epub_align, quote, hint_pct=hint_pct) if quote else None
        if hit:
            s_idx = int(hit['spine_index'])
            char_off = int(hit['char_offset'])
            b_pct = float(hit['true_book_pct'])
        else:
            s_idx = int(sp_obj['spine_index'])
            char_off = int(sp_obj.get('moon_len') or 0) // 2
            b_pct = round(max(0.0, min(100.0, ((int(sp_obj.get('moon_cum_start') or 0) + char_off) / tot_chars) * 100.0)), 2)

        anchored.append({
            'spine_index': s_idx,
            'char_offset': char_off,
            'book_pct': round(b_pct, 2),
            'caption': re.sub(r'\s+', ' ', str(raw_s.get('caption') or 'Scene Illustration')).strip()[:120],
            'anchor_quote': re.sub(r'\s+', ' ', quote).strip()[:220],
            'image_prompt': re.sub(r'\s+', ' ', str(raw_s.get('image_prompt') or raw_s.get('caption') or '')).strip()[:900],
        })

    anchored.sort(key=lambda x: (int(x['spine_index']), int(x['char_offset'])))
    final_scenes: List[Dict[str, Any]] = []
    for i, sc in enumerate(anchored, 1):
        sc['id'] = f"scene_{i:02d}"
        sc['order'] = i
        sc['image_file'] = f"scene_{i:02d}.jpg"
        final_scenes.append(sc)
    return visual_bible, final_scenes, cover_has_ref, cover_ref_note


def _generate_scene_image_jpeg(
    book_title: str,
    visual_bible: str,
    scene: Dict[str, Any],
    style_def: Dict[str, str],
    custom_prompt: str = '',
    cover_jpeg: Optional[bytes] = None,
) -> Optional[bytes]:
    import requests
    from PIL import Image
    from .opds import is_ai_suspended_now, record_ai_usage_event

    if is_ai_suspended_now(is_manual=True):
        return None
    gemini_key, _ = _get_gemini_key_and_text_model()
    if not gemini_key:
        return None

    desc = (custom_prompt or scene.get('image_prompt') or scene.get('caption') or '').strip()
    cover_b64 = base64.b64encode(cover_jpeg).decode('ascii') if cover_jpeg else ''
    cover_ref_line = (
        "Reference Image Hint: The attached image is the book's cover. Use ONLY the visual appearance of any recurring protagonist, companion animal, attire, or world aesthetic shown on the cover when they appear in this scene — DO NOT reproduce any cover title text, author name, typography, badges, or copy the cover's layout; paint an entirely original scene with NO text anywhere."
        if cover_b64 else ""
    )
    prompts_to_try = [
        "\n".join(filter(None, [
            "Create a full-bleed vertical book scene illustration filling 100% of the 3:4 canvas edge-to-edge (NO text, NO letters, NO captions, NO watermarks, NO borders, NO book mockups).",
            cover_ref_line,
            f"Art Style: {style_def['prompt_suffix']}.",
            f"Consistent Visual & Character Bible: {visual_bible}" if visual_bible else "",
            f"Scene to depict: {desc}",
        ])),
        "\n".join(filter(None, [
            "Create a serene, full-bleed atmospheric 3:4 bookplate illustration focusing on the setting, architecture, natural lighting, and distant silhouettes (NO graphic violence, NO explicit elements, NO text, NO borders).",
            f"Art Style: {style_def['prompt_suffix']}.",
            f"Setting & mood inspired by: {scene.get('caption') or ''} — {desc[:260]}",
        ])),
    ]

    for p_idx, full_prompt in enumerate(prompts_to_try):
        req_parts: List[Dict[str, Any]] = []
        if p_idx == 0 and cover_b64:
            req_parts.append({'inlineData': {'mimeType': 'image/jpeg', 'data': cover_b64}})
        req_parts.append({'text': full_prompt})
        for img_model in ('gemini-3.1-flash-lite-image', 'gemini-3.1-flash-image', 'gemini-2.5-flash-image'):
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{img_model}:generateContent?key={gemini_key}"
                resp = requests.post(
                    url,
                    json={
                        'contents': [{'parts': req_parts}],
                        'generationConfig': {
                            'responseModalities': ['IMAGE', 'TEXT'],
                            'imageConfig': {'aspectRatio': '3:4'},
                        },
                    },
                    timeout=34.0,
                )
                if resp.status_code != 200:
                    continue
                parts = ((resp.json().get('candidates') or [{}])[0].get('content') or {}).get('parts') or []
                for p in parts:
                    inline = p.get('inlineData') or p.get('inline_data')
                    if inline and inline.get('data'):
                        raw_bytes = base64.b64decode(inline['data'])
                        im = Image.open(io.BytesIO(raw_bytes)).convert('RGB')
                        im.thumbnail((768, 1024), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        im.save(buf, format='JPEG', quality=88, optimize=True)
                        jpeg_bytes = buf.getvalue()
                        record_ai_usage_event(
                            source='scene_illustration',
                            trigger_type='manual',
                            model=img_model,
                            input_tokens=max(len(full_prompt) // 3, 250),
                            output_tokens=1290,
                            cost_usd=0.039,
                            status='ok',
                            detail=f"{book_title[:50]} {scene.get('id')}{' (soft retry)' if p_idx else ''}",
                            also_record_daily=True,
                        )
                        return jpeg_bytes
            except Exception:
                continue
    return None


def _inject_figures_into_xhtml(raw_html: str, insertions: List[Tuple[int, str]]) -> str:
    """
    Inject `<figure class="mylib-scene-illus">...</figure>` right after the `</p>` tag closest to each
    scene's plain-text `char_offset`, keeping the surrounding XHTML well-formed.
    """
    if not insertions:
        return raw_html

    # Walk tags to map each `</p>` closing tag's end index -> cumulative plain-text length
    p_positions: List[Tuple[int, int]] = []
    plain_len = 0
    for m in re.finditer(r'(<[^>]+>|[^<]+)', raw_html):
        tok = m.group(0)
        if tok.startswith('<'):
            if re.match(r'^</p\s*>$', tok, flags=re.I):
                p_positions.append((m.end(), plain_len))
        else:
            plain_len += len(tok)

    edits: List[Tuple[int, str]] = []
    body_close = re.search(r'</body\s*>', raw_html, flags=re.I)
    fallback_pos = body_close.start() if body_close else len(raw_html)

    for target_off, fig_html in insertions:
        ins_pos = fallback_pos
        if p_positions:
            best_p = min(p_positions, key=lambda pair: abs(pair[1] - target_off))
            ins_pos = best_p[0]
        edits.append((ins_pos, fig_html))

    # Apply edits from back to front so offsets never shift
    edits.sort(key=lambda x: x[0], reverse=True)
    out = raw_html
    for pos, snippet in edits:
        out = out[:pos] + '\n' + snippet + '\n' + out[pos:]
    return out


def build_reversible_illustrated_epub(
    book_item_id: str,
    orig_epub_path: Path,
    book_title: str,
    epub_align: Dict[str, Any],
    scenes: List[Dict[str, Any]],
) -> Optional[Path]:
    """
    Create a brand-new derived `[Illustrated].epub` inside the sidecar directory by reading
    `orig_epub_path` strictly read-only (`'r'`). Original EPUB is NEVER modified.
    """
    if not orig_epub_path or not orig_epub_path.exists():
        return None
    out_dir = get_book_illus_dir(book_item_id, create=True)
    ready_scenes = [
        sc for sc in scenes
        if sc.get('image_file') and (out_dir / str(sc['image_file'])).exists()
    ]
    if not ready_scenes:
        return None

    sp_href_by_idx = {int(sp['spine_index']): str(sp['href']) for sp in (epub_align.get('spine_items') or [])}
    scenes_by_href: Dict[str, List[Dict[str, Any]]] = {}
    for sc in ready_scenes:
        href = sp_href_by_idx.get(int(sc.get('spine_index', -1)))
        if href:
            scenes_by_href.setdefault(href, []).append(sc)
    if not scenes_by_href:
        return None

    dest_epub = out_dir / 'illustrated.epub'
    tmp_epub = out_dir / 'illustrated.epub.tmp'

    with zipfile.ZipFile(orig_epub_path, 'r') as z_in:
        in_names = z_in.namelist()
        opf_name = next((n for n in in_names if n.lower().endswith('.opf')), '')
        opf_dir = posixpath.dirname(opf_name) if opf_name else ''

        manifest_items_xml: List[str] = []
        image_zip_entries: List[Tuple[str, bytes]] = []
        scene_zip_path_by_id: Dict[str, str] = {}
        for sc in ready_scenes:
            sc_id = str(sc['id'])
            img_rel_to_opf = f"Images/mylib_{sc_id}.jpg"
            img_zip_path = posixpath.join(opf_dir, img_rel_to_opf) if opf_dir else img_rel_to_opf
            scene_zip_path_by_id[sc_id] = img_zip_path
            manifest_items_xml.append(
                f'    <item id="mylib_{sc_id}" href="{img_rel_to_opf}" media-type="image/jpeg"/>'
            )
            image_zip_entries.append((img_zip_path, (out_dir / str(sc['image_file'])).read_bytes()))

        with zipfile.ZipFile(tmp_epub, 'w') as z_out:
            # 1. EPUB spec requires `mimetype` first and uncompressed
            if 'mimetype' in in_names:
                z_out.writestr('mimetype', z_in.read('mimetype'), compress_type=zipfile.ZIP_STORED)
            else:
                z_out.writestr('mimetype', b'application/epub+zip', compress_type=zipfile.ZIP_STORED)

            written_names = {'mimetype'}
            for name in in_names:
                if name == 'mimetype' or name in written_names:
                    continue
                raw_data = z_in.read(name)

                if name == opf_name and manifest_items_xml:
                    opf_txt = raw_data.decode('utf-8', errors='replace')
                    if '</manifest>' in opf_txt:
                        inject_block = '\n'.join(manifest_items_xml) + '\n  </manifest>'
                        opf_txt = opf_txt.replace('</manifest>', inject_block, 1)
                        raw_data = opf_txt.encode('utf-8')
                elif name in scenes_by_href:
                    html_txt = raw_data.decode('utf-8', errors='replace')
                    ch_dir = posixpath.dirname(name)
                    insertions: List[Tuple[int, str]] = []
                    for sc in scenes_by_href[name]:
                        sc_id = str(sc['id'])
                        img_zp = scene_zip_path_by_id[sc_id]
                        rel_src = posixpath.relpath(img_zp, ch_dir or '.')
                        safe_cap = _html.escape(str(sc.get('caption') or ''), quote=True)
                        fig_html = (
                            '<figure class="mylib-scene-illus" style="text-align:center;margin:1.25em auto;page-break-inside:avoid;">'
                            f'<img src="{rel_src}" alt="" style="max-width:100%;height:auto;border-radius:6px;"/>'
                            f'<figcaption style="font-size:0.82em;font-style:italic;opacity:0.78;margin-top:0.35em;">{safe_cap}</figcaption>'
                            '</figure>'
                        )
                        insertions.append((int(sc.get('char_offset') or 0), fig_html))
                    html_txt = _inject_figures_into_xhtml(html_txt, insertions)
                    raw_data = html_txt.encode('utf-8')

                z_out.writestr(name, raw_data, compress_type=zipfile.ZIP_DEFLATED)
                written_names.add(name)

            for zp, zbytes in image_zip_entries:
                if zp not in written_names:
                    z_out.writestr(zp, zbytes, compress_type=zipfile.ZIP_DEFLATED)
                    written_names.add(zp)

    tmp_epub.replace(dest_epub)
    return dest_epub


def _is_job_cancelled(book_item_id: str) -> bool:
    with _ILLUSTRATIONS_LOCK:
        entry = _ACTIVE_JOBS.get(book_item_id)
        return bool(entry and entry.get('cancel'))


def _run_illustration_worker(
    book_item_id: str,
    scene_count: int,
    style_key: str,
    use_cover_hint: bool = True,
) -> None:
    close_old_connections()
    from .bookmark_sync import _build_epub_alignment

    style_def = _STYLE_BY_KEY.get(style_key) or ILLUSTRATION_STYLES[0]
    is_tech_qr = style_def['key'] == 'tech_quickref'
    try:
        book_item, _, epub_phys, _ = _resolve_target_book_item(book_item_id)
        if not book_item or not epub_phys:
            raise RuntimeError('No readable EPUB file found for this book.')

        cover_jpeg: Optional[bytes] = (
            _extract_book_cover_jpeg_bytes(book_item)
            if (use_cover_hint and not is_tech_qr)
            else None
        )

        doc: Dict[str, Any] = {
            'status': 'planning',
            'style_key': style_def['key'],
            'scene_count_requested': scene_count,
            'use_cover_hint': bool(use_cover_hint),
            'cover_has_visual_reference': False,
            'cover_reference_note': '',
            'progress_done': 0,
            'progress_total': scene_count,
            'progress_message': (
                'Analyzing chapters & extracting Technical Quick-Reference cards…'
                if is_tech_qr
                else (
                    'Inspecting book cover & chapters to build Visual Bible…'
                    if cover_jpeg
                    else 'Reading chapters & creating Visual Bible…'
                )
            ),
            'error': '',
            'visual_bible': '',
            'scenes': [],
            'illustrated_epub_name': _safe_epub_filename(book_item.title),
            'quickref_pdf_name': _safe_quickref_pdf_filename(book_item.title),
            'updated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'updated_epoch': int(time.time()),
        }
        _save_scenes_doc(book_item_id, doc)

        epub_align = _build_epub_alignment(epub_phys)
        if not epub_align:
            raise RuntimeError('Could not parse EPUB structure.')

        cover_has_ref = False
        cover_ref_note = ''
        if is_tech_qr:
            visual_bible, scenes = _plan_technical_quickref_with_gemini(book_item, epub_align, scene_count)
        else:
            # Remove stale quick_reference.pdf if user switched a book from tech_quickref to an art style
            stale_pdf = get_book_illus_dir(book_item_id, create=False) / 'quick_reference.pdf'
            if stale_pdf.exists():
                stale_pdf.unlink(missing_ok=True)
            visual_bible, scenes, cover_has_ref, cover_ref_note = _plan_book_scenes_with_gemini(
                book_item,
                epub_align,
                scene_count,
                style_def,
                cover_jpeg=cover_jpeg,
            )

        if _is_job_cancelled(book_item_id):
            doc['status'] = 'cancelled'
            doc['progress_message'] = 'Cancelled.'
            _save_scenes_doc(book_item_id, doc)
            return

        out_dir = get_book_illus_dir(book_item_id, create=True)
        doc['status'] = 'generating'
        doc['visual_bible'] = visual_bible
        doc['cover_has_visual_reference'] = bool(cover_has_ref)
        doc['cover_reference_note'] = cover_ref_note
        doc['scenes'] = scenes
        doc['progress_total'] = len(scenes)
        doc['progress_message'] = (
            f'Extracted {len(scenes)} reference cards. Rendering vector diagrams & cheat sheets…'
            if is_tech_qr
            else f'Planned {len(scenes)} scenes. Painting illustration 1/{len(scenes)}…'
        )
        doc['updated_epoch'] = int(time.time())
        _save_scenes_doc(book_item_id, doc)

        done_cnt = 0
        card_pdf_pages: List[bytes] = []
        for i, sc in enumerate(scenes, 1):
            if _is_job_cancelled(book_item_id):
                doc['status'] = 'cancelled'
                doc['progress_message'] = f'Cancelled after {done_cnt}/{len(scenes)} items.'
                _save_scenes_doc(book_item_id, doc)
                return
            doc['progress_message'] = (
                f'Rendering card {i}/{len(scenes)}: {sc.get("caption", "")[:60]}…'
                if is_tech_qr
                else f'Painting scene {i}/{len(scenes)}: {sc.get("caption", "")[:60]}…'
            )
            _save_scenes_doc(book_item_id, doc)

            if is_tech_qr:
                pdf_page_b, img_bytes = _render_technical_card_pdf_and_jpeg(
                    book_title=str(book_item.title or 'Book'),
                    card=sc,
                    total_cards=len(scenes),
                )
                card_pdf_pages.append(pdf_page_b)
            else:
                img_bytes = _generate_scene_image_jpeg(
                    book_title=str(book_item.title or ''),
                    visual_bible=visual_bible,
                    scene=sc,
                    style_def=style_def,
                    cover_jpeg=(cover_jpeg if cover_has_ref else None),
                )
            if img_bytes:
                img_p = out_dir / str(sc['image_file'])
                tmp_img = img_p.with_suffix('.jpg.tmp')
                tmp_img.write_bytes(img_bytes)
                tmp_img.replace(img_p)
                sc['regen_v'] = int(time.time())
                done_cnt += 1
            doc['progress_done'] = done_cnt
            doc['updated_epoch'] = int(time.time())
            _save_scenes_doc(book_item_id, doc)

        if done_cnt == 0:
            raise RuntimeError('No scene illustrations could be generated (check AI quota or safety filters).')

        if is_tech_qr:
            doc['progress_message'] = 'Compiling searchable Quick-Reference PDF & reversible [Illustrated].epub…'
            _save_scenes_doc(book_item_id, doc)
            build_quick_reference_pdf(
                book_item_id=book_item_id,
                book_title=str(book_item.title or 'Book'),
                book_authors=str(book_item.authors or ''),
                visual_bible=visual_bible,
                cards=scenes,
                card_pdf_pages=card_pdf_pages,
            )
        else:
            doc['progress_message'] = 'Building reversible [Illustrated].epub copy…'
            _save_scenes_doc(book_item_id, doc)

        build_reversible_illustrated_epub(book_item_id, epub_phys, str(book_item.title or 'Book'), epub_align, scenes)

        doc['status'] = 'completed'
        doc['progress_done'] = done_cnt
        doc['progress_message'] = (
            f'Done! Built {done_cnt} Quick-Reference cards + Quick-Reference PDF + reversible [Illustrated].epub.'
            if is_tech_qr
            else f'Done! Generated {done_cnt}/{len(scenes)} scenes + reversible Illustrated EPUB.'
        )
        doc['updated_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        doc['updated_epoch'] = int(time.time())
        _save_scenes_doc(book_item_id, doc)
    except Exception as exc:
        err_doc = _load_scenes_doc(book_item_id)
        err_doc['status'] = 'failed'
        err_doc['error'] = str(exc)[:600]
        err_doc['progress_message'] = f'Failed: {str(exc)[:180]}'
        err_doc['updated_epoch'] = int(time.time())
        _save_scenes_doc(book_item_id, err_doc)
    finally:
        with _ILLUSTRATIONS_LOCK:
            _ACTIVE_JOBS.pop(book_item_id, None)
        close_old_connections()


def start_illustration_job(
    item_id: str,
    scene_count: int = 10,
    style_key: str = 'painterly',
    use_cover_hint: bool = True,
) -> Dict[str, Any]:
    from .app_options import is_feature_enabled
    from .opds import is_ai_suspended_now

    if not is_feature_enabled('scene_illustrations_enabled', True):
        return {'ok': False, 'error': 'AI Scene Illustrations are disabled in Options.'}
    if is_ai_suspended_now(is_manual=True):
        return {'ok': False, 'error': 'Gemini AI is currently suspended in AI Usage settings.'}

    book_item, _, epub_phys, _ = _resolve_target_book_item(item_id)
    if not book_item:
        return {'ok': False, 'error': 'Book not found.'}
    if not epub_phys:
        return {'ok': False, 'error': 'This book does not have a readable EPUB file yet.'}

    bid = str(book_item.id)
    clean_count = max(4, min(24, int(scene_count or 10)))
    clean_style = style_key if style_key in _STYLE_BY_KEY else 'painterly'

    with _ILLUSTRATIONS_LOCK:
        existing = _ACTIVE_JOBS.get(bid)
        if existing and existing.get('running'):
            return _build_status_payload(book_item, True, _load_scenes_doc(bid))
        t = threading.Thread(
            target=_run_illustration_worker,
            args=(bid, clean_count, clean_style, bool(use_cover_hint)),
            name=f'illus-{bid[:8]}',
            daemon=True,
        )
        _ACTIVE_JOBS[bid] = {'thread': t, 'running': True, 'cancel': False}
        t.start()

    time.sleep(0.08)
    return _build_status_payload(book_item, True, _load_scenes_doc(bid))


def cancel_illustration_job(item_id: str) -> Dict[str, Any]:
    book_item, _, epub_phys, _ = _resolve_target_book_item(item_id)
    if not book_item:
        return {'ok': False, 'error': 'Book not found.'}
    bid = str(book_item.id)
    with _ILLUSTRATIONS_LOCK:
        entry = _ACTIVE_JOBS.get(bid)
        if entry:
            entry['cancel'] = True
    doc = _load_scenes_doc(bid)
    if doc and doc.get('status') in ('planning', 'generating'):
        doc['progress_message'] = 'Cancelling after current scene…'
        _save_scenes_doc(bid, doc)
    return _build_status_payload(book_item, epub_phys is not None, doc)


def _refine_fiction_prompt_with_correction(
    book_item: Any,
    epub_align: Optional[Dict[str, Any]],
    visual_bible: str,
    target_scene: Dict[str, Any],
    user_direction: str,
) -> Tuple[str, str]:
    """
    Use Gemini text + the actual surrounding EPUB passage around `target_scene` to turn a user's
    natural-language correction (e.g. "It is still Harold visiting Earl in the hospital, not his daughter")
    into a concrete, character-accurate `image_prompt` (and refined `caption` if needed).
    """
    from google import genai
    from google.genai import types
    from .opds import record_ai_usage_event

    cur_prompt = str(target_scene.get('image_prompt') or '').strip()
    cur_caption = str(target_scene.get('caption') or '').strip()
    direction = str(user_direction or '').strip()
    if not direction:
        return cur_prompt, cur_caption

    gemini_key, text_model = _get_gemini_key_and_text_model()
    if not gemini_key:
        merged = f"{cur_prompt}. IMPORTANT CORRECTION: {direction}" if cur_prompt else direction
        return merged[:900], cur_caption

    passage_context = ''
    if epub_align:
        try:
            s_idx = int(target_scene.get('spine_index') or 0)
            c_off = int(target_scene.get('char_offset') or 0)
            sp = next((x for x in (epub_align.get('spine_items') or []) if int(x.get('spine_index', -1)) == s_idx), None)
            if sp:
                full_t = str(sp.get('moon_text') or '')
                opening = re.sub(r'\s+', ' ', full_t[:360]).strip()
                lo = max(0, c_off - 650)
                hi = min(len(full_t), c_off + 650)
                around = re.sub(r'\s+', ' ', full_t[lo:hi]).strip()
                passage_context = f"Chapter Opening: {opening}\n...\nScene Passage: {around}"
        except Exception:
            passage_context = ''

    try:
        prompt = (
            f"You are fixing an inaccurate book scene illustration for \"{book_item.title}\" by {book_item.authors or 'Unknown'}.\n"
            f"Visual & Character Bible: {visual_bible}\n"
            + (f"Surrounding Book Text:\n{passage_context}\n" if passage_context else "")
            + f"Previous Caption: {cur_caption}\n"
            f"Previous Image Prompt: {cur_prompt}\n"
            f"USER CORRECTION / DIRECTION (HIGHEST PRIORITY): {direction}\n\n"
            "Rewrite `image_prompt` (vivid concrete visual description, NO text/letters/speech bubbles, NO generic words like 'a visitor' — explicitly state each physically present person's gender, age, build, hair, and clothing matching the Visual Bible and strictly obeying the user's correction; exclude anyone who is NOT physically in the room). "
            "Also update `caption` (4-8 words) ONLY if the previous caption was inaccurate, otherwise keep it.\n"
            "Return STRICT JSON with keys `image_prompt` and `caption`."
        )
        client = genai.Client(api_key=gemini_key)
        resp = client.models.generate_content(
            model=text_model,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type='application/json', temperature=0.3),
        )
        parsed = json.loads(str(getattr(resp, 'text', '') or '{}'))
        new_p = re.sub(r'\s+', ' ', str(parsed.get('image_prompt') or '')).strip()[:900]
        new_c = re.sub(r'\s+', ' ', str(parsed.get('caption') or cur_caption)).strip()[:120]
        usage = getattr(resp, 'usage_metadata', None)
        in_tok = int(getattr(usage, 'prompt_token_count', 0) or 0)
        out_tok = int(getattr(usage, 'candidates_token_count', 0) or 0)
        record_ai_usage_event(
            source='scene_illus_refine',
            trigger_type='manual',
            model=text_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=round((in_tok * 0.0000003) + (out_tok * 0.0000025), 6),
            status='ok',
            detail=f"Refine {target_scene.get('id')}: {str(book_item.title or '')[:45]}",
            also_record_daily=True,
        )
        if new_p:
            return new_p, (new_c or cur_caption)
    except Exception:
        pass

    merged = f"{direction}. ({cur_prompt})" if cur_prompt else direction
    return merged[:900], cur_caption


def regenerate_single_scene(
    item_id: str,
    scene_id: str,
    custom_prompt: str = '',
    use_cover_hint: Optional[bool] = None,
    new_caption: str = '',
    raw_prompt_override: bool = False,
) -> Dict[str, Any]:
    from .app_options import is_feature_enabled
    from .bookmark_sync import _build_epub_alignment
    from .opds import is_ai_suspended_now

    if not is_feature_enabled('scene_illustrations_enabled', True):
        return {'ok': False, 'error': 'AI Scene Illustrations are disabled in Options.'}
    if is_ai_suspended_now(is_manual=True):
        return {'ok': False, 'error': 'Gemini AI is currently suspended.'}

    book_item, _, epub_phys, _ = _resolve_target_book_item(item_id)
    if not book_item or not epub_phys:
        return {'ok': False, 'error': 'Book or EPUB not found.'}

    bid = str(book_item.id)
    doc = _load_scenes_doc(bid)
    scenes = doc.get('scenes') or []
    target = next((s for s in scenes if str(s.get('id')) == str(scene_id)), None)
    if not target:
        return {'ok': False, 'error': f'Scene {scene_id} not found.'}

    epub_align = _build_epub_alignment(epub_phys)
    style_def = _STYLE_BY_KEY.get(str(doc.get('style_key') or 'painterly')) or ILLUSTRATION_STYLES[0]
    is_tech_qr = style_def['key'] == 'tech_quickref'
    want_cover = bool(doc.get('use_cover_hint', True)) if use_cover_hint is None else bool(use_cover_hint)

    clean_new_cap = re.sub(r'\s+', ' ', str(new_caption or '')).strip()[:120]
    if clean_new_cap:
        target['caption'] = clean_new_cap

    effective_prompt = ''
    if is_tech_qr:
        _, img_bytes = _regenerate_technical_card_with_gemini(
            book_item=book_item,
            visual_bible=str(doc.get('visual_bible') or ''),
            card=target,
            total_cards=len(scenes),
            custom_prompt=custom_prompt,
        )
    else:
        if custom_prompt.strip():
            if raw_prompt_override:
                effective_prompt = re.sub(r'\s+', ' ', custom_prompt).strip()[:900]
            else:
                effective_prompt, refined_cap = _refine_fiction_prompt_with_correction(
                    book_item=book_item,
                    epub_align=epub_align,
                    visual_bible=str(doc.get('visual_bible') or ''),
                    target_scene=target,
                    user_direction=custom_prompt,
                )
                if not clean_new_cap and refined_cap:
                    target['caption'] = refined_cap
            target['last_correction'] = custom_prompt.strip()[:400]
        cov_jpeg = (
            _extract_book_cover_jpeg_bytes(book_item)
            if (want_cover and bool(doc.get('cover_has_visual_reference', True)))
            else None
        )
        img_bytes = _generate_scene_image_jpeg(
            book_title=str(book_item.title or ''),
            visual_bible=str(doc.get('visual_bible') or ''),
            scene=target,
            style_def=style_def,
            custom_prompt=effective_prompt,
            cover_jpeg=cov_jpeg,
        )
    if not img_bytes:
        return {'ok': False, 'error': 'Could not regenerate scene image.'}

    out_dir = get_book_illus_dir(bid, create=True)
    img_p = out_dir / str(target['image_file'])
    tmp_p = img_p.with_suffix('.jpg.tmp')
    tmp_p.write_bytes(img_bytes)
    tmp_p.replace(img_p)
    if effective_prompt and not is_tech_qr:
        target['image_prompt'] = effective_prompt[:900]
    target['regen_v'] = int(time.time())
    doc['updated_epoch'] = int(time.time())
    doc['progress_message'] = f'Updated Scene #{target.get("order")}: {target.get("caption", "")}'
    _save_scenes_doc(bid, doc)

    if is_tech_qr:
        build_quick_reference_pdf(
            book_item_id=bid,
            book_title=str(book_item.title or 'Book'),
            book_authors=str(book_item.authors or ''),
            visual_bible=str(doc.get('visual_bible') or ''),
            cards=scenes,
        )
    if epub_align:
        build_reversible_illustrated_epub(bid, epub_phys, str(book_item.title or 'Book'), epub_align, scenes)
    return _build_status_payload(book_item, True, doc)


def delete_single_scene(item_id: str, scene_id: str) -> Dict[str, Any]:
    """
    Remove a single inaccurate or unwanted scene illustration, renumber remaining scenes cleanly,
    and rebuild `[Illustrated].epub` (and `quick_reference.pdf` if technical) so both EPUB and
    Audiobook playback immediately drop the removed scene.
    """
    from .bookmark_sync import _build_epub_alignment

    book_item, _, epub_phys, _ = _resolve_target_book_item(item_id)
    if not book_item:
        return {'ok': False, 'error': 'Book not found.'}

    bid = str(book_item.id)
    doc = _load_scenes_doc(bid)
    scenes = list(doc.get('scenes') or [])
    target = next((s for s in scenes if str(s.get('id')) == str(scene_id)), None)
    if not target:
        return {'ok': False, 'error': f'Scene {scene_id} not found.'}

    out_dir = get_book_illus_dir(bid, create=False)
    img_file = str(target.get('image_file') or '')
    if img_file and (out_dir / img_file).exists():
        try:
            (out_dir / img_file).unlink(missing_ok=True)
        except Exception:
            pass

    remaining = [s for s in scenes if str(s.get('id')) != str(scene_id)]
    for idx_s, sc in enumerate(remaining, 1):
        sc['order'] = idx_s

    doc['scenes'] = remaining
    doc['progress_done'] = len(remaining)
    doc['progress_total'] = len(remaining)
    doc['updated_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    doc['updated_epoch'] = int(time.time())

    is_tech_qr = str(doc.get('style_key') or '') == 'tech_quickref'
    if not remaining:
        for fn in ('illustrated.epub', 'quick_reference.pdf'):
            fp = out_dir / fn
            if fp.exists():
                fp.unlink(missing_ok=True)
        doc['status'] = 'idle'
        doc['progress_message'] = 'All scenes removed. Original EPUB was never modified.'
        _save_scenes_doc(bid, doc)
    else:
        doc['progress_message'] = f'Removed scene ({len(remaining)} remaining) and rebuilt [Illustrated].epub.'
        _save_scenes_doc(bid, doc)
        if is_tech_qr:
            build_quick_reference_pdf(
                book_item_id=bid,
                book_title=str(book_item.title or 'Book'),
                book_authors=str(book_item.authors or ''),
                visual_bible=str(doc.get('visual_bible') or ''),
                cards=remaining,
            )
        if epub_phys and epub_phys.exists():
            epub_align = _build_epub_alignment(epub_phys)
            if epub_align:
                build_reversible_illustrated_epub(bid, epub_phys, str(book_item.title or 'Book'), epub_align, remaining)

    _ILLUS_INDEX_CACHE['expires_at'] = 0.0
    _ILLUS_ALL_IDS_CACHE.clear()
    payload = _build_status_payload(book_item, epub_phys is not None, doc)
    payload['message'] = doc['progress_message']
    return payload


def delete_book_illustrations(item_id: str) -> Dict[str, Any]:
    book_item, _, epub_phys, _ = _resolve_target_book_item(item_id)
    if not book_item:
        return {'ok': False, 'error': 'Book not found.'}
    bid = str(book_item.id)
    with _ILLUSTRATIONS_LOCK:
        entry = _ACTIVE_JOBS.get(bid)
        if entry:
            entry['cancel'] = True
    d = get_book_illus_dir(bid, create=False)
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    _ILLUS_INDEX_CACHE['expires_at'] = 0.0
    _ILLUS_ALL_IDS_CACHE.clear()
    payload = _build_status_payload(book_item, epub_phys is not None, {})
    payload['message'] = 'Removed illustrations & derived EPUB. Original EPUB was never modified.'
    return payload


def get_audio_scene_timeline(
    audio_item: Any,
    chapters: List[Dict[str, Any]],
    total_dur: float,
) -> List[Dict[str, Any]]:
    """
    Return playback-synchronized scene illustration timestamps for `audio_item`, mapped via
    `bookmark_sync._map_ebook_to_audio_position()` (using Read-to-Me `sync_anchors.json` when present).
    """
    from .app_options import is_feature_enabled
    from .bookmark_sync import (
        _build_epub_alignment,
        _get_best_epub_file_for_book,
        _get_item_primary_audio_path,
        _get_read_to_me_info,
        _map_ebook_to_audio_position,
        _resolve_pair_and_saved_link,
    )

    if not audio_item or not chapters or not is_feature_enabled('scene_illustrations_enabled', True):
        return []
    illus_idx = get_illustrated_books_index()
    if not illus_idx:
        return []
    src_bid, _ = find_illustrated_book_id_for_item(audio_item, illus_idx)
    if src_bid:
        from .opds import resolve_catalog_item_by_id_or_fallback
        book_item = resolve_catalog_item_by_id_or_fallback(src_bid)
        _, _, saved_link, _ = _resolve_pair_and_saved_link(str(audio_item.id), auto_persist=False)
    else:
        _, book_item, saved_link, _ = _resolve_pair_and_saved_link(str(audio_item.id), auto_persist=False)
    if not book_item:
        return []
    bid = str(book_item.id)
    doc = _load_scenes_doc(bid)
    raw_scenes = doc.get('scenes') or []
    if not raw_scenes:
        return []

    out_dir = get_book_illus_dir(bid, create=False)
    ab_fp = _get_item_primary_audio_path(audio_item)
    rtm_info = _get_read_to_me_info(ab_fp)
    pref_fid = str((saved_link or {}).get('epub_file_id') or '')
    pref_fn = str((saved_link or {}).get('epub_file_name') or rtm_info.get('source_file_name') or '')
    ep_phys, _ = _get_best_epub_file_for_book(book_item, preferred_file_name=pref_fn, preferred_file_id=pref_fid)
    epub_align = _build_epub_alignment(ep_phys) if ep_phys else None
    ts_ver = int(doc.get('updated_epoch') or 1)

    timeline: List[Dict[str, Any]] = []
    for sc in raw_scenes:
        img_file = str(sc.get('image_file') or '')
        if not img_file or not (out_dir / img_file).exists():
            continue
        b_pct = float(sc.get('book_pct') or 0.0)
        synth_po = {
            'parsed': {
                'chapter': int(sc.get('spine_index') or 0),
                'offset': int(sc.get('char_offset') or 0),
                'pct': b_pct,
                'has_chapter_pos': True,
            }
        }
        mapped = _map_ebook_to_audio_position(
            best_po=synth_po,
            target_pct=b_pct,
            epub_align=epub_align,
            chapters=chapters,
            total_dur=float(total_dur or 0.0),
            rtm_info=rtm_info,
        )
        if not mapped.get('ok'):
            continue
        timeline.append({
            'id': str(sc.get('id') or ''),
            'order': int(sc.get('order') or len(timeline) + 1),
            'caption': str(sc.get('caption') or ''),
            'chapter_index': int(mapped.get('chapter_index') or 0),
            'position_sec': round(float(mapped.get('position_sec') or 0.0), 2),
            'total_elapsed_sec': round(float(mapped.get('total_elapsed_sec') or 0.0), 2),
            'book_pct': round(b_pct, 2),
            'image_url': f"/mylibrary/api/illustrations/image/{bid}/{img_file}/?v={int(sc.get('regen_v') or ts_ver)}",
        })

    timeline.sort(key=lambda x: (x['chapter_index'], x['position_sec'], x['order']))
    return timeline
