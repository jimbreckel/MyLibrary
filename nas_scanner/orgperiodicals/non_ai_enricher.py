"""
100% Local / Zero-AI Periodical Enricher for MyLibrary Scanner (`$0.00` Gemini cost).

During the scanner's `#3 Magazines (/periodicals)` and `#4 Adult (/xAdult)` passes,
inspects bounded batches of cataloged periodicals that have not yet been checked locally:
  1. Backfills missing Page-1 Cover Artwork (`.pdf` via PyMuPDF, `.epub` OPF/images,
     `.cbz` first image, `.mobi`/`.azw`/`.azw3` PalmDB cover).
  2. Resolves deterministic Series Title, Publication Year, and Category (`magazines.json`,
     folder hierarchy `/periodicals/<Series>/<Year>/`, filename parser, and internal PDF/EPUB
     metadata — strictly `gemini_key=None`, zero AI calls).
  3. Extracts deterministic Table of Contents (`catalog_periodical_toc` + searchable synopsis)
     whenever the PDF/EPUB contains embedded outline bookmarks (`doc.get_toc()`), EPUB NCX/Nav
     TOC links, or clean dotted-leader / page-numbered front-matter TOC entries.
  4. Records every inspected `catalog_item_id` in `periodical_non_ai_checked` so each issue
     is inspected once and never re-opened on subsequent 4-hour cycles.
"""

from __future__ import annotations

import base64
import datetime
import io
import os
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple


_TOC_SECTION_HEADERS = {
    'NOVELLA', 'NOVELLAS', 'NOVELETTE', 'NOVELETTES', 'SHORT STORY', 'SHORT STORIES',
    'FICTION', 'STORIES', 'POETRY', 'POEM', 'POEMS', 'REFLECTIONS', 'DEPARTMENTS',
    'FEATURES', 'ARTICLES', 'COLUMNS', 'REVIEWS', 'BOOK REVIEWS', 'EDITORIAL',
    'ON BOOKS', 'NEXT ISSUE', 'SCIENCE', 'FACT', 'SERIAL', 'REGULAR FEATURES',
    'COVER STORY', 'IN THIS ISSUE', ' REGULARS', 'SPECIAL FEATURES',
}

_SKIP_BOOKMARK_RE = re.compile(
    r'^(?:page\s*\d+|cover|front\s*cover|back\s*cover|title\s*page|copyright|table\s+of\s+contents|contents|advertisement|ads?|\d+|[ivxlcdm]+)$',
    re.IGNORECASE,
)

_SUBSEC_BOOKMARK_RE = re.compile(
    r'^(?:\d+(?:\.\d+)+\s+|(?:abstract|references|acknowledg(?:e)?ments|appendix)\b)',
    re.IGNORECASE,
)


def _make_cover_data_uri(raw_img_bytes: bytes) -> Optional[str]:
    if not raw_img_bytes:
        return None
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw_img_bytes)) as img:
            if img.mode in ('RGBA', 'P') or img.mode != 'RGB':
                img = img.convert('RGB')
            img.thumbnail((320, 480))
            buf = io.BytesIO()
            img.save(buf, format='JPEG', quality=78)
            b64 = base64.b64encode(buf.getvalue()).decode('ascii')
            return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return None


