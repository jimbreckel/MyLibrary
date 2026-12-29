"""
Open-Access & Public-Domain Book Discovery & 1-Click NAS Import (`catalog/open_access.py`)
==========================================================================================
Searches legitimate public-domain and open-access ebook catalogs concurrently and allows
1-click DRM-free `.epub` / `.pdf` import directly into `/books/OpenAccess/...` + BookDB:
  1. Standard Ebooks (`standardebooks.org`) — typography-grade public-domain EPUBs
  2. Project Gutenberg (`www.gutenberg.org` official OPDS search) — 75,000+ public-domain EPUB3s
  3. Open Library & Internet Archive (`openlibrary.org` + `archive.org`) — public-domain full-text EPUBs/PDFs
  4. Open-Access Academic & Technical Books (`api.openalex.org` — DOAB, OAPEN, MIT Press Open, SpringerOpen)
"""

from __future__ import annotations

import base64
import concurrent.futures
import datetime
import hashlib
import html as _html
import io
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from django.db import transaction
from django.utils import timezone

_USER_AGENT = 'Mozilla/5.0 (compatible; MyLibraryCatalog/2.0; +OpenAccessDiscovery)'
_SEARCH_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_SEARCH_CACHE_TTL = 300.0  # 5 minutes

OPEN_ACCESS_SOURCES: List[Dict[str, str]] = [
    {'key': 'all', 'label': 'All Open-Access Sources'},
    {'key': 'standard_ebooks', 'label': 'Standard Ebooks (Curated EPUB)'},
    {'key': 'gutenberg', 'label': 'Project Gutenberg (Public Domain)'},
    {'key': 'open_library', 'label': 'Open Library / Internet Archive'},
    {'key': 'doab_oa', 'label': 'DOAB & Academic Open-Access (Tech/Science)'},
]


def _is_safe_public_url(url: str) -> bool:
    """Ensure `url` is http/https and resolves strictly to public non-loopback/non-LAN IP addresses."""
    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return False
        host = parsed.hostname.strip().lower()
        if host in ('localhost', '0.0.0.0') or host.endswith(('.local', '.lan', '.internal', '.onion')):
            return False
        for fam, _, _, _, sockaddr in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == 'https' else 80)):
            ip_obj = ipaddress.ip_address(sockaddr[0])
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
            ):
                return False
        return True
    except Exception:
        return False


def _clean_text(s: Any, max_len: int = 400) -> str:
    txt = _html.unescape(str(s or ''))
    txt = re.sub(r'<[^>]+>', ' ', txt)
    txt = re.sub(r'\s+', ' ', txt).strip()
    return txt[:max_len]


def _norm_key(s: str) -> str:
    base = str(s or '').lower().split(':', 1)[0]
    return re.sub(r'[^a-z0-9]+', '', base)


class BrowserVerificationRequiredError(RuntimeError):
    """Raised when an upstream open-access host gates file downloads behind interactive browser human verification."""


# ---------------------------------------------------------------------------
# 1. Standard Ebooks (`standardebooks.org`)
# ---------------------------------------------------------------------------
def _extract_standard_ebooks_cover_url(block: str) -> str:
    """Extract the public hashed cover JPEG URL from a Standard Ebooks `schema:Book` HTML block."""
    m_img = re.search(
        r'<img[^>]+src="(/images/covers/[^"?#]+\.(?:jpg|jpeg|png|webp))"',
        block,
        flags=re.I,
    )
    if m_img:
        return f"https://standardebooks.org{m_img.group(1)}"
    m_srcset = re.search(
        r'srcset="(/images/covers/[^",\s?#]+\.(?:jpg|jpeg|png|webp))',
        block,
        flags=re.I,
    )
    if m_srcset:
        return f"https://standardebooks.org{m_srcset.group(1)}"
    return ''


