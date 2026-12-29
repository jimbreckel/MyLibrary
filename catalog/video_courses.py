"""
Video Course & Media Server module for MyLibrary (`catalog/video_courses.py`).

Supports:
- Auto-discovery & DB sync of video courses and loose videos in `/videos` (`U:\\Media\\Videos`),
  including Packt Video `.zip` courses (extracting Section & Lesson titles, lesson summaries,
  and companion PDFs directly from `index.html` / `overview.html` without manual unzipping),
  multi-file course folders, and standalone `.mp4` / `.mkv` / `.webm` / `.m4v` files.
- Instant on-demand single-lesson extraction into `/videos/.extracted_cache/` with LRU disk cap
  so HTML5 `<video>` and Android Media3 `ExoPlayer` stream with full HTTP 206 Byte-Range seeking.
- Pure-Python ISO-BMFF / MP4 `mvhd` duration parser (zero external binary dependencies).
- Two-way server + WebDAV (`Apps/Videos/*.json`) bookmark & progress synchronization:
  * Active lesson & resume timestamp (`lesson_index`, `position_sec`, `playback_rate`)
  * Per-lesson completion checkmarks (`completed_lessons`, auto-complete >= 90% + manual toggle)
  * Named timestamp bookmarks with optional notes (`label`, `note`, `lesson_index`, `position_sec`)
  * OTA APK update metadata (`Apps/Videos/version.json` + `MyLibraryVideo.apk`).
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import html as _html
import json
import os
import posixpath
import re
import struct
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _strip_html_text(text: str | None, preserve_newlines: bool = True) -> str:
    try:
        from .models import clean_html_description
        return clean_html_description(text, preserve_newlines=preserve_newlines)
    except Exception:
        s = _html.unescape(str(text or ''))
        s = re.sub(r'</?(?:p|div|br|li|h[1-6])[^>]*>', '\n' if preserve_newlines else ' ', s, flags=re.IGNORECASE)
        s = re.sub(r'<[^>]+>', '', s)
        return re.sub(r'\s+', ' ', s).strip() if not preserve_newlines else re.sub(r'\n{3,}', '\n\n', s).strip()

VIDEO_EXTENSIONS = ('.mp4', '.m4v', '.mkv', '.webm', '.mov', '.avi', '.wmv', '.mpg', '.mpeg')
COMPANION_DOC_EXTENSIONS = ('.pdf',)
SUBTITLE_EXTENSIONS = ('.vtt', '.srt')

EXTRACTED_CACHE_DIRNAME = '.extracted_cache'
EXTRACTED_CACHE_MAX_BYTES = 12 * 1024 * 1024 * 1024  # 12 GB LRU cap

_INSPECT_MEM_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_VIDEO_CATALOG_INDEX_CACHE: Dict[str, Any] = {'expires_at': 0.0, 'data': None}
_EXTRACT_LOCKS: Dict[str, threading.Lock] = {}
_EXTRACT_LOCKS_GUARD = threading.Lock()
_BOOKMARKS_FILE_LOCK = threading.Lock()


def get_videos_root_dir() -> Optional[Path]:
    for cand in (
        Path('/videos'),
        Path('/volume1/common/Media/Videos'),
        Path(r'U:\Media\Videos'),
    ):
        try:
            if cand.exists() and cand.is_dir():
                return cand
        except Exception:
            continue
    return None


def get_video_webdav_dir() -> Optional[Path]:
    for parent in (
        Path('/webdav/Apps'),
        Path('/volume1/common/webdav/Apps'),
        Path(r'U:\webdav\Apps'),
    ):
        try:
            if parent.exists() and parent.is_dir():
                vdir = parent / 'Videos'
                vdir.mkdir(parents=True, exist_ok=True)
                return vdir
        except Exception:
            continue
    return None


def _get_video_state_dir() -> Path:
    for cand in (
        Path('/books_bad'),
        Path('/volume1/common/Media/Books_bad'),
        Path(r'U:\Media\Books_bad'),
    ):
        try:
            if cand.exists() and cand.is_dir():
                return cand
        except Exception:
            continue
    vroot = get_videos_root_dir()
    if vroot:
        return vroot
    return Path('/tmp')


def _get_video_bookmarks_store_path() -> Path:
    return _get_video_state_dir() / '.mylibrary_video_bookmarks.json'


def _get_video_custom_tags_store_path() -> Path:
    return _get_video_state_dir() / '.mylibrary_video_custom_tags.json'


def _get_extracted_cache_root() -> Optional[Path]:
    candidates = [
        _get_video_state_dir() / '.video_extracted_cache',
        Path('/tmp/mylibrary_video_extracted_cache'),
    ]
    vroot = get_videos_root_dir()
    if vroot and os.access(str(vroot), os.W_OK):
        candidates.insert(0, vroot / EXTRACTED_CACHE_DIRNAME)
    for cdir in candidates:
        try:
            cdir.mkdir(parents=True, exist_ok=True)
            if os.access(str(cdir), os.W_OK):
                return cdir
        except Exception:
            continue
    return None


def resolve_physical_video_path(raw_path: str) -> Optional[Path]:
    fp = str(raw_path or '').strip()
    if not fp:
        return None
    p_direct = Path(fp)
    try:
        if p_direct.exists():
            return p_direct
    except Exception:
        pass

    norm = fp.replace('\\', '/')
    vroot = get_videos_root_dir()
    for prefix in ('/videos/', '/volume1/common/Media/Videos/', 'U:/Media/Videos/', 'u:/media/videos/'):
        if norm.lower().startswith(prefix.lower()):
            rel = norm[len(prefix):].lstrip('/')
            if vroot:
                cand = vroot / rel
                try:
                    if cand.exists():
                        return cand
                except Exception:
                    pass
    if vroot and '/' not in norm:
        cand = vroot / norm
        try:
            if cand.exists():
                return cand
        except Exception:
            pass
    return None


def to_canonical_videos_db_path(phys_path: Path) -> str:
    vroot = get_videos_root_dir()
    if vroot:
        try:
            rel = phys_path.relative_to(vroot).as_posix()
            return f'/videos/{rel}'
        except Exception:
            pass
    norm = str(phys_path).replace('\\', '/')
    for prefix in ('/volume1/common/Media/Videos/', 'U:/Media/Videos/', 'u:/media/videos/'):
        if norm.lower().startswith(prefix.lower()):
            return '/videos/' + norm[len(prefix):].lstrip('/')
    return norm


def format_hms(seconds: float) -> str:
    sec = max(0, int(round(float(seconds or 0.0))))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    if h > 0:
        return f'{h}:{m:02d}:{s:02d}'
    return f'{m}:{s:02d}'


def compute_video_webdav_key(title: str = '', file_path: str = '', item_id: Any = '') -> str:
    """Deterministic safe key for `<key>.json` in `/webdav/Apps/Videos/`."""
    fp = str(file_path or '').replace('\\', '/').strip().rstrip('/')
    base = posixpath.basename(fp) if fp else ''
    if base.lower().endswith(('.zip', '.mp4', '.mkv', '.webm', '.m4v', '.mov')):
        base = os.path.splitext(base)[0]
    seed = base or str(title or '').strip() or str(item_id or '').strip()
    m_isbn = re.search(r'\b(97[89]\d{10})\b', seed)
    clean = re.sub(r'[^a-zA-Z0-9]+', '_', seed).strip('_')[:72]
    if m_isbn and m_isbn.group(1) not in clean:
        clean = f"{m_isbn.group(1)}_{clean}"[:80]
    if not clean:
        clean = f"video_{str(item_id or 'item')[:12]}"
    return clean


def parse_mp4_duration_seconds(file_path: Path) -> float:
    """
    Fast pure-Python ISO BMFF / MP4 `moov -> mvhd` duration parser.
    Jumps across `mdat` without reading media payloads (<64 KB I/O even on multi-GB files).
    """
    try:
        total_size = file_path.stat().st_size
        if total_size < 32:
            return 0.0
        with open(file_path, 'rb') as fh:
            pos = 0
            while pos + 8 <= total_size:
                fh.seek(pos)
                hdr = fh.read(16)
                if len(hdr) < 8:
                    break
                atom_size, atom_type = struct.unpack('>I4s', hdr[:8])
                hdr_len = 8
                if atom_size == 1:
                    if len(hdr) < 16:
                        break
                    atom_size = struct.unpack('>Q', hdr[8:16])[0]
                    hdr_len = 16
                elif atom_size == 0:
                    atom_size = total_size - pos
                if atom_size < hdr_len:
                    break

                if atom_type == b'moov':
                    moov_end = min(total_size, pos + atom_size)
                    sub = pos + hdr_len
                    while sub + 8 <= moov_end:
                        fh.seek(sub)
                        shdr = fh.read(16)
                        if len(shdr) < 8:
                            break
                        ssize, stype = struct.unpack('>I4s', shdr[:8])
                        shlen = 8
                        if ssize == 1 and len(shdr) >= 16:
                            ssize = struct.unpack('>Q', shdr[8:16])[0]
                            shlen = 16
                        elif ssize == 0:
                            ssize = moov_end - sub
                        if ssize < shlen:
                            break
                        if stype == b'mvhd':
                            fh.seek(sub + shlen)
                            mvhd = fh.read(min(120, ssize - shlen))
                            if len(mvhd) >= 20:
                                version = mvhd[0]
                                if version == 0 and len(mvhd) >= 20:
                                    timescale, duration = struct.unpack('>II', mvhd[12:20])
                                    if timescale > 0 and duration > 0:
                                        return round(float(duration) / float(timescale), 2)
                                elif version == 1 and len(mvhd) >= 32:
                                    timescale, duration = struct.unpack('>IQ', mvhd[20:32])
                                    if timescale > 0 and duration > 0:
                                        return round(float(duration) / float(timescale), 2)
                            return 0.0
                        sub += ssize
                    return 0.0
                pos += atom_size
    except Exception:
        return 0.0
    return 0.0


def _natural_sort_key(text: str) -> Tuple[Any, ...]:
    # Prefer Packt `video<sec>_<num>.mp4` ordering when present
    base = posixpath.basename(text.replace('\\', '/'))
    m_v = re.search(r'video\s*(\d+)[_.-](\d+)', base, flags=re.IGNORECASE)
    if m_v:
        return (0, int(m_v.group(1)), int(m_v.group(2)), base.lower())
    parts = re.split(r'(\d+)', text.lower())
    return (1, tuple(int(p) if p.isdigit() else p for p in parts))


def _clean_course_title_from_filename(stem: str) -> Tuple[str, str, str]:
    """
    Extract `(clean_title, author, isbn13)` from a video filename like:
      `9781837020058 Packt Harnessing Ollama - Create Secure Local LLM Solutions with Python-Paulo Dichone`
      `9781788626415 Packt .NET Core Microservices [Video] - Packt Video`
    """
    s = str(stem or '').strip()
    isbn = ''
    m_isbn = re.match(r'^(97[89]\d{10})\b[\s_-]*', s)
    if m_isbn:
        isbn = m_isbn.group(1)
        s = s[m_isbn.end():].strip()
    else:
        m_any = re.search(r'\b(97[89]\d{10})\b', s)
        if m_any:
            isbn = m_any.group(1)

    is_packt = bool(re.match(r'^Packt\b', s, flags=re.IGNORECASE) or 'packt video' in s.lower())
    s = re.sub(r'^Packt\s+', '', s, flags=re.IGNORECASE).strip()
    s = re.sub(r'\s*-\s*Packt\s+Video\s*$', '', s, flags=re.IGNORECASE).strip()
    s = re.sub(r'\s*\[video\]\s*', ' ', s, flags=re.IGNORECASE).strip()
    s = re.sub(r'\s+', ' ', s).strip(' -_')

    author = 'Packt Publishing' if is_packt else 'Unknown Author'
    # Check trailing `-Author Name` (without spaces around hyphen, or standard author suffix)
    m_auth = re.search(r'([A-Za-z0-9)\]])-([A-Z][a-zA-Z.]+(?:\s+[A-Z][a-zA-Z.]+){1,3})$', s)
    if m_auth:
        cand_auth = m_auth.group(2).strip()
        if not any(w in cand_auth.lower() for w in ('part', 'guide', 'edition', 'course', 'video', 'packt', 'python', 'data', 'web')):
            author = cand_auth
            s = (s[:m_auth.start(1) + 1]).strip()

    return (s or stem, author, isbn)


def _parse_packt_zip_html_metadata(zf: zipfile.ZipFile, names: List[str]) -> Dict[str, Any]:
    """
    Parse `index.html`, `overview.html`, and `credits.html` inside a Packt Video `.zip` archive
    without extracting video payloads.
    """
    out: Dict[str, Any] = {
        'course_title': '',
        'description': '',
        'author': '',
        'sections': {},  # sec_num (int) -> section_title
        'lessons': [],   # list of { zip_entry, title, section_index, section_title, summary }
    }
    lower_to_actual = {n.lower(): n for n in names}

    index_entry = next((n for n in names if n.lower().endswith('/index.html') or n.lower() == 'index.html'), '')
    base_dir = posixpath.dirname(index_entry) if index_entry else ''

    def _resolve_rel_in_zip(rel_href: str) -> str:
        rel_clean = str(rel_href or '').strip().replace('\\', '/').lstrip('./')
        if not rel_clean:
            return ''
        cand = posixpath.normpath(posixpath.join(base_dir, rel_clean)) if base_dir else posixpath.normpath(rel_clean)
        if cand.lower() in lower_to_actual:
            return lower_to_actual[cand.lower()]
        # Fallback: match by trailing `videos/videoX_Y.mp4` or filename
        tail = posixpath.basename(rel_clean).lower()
        for low_k, real_n in lower_to_actual.items():
            if low_k.endswith('/' + tail) or low_k == tail:
                return real_n
        return ''

    if index_entry:
        try:
            raw_html = zf.read(index_entry).decode('utf-8', errors='replace')
            m_intro = re.search(r'<div\s+class=["\']intro["\'][^>]*>.*?<h1>(.*?)</h1>', raw_html, flags=re.IGNORECASE | re.DOTALL)
            if m_intro:
                out['course_title'] = _strip_html_text(m_intro.group(1), preserve_newlines=False)

            # Parse `#content-main` sections: <h1>Section 1: ...</h1> ... id="#content-1"
            m_main = re.search(r'<div\s+id=["\']content-main["\'][^>]*>(.*?)</div>\s*(?:<div\s+id=["\']content-1|<script)', raw_html, flags=re.IGNORECASE | re.DOTALL)
            main_block = m_main.group(1) if m_main else raw_html
            for li_m in re.finditer(r'<li>\s*(?:<img[^>]*>\s*)?<h1>(.*?)</h1>(.*?)id=["\']#?content-(\d+)["\']', main_block, flags=re.IGNORECASE | re.DOTALL):
                sec_title = _strip_html_text(li_m.group(1), preserve_newlines=False)
                sec_num = int(li_m.group(3))
                if sec_title:
                    out['sections'][sec_num] = sec_title

            # Parse each `#content-<N>` lesson list
            content_starts = [(int(m.group(1)), m.start(), m.end()) for m in re.finditer(r'<div\s+[^>]*id=["\']content-(\d+)["\'][^>]*>', raw_html, flags=re.IGNORECASE)]
            for idx_cs, (sec_num, _st, body_start) in enumerate(content_starts):
                body_end = content_starts[idx_cs + 1][1] if (idx_cs + 1 < len(content_starts)) else len(raw_html)
                sec_html = raw_html[body_start:body_end]
                sec_title = out['sections'].get(sec_num) or f'Section {sec_num}'

                # Each lesson `<li>` contains `<h1>1.1 Lesson Title</h1>`, optional `<span>...</span>`, and `data-video="videos/video1_1.mp4"` (or `href="videos/..."`)
                for lesson_m in re.finditer(
                    r'<li>\s*(?:<img[^>]*>\s*)?<h1>(.*?)</h1>\s*(?:<span>(.*?)</span>)?.*?(?:data-video=["\']([^"\']+)["\']|href=["\']([^"\']+\.(?:mp4|m4v|webm|mkv))["\'])',
                    sec_html,
                    flags=re.IGNORECASE | re.DOTALL,
                ):
                    l_title = _strip_html_text(lesson_m.group(1), preserve_newlines=False)
                    l_summary = _strip_html_text(lesson_m.group(2) or '', preserve_newlines=True)
                    rel_vid = lesson_m.group(3) or lesson_m.group(4) or ''
                    resolved_entry = _resolve_rel_in_zip(rel_vid)
                    if resolved_entry:
                        out['lessons'].append({
                            'zip_entry': resolved_entry,
                            'title': l_title or posixpath.splitext(posixpath.basename(resolved_entry))[0],
                            'section_index': sec_num,
                            'section_title': sec_title,
                            'summary': l_summary[:500],
                        })
        except Exception:
            pass

    # Parse `overview.html` for rich course synopsis
    overview_entry = next((n for n in names if n.lower().endswith('/overview.html') or n.lower() == 'overview.html'), '')
    if overview_entry:
        try:
            ov_html = zf.read(overview_entry).decode('utf-8', errors='replace')
            m_cred = re.search(r'<div\s+class=["\']credits["\'][^>]*>(.*?)</div>', ov_html, flags=re.IGNORECASE | re.DOTALL)
            ov_body = m_cred.group(1) if m_cred else ov_html
            # Strip leading course H1
            ov_body = re.sub(r'<h1>.*?</h1>', '', ov_body, count=1, flags=re.IGNORECASE | re.DOTALL)
            desc = _strip_html_text(ov_body, preserve_newlines=True)
            if desc and len(desc) > 25:
                out['description'] = desc[:2500]
        except Exception:
            pass

    # Parse `credits.html` for author name
    credits_entry = next((n for n in names if n.lower().endswith('/credits.html') or n.lower() == 'credits.html'), '')
    if credits_entry:
        try:
            cr_html = zf.read(credits_entry).decode('utf-8', errors='replace')
            m_author = re.search(r'Author(?:s)?\s*</[^>]+>\s*(?:<[^>]+>\s*)*([^<\r\n]{3,80})', cr_html, flags=re.IGNORECASE)
            if m_author:
                cand = _strip_html_text(m_author.group(1), preserve_newlines=False).strip(' :-')
                if cand and len(cand) >= 3 and 'packt' not in cand.lower():
                    out['author'] = cand
        except Exception:
            pass

    return out


def _manifest_cache_file_for(phys_path: Path) -> Optional[Path]:
    croot = _get_extracted_cache_root()
    if not croot:
        return None
    mdir = croot / 'manifests'
    try:
        mdir.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256(str(phys_path).encode('utf-8')).hexdigest()[:20]
        return mdir / f'{h}.json'
    except Exception:
        return None


def _extracted_course_dir_for(phys_path: Path) -> Optional[Path]:
    croot = _get_extracted_cache_root()
    if not croot:
        return None
    h = hashlib.sha256(str(phys_path).encode('utf-8')).hexdigest()[:16]
    safe_stem = re.sub(r'[^a-zA-Z0-9._-]+', '_', phys_path.stem).strip('_')[:40]
    d = croot / f'{safe_stem}_{h}'
    try:
        d.mkdir(parents=True, exist_ok=True)
        return d
    except Exception:
        return None


def inspect_video_item(target_path: str, force_refresh: bool = False) -> Dict[str, Any]:
    """
    Inspect a video course `.zip`, directory, or standalone video file and return its ordered
    sections & lessons, companion PDFs, file sizes, and cached/known durations.
    """
    phys = resolve_physical_video_path(target_path)
    if not phys or not phys.exists():
        return {'ok': False, 'error': f'Video path not found on NAS: {target_path}'}

    try:
        st = phys.stat()
        mtime = round(float(st.st_mtime), 2)
    except Exception as exc:
        return {'ok': False, 'error': f'Cannot stat video path: {exc}'}

    cache_key = str(phys)
    if not force_refresh and cache_key in _INSPECT_MEM_CACHE:
        cached_mtime, cached_info = _INSPECT_MEM_CACHE[cache_key]
        if cached_mtime == mtime:
            return cached_info

    mfile = _manifest_cache_file_for(phys)
    if not force_refresh and mfile and mfile.exists():
        try:
            disk_obj = json.loads(mfile.read_text(encoding='utf-8'))
            if isinstance(disk_obj, dict) and disk_obj.get('mtime') == mtime and disk_obj.get('ok'):
                _INSPECT_MEM_CACHE[cache_key] = (mtime, disk_obj)
                return disk_obj
        except Exception:
            pass

    canonical_path = to_canonical_videos_db_path(phys)
    clean_title, guessed_author, isbn = _clean_course_title_from_filename(phys.stem if phys.is_file() else phys.name)

    lessons: List[Dict[str, Any]] = []
    companion_pdfs: List[Dict[str, Any]] = []
    description = ''
    author = guessed_author
    total_size = 0
    container_kind = 'file'

    if phys.is_file() and phys.suffix.lower() == '.zip':
        container_kind = 'zip'
        total_size = int(st.st_size)
        try:
            with zipfile.ZipFile(phys, 'r') as zf:
                infos = zf.infolist()
                info_by_name = {i.filename: i for i in infos}
                names = [i.filename for i in infos if not i.is_dir()]
                vid_entries = [
                    n for n in names
                    if posixpath.splitext(n)[1].lower() in VIDEO_EXTENSIONS
                    and not posixpath.basename(n).startswith('._')
                ]
                if not vid_entries:
                    return {'ok': False, 'error': 'ZIP archive contains no video files.', 'is_non_video_zip': True}

                packt_meta = _parse_packt_zip_html_metadata(zf, names)
                if packt_meta.get('course_title'):
                    clean_title = packt_meta['course_title']
                if packt_meta.get('description'):
                    description = packt_meta['description']
                if packt_meta.get('author'):
                    author = packt_meta['author']

                seen_entries = set()
                ext_dir = _extracted_course_dir_for(phys)

                for raw_l in packt_meta.get('lessons') or []:
                    ze = raw_l['zip_entry']
                    if ze in seen_entries or ze not in info_by_name:
                        continue
                    seen_entries.add(ze)
                    zinfo = info_by_name[ze]
                    idx = len(lessons)
                    dur_sec = 0.0
                    if ext_dir:
                        cached_mp4 = ext_dir / f'lesson_{idx:04d}{posixpath.splitext(ze)[1].lower() or ".mp4"}'
                        if cached_mp4.exists():
                            dur_sec = parse_mp4_duration_seconds(cached_mp4)
                    lessons.append({
                        'index': idx,
                        'number': idx + 1,
                        'title': raw_l['title'],
                        'section_index': raw_l.get('section_index') or 1,
                        'section_title': raw_l.get('section_title') or 'Course Lessons',
                        'summary': raw_l.get('summary') or '',
                        'source_kind': 'zip',
                        'zip_entry': ze,
                        'file_name': posixpath.basename(ze),
                        'size_bytes': int(zinfo.file_size),
                        'duration_sec': dur_sec,
                        'formatted_duration': format_hms(dur_sec) if dur_sec > 0 else '',
                    })

                # Append any remaining video files in the zip not listed in `index.html`
                remaining = [n for n in vid_entries if n not in seen_entries]
                remaining.sort(key=_natural_sort_key)
                for ze in remaining:
                    zinfo = info_by_name[ze]
                    idx = len(lessons)
                    base_name = posixpath.splitext(posixpath.basename(ze))[0]
                    m_sv = re.match(r'^video\s*(\d+)[_.-](\d+)$', base_name, flags=re.IGNORECASE)
                    if m_sv:
                        sec_idx = int(m_sv.group(1))
                        sec_title = (packt_meta.get('sections') or {}).get(sec_idx) or f'Section {sec_idx}'
                        l_title = f'{sec_idx}.{int(m_sv.group(2))} Lesson {int(m_sv.group(2))}'
                    else:
                        parent_seg = posixpath.basename(posixpath.dirname(ze))
                        sec_idx = 1
                        sec_title = parent_seg if parent_seg and parent_seg.lower() not in ('videos', 'package', isbn.lower()) else 'Course Lessons'
                        l_title = re.sub(r'[_]+', ' ', base_name).strip()
                    dur_sec = 0.0
                    if ext_dir:
                        cached_mp4 = ext_dir / f'lesson_{idx:04d}{posixpath.splitext(ze)[1].lower() or ".mp4"}'
                        if cached_mp4.exists():
                            dur_sec = parse_mp4_duration_seconds(cached_mp4)
                    lessons.append({
                        'index': idx,
                        'number': idx + 1,
                        'title': l_title,
                        'section_index': sec_idx,
                        'section_title': sec_title,
                        'summary': '',
                        'source_kind': 'zip',
                        'zip_entry': ze,
                        'file_name': posixpath.basename(ze),
                        'size_bytes': int(zinfo.file_size),
                        'duration_sec': dur_sec,
                        'formatted_duration': format_hms(dur_sec) if dur_sec > 0 else '',
                    })

                pdf_entries = sorted(
                    [
                        n for n in names
                        if posixpath.splitext(n)[1].lower() in COMPANION_DOC_EXTENSIONS
                        and not posixpath.basename(n).startswith('._')
                        and 'support, complaints' not in posixpath.basename(n).lower()
                    ],
                    key=_natural_sort_key,
                )
                for p_ze in pdf_entries:
                    zinfo = info_by_name[p_ze]
                    companion_pdfs.append({
                        'file_name': posixpath.basename(p_ze),
                        'source_kind': 'zip',
                        'zip_entry': p_ze,
                        'size': int(zinfo.file_size),
                    })
        except zipfile.BadZipFile:
            return {'ok': False, 'error': f'Corrupt ZIP archive: {phys.name}'}
        except Exception as exc:
            return {'ok': False, 'error': f'Failed inspecting video ZIP: {exc}'}

    elif phys.is_dir():
        container_kind = 'dir'
        vid_files = [
            p for p in phys.rglob('*')
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS and not p.name.startswith('.')
        ]
        if not vid_files:
            return {'ok': False, 'error': 'Directory contains no playable video files.'}
        vid_files.sort(key=lambda p: _natural_sort_key(p.relative_to(phys).as_posix()))
        for idx, vp in enumerate(vid_files):
            vst = vp.stat()
            total_size += int(vst.st_size)
            rel_parent = vp.parent.relative_to(phys).as_posix()
            sec_title = rel_parent.replace('/', ' › ') if rel_parent and rel_parent != '.' else 'Videos'
            dur_sec = parse_mp4_duration_seconds(vp) if vp.suffix.lower() in ('.mp4', '.m4v', '.mov') else 0.0
            lessons.append({
                'index': idx,
                'number': idx + 1,
                'title': re.sub(r'[_]+', ' ', vp.stem).strip() or vp.name,
                'section_index': 1,
                'section_title': sec_title,
                'summary': '',
                'source_kind': 'file',
                'file_path': to_canonical_videos_db_path(vp),
                'file_name': vp.name,
                'size_bytes': int(vst.st_size),
                'duration_sec': dur_sec,
                'formatted_duration': format_hms(dur_sec) if dur_sec > 0 else '',
            })
        pdf_files = sorted(
            [p for p in phys.rglob('*.pdf') if p.is_file() and not p.name.startswith('.')],
            key=lambda p: _natural_sort_key(p.name),
        )
        for pp in pdf_files:
            companion_pdfs.append({
                'file_name': pp.name,
                'source_kind': 'file',
                'file_path': to_canonical_videos_db_path(pp),
                'size': int(pp.stat().st_size),
            })

    elif phys.is_file() and phys.suffix.lower() in VIDEO_EXTENSIONS:
        container_kind = 'file'
        total_size = int(st.st_size)
        dur_sec = parse_mp4_duration_seconds(phys) if phys.suffix.lower() in ('.mp4', '.m4v', '.mov') else 0.0
        lessons.append({
            'index': 0,
            'number': 1,
            'title': clean_title or phys.stem,
            'section_index': 1,
            'section_title': 'Video',
            'summary': '',
            'source_kind': 'file',
            'file_path': canonical_path,
            'file_name': phys.name,
            'size_bytes': total_size,
            'duration_sec': dur_sec,
            'formatted_duration': format_hms(dur_sec) if dur_sec > 0 else '',
        })
    else:
        return {'ok': False, 'error': f'Unsupported video format: {phys.name}'}

    known_total_dur = round(sum(float(l.get('duration_sec') or 0.0) for l in lessons), 2)
    sections_seen: List[str] = []
    for l in lessons:
        st_name = l.get('section_title') or 'Lessons'
        if st_name not in sections_seen:
            sections_seen.append(st_name)

    result: Dict[str, Any] = {
        'ok': True,
        'mtime': mtime,
        'container_kind': container_kind,
        'canonical_path': canonical_path,
        'title': clean_title,
        'authors': author,
        'isbn': isbn,
        'description': description,
        'total_size': total_size,
        'total_duration_sec': known_total_dur,
        'formatted_duration': format_hms(known_total_dur) if known_total_dur > 0 else f'{len(lessons)} lesson{"s" if len(lessons) != 1 else ""}',
        'sections_count': len(sections_seen),
        'lessons_count': len(lessons),
        'lessons': lessons,
        'companion_pdfs': companion_pdfs,
    }
    _INSPECT_MEM_CACHE[cache_key] = (mtime, result)
    if mfile:
        try:
            tmp = mfile.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            tmp.replace(mfile)
        except Exception:
            pass
    return result


def _get_extract_lock(key: str) -> threading.Lock:
    with _EXTRACT_LOCKS_GUARD:
        lk = _EXTRACT_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _EXTRACT_LOCKS[key] = lk
        return lk


def _prune_extracted_cache_lru_if_needed() -> None:
    croot = _get_extracted_cache_root()
    if not croot:
        return
    try:
        files: List[Tuple[float, int, Path]] = []
        total_bytes = 0
        for p in croot.rglob('*'):
            if not p.is_file() or p.parent.name == 'manifests' or p.name.endswith('.tmp'):
                continue
            st = p.stat()
            total_bytes += st.st_size
            files.append((st.st_mtime, st.st_size, p))
        if total_bytes <= EXTRACTED_CACHE_MAX_BYTES:
            return
        files.sort(key=lambda x: x[0])  # oldest mtime first
        target_bytes = int(EXTRACTED_CACHE_MAX_BYTES * 0.82)
        for _mt, sz, fp in files:
            if total_bytes <= target_bytes:
                break
            try:
                fp.unlink()
                total_bytes -= sz
            except Exception:
                pass
    except Exception:
        pass


def materialize_video_stream_target(
    target_path: str,
    lesson_index: Optional[int] = None,
    pdf_index: Optional[int] = None,
) -> Tuple[Optional[Path], str, str]:
    """
    Resolve `(physical_file_path, content_type, download_filename)` for a video lesson or companion PDF.
    If the lesson/PDF lives inside a `.zip` course archive, extracts just that single entry into
    `/videos/.extracted_cache/<course_hash>/` on first access so HTTP 206 Byte-Range seeking is instant.
    """
    info = inspect_video_item(target_path)
    if not info.get('ok'):
        return (None, '', '')

    phys_container = resolve_physical_video_path(target_path)
    if not phys_container:
        return (None, '', '')

    if pdf_index is not None:
        pdfs = info.get('companion_pdfs') or []
        if pdf_index < 0 or pdf_index >= len(pdfs):
            return (None, '', '')
        p_entry = pdfs[pdf_index]
        if p_entry.get('source_kind') == 'file':
            pf = resolve_physical_video_path(p_entry['file_path'])
            return (pf, 'application/pdf', p_entry.get('file_name') or 'document.pdf')

        ext_dir = _extracted_course_dir_for(phys_container)
        if not ext_dir:
            return (None, '', '')
        dest = ext_dir / f'pdf_{pdf_index:03d}.pdf'
        lk = _get_extract_lock(str(dest))
        with lk:
            if not dest.exists() or dest.stat().st_size == 0:
                tmp = ext_dir / f'.pdf_{pdf_index:03d}.{uuid.uuid4().hex[:8]}.tmp'
                with zipfile.ZipFile(phys_container, 'r') as zf:
                    with zf.open(p_entry['zip_entry'], 'r') as src, open(tmp, 'wb') as out_f:
                        while True:
                            buf = src.read(262144)
                            if not buf:
                                break
                            out_f.write(buf)
                tmp.replace(dest)
        return (dest, 'application/pdf', p_entry.get('file_name') or dest.name)

    lessons = info.get('lessons') or []
    if not lessons:
        return (None, '', '')
    idx = 0 if lesson_index is None else max(0, min(int(lesson_index), len(lessons) - 1))
    l_entry = lessons[idx]

    mime_map = {
        '.mp4': 'video/mp4',
        '.m4v': 'video/mp4',
        '.mov': 'video/quicktime',
        '.webm': 'video/webm',
        '.mkv': 'video/x-matroska',
    }

    if l_entry.get('source_kind') == 'file':
        vf = resolve_physical_video_path(l_entry['file_path'])
        ext = (vf.suffix.lower() if vf else '.mp4')
        return (vf, mime_map.get(ext, 'video/mp4'), l_entry.get('file_name') or 'lesson.mp4')

    ext_dir = _extracted_course_dir_for(phys_container)
    if not ext_dir:
        return (None, '', '')
    ze = l_entry['zip_entry']
    ext = posixpath.splitext(ze)[1].lower() or '.mp4'
    dest = ext_dir / f'lesson_{idx:04d}{ext}'
    lk = _get_extract_lock(str(dest))
    newly_extracted = False
    with lk:
        expected_sz = int(l_entry.get('size_bytes') or 0)
        if not dest.exists() or (expected_sz > 0 and dest.stat().st_size != expected_sz):
            tmp = ext_dir / f'.lesson_{idx:04d}.{uuid.uuid4().hex[:8]}.tmp'
            with zipfile.ZipFile(phys_container, 'r') as zf:
                with zf.open(ze, 'r') as src, open(tmp, 'wb') as out_f:
                    while True:
                        buf = src.read(524288)
                        if not buf:
                            break
                        out_f.write(buf)
            tmp.replace(dest)
            newly_extracted = True

    try:
        os.utime(dest, None)
    except Exception:
        pass

    if newly_extracted:
        # Update cached duration for this lesson in memory + manifest file
        try:
            if ext in ('.mp4', '.m4v', '.mov') and not l_entry.get('duration_sec'):
                dur = parse_mp4_duration_seconds(dest)
                if dur > 0:
                    l_entry['duration_sec'] = dur
                    l_entry['formatted_duration'] = format_hms(dur)
                    tot_d = round(sum(float(x.get('duration_sec') or 0.0) for x in lessons), 2)
                    info['total_duration_sec'] = tot_d
                    if tot_d > 0:
                        info['formatted_duration'] = format_hms(tot_d)
                    mfile = _manifest_cache_file_for(phys_container)
                    if mfile:
                        tmp_m = mfile.with_suffix('.json.tmp')
                        tmp_m.write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
                        tmp_m.replace(mfile)
        except Exception:
            pass
        _prune_extracted_cache_lru_if_needed()

    return (dest, mime_map.get(ext, 'video/mp4'), l_entry.get('file_name') or dest.name)


# ============================================================================
# Two-Way Server + WebDAV Video Bookmark & Progress Store
# ============================================================================

def _load_all_video_bookmarks_raw() -> Dict[str, Dict[str, Any]]:
    sp = _get_video_bookmarks_store_path()
    if not sp.exists():
        return {}
    try:
        raw = json.loads(sp.read_text(encoding='utf-8-sig'))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_all_video_bookmarks_raw(store: Dict[str, Dict[str, Any]]) -> None:
    sp = _get_video_bookmarks_store_path()
    try:
        tmp = sp.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.replace(sp)
    except Exception:
        pass


def _mirror_bookmark_to_webdav(webdav_key: str, state: Dict[str, Any]) -> None:
    dav_dir = get_video_webdav_dir()
    if not dav_dir or not webdav_key:
        return
    safe_key = re.sub(r'[^a-zA-Z0-9._-]+', '_', webdav_key).strip('_')
    if not safe_key:
        return
    try:
        dest = dav_dir / f'{safe_key}.json'
        tmp = dav_dir / f'.{safe_key}.json.tmp'
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.replace(dest)
    except Exception:
        pass


def _read_webdav_bookmark_if_newer(webdav_key: str, current_epoch: float) -> Optional[Dict[str, Any]]:
    dav_dir = get_video_webdav_dir()
    if not dav_dir or not webdav_key:
        return None
    safe_key = re.sub(r'[^a-zA-Z0-9._-]+', '_', webdav_key).strip('_')
    fp = dav_dir / f'{safe_key}.json'
    if not fp.exists():
        return None
    try:
        dav_obj = json.loads(fp.read_text(encoding='utf-8-sig'))
        if isinstance(dav_obj, dict):
            dav_ep = float(dav_obj.get('updated_epoch') or 0.0)
            if dav_ep > current_epoch + 0.5:
                return dav_obj
    except Exception:
        pass
    return None


def get_all_video_bookmarks_map() -> Dict[str, Dict[str, Any]]:
    store = _load_all_video_bookmarks_raw()
    # Also fold in any newer WebDAV `<webdav_key>.json` updates written directly by Android over WebDAV
    dav_dir = get_video_webdav_dir()
    if dav_dir and dav_dir.exists():
        by_wkey = {str(v.get('webdav_key') or ''): k for k, v in store.items() if isinstance(v, dict) and v.get('webdav_key')}
        dirty = False
        try:
            for entry in os.scandir(dav_dir):
                if not entry.is_file() or not entry.name.endswith('.json') or entry.name == 'version.json':
                    continue
                wkey = entry.name[:-5]
                try:
                    dav_obj = json.loads(Path(entry.path).read_text(encoding='utf-8-sig'))
                except Exception:
                    continue
                if not isinstance(dav_obj, dict):
                    continue
                item_id = str(dav_obj.get('item_id') or by_wkey.get(wkey) or '').strip()
                if not item_id:
                    continue
                cur = store.get(item_id)
                cur_ep = float((cur or {}).get('updated_epoch') or 0.0)
                dav_ep = float(dav_obj.get('updated_epoch') or 0.0)
                if dav_ep > cur_ep + 0.5:
                    # Preserve union of named bookmarks by id
                    merged_bms = _merge_bookmark_pins((cur or {}).get('bookmarks') or [], dav_obj.get('bookmarks') or [])
                    dav_copy = dict(dav_obj)
                    dav_copy['item_id'] = item_id
                    dav_copy['webdav_key'] = wkey
                    dav_copy['bookmarks'] = merged_bms
                    store[item_id] = dav_copy
                    dirty = True
        except Exception:
            pass
        if dirty:
            with _BOOKMARKS_FILE_LOCK:
                _save_all_video_bookmarks_raw(store)
    return store


def _merge_bookmark_pins(pins_a: List[Dict[str, Any]], pins_b: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    for p in list(pins_a or []) + list(pins_b or []):
        if not isinstance(p, dict):
            continue
        pid = str(p.get('id') or '').strip()
        if not pid:
            pid = f"bm_{int(p.get('lesson_index') or 0)}_{int(float(p.get('position_sec') or 0))}"
            p = dict(p, id=pid)
        by_id[pid] = p
    merged = list(by_id.values())
    merged.sort(key=lambda x: (int(x.get('lesson_index') or 0), float(x.get('position_sec') or 0.0)))
    return merged


def get_video_bookmark(item_id: Any, title: str = '', file_path: str = '', lessons_count: int = 1) -> Dict[str, Any]:
    cid = str(item_id or '').strip()
    wkey = compute_video_webdav_key(title=title, file_path=file_path, item_id=cid)
    store = _load_all_video_bookmarks_raw()
    cur = store.get(cid)
    cur_ep = float((cur or {}).get('updated_epoch') or 0.0)
    newer_dav = _read_webdav_bookmark_if_newer(wkey, cur_ep)
    if newer_dav:
        merged_bms = _merge_bookmark_pins((cur or {}).get('bookmarks') or [], newer_dav.get('bookmarks') or [])
        cur = dict(newer_dav)
        cur['item_id'] = cid
        cur['webdav_key'] = wkey
        cur['bookmarks'] = merged_bms
        with _BOOKMARKS_FILE_LOCK:
            store[cid] = cur
            _save_all_video_bookmarks_raw(store)

    if not isinstance(cur, dict):
        return {
            'item_id': cid,
            'webdav_key': wkey,
            'lesson_index': 0,
            'lesson_number': 1,
            'lesson_title': '',
            'section_title': '',
            'position_sec': 0.0,
            'formatted_position': '0:00',
            'lesson_duration_sec': 0.0,
            'lessons_count': max(1, lessons_count),
            'completed_lessons': [],
            'progress_pct': 0.0,
            'playback_rate': 1.0,
            'bookmarks': [],
            'updated_at': '',
            'updated_epoch': 0.0,
        }
    return cur


def _compute_course_progress_pct(
    lesson_index: int,
    position_sec: float,
    lesson_duration_sec: float,
    completed_lessons: List[int],
    lessons_count: int,
) -> float:
    total_l = max(1, int(lessons_count or 1))
    comp_set = {i for i in completed_lessons if 0 <= int(i) < total_l}
    if total_l == 1:
        if 0 in comp_set:
            return 100.0
        if lesson_duration_sec > 0:
            return round(min(100.0, max(0.0, (position_sec / lesson_duration_sec) * 100.0)), 1)
        return 0.0
    frac = 0.0
    if lesson_index not in comp_set and lesson_duration_sec > 0:
        frac = min(0.95, max(0.0, position_sec / lesson_duration_sec))
    pct = ((len(comp_set) + frac) / float(total_l)) * 100.0
    return round(min(100.0, max(0.0, pct)), 1)


def save_video_position(
    *,
    item_id: str,
    title: str = '',
    file_path: str = '',
    lesson_index: int = 0,
    lesson_title: str = '',
    section_title: str = '',
    position_sec: float = 0.0,
    lesson_duration_sec: float = 0.0,
    lessons_count: int = 1,
    playback_rate: float = 1.0,
    mark_lesson_completed: Optional[bool] = None,
    completed_lessons_override: Optional[List[int]] = None,
    bookmark_label: str = '',
    bookmark_note: str = '',
) -> Dict[str, Any]:
    cid = str(item_id or '').strip()
    if not cid:
        return {'ok': False, 'error': 'item_id is required'}

    wkey = compute_video_webdav_key(title=title, file_path=file_path, item_id=cid)
    now_ep = round(time.time(), 3)
    now_iso = _dt.datetime.now(_dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    with _BOOKMARKS_FILE_LOCK:
        store = _load_all_video_bookmarks_raw()
        prev = store.get(cid) if isinstance(store.get(cid), dict) else {}
        total_l = max(1, int(lessons_count or prev.get('lessons_count') or 1))
        l_idx = max(0, min(int(lesson_index or 0), total_l - 1))
        pos = max(0.0, round(float(position_sec or 0.0), 2))
        dur = max(0.0, round(float(lesson_duration_sec or prev.get('lesson_duration_sec') or 0.0), 2))
        rate = max(0.5, min(3.0, round(float(playback_rate or prev.get('playback_rate') or 1.0), 2)))

        if completed_lessons_override is not None:
            comp_set = {int(x) for x in completed_lessons_override if 0 <= int(x) < total_l}
        else:
            comp_set = {int(x) for x in (prev.get('completed_lessons') or []) if 0 <= int(x) < total_l}

        # Auto-mark lesson completed when watched >= 90% (and at least 15s duration)
        if mark_lesson_completed is True:
            comp_set.add(l_idx)
        elif mark_lesson_completed is False:
            comp_set.discard(l_idx)
        elif dur >= 15.0 and pos >= dur * 0.90:
            comp_set.add(l_idx)

        comp_list = sorted(comp_set)
        bms = list(prev.get('bookmarks') or [])

        lbl = str(bookmark_label or '').strip()
        note = str(bookmark_note or '').strip()
        if lbl or note:
            new_pin = {
                'id': f'vbm_{uuid.uuid4().hex[:10]}',
                'lesson_index': l_idx,
                'lesson_number': l_idx + 1,
                'lesson_title': lesson_title or prev.get('lesson_title') or f'Lesson {l_idx + 1}',
                'section_title': section_title or prev.get('section_title') or '',
                'position_sec': pos,
                'formatted_position': format_hms(pos),
                'label': lbl or (note[:60] if note else 'Bookmarked Moment'),
                'note': note,
                'created_at': now_iso,
                'created_epoch': now_ep,
            }
            bms.append(new_pin)
            bms.sort(key=lambda x: (int(x.get('lesson_index') or 0), float(x.get('position_sec') or 0.0)))

        pct = _compute_course_progress_pct(l_idx, pos, dur, comp_list, total_l)
        state: Dict[str, Any] = {
            'item_id': cid,
            'webdav_key': wkey,
            'title': title or prev.get('title') or '',
            'file_path': file_path or prev.get('file_path') or '',
            'lesson_index': l_idx,
            'lesson_number': l_idx + 1,
            'lesson_title': lesson_title or prev.get('lesson_title') or f'Lesson {l_idx + 1}',
            'section_title': section_title or prev.get('section_title') or '',
            'position_sec': pos,
            'formatted_position': format_hms(pos),
            'lesson_duration_sec': dur,
            'lessons_count': total_l,
            'completed_lessons': comp_list,
            'progress_pct': pct,
            'playback_rate': rate,
            'bookmarks': bms,
            'updated_at': now_iso,
            'updated_epoch': now_ep,
        }
        store[cid] = state
        _save_all_video_bookmarks_raw(store)

    _mirror_bookmark_to_webdav(wkey, state)
    invalidate_video_catalog_cache()
    return {'ok': True, 'bookmark_state': state}


def toggle_video_lesson_completed(
    *,
    item_id: str,
    lesson_index: int,
    completed: Optional[bool] = None,
    lessons_count: int = 1,
    title: str = '',
    file_path: str = '',
) -> Dict[str, Any]:
    cid = str(item_id or '').strip()
    if not cid:
        return {'ok': False, 'error': 'item_id is required'}
    cur = get_video_bookmark(cid, title=title, file_path=file_path, lessons_count=lessons_count)
    comp_set = {int(x) for x in (cur.get('completed_lessons') or [])}
    target = (lesson_index not in comp_set) if completed is None else bool(completed)
    if target:
        comp_set.add(int(lesson_index))
    else:
        comp_set.discard(int(lesson_index))
    return save_video_position(
        item_id=cid,
        title=title or cur.get('title') or '',
        file_path=file_path or cur.get('file_path') or '',
        lesson_index=int(cur.get('lesson_index') or 0),
        lesson_title=str(cur.get('lesson_title') or ''),
        section_title=str(cur.get('section_title') or ''),
        position_sec=float(cur.get('position_sec') or 0.0),
        lesson_duration_sec=float(cur.get('lesson_duration_sec') or 0.0),
        lessons_count=max(int(lessons_count or 1), int(cur.get('lessons_count') or 1)),
        playback_rate=float(cur.get('playback_rate') or 1.0),
        completed_lessons_override=sorted(comp_set),
    )


def delete_video_bookmark_pin(item_id: str, bookmark_id: str) -> Dict[str, Any]:
    cid = str(item_id or '').strip()
    bid = str(bookmark_id or '').strip()
    if not cid or not bid:
        return {'ok': False, 'error': 'item_id and bookmark_id are required'}

    now_ep = round(time.time(), 3)
    now_iso = _dt.datetime.now(_dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    with _BOOKMARKS_FILE_LOCK:
        store = _load_all_video_bookmarks_raw()
        cur = store.get(cid)
        if not isinstance(cur, dict):
            return {'ok': True, 'bookmark_state': get_video_bookmark(cid)}
        cur['bookmarks'] = [b for b in (cur.get('bookmarks') or []) if str(b.get('id') or '') != bid]
        cur['updated_epoch'] = now_ep
        cur['updated_at'] = now_iso
        store[cid] = cur
        _save_all_video_bookmarks_raw(store)

    _mirror_bookmark_to_webdav(str(cur.get('webdav_key') or ''), cur)
    invalidate_video_catalog_cache()
    return {'ok': True, 'bookmark_state': cur}


def update_video_bookmark_pin(item_id: str, bookmark_id: str, label: str, note: str) -> Dict[str, Any]:
    cid = str(item_id or '').strip()
    bid = str(bookmark_id or '').strip()
    if not cid or not bid:
        return {'ok': False, 'error': 'item_id and bookmark_id are required'}
    now_ep = round(time.time(), 3)
    now_iso = _dt.datetime.now(_dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    with _BOOKMARKS_FILE_LOCK:
        store = _load_all_video_bookmarks_raw()
        cur = store.get(cid)
        if not isinstance(cur, dict):
            return {'ok': False, 'error': 'No bookmark state for video'}
        for b in (cur.get('bookmarks') or []):
            if str(b.get('id') or '') == bid:
                b['label'] = str(label or '').strip() or 'Bookmarked Moment'
                b['note'] = str(note or '').strip()
                break
        cur['updated_epoch'] = now_ep
        cur['updated_at'] = now_iso
        store[cid] = cur
        _save_all_video_bookmarks_raw(store)
    _mirror_bookmark_to_webdav(str(cur.get('webdav_key') or ''), cur)
    return {'ok': True, 'bookmark_state': cur}


# ============================================================================
# NAS `/videos` Discovery, DB Registration & Catalog Index
# ============================================================================

def invalidate_video_catalog_cache() -> None:
    _VIDEO_CATALOG_INDEX_CACHE['expires_at'] = 0.0


def get_all_video_custom_tags_map() -> Dict[str, List[str]]:
    sp = _get_video_custom_tags_store_path()
    if not sp.exists():
        return {}
    try:
        obj = json.loads(sp.read_text(encoding='utf-8'))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def set_video_custom_tag(item_id: str, tag: str, remove: bool = False) -> Dict[str, Any]:
    cid = str(item_id or '').strip()
    t_clean = re.sub(r'\s+', ' ', str(tag or '').strip())[:48]
    if not cid or not t_clean:
        return {'ok': False, 'error': 'item_id and tag are required'}
    tmap = get_all_video_custom_tags_map()
    cur = list(tmap.get(cid) or [])
    if remove:
        cur = [x for x in cur if x.lower() != t_clean.lower()]
    elif not any(x.lower() == t_clean.lower() for x in cur):
        cur.append(t_clean)
    tmap[cid] = cur
    sp = _get_video_custom_tags_store_path()
    try:
        tmp = sp.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(tmap, indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.replace(sp)
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}
    invalidate_video_catalog_cache()
    return {'ok': True, 'tags': cur}


def derive_video_tags(title: str, description: str, publisher: str, custom_tags: Optional[List[str]] = None) -> List[str]:
    tags: List[str] = []
    blob = f'{title} {description}'.lower()
    if 'packt' in (publisher or '').lower() or 'packt' in blob:
        tags.append('Packt Course')
    topic_rules = [
        ('Python', r'\bpython\b|shiny for python|django|fastapi'),
        ('AI & LLMs', r'\bollama\b|\bllm\b|machine learning|deep learning|generative ai|openai'),
        ('Azure & Cloud', r'\bazure\b|\baws\b|cloud|serverless|fabric|data factory'),
        ('C# & .NET', r'\bc#\b|\.net\b|asp\.net|microservices'),
        ('Web Dev', r'\bjavascript\b|\bhtml5?\b|\bcss\b|\bjquery\b|front-end|backend|responsive web'),
        ('Automation & Office', r'power automate|\bexcel\b|salesforce'),
        ('Hardware & IoT', r'raspberry pi|arduino|\biot\b'),
        ('SQL & Data', r'\bsql\b|database|data ingestion|\bfabric\b'),
    ]
    for label, pat in topic_rules:
        if re.search(pat, blob, flags=re.IGNORECASE):
            tags.append(label)
    for ct in (custom_tags or []):
        if ct and not any(t.lower() == ct.lower() for t in tags):
            tags.append(ct)
    return tags


def sync_nas_videos_to_bookdb(force_refresh: bool = False) -> Dict[str, Any]:
    """
    Scan `/videos` (`U:\\Media\\Videos`) for video course `.zip` archives, course folders,
    and standalone `.mp4`/`.mkv`/`.webm` files, registering/updating their `FileLocation` and
    `CatalogItem` rows cleanly without duplicating existing Packt Owned items.
    """
    from django.db import transaction
    from django.db.models import Q
    from .models import CatalogItem, FileLocation

    vroot = get_videos_root_dir()
    if not vroot:
        return {'ok': False, 'error': 'NAS /videos directory is not mounted'}

    skip_dirs = {'$recycle.bin', EXTRACTED_CACHE_DIRNAME.lower(), '#recycle', '@eadir'}
    candidates: List[Path] = []
    for entry in sorted(vroot.iterdir(), key=lambda p: p.name.lower()):
        name_low = entry.name.lower()
        if entry.name.startswith('.') or name_low in skip_dirs:
            continue
        if entry.is_file():
            ext = entry.suffix.lower()
            if ext in VIDEO_EXTENSIONS or ext == '.zip':
                candidates.append(entry)
        elif entry.is_dir():
            # Only include directories that actually contain playable video files
            has_vid = any(
                p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS and not p.name.startswith('.')
                for p in entry.rglob('*')
            )
            if has_vid:
                candidates.append(entry)

    existing_fls = {
        fl.file_path: fl
        for fl in FileLocation.objects.filter(
            Q(library_name='Videos') | Q(file_path__startswith='/videos/')
        ).select_related('catalog_item')
    }

    created_count = 0
    updated_count = 0
    skipped_non_video = 0
    active_paths = set()

    for phys in candidates:
        info = inspect_video_item(str(phys), force_refresh=force_refresh)
        if not info.get('ok'):
            if info.get('is_non_video_zip'):
                skipped_non_video += 1
            continue

        db_path = info['canonical_path']
        active_paths.add(db_path)
        st = phys.stat()
        f_fmt = 'ZIP' if info['container_kind'] == 'zip' else (
            'DIR' if info['container_kind'] == 'dir' else phys.suffix.lstrip('.').upper()[:16] or 'MP4'
        )
        f_hash = hashlib.sha256(f"{db_path}:{info['total_size']}:{int(st.st_mtime)}".encode('utf-8')).hexdigest()

        fl = existing_fls.get(db_path)
        isbn = info.get('isbn') or ''
        is_packt = 'packt' in phys.name.lower() or bool(isbn)
        pub_val = 'Packt Publishing' if is_packt else ''

        if fl and fl.catalog_item:
            ci = fl.catalog_item
            ci_dirty = []
            has_non_vid = FileLocation.objects.filter(catalog_item=ci).exclude(
                Q(library_name='Videos') | Q(file_path__startswith='/videos/') | Q(file_format__in=['MP4', 'MKV', 'WEBM', 'M4V', 'MOV'])
            ).exists()
            if not has_non_vid and ci.item_type != 'VIDEO':
                ci.item_type = 'VIDEO'
                ci_dirty.append('item_type')
            if info.get('description') and (not ci.description or len(ci.description.strip()) < 30):
                ci.description = info['description']
                ci_dirty.append('description')
            if info.get('authors') and info['authors'] not in ('Unknown Author', 'Packt Publishing') and (not ci.authors or ci.authors in ('Unknown Author', 'Packt Publishing')):
                ci.authors = info['authors']
                ci_dirty.append('authors')
            if pub_val and not ci.publisher:
                ci.publisher = pub_val
                ci_dirty.append('publisher')
            if isbn and not ci.isbn:
                ci.isbn = isbn
                ci_dirty.append('isbn')
            if isbn and not ci.cover_image_url and not ci.cover_thumbnail:
                ci.cover_image_url = f'https://static.packt-cdn.com/products/{isbn}/cover/smaller'
                ci_dirty.append('cover_image_url')
            if ci_dirty:
                ci.save(update_fields=ci_dirty)
                updated_count += 1
            if fl.file_size != info['total_size'] or fl.file_format != f_fmt:
                fl.file_size = info['total_size']
                fl.file_format = f_fmt
                fl.file_hash = f_hash
                fl.library_name = 'Videos'
                fl.library_path = '/videos'
                fl.save(update_fields=['file_size', 'file_format', 'file_hash', 'library_name', 'library_path'])
            continue

        # Check if an existing CatalogItem matches by ISBN (e.g. from Packt Owned Titles sync)
        target_ci = None
        if isbn:
            target_ci = CatalogItem.objects.filter(isbn=isbn).first()
        if not target_ci:
            target_ci = CatalogItem.objects.filter(
                title__iexact=info['title'],
                files__library_name='Videos',
            ).first()

        with transaction.atomic():
            if not target_ci:
                target_ci = CatalogItem.objects.create(
                    title=info['title'][:512],
                    authors=(info.get('authors') or 'Unknown Author')[:512],
                    publisher=pub_val[:256] or None,
                    isbn=isbn[:32] or None,
                    item_type='VIDEO',
                    description=info.get('description') or f"Video Course ({info['lessons_count']} lessons)",
                    cover_image_url=f'https://static.packt-cdn.com/products/{isbn}/cover/smaller' if isbn else None,
                )
                created_count += 1
            else:
                ci_dirty = []
                has_non_vid = FileLocation.objects.filter(catalog_item=target_ci).exclude(
                    Q(library_name='Videos') | Q(file_path__startswith='/videos/') | Q(file_format__in=['MP4', 'MKV', 'WEBM', 'M4V', 'MOV'])
                ).exists()
                if not has_non_vid and target_ci.item_type != 'VIDEO':
                    target_ci.item_type = 'VIDEO'
                    ci_dirty.append('item_type')
                if info.get('description') and (not target_ci.description or len(target_ci.description.strip()) < 30):
                    target_ci.description = info['description']
                    ci_dirty.append('description')
                if isbn and not target_ci.cover_image_url and not target_ci.cover_thumbnail:
                    target_ci.cover_image_url = f'https://static.packt-cdn.com/products/{isbn}/cover/smaller'
                    ci_dirty.append('cover_image_url')
                if ci_dirty:
                    target_ci.save(update_fields=ci_dirty)

            FileLocation.objects.update_or_create(
                file_path=db_path,
                defaults={
                    'catalog_item': target_ci,
                    'file_name': phys.name[:512],
                    'file_size': info['total_size'],
                    'file_format': f_fmt,
                    'file_hash': f_hash,
                    'library_name': 'Videos',
                    'library_path': '/videos',
                    'last_added_at': _dt.datetime.fromtimestamp(st.st_mtime, tz=_dt.timezone.utc),
                },
            )

    invalidate_video_catalog_cache()
    return {
        'ok': True,
        'scanned': len(candidates),
        'active_videos': len(active_paths),
        'created': created_count,
        'updated': updated_count,
        'skipped_non_video_zips': skipped_non_video,
    }


def is_catalog_item_video(item: Any) -> bool:
    try:
        if getattr(item, 'item_type', '') == 'VIDEO':
            return True
        for fl in item.files.all():
            fp = str(fl.file_path or '').replace('\\', '/')
            if fl.library_name == 'Videos' or fp.startswith('/videos/') or '/Media/Videos/' in fp:
                return True
            if (fl.file_format or '').upper() in ('MP4', 'MKV', 'WEBM', 'M4V', 'MOV'):
                return True
    except Exception:
        pass
    return False


def get_video_shelf_item_ids(sync_if_empty: bool = True) -> List[str]:
    idx = get_video_catalog_index(force_refresh=False, sync_if_empty=sync_if_empty)
    return [r['id'] for r in idx['rows']]


def get_video_catalog_index(force_refresh: bool = False, sync_if_empty: bool = True) -> Dict[str, Any]:
    from django.db.models import Q
    from .models import FileLocation

    now = time.time()
    if not force_refresh and _VIDEO_CATALOG_INDEX_CACHE['data'] is not None and now < _VIDEO_CATALOG_INDEX_CACHE['expires_at']:
        return _VIDEO_CATALOG_INDEX_CACHE['data']

    if force_refresh:
        sync_nas_videos_to_bookdb(force_refresh=False)

    fl_qs = list(
        FileLocation.objects.filter(
            Q(library_name='Videos') | Q(file_path__startswith='/videos/') | Q(file_format__in=['MP4', 'MKV', 'WEBM', 'M4V'])
        ).select_related('catalog_item')
    )
    if not fl_qs and sync_if_empty:
        sync_nas_videos_to_bookdb(force_refresh=False)
        fl_qs = list(
            FileLocation.objects.filter(
                Q(library_name='Videos') | Q(file_path__startswith='/videos/') | Q(file_format__in=['MP4', 'MKV', 'WEBM', 'M4V'])
            ).select_related('catalog_item')
        )

    from .opds import get_interesting_item_ids
    interesting_ids = set(get_interesting_item_ids())
    interesting_rank = {cid: idx for idx, cid in enumerate(get_interesting_item_ids())}
    bm_map = get_all_video_bookmarks_map()
    custom_tags_map = get_all_video_custom_tags_map()

    by_item_id: Dict[str, FileLocation] = {}
    for fl in fl_qs:
        if not fl.catalog_item_id:
            continue
        cid = str(fl.catalog_item_id)
        if cid not in by_item_id:
            by_item_id[cid] = fl

    rows: List[Dict[str, Any]] = []
    tag_counts: Dict[str, int] = {}
    author_counts: Dict[str, int] = {}
    publisher_counts: Dict[str, int] = {}

    for cid, fl in by_item_id.items():
        ci = fl.catalog_item
        info = inspect_video_item(fl.file_path)
        if not info.get('ok'):
            continue

        bm = bm_map.get(cid) or {}
        wkey = compute_video_webdav_key(title=ci.title or info['title'], file_path=fl.file_path, item_id=cid)
        custom_tags = custom_tags_map.get(cid) or []
        title_val = ci.title or info['title']
        authors_val = (ci.authors if ci.authors and ci.authors != 'Unknown Author' else info.get('authors')) or 'Unknown Author'
        pub_val = ci.publisher or ('Packt Publishing' if 'packt' in fl.file_name.lower() else '')
        desc_val = (ci.description or info.get('description') or '')[:500]
        tags_list = derive_video_tags(title_val, desc_val, pub_val, custom_tags)

        for t in tags_list:
            tag_counts[t] = tag_counts.get(t, 0) + 1
        if authors_val and authors_val != 'Unknown Author':
            author_counts[authors_val] = author_counts.get(authors_val, 0) + 1
        if pub_val:
            publisher_counts[pub_val] = publisher_counts.get(pub_val, 0) + 1

        lessons_cnt = int(info.get('lessons_count') or 1)
        comp_lessons = [int(x) for x in (bm.get('completed_lessons') or []) if 0 <= int(x) < lessons_cnt]
        pct = float(bm.get('progress_pct') or 0.0)
        updated_ep = float(bm.get('updated_epoch') or 0.0)
        added_dt = fl.last_added_at or fl.file_modified_at or ci.created_at
        added_ep = float(added_dt.timestamp()) if added_dt else 0.0
        is_int = cid in interesting_ids

        cover_url = f'/mylibrary/opds/cover/{cid}.jpg' if ci.cover_thumbnail else (
            ci.cover_image_url or f'/mylibrary/opds/cover/{cid}.jpg'
        )

        rows.append({
            'id': cid,
            'webdav_key': wkey,
            'title': title_val,
            'authors': authors_val,
            'publisher': pub_val,
            'isbn': ci.isbn or info.get('isbn') or '',
            'cover_url': cover_url,
            'file_path': info['canonical_path'],
            'container_kind': info['container_kind'],
            'total_size': info['total_size'],
            'total_duration_sec': info.get('total_duration_sec') or 0.0,
            'formatted_duration': info.get('formatted_duration') or '',
            'sections_count': info.get('sections_count') or 1,
            'lessons_count': lessons_cnt,
            'companion_pdfs_count': len(info.get('companion_pdfs') or []),
            'description_snippet': desc_val,
            'pub_year': ci.pub_date.year if ci.pub_date else None,
            'is_interesting': is_int,
            'interesting_rank': interesting_rank.get(cid, 999999),
            'tags': tags_list,
            'progress_pct': pct,
            'lesson_index': int(bm.get('lesson_index') or 0),
            'lesson_number': int(bm.get('lesson_index') or 0) + 1,
            'lesson_title': str(bm.get('lesson_title') or ''),
            'position_sec': float(bm.get('position_sec') or 0.0),
            'formatted_position': format_hms(float(bm.get('position_sec') or 0.0)),
            'completed_lessons_count': len(comp_lessons),
            'bookmarks_count': len(bm.get('bookmarks') or []),
            'updated_epoch': updated_ep,
            'added_epoch': added_ep,
            'created_epoch': float(ci.created_at.timestamp()) if ci.created_at else 0.0,
        })

    in_prog_cnt = sum(1 for r in rows if 0.0 < r['progress_pct'] < 99.5 or (r['position_sec'] > 5 and r['progress_pct'] < 99.5))
    comp_cnt = sum(1 for r in rows if r['progress_pct'] >= 99.5)
    int_cnt = sum(1 for r in rows if r['is_interesting'])
    cutoff_30d = now - 30 * 86400
    recent_cnt = sum(1 for r in rows if r['added_epoch'] >= cutoff_30d)

    shelves = {
        'total_count': len(rows),
        'in_progress_count': in_prog_cnt,
        'completed_count': comp_cnt,
        'interesting_count': int_cnt,
        'recent_30d_count': recent_cnt,
        'tags': [{'name': k, 'count': v} for k, v in sorted(tag_counts.items(), key=lambda x: (-x[1], x[0].lower()))],
        'authors': [{'name': k, 'count': v} for k, v in sorted(author_counts.items(), key=lambda x: (-x[1], x[0].lower()))],
        'publishers': [{'name': k, 'count': v} for k, v in sorted(publisher_counts.items(), key=lambda x: (-x[1], x[0].lower()))],
    }

    data = {'rows': rows, 'shelves': shelves}
    _VIDEO_CATALOG_INDEX_CACHE['data'] = data
    _VIDEO_CATALOG_INDEX_CACHE['expires_at'] = now + 120.0
    return data