def _parse_front_text_toc_heuristics(front_text: str) -> List[Dict[str, str]]:
    """
    Deterministic regex TOC parser for text-layer magazine Contents pages
    (dotted leaders `<Page> <Title> . . . <Author>`, `<Title> . . . <Page>`, etc.).
    """
    if not front_text:
        return []
    entries: List[Dict[str, str]] = []
    seen_keys: set = set()
    cur_section = ''

    raw_lines = [ln.strip() for ln in front_text.splitlines()]
    merged_lines: List[str] = []
    i = 0
    while i < len(raw_lines):
        ln = raw_lines[i]
        if not ln or ln.startswith('--- PAGE '):
            i += 1
            continue
        up_ln = ln.upper().strip(' :')
        if up_ln in _TOC_SECTION_HEADERS:
            merged_lines.append(ln)
            i += 1
            continue
        if (
            i + 1 < len(raw_lines)
            and re.match(r'^\d{1,3}\s+[A-Z]', ln)
            and '. .' not in ln
            and '...' not in ln
            and ('. .' in raw_lines[i + 1] or '...' in raw_lines[i + 1])
            and not re.match(r'^\d{1,3}\s+', raw_lines[i + 1])
        ):
            merged_lines.append(f"{ln} {raw_lines[i + 1]}")
            i += 2
            continue
        merged_lines.append(ln)
        i += 1

    for ln in merged_lines:
        up = ln.upper().strip(' :•-')
        if up in _TOC_SECTION_HEADERS:
            cur_section = up.title()
            continue

        # Pattern 1: `<Page> <Title> . . . . . <Author>`
        m1 = re.match(
            r'^(\d{1,3})\s+(.{2,140}?)\s*(?:\.\s*){3,}\s*([A-Z][A-Za-z.\'\-\s,&]{2,70})$',
            ln,
        )
        if m1:
            pg, t_raw, a_raw = m1.group(1), m1.group(2).strip(' .•-'), m1.group(3).strip(' .')
            if len(t_raw) >= 3 and t_raw.lower() not in ('next issue', 'cover art'):
                dk = (t_raw.lower(), pg)
                if dk not in seen_keys:
                    seen_keys.add(dk)
                    entries.append({
                        'section': cur_section,
                        'title': t_raw[:300],
                        'authors': a_raw[:250],
                        'page': pg,
                        'summary': '',
                    })
                continue

        # Pattern 2: `<Title> . . . . . <Page>` (with optional `by <Author>`)
        m2 = re.match(
            r'^([A-Z0-9"\'“].{3,140}?)\s*(?:\.\s*){3,}\s*(\d{1,3})$',
            ln,
        )
        if m2:
            t_raw, pg = m2.group(1).strip(' .•-'), m2.group(2)
            a_raw = ''
            m_by = re.match(r'^(.{3,120}?)\s+(?:by|—|–)\s+([A-Z][A-Za-z.\'\-\s,&]{3,70})$', t_raw, flags=re.I)
            if m_by:
                t_raw = m_by.group(1).strip(' "“”\'')
                a_raw = m_by.group(2).strip()
            dk = (t_raw.lower(), pg)
            if len(t_raw) >= 3 and dk not in seen_keys:
                seen_keys.add(dk)
                entries.append({
                    'section': cur_section,
                    'title': t_raw[:300],
                    'authors': a_raw[:250],
                    'page': pg,
                    'summary': '',
                })

    return entries


def _format_toc_synopsis(
    series_title: str,
    issue_title: str,
    pub_year: Optional[int],
    toc_entries: List[Dict[str, str]],
) -> str:
    yr_s = f" ({pub_year})" if pub_year else ""
    header = f"{issue_title or series_title}{yr_s} — Table of Contents ({len(toc_entries)} papers/articles):"
    bullets: List[str] = []
    for ent in toc_entries[:45]:
        t = (ent.get('title') or '').strip()
        if not t:
            continue
        sec = (ent.get('section') or '').strip()
        auth = (ent.get('authors') or '').strip()
        pg = (ent.get('page') or '').strip()
        line = f"• {f'[{sec}] ' if sec else ''}{t}"
        if auth:
            line += f" — by {auth}"
        if pg:
            line += f" (p. {pg})" if not pg.lower().startswith('p') else f" ({pg})"
        bullets.append(line)
    if not bullets:
        return ""
    return (header + "\n\nTable of Contents:\n" + "\n".join(bullets))[:4000]