def _search_standard_ebooks(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    url = f"https://standardebooks.org/ebooks?query={urllib.parse.quote(query)}&per-page={min(limit, 24)}"
    resp = requests.get(url, headers={'User-Agent': _USER_AGENT}, timeout=7.5)
    if resp.status_code != 200:
        return []
    raw_html = resp.text

    results: List[Dict[str, Any]] = []
    seen_paths = set()
    # Match each book block or `/ebooks/<author>/<title>` path
    for m in re.finditer(
        r'<li[^>]*typeof="schema:Book"[^>]*>(.*?)</li>',
        raw_html,
        flags=re.S | re.I,
    ):
        block = m.group(1)
        hm = re.search(r'href="(/ebooks/[^"?#]+)"', block)
        if not hm:
            continue
        eb_path = hm.group(1).rstrip('/')
        if eb_path.count('/') < 3 or eb_path in seen_paths or '/downloads/' in eb_path:
            continue
        seen_paths.add(eb_path)

        tm = re.search(r'property="schema:name"[^>]*>(.*?)</span>', block, flags=re.S | re.I)
        title = _clean_text(tm.group(1) if tm else eb_path.split('/')[-1].replace('-', ' ').title(), 220)

        authors_found = [
            _clean_text(am, 90)
            for am in re.findall(r'typeof="schema:Person"[^>]*>.*?property="schema:name"[^>]*>(.*?)</span>', block, flags=re.S | re.I)
        ]
        authors = ', '.join([a for a in authors_found if a]) or _clean_text(eb_path.split('/')[2].replace('-', ' ').title(), 120)

        slug_file = eb_path[len('/ebooks/'):].replace('/', '_') + '.epub'
        dl_url = f"https://standardebooks.org{eb_path}/downloads/{slug_file}"
        cov_url = _extract_standard_ebooks_cover_url(block)
        web_url = f"https://standardebooks.org{eb_path}"

        results.append({
            'id': f"se:{eb_path[len('/ebooks/'):]}",
            'source': 'standard_ebooks',
            'source_label': 'Standard Ebooks',
            'license': 'Public Domain (CC0)',
            'title': title,
            'authors': authors,
            'pub_year': None,
            'publisher': 'Standard Ebooks',
            'isbn': '',
            'description': 'Carefully typeset, proofread, and semantically enhanced public-domain edition from Standard Ebooks.',
            'subjects': ['Public Domain', 'Classics'],
            'cover_url': cov_url,
            'web_url': web_url,
            'download_url': dl_url,
            'file_format': 'EPUB',
            'can_direct_import': False,
            'requires_browser_download': True,
            'browser_download_note': 'Standard Ebooks gates EPUB downloads behind browser human verification — click Download in Browser ↗, then Upload to NAS (or drop in /toBooks).',
        })
        if len(results) >= limit:
            break

    # Fallback regex if `schema:Book` markup ever changes
    if not results:
        for hm in re.finditer(r'href="(/ebooks/[a-z0-9-]+/[a-z0-9-]+(?:/[a-z0-9-]+)?)"', raw_html):
            eb_path = hm.group(1).rstrip('/')
            if eb_path in seen_paths or eb_path.endswith(('/downloads', '/text', '/single-page')):
                continue
            seen_paths.add(eb_path)
            parts = eb_path.split('/')
            author_guess = parts[2].replace('-', ' ').title()
            title_guess = parts[3].replace('-', ' ').title()
            slug_file = eb_path[len('/ebooks/'):].replace('/', '_') + '.epub'
            results.append({
                'id': f"se:{eb_path[len('/ebooks/'):]}",
                'source': 'standard_ebooks',
                'source_label': 'Standard Ebooks',
                'license': 'Public Domain (CC0)',
                'title': title_guess,
                'authors': author_guess,
                'pub_year': None,
                'publisher': 'Standard Ebooks',
                'isbn': '',
                'description': 'Carefully typeset public-domain EPUB edition from Standard Ebooks.',
                'subjects': ['Public Domain', 'Classics'],
                'cover_url': '',
                'web_url': f"https://standardebooks.org{eb_path}",
                'download_url': f"https://standardebooks.org{eb_path}/downloads/{slug_file}",
                'file_format': 'EPUB',
                'can_direct_import': False,
                'requires_browser_download': True,
                'browser_download_note': 'Standard Ebooks gates EPUB downloads behind browser human verification — click Download in Browser ↗, then Upload to NAS (or drop in /toBooks).',
            })
            if len(results) >= limit:
                break
    return results


# ---------------------------------------------------------------------------
# 2. Project Gutenberg Official OPDS (`www.gutenberg.org`)
# ---------------------------------------------------------------------------
def _search_project_gutenberg(query: str, limit: int = 12) -> List[Dict[str, Any]]:
    url = f"https://www.gutenberg.org/ebooks/search.opds/?query={urllib.parse.quote(query)}"
    resp = requests.get(url, headers={'User-Agent': _USER_AGENT}, timeout=7.5)
    if resp.status_code != 200:
        return []

    ns = {'atom': 'http://www.w3.org/2005/Atom'}
    root = ET.fromstring(resp.content)
    results: List[Dict[str, Any]] = []
    for entry in root.findall('atom:entry', ns):
        eid = str(entry.findtext('atom:id', default='', namespaces=ns) or '').strip()
        m = re.search(r'/ebooks/(\d+)\.opds', eid)
        if not m:
            continue  # Skip facet headers ("Subjects", "Authors", "Bookshelves")
        pg_id = m.group(1)
        raw_title = _clean_text(entry.findtext('atom:title', default='', namespaces=ns), 240)
        raw_content = _clean_text(entry.findtext('atom:content', default='', namespaces=ns), 180)
        authors = raw_content if raw_content and not raw_content.lower().startswith('downloads') else 'Unknown Author'
        results.append({
            'id': f"pg:{pg_id}",
            'source': 'gutenberg',
            'source_label': 'Project Gutenberg',
            'license': 'Public Domain',
            'title': raw_title or f"Gutenberg #{pg_id}",
            'authors': authors,
            'pub_year': None,
            'publisher': 'Project Gutenberg',
            'isbn': '',
            'description': f"Project Gutenberg Public-Domain Edition (#{pg_id}) — EPUB3 with illustrations.",
            'subjects': ['Public Domain', 'Project Gutenberg'],
            'cover_url': f"https://www.gutenberg.org/cache/epub/{pg_id}/pg{pg_id}.cover.medium.jpg",
            'web_url': f"https://www.gutenberg.org/ebooks/{pg_id}",
            'download_url': f"https://www.gutenberg.org/ebooks/{pg_id}.epub3.images",
            'fallback_download_url': f"https://www.gutenberg.org/ebooks/{pg_id}.epub.images",
            'file_format': 'EPUB',
            'can_direct_import': True,
        })
        if len(results) >= limit:
            break
    return results


# ---------------------------------------------------------------------------
# 3. Open Library & Internet Archive Public-Domain Full-Text
# ---------------------------------------------------------------------------
def _search_open_library_public(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    params = urllib.parse.urlencode({
        'q': query,
        'ebook_access': 'public',
        'has_fulltext': 'true',
        'limit': min(limit + 4, 18),
        'fields': 'key,title,author_name,first_publish_year,ia,cover_i,ebook_access,isbn,subject,publisher',
    })
    url = f"https://openlibrary.org/search.json?{params}"
    resp = requests.get(url, headers={'User-Agent': _USER_AGENT}, timeout=8.0)
    if resp.status_code != 200:
        return []
    docs = (resp.json() or {}).get('docs') or []
    results: List[Dict[str, Any]] = []
    for d in docs:
        if d.get('ebook_access') != 'public':
            continue
        ia_list = d.get('ia') or []
        if not ia_list:
            continue
        ia_id = str(ia_list[0]).strip()
        if not ia_id:
            continue
        title = _clean_text(d.get('title'), 240)
        authors = ', '.join([_clean_text(a, 80) for a in (d.get('author_name') or [])[:3] if a]) or 'Unknown Author'
        cov_i = d.get('cover_i')
        cov_url = f"https://covers.openlibrary.org/b/id/{cov_i}-M.jpg" if cov_i else f"https://archive.org/services/img/{ia_id}"
        isbns = [str(x).strip() for x in (d.get('isbn') or []) if str(x).strip().isdigit()]
        best_isbn = next((x for x in isbns if len(x) == 13), isbns[0] if isbns else '')
        pubs = [str(p).strip() for p in (d.get('publisher') or []) if str(p).strip()]
        subjects = [_clean_text(s, 45) for s in (d.get('subject') or [])[:4] if s]
        pub_year = d.get('first_publish_year')

        results.append({
            'id': f"ia:{ia_id}",
            'ia_id': ia_id,
            'source': 'open_library',
            'source_label': 'Open Library / Internet Archive',
            'license': 'Public Domain / Open Access',
            'title': title,
            'authors': authors,
            'pub_year': int(pub_year) if isinstance(pub_year, int) else None,
            'publisher': pubs[0][:120] if pubs else 'Internet Archive',
            'isbn': best_isbn[:32],
            'description': f"Full-text public-domain edition hosted on Internet Archive ({ia_id}).",
            'subjects': subjects or ['Public Domain'],
            'cover_url': cov_url,
            'web_url': f"https://archive.org/details/{ia_id}",
            'download_url': f"https://archive.org/download/{ia_id}/{ia_id}.epub",
            'file_format': 'EPUB',
            'can_direct_import': True,
        })
        if len(results) >= limit:
            break
    return results


# ---------------------------------------------------------------------------
# 4. DOAB / OAPEN / OpenAlex Open-Access Technical & Academic Monographs
# ---------------------------------------------------------------------------
def _reconstruct_openalex_abstract(inv_idx: Optional[Dict[str, List[int]]]) -> str:
    if not isinstance(inv_idx, dict) or not inv_idx:
        return ''
    pos_to_word: Dict[int, str] = {}
    for word, positions in inv_idx.items():
        if isinstance(positions, list):
            for p in positions:
                if isinstance(p, int) and p < 220:
                    pos_to_word[p] = word
    if not pos_to_word:
        return ''
    ordered = [pos_to_word[k] for k in sorted(pos_to_word.keys())]
    return _clean_text(' '.join(ordered), 380)


def _search_doab_openalex_books(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    params = urllib.parse.urlencode({
        'filter': 'type:book,is_oa:true',
        'search': query,
        'per-page': min(limit + 6, 20),
    })
    url = f"https://api.openalex.org/works?{params}"
    resp = requests.get(url, headers={'User-Agent': _USER_AGENT}, timeout=8.0)
    if resp.status_code != 200:
        return []
    works = (resp.json() or {}).get('results') or []
    results: List[Dict[str, Any]] = []
    for w in works:
        title = _clean_text(w.get('title') or w.get('display_name'), 240)
        if not title:
            continue
        auths = []
        for a in (w.get('authorships') or [])[:4]:
            nm = _clean_text(((a.get('author') or {}).get('display_name')), 80)
            if nm:
                auths.append(nm)
        authors = ', '.join(auths) or 'Unknown Author'

        best_oa = w.get('best_oa_location') or w.get('primary_location') or {}
        oa_meta = w.get('open_access') or {}
        pdf_url = str(best_oa.get('pdf_url') or '').strip()
        landing_url = str(best_oa.get('landing_page_url') or oa_meta.get('oa_url') or w.get('doi') or '').strip()
        oa_url = str(oa_meta.get('oa_url') or '').strip()

        dl_url = ''
        fmt = 'PDF'
        if pdf_url:
            dl_url = pdf_url
            fmt = 'EPUB' if '.epub' in pdf_url.lower() else 'PDF'
        elif oa_url and any(ext in oa_url.lower() for ext in ('.pdf', '.epub', '/pdf/', 'bitstream')):
            dl_url = oa_url
            fmt = 'EPUB' if '.epub' in oa_url.lower() else 'PDF'

        src_info = best_oa.get('source') or {}
        publisher = _clean_text(src_info.get('display_name') or src_info.get('host_organization_name') or 'Open Access Monograph', 120)
        lic = str(best_oa.get('license') or 'Open Access').upper()
        pub_year = w.get('publication_year')
        abstract = _reconstruct_openalex_abstract(w.get('abstract_inverted_index'))
        concepts = [_clean_text(c.get('display_name'), 40) for c in (w.get('concepts') or [])[:4] if c.get('display_name')]
        ids_dict = w.get('ids') or {}
        raw_isbn = ids_dict.get('isbn')
        if isinstance(raw_isbn, list) and raw_isbn:
            raw_isbn = raw_isbn[0]
        clean_isbn = re.sub(r'[^0-9Xx]', '', str(raw_isbn or ''))[:32]
        oa_id = str(w.get('id') or title).rsplit('/', 1)[-1]

        results.append({
            'id': f"oa:{oa_id}",
            'source': 'doab_oa',
            'source_label': 'DOAB / Academic Open-Access',
            'license': lic,
            'title': title,
            'authors': authors,
            'pub_year': int(pub_year) if isinstance(pub_year, int) else None,
            'publisher': publisher,
            'isbn': clean_isbn,
            'description': abstract or f"Peer-reviewed Open-Access book ({publisher}).",
            'subjects': concepts or ['Open Access', 'Academic & Technical'],
            'cover_url': '',
            'web_url': landing_url or dl_url,
            'download_url': dl_url,
            'file_format': fmt if dl_url else 'WEB',
            'can_direct_import': bool(dl_url),
        })
        if len(results) >= limit:
            break
    return results


# ---------------------------------------------------------------------------
# Unified Parallel Search + Local BookDB Ownership Cross-Check
# ---------------------------------------------------------------------------
def _annotate_in_mylibrary(items: List[Dict[str, Any]]) -> None:
    """Fast (<10ms) indexed B-tree lookup against 1.2M+ CatalogItem rows (no ILIKE table scans)."""
    if not items:
        return
    from .models import CatalogItem

    isbns = list({it['isbn'] for it in items if it.get('isbn')})
    isbn_matches: Dict[str, str] = {}
    if isbns:
        for pk, isb in CatalogItem.objects.filter(isbn__in=isbns).values_list('id', 'isbn')[:100]:
            if isb:
                isbn_matches[str(isb).strip()] = str(pk)

    cand_titles = set()
    for it in items:
        raw_t = str(it.get('title') or '').strip()
        if not raw_t:
            continue
        cand_titles.add(raw_t)
        cand_titles.add(raw_t.title())
        short_t = raw_t.split(':', 1)[0].strip()
        if len(short_t) >= 3:
            cand_titles.add(short_t)
            cand_titles.add(short_t.title())

    norm_title_map: Dict[str, List[Tuple[str, str]]] = {}
    if cand_titles:
        for pk, t_val, a_val in CatalogItem.objects.filter(title__in=list(cand_titles)).values_list('id', 'title', 'authors')[:250]:
            nk = _norm_key(t_val or '')
            if nk:
                norm_title_map.setdefault(nk, []).append((str(pk), _norm_key(a_val or '')))

    for it in items:
        matched_id = ''
        if it.get('isbn') and it['isbn'] in isbn_matches:
            matched_id = isbn_matches[it['isbn']]
        else:
            nk = _norm_key(it.get('title') or '')
            cands = norm_title_map.get(nk) or []
            it_auth = _norm_key(it.get('authors') or '')
            for cand_id, cand_auth in cands:
                if not cand_auth or not it_auth or cand_auth[:6] in it_auth or it_auth[:6] in cand_auth:
                    matched_id = cand_id
                    break
        it['in_library'] = bool(matched_id)
        it['library_item_id'] = matched_id


_SEARCH_CACHE_VERSION = 'v2'


def search_open_access_catalogs(
    query: str,
    source: str = 'all',
    limit_per_source: int = 10,
) -> Dict[str, Any]:
    q = re.sub(r'\s+', ' ', str(query or '')).strip()
    if not q:
        return {'ok': True, 'query': '', 'source': source, 'sources': OPEN_ACCESS_SOURCES, 'results': [], 'counts_by_source': {}}

    src = str(source or 'all').strip().lower()
    cache_key = f"{_SEARCH_CACHE_VERSION}:{src}:{limit_per_source}:{q.lower()}"
    now_m = time.monotonic()
    cached = _SEARCH_CACHE.get(cache_key)
    if cached and now_m < cached[0]:
        payload = dict(cached[1])
        results_copy = [dict(x) for x in payload.get('results', [])]
        try:
            _annotate_in_mylibrary(results_copy)
        except Exception:
            pass
        payload['results'] = results_copy
        return payload

    tasks: Dict[str, Any] = {}
    if src in ('all', 'standard_ebooks'):
        tasks['standard_ebooks'] = (_search_standard_ebooks, q, limit_per_source)
    if src in ('all', 'gutenberg'):
        tasks['gutenberg'] = (_search_project_gutenberg, q, limit_per_source)
    if src in ('all', 'open_library'):
        tasks['open_library'] = (_search_open_library_public, q, limit_per_source)
    if src in ('all', 'doab_oa'):
        tasks['doab_oa'] = (_search_doab_openalex_books, q, limit_per_source)

    by_source: Dict[str, List[Dict[str, Any]]] = {k: [] for k in tasks}
    errors_by_source: Dict[str, str] = {}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(tasks)))
    try:
        fut_map = {
            pool.submit(fn, arg_q, arg_lim): s_key
            for s_key, (fn, arg_q, arg_lim) in tasks.items()
        }
        try:
            for fut in concurrent.futures.as_completed(fut_map, timeout=9.5):
                s_key = fut_map[fut]
                try:
                    by_source[s_key] = fut.result() or []
                except Exception as exc:
                    by_source[s_key] = []
                    errors_by_source[s_key] = str(exc)[:160]
        except concurrent.futures.TimeoutError:
            for fut, s_key in fut_map.items():
                if not fut.done():
                    errors_by_source[s_key] = 'Source timed out (>9.5s)'
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # Interleave results across active sources so top matches from every catalog appear immediately
    ordered_keys = [k for k in ('standard_ebooks', 'gutenberg', 'open_library', 'doab_oa') if k in tasks]
    merged: List[Dict[str, Any]] = []
    max_len = max((len(by_source.get(k, [])) for k in ordered_keys), default=0)
    for idx in range(max_len):
        for k in ordered_keys:
            lst = by_source.get(k, [])
            if idx < len(lst):
                merged.append(lst[idx])

    counts = {k: len(by_source.get(k, [])) for k in ordered_keys}
    base_payload = {
        'ok': True,
        'query': q,
        'source': src,
        'sources': OPEN_ACCESS_SOURCES,
        'counts_by_source': counts,
        'errors_by_source': errors_by_source,
        'results': merged,
    }
    _SEARCH_CACHE[cache_key] = (now_m + _SEARCH_CACHE_TTL, base_payload)
    results_out = [dict(x) for x in merged]
    try:
        _annotate_in_mylibrary(results_out)
    except Exception:
        pass
    out = dict(base_payload)
    out['results'] = results_out
    return out


# ---------------------------------------------------------------------------
# 1-Click Direct NAS Import (`/books/<DestFolder>/<PRE>/<Title> - <Author>.<ext>`)
# ---------------------------------------------------------------------------
def _resolve_ia_best_download_url(ia_id: str) -> Tuple[str, str]:
    """Query `archive.org/metadata/<ia_id>` to find the exact `.epub` (or `.pdf`) filename."""
    clean_ia = re.sub(r'[^a-zA-Z0-9._-]+', '', str(ia_id or '').strip())
    if not clean_ia:
        return '', 'EPUB'
    try:
        r = requests.get(
            f"https://archive.org/metadata/{clean_ia}",
            headers={'User-Agent': _USER_AGENT},
            timeout=8.0,
        )
        if r.status_code == 200:
            files = (r.json() or {}).get('files') or []
            epubs = [
                f for f in files
                if str(f.get('name') or '').lower().endswith('.epub')
                and 'encrypted' not in str(f.get('format') or '').lower()
                and 'lcp' not in str(f.get('format') or '').lower()
            ]
            if epubs:
                best = sorted(epubs, key=lambda x: int(x.get('size') or 0), reverse=True)[0]
                return f"https://archive.org/download/{clean_ia}/{urllib.parse.quote(str(best['name']))}", 'EPUB'
            pdfs = [
                f for f in files
                if str(f.get('name') or '').lower().endswith('.pdf')
                and 'encrypted' not in str(f.get('format') or '').lower()
            ]
            if pdfs:
                best_p = sorted(pdfs, key=lambda x: int(x.get('size') or 0), reverse=True)[0]
                return f"https://archive.org/download/{clean_ia}/{urllib.parse.quote(str(best_p['name']))}", 'PDF'
    except Exception:
        pass
    return f"https://archive.org/download/{clean_ia}/{clean_ia}.epub", 'EPUB'


def _validate_uploaded_ebook_bytes(data: bytes) -> Tuple[bytes, str]:
    """Verify locally uploaded EPUB (ZIP) or PDF file bytes (`1 KB .. 120 MB`)."""
    max_bytes = 120 * 1024 * 1024
    if not data or len(data) < 1024:
        raise RuntimeError('Uploaded file is empty or too small (<1 KB).')
    if len(data) > max_bytes:
        raise RuntimeError('Uploaded file exceeds 120 MB open-access import cap.')
    if data[:4] == b'PK\x03\x04' and zipfile.is_zipfile(io.BytesIO(data)):
        return data, 'EPUB'
    if data[:5] == b'%PDF-':
        return data, 'PDF'
    raise RuntimeError('Uploaded file is not a valid EPUB or PDF archive.')


def _is_human_verification_html(data: bytes, final_url: str = '') -> bool:
    u_low = str(final_url or '').lower()
    if '/human-verifications' in u_low or 'captcha' in u_low:
        return True
    head_txt = data[:24576].decode('utf-8', errors='ignore').lower()
    markers = (
        '/human-verifications/',
        'human-verification',
        'verify you are human',
        'cf-turnstile',
        'g-recaptcha',
        'hcaptcha',
    )
    return any(m in head_txt for m in markers)


def _download_validated_ebook_bytes(
    download_url: str,
    fallback_url: str = '',
    ia_id: str = '',
    expected_format: str = 'EPUB',
) -> Tuple[bytes, str]:
    """Download up to 120 MB from a public open-access URL and verify valid EPUB (ZIP) or PDF magic bytes."""
    candidate_urls: List[Tuple[str, str]] = []
    if ia_id:
        ia_url, ia_fmt = _resolve_ia_best_download_url(ia_id)
        if ia_url:
            candidate_urls.append((ia_url, ia_fmt))
    if download_url and (not candidate_urls or candidate_urls[0][0] != download_url):
        candidate_urls.append((download_url, expected_format))
    if fallback_url:
        candidate_urls.append((fallback_url, expected_format))

    max_bytes = 120 * 1024 * 1024
    last_err = 'Could not download open-access file.'
    saw_human_gate = False
    for cand_url, cand_fmt in candidate_urls:
        if not _is_safe_public_url(cand_url):
            last_err = 'Blocked unsafe or non-public download URL.'
            continue
        try:
            with requests.get(
                cand_url,
                headers={'User-Agent': _USER_AGENT},
                stream=True,
                timeout=(10.0, 60.0),
                allow_redirects=True,
            ) as resp:
                if not _is_safe_public_url(resp.url):
                    last_err = 'Redirected to non-public URL.'
                    continue
                if resp.status_code != 200:
                    last_err = f"Upstream HTTP {resp.status_code}"
                    continue
                chunks: List[bytes] = []
                total = 0
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise RuntimeError('File exceeds 120 MB open-access import cap.')
                    chunks.append(chunk)
                data = b''.join(chunks)
                if len(data) < 1024:
                    last_err = 'Downloaded file was too small (<1 KB).'
                    continue
                if data[:4] == b'PK\x03\x04':
                    # Verify valid zip archive
                    if zipfile.is_zipfile(io.BytesIO(data)):
                        return data, 'EPUB'
                if data[:5] == b'%PDF-':
                    return data, 'PDF'
                if _is_human_verification_html(data, resp.url):
                    saw_human_gate = True
                    last_err = (
                        'Upstream site requires interactive human verification in your browser — '
                        'click "Download in Browser ↗", then click "Upload to NAS" (or drop the file into /toBooks).'
                    )
                else:
                    last_err = 'Upstream link returned a web page instead of a direct EPUB/PDF file (use Source ↗).'
        except BrowserVerificationRequiredError:
            raise
        except Exception as exc:
            last_err = str(exc)[:200]
    if saw_human_gate:
        raise BrowserVerificationRequiredError(last_err)
    raise RuntimeError(last_err)


def _fetch_cover_data_uri(cover_url: str) -> Optional[str]:
    if not cover_url or not _is_safe_public_url(cover_url):
        return None
    try:
        from PIL import Image
        r = requests.get(cover_url, headers={'User-Agent': _USER_AGENT}, timeout=6.0)
        if r.status_code != 200 or len(r.content) < 400:
            return None
        im = Image.open(io.BytesIO(r.content)).convert('RGB')
        if im.width < 40 or im.height < 40:
            return None
        im.thumbnail((360, 540), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format='JPEG', quality=84, optimize=True)
        return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
    except Exception:
        return None


def import_open_access_book(payload: Dict[str, Any], uploaded_bytes: Optional[bytes] = None) -> Dict[str, Any]:
    """
    Download (or accept user-uploaded bytes of) an open-access EPUB/PDF directly into
    `/books/<dest_folder>/<PRE>/<Title> - <Author>.<ext>`, register `CatalogItem` + `FileLocation`
    atomically in BookDB, and optionally enrich via `epubmeta`.
    """
    from .models import CatalogItem, FileLocation, clean_html_description
    from .opds import _calibre_normalize_filename, enrich_file_location_on_demand, extract_original_cover_for_item
    from .views import _MAIN_DASHBOARD_CACHE

    title = _clean_text(payload.get('title') or 'Untitled', 240)
    authors = _clean_text(payload.get('authors') or 'Unknown Author', 200) or 'Unknown Author'
    publisher = _clean_text(payload.get('publisher') or payload.get('source_label') or 'Open Access', 180)
    isbn = re.sub(r'[^0-9Xx]', '', str(payload.get('isbn') or ''))[:32] or None
    description = clean_html_description(str(payload.get('description') or ''), preserve_newlines=True)
    download_url = str(payload.get('download_url') or '').strip()
    fallback_url = str(payload.get('fallback_download_url') or '').strip()
    ia_id = str(payload.get('ia_id') or '').strip()
    cover_url = str(payload.get('cover_url') or '').strip()
    pub_year = payload.get('pub_year')
    dest_folder = re.sub(r'[^a-zA-Z0-9 _-]+', '', str(payload.get('dest_folder') or 'OpenAccess')).strip() or 'OpenAccess'
    auto_enrich = str(payload.get('auto_enrich', True)).strip().lower() not in ('0', 'false', 'no')

    if uploaded_bytes is not None:
        file_bytes, detected_fmt = _validate_uploaded_ebook_bytes(uploaded_bytes)
    else:
        if not download_url and not ia_id:
            return {'ok': False, 'error': 'No direct EPUB/PDF download URL available for this title.'}
        file_bytes, detected_fmt = _download_validated_ebook_bytes(
            download_url=download_url,
            fallback_url=fallback_url,
            ia_id=ia_id,
            expected_format=str(payload.get('file_format') or 'EPUB').upper(),
        )
    file_hash = hashlib.sha256(file_bytes).hexdigest()

    # Check if exact SHA-256 already exists in BookDB
    existing_loc = FileLocation.objects.select_related('catalog_item').filter(file_hash=file_hash).first()
    if existing_loc and existing_loc.catalog_item:
        return {
            'ok': True,
            'already_existed': True,
            'catalog_item_id': str(existing_loc.catalog_item.id),
            'title': existing_loc.catalog_item.title,
            'authors': existing_loc.catalog_item.authors,
            'file_path': existing_loc.file_path,
            'file_size': existing_loc.file_size,
            'file_format': existing_loc.file_format,
            'message': f'Already in MyLibrary: {existing_loc.file_name}',
        }

    books_root = Path('/books') if Path('/books').exists() else (Path(os.getcwd()) / '.imported_books')
    norm_filename = _calibre_normalize_filename(title, authors, detected_fmt.lower())
    alnum_prefix = re.sub(r'[^A-Za-z0-9]', '', title).upper()[:3] or 'GEN'
    target_dir = books_root / dest_folder / alnum_prefix
    target_dir.mkdir(parents=True, exist_ok=True)

    dest_file = target_dir / norm_filename
    if dest_file.exists():
        stem = dest_file.stem
        ext = dest_file.suffix
        dest_file = target_dir / f"{stem} ({file_hash[:6]}){ext}"

    tmp_file = dest_file.with_suffix(dest_file.suffix + '.tmp')
    tmp_file.write_bytes(file_bytes)
    tmp_file.replace(dest_file)

    nas_rel_path = (
        f"/books/{dest_folder}/{alnum_prefix}/{dest_file.name}"
        if books_root == Path('/books')
        else str(dest_file).replace('\\', '/')
    )
    now_dt = timezone.now()
    pub_date_obj: Optional[datetime.date] = None
    try:
        if pub_year and 1000 <= int(pub_year) <= 2100:
            pub_date_obj = datetime.date(int(pub_year), 1, 1)
    except Exception:
        pub_date_obj = None

    cov_thumb = _fetch_cover_data_uri(cover_url)

    with transaction.atomic():
        cat_item = CatalogItem.objects.create(
            title=title,
            authors=authors,
            publisher=publisher,
            pub_date=pub_date_obj,
            isbn=isbn,
            item_type='BOOK',
            description=description,
            cover_thumbnail=cov_thumb,
        )
        file_loc = FileLocation.objects.create(
            catalog_item=cat_item,
            file_path=nas_rel_path,
            file_name=dest_file.name,
            file_size=len(file_bytes),
            file_format=detected_fmt,
            file_created_at=now_dt,
            file_modified_at=now_dt,
            last_added_at=now_dt,
            file_hash=file_hash,
            library_name='NAS Books',
            library_path='/books',
        )

    # Extract embedded EPUB/PDF cover if upstream cover URL wasn't available
    if not cat_item.cover_thumbnail:
        try:
            emb_cov = extract_original_cover_for_item(cat_item)
            if emb_cov and emb_cov.startswith('data:image'):
                cat_item.cover_thumbnail = emb_cov
                cat_item.save(update_fields=['cover_thumbnail'])
        except Exception:
            pass

    if auto_enrich and detected_fmt in ('EPUB', 'PDF'):
        try:
            enrich_file_location_on_demand(file_loc, force=False)
            cat_item.refresh_from_db()
            file_loc.refresh_from_db()
        except Exception:
            pass

    _MAIN_DASHBOARD_CACHE['expires_at'] = 0.0
    return {
        'ok': True,
        'already_existed': False,
        'catalog_item_id': str(cat_item.id),
        'title': cat_item.title,
        'authors': cat_item.authors,
        'file_path': file_loc.file_path,
        'file_size': file_loc.file_size,
        'file_format': file_loc.file_format,
        'message': f'Imported "{cat_item.title}" ({detected_fmt}, {round(file_loc.file_size / 1024):,} KB) to {file_loc.file_path}',
    }