def inspect_periodical_file_non_ai(
    phys_path: Path,
    need_cover: bool = True,
    need_toc: bool = True,
) -> Tuple[Optional[str], List[Dict[str, str]], str]:
    """
    Open `phys_path` ONCE and extract:
      - `cover_data_uri`: Page-1 JPEG data URI (if `need_cover=True`)
      - `toc_entries`: deterministic non-AI TOC entries (if `need_toc=True` and >= 3 valid entries found)
      - `extract_method`: `'pdf_outline'`, `'front_text_parser'`, `'epub_nav'`, or `''`
    Strictly $0.00 AI cost (never calls Gemini).
    """
    ext = phys_path.suffix.lower()
    cover_uri: Optional[str] = None
    toc_entries: List[Dict[str, str]] = []
    extract_method = ''

    if ext == '.pdf':
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
            doc = fitz.open(str(phys_path))
            try:
                total_pages = len(doc)
                if need_cover and total_pages > 0:
                    try:
                        pix = doc[0].get_pixmap(dpi=105)
                        cover_uri = _make_cover_data_uri(pix.tobytes('jpeg'))
                    except Exception:
                        pass

                if need_toc and total_pages > 1:
                    # 1. Embedded PDF Outline / Bookmarks (`doc.get_toc()`)
                    outline_entries: List[Dict[str, str]] = []
                    try:
                        raw_toc = doc.get_toc(simple=True) or []
                        cur_sec = ''
                        for idx_b, entry in enumerate(raw_toc[:300]):
                            if len(entry) < 3:
                                continue
                            lvl, t_str, p_num = entry[0], str(entry[1] or '').replace('\xa0', ' ').strip(), entry[2]
                            if not t_str or len(t_str) < 3 or _SKIP_BOOKMARK_RE.match(t_str):
                                continue
                            if lvl >= 3 or _SUBSEC_BOOKMARK_RE.match(t_str):
                                continue
                            if lvl == 1 and idx_b + 1 < len(raw_toc):
                                nxt_lvl, nxt_t, nxt_p = raw_toc[idx_b + 1][0], str(raw_toc[idx_b + 1][1] or '').strip(), raw_toc[idx_b + 1][2]
                                if nxt_lvl in (1, 2) and not _SUBSEC_BOOKMARK_RE.match(nxt_t) and nxt_p in (p_num, (p_num or 0) + 1) and t_str.upper() in _TOC_SECTION_HEADERS:
                                    cur_sec = re.sub(r'\s+', ' ', t_str)[:250]
                                    continue
                            clean_t = re.sub(r'\s+', ' ', t_str)[:300]
                            clean_a = ''
                            m_by = re.match(r'^(.{3,180}?)\s+(?:by|—|–|-)\s+([A-Z][A-Za-z.\'\-\s,&]{3,80})$', clean_t)
                            if m_by:
                                clean_t = m_by.group(1).strip(' "“”\'')
                                clean_a = m_by.group(2).strip()
                            outline_entries.append({
                                'section': cur_sec,
                                'title': clean_t,
                                'authors': clean_a,
                                'page': str(p_num) if p_num and int(p_num) > 0 else '',
                                'summary': '',
                            })
                    except Exception:
                        pass

                    # Reject degenerate "Page 1, Page 2, ..." bookmark lists
                    if len(outline_entries) >= 3:
                        toc_entries = outline_entries
                        extract_method = 'pdf_outline'

                    # 2. Front-matter dotted-leader / structured text TOC parser (pages 1..12)
                    if not toc_entries:
                        front_parts: List[str] = []
                        for p_idx in range(min(12, total_pages)):
                            try:
                                raw_t = (doc[p_idx].get_text('text') or '').strip()
                            except Exception:
                                continue
                            if not raw_t:
                                continue
                            low_t = raw_t.lower()
                            if any(kw in low_t for kw in ('contents', 'in this issue', 'features', 'departments', '. . .', '...')):
                                front_parts.append(f"--- PAGE {p_idx + 1} ---\n{raw_t[:4000]}")
                        if front_parts:
                            heur = _parse_front_text_toc_heuristics('\n\n'.join(front_parts))
                            if len(heur) >= 3:
                                toc_entries = heur
                                extract_method = 'front_text_parser'
            finally:
                doc.close()
        except Exception:
            pass

    elif ext == '.epub':
        try:
            with zipfile.ZipFile(phys_path, 'r') as zf:
                namelist = zf.namelist()
                if need_cover:
                    opf_path = next((n for n in namelist if n.lower().endswith('.opf')), None)
                    cover_cand = None
                    if opf_path:
                        try:
                            opf_dir = os.path.dirname(opf_path)
                            root = ET.fromstring(zf.read(opf_path))
                            cover_id = None
                            for el in root.iter():
                                tl = el.tag.split('}')[-1].lower()
                                if tl == 'meta' and (el.attrib.get('name') or '').lower() == 'cover':
                                    cover_id = el.attrib.get('content')
                                elif tl == 'item' and 'cover-image' in (el.attrib.get('properties') or '').lower():
                                    href = el.attrib.get('href') or ''
                                    cover_cand = f"{opf_dir}/{href}".lstrip('/') if opf_dir else href.lstrip('/')
                            if not cover_cand and cover_id:
                                for el in root.iter():
                                    if el.tag.split('}')[-1].lower() == 'item' and el.attrib.get('id') == cover_id:
                                        href = el.attrib.get('href') or ''
                                        cover_cand = f"{opf_dir}/{href}".lstrip('/') if opf_dir else href.lstrip('/')
                                        break
                        except Exception:
                            pass
                    if not cover_cand:
                        cover_cand = next(
                            (n for n in namelist if re.search(r'cover.*\.(?:jpe?g|png|webp)$', n, re.I)),
                            next((n for n in sorted(namelist) if re.search(r'\.(?:jpe?g|png|webp)$', n, re.I)), None),
                        )
                    if cover_cand and cover_cand in namelist:
                        cover_uri = _make_cover_data_uri(zf.read(cover_cand))

                if need_toc:
                    ncx_name = next((n for n in namelist if n.lower().endswith('.ncx')), None)
                    if ncx_name:
                        try:
                            n_root = ET.fromstring(zf.read(ncx_name))
                            ep_entries: List[Dict[str, str]] = []
                            for np in n_root.iter():
                                if np.tag.split('}')[-1].lower() == 'navpoint':
                                    lbl_txt = ''
                                    for ch in np:
                                        if ch.tag.split('}')[-1].lower() == 'navlabel':
                                            for sub in ch.iter():
                                                if sub.tag.split('}')[-1].lower() == 'text' and (sub.text or '').strip():
                                                    lbl_txt = re.sub(r'\s+', ' ', sub.text.strip())
                                                    break
                                    if lbl_txt and len(lbl_txt) >= 3 and not _SKIP_BOOKMARK_RE.match(lbl_txt):
                                        ep_entries.append({
                                            'section': '',
                                            'title': lbl_txt[:300],
                                            'authors': '',
                                            'page': '',
                                            'summary': '',
                                        })
                            if len(ep_entries) >= 3:
                                toc_entries = ep_entries[:200]
                                extract_method = 'epub_nav'
                        except Exception:
                            pass
        except Exception:
            pass

    elif ext == '.cbz':
        if need_cover:
            try:
                with zipfile.ZipFile(phys_path, 'r') as zf:
                    imgs = sorted(
                        n for n in zf.namelist()
                        if not os.path.basename(n).startswith('.')
                        and re.search(r'\.(?:jpe?g|png|webp)$', n, re.I)
                    )
                    if imgs:
                        cover_uri = _make_cover_data_uri(zf.read(imgs[0]))
            except Exception:
                pass

    elif ext in ('.mobi', '.azw', '.azw3', '.prc', '.pdb'):
        if need_cover:
            try:
                from epubmeta.readers.mobi import MobiReader
                cov_b = MobiReader(phys_path).extract_cover_bytes()
                if cov_b:
                    cover_uri = _make_cover_data_uri(cov_b)
            except Exception:
                pass

    return cover_uri, toc_entries, extract_method


def enrich_periodicals_without_ai(
    directory_prefix: str = '/periodicals',
    batch_limit: int = 4000,
    db_path: str = 'scanner_state.db',
    io_throttle_fn: Optional[Callable[..., bool]] = None,
) -> Dict[str, int]:
    """
    Inspect up to `batch_limit` periodicals under `directory_prefix` (`/periodicals` or `/xAdult`)
    using 100% local deterministic extraction ($0.00 AI cost):
      - Priority 1: Magazines missing cover artwork OR unorganized (`Unknown Author` / `Unorganized`).
      - Priority 2: Covered magazines not yet checked for embedded PDF/EPUB/text Table of Contents.
    """
    stats = {
        'inspected': 0,
        'covers_added': 0,
        'tocs_added': 0,
        'toc_articles_added': 0,
        'metadata_updated': 0,
    }
    if batch_limit <= 0:
        return stats

    try:
        from epubmeta.pg_scanner_db import connect_scanner_db, is_postgres_scanner_enabled
    except ImportError:
        return stats

    if not is_postgres_scanner_enabled():
        return stats

    from orgperiodicals.organizer import identify_and_organize_periodical

    prefix_clean = directory_prefix.rstrip('/') + '/%'
    is_adult_dir = 'adult' in directory_prefix.lower()

    conn = connect_scanner_db(db_path, timeout=30.0)
    try:
        conn.execute(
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
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS catalog_periodical_toc (
                id SERIAL PRIMARY KEY,
                catalog_item_id UUID NOT NULL,
                file_path TEXT DEFAULT '',
                series_title VARCHAR(256) DEFAULT '',
                issue_title VARCHAR(512) DEFAULT '',
                pub_year INTEGER NULL,
                entry_order INTEGER DEFAULT 0,
                section VARCHAR(256) DEFAULT '',
                article_title TEXT NOT NULL,
                article_authors VARCHAR(512) DEFAULT '',
                page_number VARCHAR(64) DEFAULT '',
                summary TEXT DEFAULT '',
                extract_method VARCHAR(64) DEFAULT 'pdf_outline',
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.commit()

        # Priority 1: Missing cover OR unorganized series/author
        if is_adult_dir:
            p1_rows = conn.execute(
                """
                SELECT ci.id, ci.title, ci.authors, ci.publisher, ci.pub_date, ci.description,
                       ((ci.cover_thumbnail IS NOT NULL AND ci.cover_thumbnail <> '')
                        OR (ci.cover_image_url IS NOT NULL AND ci.cover_image_url <> '')) AS has_cov,
                       EXISTS (SELECT 1 FROM catalog_periodical_toc pt WHERE pt.catalog_item_id = ci.id) AS has_toc,
                       fl.file_path
                FROM catalog_filelocation fl
                JOIN catalog_catalogitem ci ON ci.id = fl.catalog_item_id
                LEFT JOIN periodical_non_ai_checked pnc ON pnc.catalog_item_id = ci.id
                WHERE (fl.library_name = 'Archive-X' OR fl.file_path LIKE ?)
                  AND pnc.catalog_item_id IS NULL
                  AND (
                      ((ci.cover_thumbnail IS NULL OR ci.cover_thumbnail = '')
                       AND (ci.cover_image_url IS NULL OR ci.cover_image_url = ''))
                      OR ci.authors IS NULL OR ci.authors = ''
                      OR ci.authors IN ('Unknown Author', 'Unorganized')
                  )
                LIMIT ?
                """,
                (prefix_clean, int(batch_limit)),
            ).fetchall()
        else:
            p1_rows = conn.execute(
                """
                SELECT ci.id, ci.title, ci.authors, ci.publisher, ci.pub_date, ci.description,
                       ((ci.cover_thumbnail IS NOT NULL AND ci.cover_thumbnail <> '')
                        OR (ci.cover_image_url IS NOT NULL AND ci.cover_image_url <> '')) AS has_cov,
                       EXISTS (SELECT 1 FROM catalog_periodical_toc pt WHERE pt.catalog_item_id = ci.id) AS has_toc,
                       fl_one.file_path
                FROM catalog_catalogitem ci
                LEFT JOIN periodical_non_ai_checked pnc ON pnc.catalog_item_id = ci.id
                JOIN LATERAL (
                    SELECT fl.file_path
                    FROM catalog_filelocation fl
                    WHERE fl.catalog_item_id = ci.id
                      AND fl.file_path LIKE ?
                    ORDER BY fl.file_path ASC
                    LIMIT 1
                ) fl_one ON TRUE
                WHERE ci.item_type = 'MAGAZINE'
                  AND pnc.catalog_item_id IS NULL
                  AND (
                      ((ci.cover_thumbnail IS NULL OR ci.cover_thumbnail = '')
                       AND (ci.cover_image_url IS NULL OR ci.cover_image_url = ''))
                      OR ci.authors IS NULL OR ci.authors = ''
                      OR ci.authors IN ('Unknown Author', 'Unorganized')
                  )
                LIMIT ?
                """,
                (prefix_clean, int(batch_limit)),
            ).fetchall()

        # Deduplicate by ci.id in case an item had multiple file_locations
        seen_cand_ids: set = set()
        candidates = []
        for r in p1_rows:
            cid_s = str(r[0])
            if cid_s not in seen_cand_ids:
                seen_cand_ids.add(cid_s)
                candidates.append(r)
        rem_slots = int(batch_limit) - len(candidates)

        # Priority 2: Already has cover, not yet checked for non-AI embedded/text TOC
        if rem_slots > 0:
            if is_adult_dir:
                p2_rows = conn.execute(
                    """
                    SELECT ci.id, ci.title, ci.authors, ci.publisher, ci.pub_date, ci.description,
                           TRUE AS has_cov,
                           FALSE AS has_toc,
                           fl.file_path
                    FROM catalog_filelocation fl
                    JOIN catalog_catalogitem ci ON ci.id = fl.catalog_item_id
                    LEFT JOIN periodical_non_ai_checked pnc ON pnc.catalog_item_id = ci.id
                    WHERE (fl.library_name = 'Archive-X' OR fl.file_path LIKE ?)
                      AND pnc.catalog_item_id IS NULL
                      AND NOT EXISTS (SELECT 1 FROM catalog_periodical_toc pt WHERE pt.catalog_item_id = ci.id)
                    LIMIT ?
                    """,
                    (prefix_clean, int(rem_slots)),
                ).fetchall()
            else:
                p2_rows = conn.execute(
                    """
                    SELECT ci.id, ci.title, ci.authors, ci.publisher, ci.pub_date, ci.description,
                           TRUE AS has_cov,
                           FALSE AS has_toc,
                           fl_one.file_path
                    FROM catalog_catalogitem ci
                    LEFT JOIN periodical_non_ai_checked pnc ON pnc.catalog_item_id = ci.id
                    JOIN LATERAL (
                        SELECT fl.file_path
                        FROM catalog_filelocation fl
                        WHERE fl.catalog_item_id = ci.id
                          AND fl.file_path LIKE ?
                        ORDER BY fl.file_path ASC
                        LIMIT 1
                    ) fl_one ON TRUE
                    WHERE ci.item_type = 'MAGAZINE'
                      AND pnc.catalog_item_id IS NULL
                      AND NOT EXISTS (SELECT 1 FROM catalog_periodical_toc pt WHERE pt.catalog_item_id = ci.id)
                    LIMIT ?
                    """,
                    (prefix_clean, int(rem_slots)),
                ).fetchall()
            for r2 in p2_rows:
                if str(r2[0]) not in seen_cand_ids:
                    seen_cand_ids.add(str(r2[0]))
                    candidates.append(r2)

        if not candidates:
            return stats

        print(
            f"\n[Periodicals Non-AI Enricher] Inspecting {len(candidates)} periodical(s) under {directory_prefix} "
            f"(Page-1 covers + deterministic metadata + embedded/text TOCs, $0.00 AI)...",
            flush=True,
        )

        io_t0 = time.monotonic()
        io_cnt = 0
        io_throttled = False

        for idx, row in enumerate(candidates, start=1):
            item_id = str(row[0])
            cur_title = str(row[1] or '').strip()
            cur_authors = str(row[2] or '').strip()
            cur_pub = str(row[3] or '').strip()
            cur_pub_date = row[4]
            cur_desc = str(row[5] or '').strip()
            has_cov = bool(row[6])
            has_toc = bool(row[7])
            raw_fp = str(row[8] or '').strip()

            phys_p = Path(raw_fp)
            if not phys_p.exists():
                # Mark missing path checked so we don't spin on stale rows before pruning
                conn.execute(
                    """
                    INSERT INTO periodical_non_ai_checked (catalog_item_id, cover_added, toc_entries_added, metadata_updated, extract_method)
                    VALUES (?, FALSE, 0, FALSE, 'missing_file')
                    ON CONFLICT (catalog_item_id) DO NOTHING
                    """,
                    (item_id,),
                )
                continue

            stats['inspected'] += 1
            io_cnt += 1

            # 1. Single-open Page-1 cover + non-AI TOC extraction
            cov_uri, toc_entries, toc_method = inspect_periodical_file_non_ai(
                phys_p,
                need_cover=(not has_cov),
                need_toc=(not has_toc),
            )

            # 2. Deterministic Series / Year / Metadata check (strictly gemini_key=None -> zero AI!)
            need_meta = (
                not cur_authors
                or cur_authors in ('Unknown Author', 'Unorganized')
                or not cur_pub
                or cur_pub_date is None
            )
            new_authors = cur_authors
            new_pub = cur_pub
            new_pub_date = cur_pub_date
            new_title = cur_title
            meta_changed = False

            series_for_toc = cur_authors if (cur_authors and cur_authors not in ('Unknown Author', 'Unorganized')) else ''
            year_for_toc: Optional[int] = None
            if hasattr(cur_pub_date, 'year'):
                year_for_toc = int(cur_pub_date.year)
            elif isinstance(cur_pub_date, str) and len(cur_pub_date) >= 4 and cur_pub_date[:4].isdigit():
                year_for_toc = int(cur_pub_date[:4])

            if need_meta or not series_for_toc or not year_for_toc:
                try:
                    info = identify_and_organize_periodical(
                        phys_p,
                        gemini_key=None,
                        move_file=False,
                        force_adult=is_adult_dir,
                    )
                    det_series = str(info.get('series_title') or '').strip()
                    det_year = info.get('year')
                    if det_series and det_series not in ('Unorganized', 'Unknown'):
                        series_for_toc = series_for_toc or det_series
                        if not new_authors or new_authors in ('Unknown Author', 'Unorganized'):
                            new_authors = det_series
                            meta_changed = True
                        if not new_pub:
                            new_pub = det_series
                            meta_changed = True
                        if not new_title or new_title.lower() in ('unknown', 'untitled'):
                            new_title = f"{det_series} ({det_year})" if det_year else det_series
                            meta_changed = True
                    if det_year and isinstance(det_year, int) and 1900 <= det_year <= 2099:
                        year_for_toc = year_for_toc or det_year
                        if new_pub_date is None:
                            new_pub_date = datetime.date(det_year, 1, 1)
                            meta_changed = True
                except Exception:
                    pass

            if not series_for_toc:
                parts = phys_p.parts
                for marker in ('periodicals', 'Periodicals', 'xAdult'):
                    if marker in parts:
                        m_idx = parts.index(marker)
                        if m_idx + 1 < len(parts) and parts[m_idx + 1] not in ('Unknown', 'Unorganized'):
                            series_for_toc = parts[m_idx + 1]
                        if not year_for_toc and m_idx + 2 < len(parts) and re.match(r'^(19\d\d|20\d\d)$', parts[m_idx + 2]):
                            year_for_toc = int(parts[m_idx + 2])
                        break

            # 3. Apply cover, deterministic metadata, and non-AI TOC updates to BookDB
            added_cov = bool(cov_uri and not has_cov)
            saved_toc_cnt = 0
            new_desc = cur_desc

            if toc_entries and not has_toc:
                conn.execute("DELETE FROM catalog_periodical_toc WHERE catalog_item_id = ?", (item_id,))
                for e_idx, ent in enumerate(toc_entries, start=1):
                    art_t = (ent.get('title') or '').strip()
                    if not art_t:
                        continue
                    conn.execute(
                        """
                        INSERT INTO catalog_periodical_toc (
                            catalog_item_id, file_path, series_title, issue_title, pub_year,
                            entry_order, section, article_title, article_authors, page_number,
                            summary, extract_method
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item_id,
                            raw_fp[:1000],
                            (series_for_toc or new_authors or '')[:250],
                            (new_title or phys_p.stem)[:500],
                            year_for_toc,
                            e_idx,
                            (ent.get('section') or '')[:250],
                            art_t[:1000],
                            (ent.get('authors') or '')[:500],
                            (ent.get('page') or '')[:60],
                            '',
                            (toc_method or 'pdf_outline')[:60],
                        ),
                    )
                    saved_toc_cnt += 1
                if saved_toc_cnt > 0:
                    syn = _format_toc_synopsis(
                        series_title=series_for_toc or new_authors or 'Periodical',
                        issue_title=new_title or phys_p.stem,
                        pub_year=year_for_toc,
                        toc_entries=toc_entries,
                    )
                    if syn:
                        new_desc = syn

            if added_cov or meta_changed or saved_toc_cnt > 0:
                conn.execute(
                    """
                    UPDATE catalog_catalogitem
                    SET title = ?,
                        authors = ?,
                        publisher = ?,
                        pub_date = ?,
                        description = ?,
                        item_type = 'MAGAZINE',
                        cover_thumbnail = CASE WHEN ? <> '' THEN ? ELSE cover_thumbnail END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        new_title[:512],
                        (new_authors or 'Unknown Author')[:512],
                        (new_pub or '')[:256] if new_pub else None,
                        new_pub_date,
                        new_desc,
                        cov_uri or '',
                        cov_uri or '',
                        item_id,
                    ),
                )

            if added_cov:
                stats['covers_added'] += 1
            if meta_changed:
                stats['metadata_updated'] += 1
            if saved_toc_cnt > 0:
                stats['tocs_added'] += 1
                stats['toc_articles_added'] += saved_toc_cnt

            conn.execute(
                """
                INSERT INTO periodical_non_ai_checked (
                    catalog_item_id, checked_at, cover_added, toc_entries_added, metadata_updated, extract_method
                ) VALUES (?, CURRENT_TIMESTAMP, ?, ?, ?, ?)
                ON CONFLICT (catalog_item_id) DO UPDATE SET
                    checked_at = CURRENT_TIMESTAMP,
                    cover_added = EXCLUDED.cover_added,
                    toc_entries_added = EXCLUDED.toc_entries_added,
                    metadata_updated = EXCLUDED.metadata_updated,
                    extract_method = EXCLUDED.extract_method
                """,
                (item_id, added_cov, saved_toc_cnt, meta_changed, toc_method or ('page1_cover' if added_cov else 'checked')),
            )

            if idx % 50 == 0:
                conn.commit()
            if idx % 250 == 0 or idx == len(candidates):
                print(
                    f"  [Periodicals Non-AI] {idx}/{len(candidates)} inspected | "
                    f"Covers added: {stats['covers_added']} | Non-AI TOCs: {stats['tocs_added']} ({stats['toc_articles_added']} articles) | "
                    f"Metadata fixed: {stats['metadata_updated']}",
                    flush=True,
                )

            if io_throttle_fn is not None and io_cnt >= 25:
                io_dt = time.monotonic() - io_t0
                io_throttled = io_throttle_fn(
                    directory_prefix, io_cnt, io_dt, io_throttled, label='periodical opens', stat_ops=io_cnt * 4
                )
                io_cnt = 0
                io_t0 = time.monotonic()

        conn.commit()
    finally:
        conn.close()

    return stats
