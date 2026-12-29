"""
Standalone On-Demand MP3 / Music Jukebox backend (`catalog/mp3_music.py`).

Completely isolated from `CatalogItem` (BookDB) so tens of thousands of songs never pollute
book/author searches or enrichment queues, while reusing `mylibrary-web` auth, LAN/external
routing, on-demand `.zip` track streaming with HTTP 206 Byte-Range seeking, cover art extraction,
OTA `MyLibraryMusic.apk` updates, and 1-click "Move to Audiobooks" triage.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import struct
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

AUDIO_EXTENSIONS = ('.mp3', '.m4a', '.flac', '.ogg', '.opus', '.wav', '.aac')
COVER_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.webp')

AUDIO_MIME_TYPES = {
    '.mp3': 'audio/mpeg',
    '.m4a': 'audio/mp4',
    '.aac': 'audio/aac',
    '.flac': 'audio/flac',
    '.ogg': 'audio/ogg',
    '.opus': 'audio/ogg',
    '.wav': 'audio/wav',
}

MUSIC_EXTRACTED_CACHE_MAX_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB LRU cache for single-track zip streaming

_MUSIC_INDEX_CACHE: Dict[str, Any] = {
    'expires_at': 0.0,
    'sig': None,
    'data': None,
    '_refreshing': False,
}
_INDEX_BUILD_LOCK = threading.Lock()
_TRACK_EXTRACT_LOCKS: Dict[str, threading.Lock] = {}
_TRACK_EXTRACT_GUARD = threading.Lock()


def get_mp3_roots() -> List[Tuple[str, Path]]:
    """Return active `(mount_key, Path)` roots for MP3 Files and Music."""
    roots: List[Tuple[str, Path]] = []
    seen_real: set[str] = set()

    for key, candidates in (
        (
            'mp3s',
            (
                Path('/mp3s'),
                Path('/volume1/common/Media/MP3 Files (.mp3)'),
                Path(r'U:\Media\MP3 Files (.mp3)'),
            ),
        ),
        (
            'music',
            (
                Path('/music'),
                Path('/volume1/common/Media/Music'),
                Path(r'U:\Media\Music'),
            ),
        ),
    ):
        for cand in candidates:
            try:
                if cand.exists() and cand.is_dir():
                    rk = str(cand.resolve())
                    if rk not in seen_real:
                        seen_real.add(rk)
                        roots.append((key, cand))
                    break
            except Exception:
                continue
    return roots


def get_music_webdav_dir() -> Optional[Path]:
    for parent in (
        Path('/webdav/Apps'),
        Path('/volume1/common/webdav/Apps'),
        Path(r'U:\webdav\Apps'),
    ):
        try:
            if parent.exists() and parent.is_dir():
                mdir = parent / 'Music'
                mdir.mkdir(parents=True, exist_ok=True)
                return mdir
        except Exception:
            continue
    return None


def _get_music_state_dir() -> Path:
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
    return Path('/tmp')


def _get_music_index_cache_path() -> Path:
    return _get_music_state_dir() / '.mylibrary_music_index_v1.json'


def _get_music_extracted_cache_dir() -> Path:
    d = _get_music_state_dir() / '.music_extracted_cache'
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        d = Path('/tmp/mylibrary_music_extracted_cache')
        d.mkdir(parents=True, exist_ok=True)
    return d


def _get_music_cover_cache_dir() -> Path:
    d = _get_music_state_dir() / '.music_cover_cache'
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        d = Path('/tmp/mylibrary_music_cover_cache')
        d.mkdir(parents=True, exist_ok=True)
    return d


def _stable_id(raw: str) -> str:
    return hashlib.sha1(raw.encode('utf-8', errors='ignore')).hexdigest()[:16]


def _compute_roots_signature(roots: List[Tuple[str, Path]]) -> Tuple[Any, ...]:
    sig_parts = []
    for key, rpath in roots:
        try:
            st = rpath.stat()
            entries = [e.name for e in os.scandir(rpath) if not e.name.startswith(('.', '@', '$'))]
            sig_parts.append((key, round(st.st_mtime, 1), len(entries)))
        except Exception:
            sig_parts.append((key, 0.0, 0))
    return tuple(sig_parts)


def parse_id3v2_metadata(raw: bytes, extract_apic: bool = False) -> Dict[str, Any]:
    """Fast pure-Python ID3v2.2 / v2.3 / v2.4 header parser for Artist, Title, Album, Genre, Year, Track, and APIC."""
    out: Dict[str, Any] = {}
    if len(raw) < 10 or raw[:3] != b'ID3':
        return out
    ver = raw[3]
    flags = raw[5]
    tag_size = ((raw[6] & 0x7F) << 21) | ((raw[7] & 0x7F) << 14) | ((raw[8] & 0x7F) << 7) | (raw[9] & 0x7F)
    end = min(len(raw), 10 + tag_size)
    pos = 10
    if (flags & 0x40) and pos + 4 <= end:
        try:
            ext_sz = struct.unpack('>I', raw[pos : pos + 4])[0]
            pos += ext_sz
        except Exception:
            return out

    while pos + 10 <= end:
        if ver == 2:
            fid = raw[pos : pos + 3].decode('latin1', 'ignore')
            fsz = (raw[pos + 3] << 16) | (raw[pos + 4] << 8) | raw[pos + 5]
            hdr = 6
        else:
            fid = raw[pos : pos + 4].decode('latin1', 'ignore')
            if ver == 4:
                fsz = (
                    ((raw[pos + 4] & 0x7F) << 21)
                    | ((raw[pos + 5] & 0x7F) << 14)
                    | ((raw[pos + 6] & 0x7F) << 7)
                    | (raw[pos + 7] & 0x7F)
                )
            else:
                fsz = struct.unpack('>I', raw[pos + 4 : pos + 8])[0]
            hdr = 10

        if not fid.strip('\x00') or fsz <= 0:
            break
        frame_end = pos + hdr + fsz
        if frame_end > len(raw):
            break
        payload = raw[pos + hdr : frame_end]
        pos = frame_end

        if fid in ('TIT2', 'TT2', 'TPE1', 'TP1', 'TALB', 'TAL', 'TCON', 'TCO', 'TYER', 'TYE', 'TDRC', 'TRCK', 'TRK'):
            if not payload:
                continue
            enc = payload[0]
            btxt = payload[1:]
            try:
                if enc == 0:
                    val = btxt.decode('latin1', 'ignore')
                elif enc in (1, 2):
                    val = btxt.decode('utf-16', 'ignore')
                else:
                    val = btxt.decode('utf-8', 'ignore')
                val = re.sub(r'\s+', ' ', val.replace('\x00', ' ')).strip()
            except Exception:
                val = ''
            if not val:
                continue
            if fid in ('TIT2', 'TT2'):
                out['title'] = val
            elif fid in ('TPE1', 'TP1'):
                out['artist'] = val
            elif fid in ('TALB', 'TAL'):
                out['album'] = val
            elif fid in ('TCON', 'TCO'):
                out['genre'] = re.sub(r'^\(\d+\)', '', val).strip() or val
            elif fid in ('TYER', 'TYE', 'TDRC'):
                m_yr = re.search(r'\b((?:19|20)\d{2})\b', val)
                if m_yr:
                    out['year'] = m_yr.group(1)
            elif fid in ('TRCK', 'TRK'):
                m_tr = re.match(r'(\d+)', val)
                if m_tr:
                    out['track_num'] = int(m_tr.group(1))
        elif extract_apic and fid in ('APIC', 'PIC') and 'apic_bytes' not in out:
            try:
                if fid == 'PIC':
                    # enc(1) + fmt(3) + pic_type(1) + desc(\x00) + img_data
                    nul = payload.find(b'\x00', 5)
                    img_data = payload[nul + 1 :] if nul != -1 else payload[5:]
                else:
                    enc = payload[0]
                    mime_end = payload.find(b'\x00', 1)
                    if mime_end == -1:
                        continue
                    idx_p = mime_end + 2  # skip null + picture_type(1)
                    if enc in (1, 2):
                        desc_end = payload.find(b'\x00\x00', idx_p)
                        img_data = payload[desc_end + 2 :] if desc_end != -1 else b''
                    else:
                        desc_end = payload.find(b'\x00', idx_p)
                        img_data = payload[desc_end + 1 :] if desc_end != -1 else b''
                if len(img_data) >= 512 and (
                    img_data[:3] == b'\xff\xd8\xff'
                    or img_data[:8] == b'\x89PNG\r\n\x1a\n'
                    or img_data[:4] == b'RIFF'
                ):
                    out['apic_bytes'] = img_data
            except Exception:
                pass
    return out


def _clean_display_token(s: str) -> str:
    s = str(s or '').replace('_', ' ').strip(' -._')
    return re.sub(r'\s+', ' ', s).strip()


def parse_track_filename_heuristics(filename: str, fallback_artist: str = '', fallback_album: str = '') -> Dict[str, Any]:
    """
    Parse common MP3 naming patterns cleanly:
      - `1985 - 67 - Elton John - Nikita.mp3` -> year=1985, track=67, artist=Elton John, title=Nikita
      - `Coldplay - Viva La Vida - Disco - 2008.mp3` -> artist=Coldplay, title=Viva La Vida, genre=Disco, year=2008
      - `01 - Track Title.mp3` -> track=1, title=Track Title
      - `Artist - Title.mp3` -> artist=Artist, title=Title
    """
    stem = os.path.splitext(os.path.basename(filename))[0]
    stem_sp = re.sub(r'\s+', ' ', stem.replace('_', ' ')).strip()
    parts = [p.strip() for p in stem_sp.split(' - ') if p.strip()]

    artist = fallback_artist
    title = stem_sp
    genre = ''
    year = ''
    track_num = 0

    # Pattern 1: YYYY - NN - Artist - Title
    if len(parts) >= 4 and re.fullmatch(r'(?:19|20)\d{2}', parts[0]) and re.fullmatch(r'\d{1,3}', parts[1]):
        year = parts[0]
        track_num = int(parts[1])
        artist = parts[2]
        title = ' - '.join(parts[3:])
    # Pattern 2: Artist - Title - Genre - YYYY (or trailing empty `- .mp3`)
    elif len(parts) == 4 and (re.fullmatch(r'(?:19|20)\d{2}', parts[3]) or not parts[3]):
        artist = parts[0]
        title = parts[1]
        genre = parts[2]
        year = parts[3]
    elif len(parts) == 3 and stem_sp.endswith('-'):
        artist = parts[0]
        title = parts[1]
        genre = parts[2]
    # Pattern 3: Artist - NN - Title - Genre - YYYY
    elif len(parts) >= 5 and re.fullmatch(r'\d{1,3}', parts[1]) and re.fullmatch(r'(?:19|20)\d{2}', parts[-1]):
        artist = parts[0]
        track_num = int(parts[1])
        title = ' - '.join(parts[2:-2])
        genre = parts[-2]
        year = parts[-1]
    # Pattern 4: NN - Artist - Title OR Artist - NN - Title
    elif len(parts) == 3 and re.fullmatch(r'\d{1,3}', parts[0]):
        track_num = int(parts[0])
        artist = parts[1]
        title = parts[2]
    elif len(parts) == 3 and re.fullmatch(r'\d{1,3}', parts[1]):
        artist = parts[0]
        track_num = int(parts[1])
        title = parts[2]
    # Pattern 5: NN - Title
    elif len(parts) == 2 and re.fullmatch(r'\d{1,3}', parts[0]):
        track_num = int(parts[0])
        title = parts[1]
    # Pattern 6: Artist - Title
    elif len(parts) >= 2:
        if not fallback_artist:
            artist = parts[0]
            title = ' - '.join(parts[1:])
        else:
            # Inside an album folder, `01. Song` or `Artist - Song`
            if parts[0].lower() == fallback_artist.lower():
                title = ' - '.join(parts[1:])
            else:
                artist = parts[0]
                title = ' - '.join(parts[1:])
    else:
        m_lead = re.match(r'^(\d{1,3})[\s._-]+(.+)$', stem_sp)
        if m_lead:
            track_num = int(m_lead.group(1))
            title = m_lead.group(2).strip()

    return {
        'title': _clean_display_token(title) or stem,
        'artist': _clean_display_token(artist) or _clean_display_token(fallback_artist) or 'Unknown Artist',
        'album': _clean_display_token(fallback_album) or 'Loose Singles',
        'genre': _clean_display_token(genre),
        'year': year,
        'track_num': track_num,
    }


def parse_album_container_name(raw_name: str) -> Tuple[str, str, str]:
    """Parse `(artist, album_title, year)` from a folder or `.zip` filename."""
    stem = re.sub(r'\.zip$', '', raw_name, flags=re.I).strip()
    # Strip scene release suffix like `-2008-WRE`, `-Retail-1988`, `(Remastered)-2003`
    m_yr = re.search(r'\b((?:19|20)\d{2})\b', stem)
    year = m_yr.group(1) if m_yr else ''

    clean = re.sub(r'-(?:19|20)\d{2}-[A-Za-z0-9]{2,8}$', '', stem)
    clean = re.sub(r'-(?:Retail|Proper|Reissue|Recycled)(?:-(?:19|20)\d{2})?$', '', clean, flags=re.I)
    clean = clean.replace('_', ' ').strip(' -._')
    clean = re.sub(r'\s+', ' ', clean)

    if ' - ' in clean:
        parts = [p.strip() for p in clean.split(' - ') if p.strip()]
        if len(parts) >= 2:
            if re.fullmatch(r'(?:19|20)\d{2}|\d{1,3}', parts[0]) and len(parts) >= 3:
                return parts[1], ' - '.join(parts[2:]), year
            return parts[0], ' - '.join(parts[1:]), year

    # Scene hyphen format: `ACDC-Back In Black-1980` or `David.Bowie-1993-Black.Tie.White.Noise`
    if '-' in stem:
        hy_parts = [p.replace('.', ' ').replace('_', ' ').strip() for p in stem.split('-') if p.strip()]
        hy_parts = [p for p in hy_parts if not re.fullmatch(r'(?:retail|remastered|reissue|proper|[a-z0-9]{2,4})', p, flags=re.I) or len(hy_parts) <= 2]
        if len(hy_parts) >= 2:
            artist_p = hy_parts[0]
            rest = [p for p in hy_parts[1:] if not re.fullmatch(r'(?:19|20)\d{2}', p)]
            if artist_p and rest:
                return _clean_display_token(artist_p), _clean_display_token(' - '.join(rest)), year

    return 'Various Artists', _clean_display_token(clean) or raw_name, year


def _estimate_duration_sec(size_bytes: int, ext: str) -> int:
    if size_bytes <= 0:
        return 0
    ext_l = ext.lower()
    if ext_l == '.flac':
        kbps = 850
    elif ext_l == '.wav':
        kbps = 1411
    else:
        kbps = 192
    return max(1, int(round((size_bytes * 8) / (kbps * 1000.0))))


def _format_mmss(sec: int) -> str:
    if sec <= 0:
        return ''
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f'{h}:{m:02d}:{s:02d}' if h > 0 else f'{m}:{s:02d}'


def _build_music_index_sync() -> Dict[str, Any]:
    roots = get_mp3_roots()
    sig = _compute_roots_signature(roots)

    albums: List[Dict[str, Any]] = []
    tracks: List[Dict[str, Any]] = []
    album_lookup: Dict[str, Dict[str, Any]] = {}
    track_lookup: Dict[str, Dict[str, Any]] = {}

    singles_tracks: List[Dict[str, Any]] = []
    singles_root_key = roots[0][0] if roots else 'mp3s'
    singles_album_id = _stable_id('__loose_singles__')

    for root_key, root_path in roots:
        try:
            entries = sorted(os.scandir(root_path), key=lambda e: e.name.lower())
        except Exception:
            continue

        for entry in entries:
            name = entry.name
            if name.startswith(('.', '._', '@', '$')):
                continue

            try:
                st = entry.stat()
            except Exception:
                continue

            # 1. Loose top-level audio files -> Loose Singles + per-track catalog
            if entry.is_file() and os.path.splitext(name)[1].lower() in AUDIO_EXTENSIONS:
                ext = os.path.splitext(name)[1].lower()
                id3: Dict[str, Any] = {}
                if ext == '.mp3':
                    try:
                        with open(entry.path, 'rb') as fp:
                            id3 = parse_id3v2_metadata(fp.read(16384), extract_apic=False)
                    except Exception:
                        id3 = {}
                heur = parse_track_filename_heuristics(name, fallback_artist='', fallback_album='Loose Singles')
                t_title = id3.get('title') or heur['title']
                t_artist = id3.get('artist') or heur['artist']
                t_album = id3.get('album') or 'Loose Singles'
                t_genre = id3.get('genre') or heur['genre']
                t_year = id3.get('year') or heur['year']
                t_num = id3.get('track_num') or heur['track_num']
                dur_s = _estimate_duration_sec(st.st_size, ext)
                tid = _stable_id(f'{root_key}::file::{name}')

                tr_obj = {
                    'id': tid,
                    'album_id': singles_album_id,
                    'title': t_title,
                    'artist': t_artist,
                    'album': t_album,
                    'genre': t_genre,
                    'year': t_year,
                    'track_num': t_num,
                    'size_bytes': st.st_size,
                    'duration_sec': dur_s,
                    'duration_label': _format_mmss(dur_s),
                    'format': ext.lstrip('.').upper(),
                    'container_kind': 'file',
                    'root_key': root_key,
                    'rel_path': name,
                    'inner_path': '',
                    'mtime': round(st.st_mtime, 1),
                    'stream_url': f'/mylibrary/api/music/stream/?track_id={tid}',
                    'cover_url': f'/mylibrary/api/music/cover/?track_id={tid}',
                }
                singles_tracks.append(tr_obj)
                tracks.append(tr_obj)
                track_lookup[tid] = tr_obj

            # 2. Album Directory
            elif entry.is_dir():
                dir_audio_files: List[Tuple[str, Path, int]] = []
                has_cover_img = False
                for r_sub, d_sub, f_sub in os.walk(entry.path):
                    d_sub[:] = [d for d in d_sub if not d.startswith(('.', '@', '$'))]
                    for fn in sorted(f_sub):
                        if fn.startswith(('._', '.')):
                            continue
                        f_ext = os.path.splitext(fn)[1].lower()
                        full_p = Path(r_sub) / fn
                        rel_inside = os.path.relpath(str(full_p), entry.path).replace('\\', '/')
                        if f_ext in AUDIO_EXTENSIONS:
                            try:
                                dir_audio_files.append((rel_inside, full_p, full_p.stat().st_size))
                            except Exception:
                                continue
                        elif f_ext in COVER_IMAGE_EXTENSIONS:
                            has_cover_img = True

                if not dir_audio_files:
                    continue

                fb_artist, fb_album, fb_year = parse_album_container_name(name)
                first_id3: Dict[str, Any] = {}
                if dir_audio_files[0][1].suffix.lower() == '.mp3':
                    try:
                        with open(dir_audio_files[0][1], 'rb') as fp:
                            first_id3 = parse_id3v2_metadata(fp.read(16384), extract_apic=False)
                    except Exception:
                        first_id3 = {}

                alb_artist = first_id3.get('artist') or fb_artist
                alb_title = first_id3.get('album') or fb_album
                alb_genre = first_id3.get('genre') or ''
                alb_year = first_id3.get('year') or fb_year
                aid = _stable_id(f'{root_key}::folder::{name}')
                cov_url = f'/mylibrary/api/music/cover/?album_id={aid}'

                alb_track_ids: List[str] = []
                tot_bytes = 0
                tot_dur = 0
                for idx_t, (rel_in, full_f, f_sz) in enumerate(dir_audio_files, 1):
                    ext_f = full_f.suffix.lower()
                    heur = parse_track_filename_heuristics(rel_in, fallback_artist=alb_artist, fallback_album=alb_title)
                    dur_s = _estimate_duration_sec(f_sz, ext_f)
                    tid = _stable_id(f'{root_key}::folder::{name}::{rel_in}')
                    tr_obj = {
                        'id': tid,
                        'album_id': aid,
                        'title': heur['title'],
                        'artist': heur['artist'] if heur['artist'] != 'Unknown Artist' else alb_artist,
                        'album': alb_title,
                        'genre': alb_genre or heur['genre'],
                        'year': alb_year or heur['year'],
                        'track_num': heur['track_num'] or idx_t,
                        'size_bytes': f_sz,
                        'duration_sec': dur_s,
                        'duration_label': _format_mmss(dur_s),
                        'format': ext_f.lstrip('.').upper(),
                        'container_kind': 'folder',
                        'root_key': root_key,
                        'rel_path': name,
                        'inner_path': rel_in,
                        'mtime': round(st.st_mtime, 1),
                        'stream_url': f'/mylibrary/api/music/stream/?track_id={tid}',
                        'cover_url': cov_url,
                    }
                    tracks.append(tr_obj)
                    track_lookup[tid] = tr_obj
                    alb_track_ids.append(tid)
                    tot_bytes += f_sz
                    tot_dur += dur_s

                alb_obj = {
                    'id': aid,
                    'title': alb_title,
                    'artist': alb_artist,
                    'genre': alb_genre,
                    'year': alb_year,
                    'container_kind': 'folder',
                    'root_key': root_key,
                    'rel_path': name,
                    'tracks_count': len(alb_track_ids),
                    'track_ids': alb_track_ids,
                    'total_bytes': tot_bytes,
                    'duration_sec': tot_dur,
                    'duration_label': _format_mmss(tot_dur),
                    'has_cover_hint': has_cover_img,
                    'cover_url': cov_url,
                    'mtime': round(st.st_mtime, 1),
                }
                albums.append(alb_obj)
                album_lookup[aid] = alb_obj

            # 3. `.zip` Album Archive
            elif entry.is_file() and name.lower().endswith('.zip'):
                try:
                    with zipfile.ZipFile(entry.path, 'r') as zf:
                        infos = [
                            i for i in zf.infolist()
                            if not i.is_dir() and not os.path.basename(i.filename).startswith(('._', '.'))
                        ]
                        aud_infos = sorted(
                            [i for i in infos if os.path.splitext(i.filename)[1].lower() in AUDIO_EXTENSIONS],
                            key=lambda i: i.filename.lower(),
                        )
                        if not aud_infos:
                            continue
                        has_cover_img = any(os.path.splitext(i.filename)[1].lower() in COVER_IMAGE_EXTENSIONS for i in infos)
                        fb_artist, fb_album, fb_year = parse_album_container_name(name)
                        first_id3 = {}
                        # Only decompress inner MP3 header if container name lacked an explicit artist
                        if fb_artist == 'Various Artists' and aud_infos[0].filename.lower().endswith('.mp3'):
                            try:
                                with zf.open(aud_infos[0], 'r') as zfp:
                                    first_id3 = parse_id3v2_metadata(zfp.read(4096), extract_apic=False)
                            except Exception:
                                first_id3 = {}
                except Exception:
                    continue
                alb_artist = first_id3.get('artist') or fb_artist
                alb_title = first_id3.get('album') or fb_album
                alb_genre = first_id3.get('genre') or ''
                alb_year = first_id3.get('year') or fb_year
                aid = _stable_id(f'{root_key}::zip::{name}')
                cov_url = f'/mylibrary/api/music/cover/?album_id={aid}'

                alb_track_ids = []
                tot_bytes = 0
                tot_dur = 0
                for idx_t, zinfo in enumerate(aud_infos, 1):
                    ext_z = os.path.splitext(zinfo.filename)[1].lower()
                    heur = parse_track_filename_heuristics(zinfo.filename, fallback_artist=alb_artist, fallback_album=alb_title)
                    dur_s = _estimate_duration_sec(zinfo.file_size, ext_z)
                    tid = _stable_id(f'{root_key}::zip::{name}::{zinfo.filename}')
                    tr_obj = {
                        'id': tid,
                        'album_id': aid,
                        'title': heur['title'],
                        'artist': heur['artist'] if heur['artist'] != 'Unknown Artist' else alb_artist,
                        'album': alb_title,
                        'genre': alb_genre or heur['genre'],
                        'year': alb_year or heur['year'],
                        'track_num': heur['track_num'] or idx_t,
                        'size_bytes': zinfo.file_size,
                        'duration_sec': dur_s,
                        'duration_label': _format_mmss(dur_s),
                        'format': ext_z.lstrip('.').upper(),
                        'container_kind': 'zip',
                        'root_key': root_key,
                        'rel_path': name,
                        'inner_path': zinfo.filename,
                        'mtime': round(st.st_mtime, 1),
                        'stream_url': f'/mylibrary/api/music/stream/?track_id={tid}',
                        'cover_url': cov_url,
                    }
                    tracks.append(tr_obj)
                    track_lookup[tid] = tr_obj
                    alb_track_ids.append(tid)
                    tot_bytes += zinfo.file_size
                    tot_dur += dur_s

                alb_obj = {
                    'id': aid,
                    'title': alb_title,
                    'artist': alb_artist,
                    'genre': alb_genre,
                    'year': alb_year,
                    'container_kind': 'zip',
                    'root_key': root_key,
                    'rel_path': name,
                    'tracks_count': len(alb_track_ids),
                    'track_ids': alb_track_ids,
                    'total_bytes': tot_bytes,
                    'duration_sec': tot_dur,
                    'duration_label': _format_mmss(tot_dur),
                    'has_cover_hint': has_cover_img,
                    'cover_url': cov_url,
                    'mtime': round(st.st_mtime, 1),
                }
                albums.append(alb_obj)
                album_lookup[aid] = alb_obj

    if singles_tracks:
        singles_tracks.sort(key=lambda t: (t['artist'].lower(), t['title'].lower()))
        s_bytes = sum(t['size_bytes'] for t in singles_tracks)
        s_dur = sum(t['duration_sec'] for t in singles_tracks)
        singles_alb = {
            'id': singles_album_id,
            'title': 'Loose MP3 Singles',
            'artist': 'Various Artists',
            'genre': 'Mixed Singles',
            'year': '',
            'container_kind': 'singles',
            'root_key': singles_root_key,
            'rel_path': '',
            'tracks_count': len(singles_tracks),
            'track_ids': [t['id'] for t in singles_tracks],
            'total_bytes': s_bytes,
            'duration_sec': s_dur,
            'duration_label': _format_mmss(s_dur),
            'has_cover_hint': False,
            'cover_url': '',
            'mtime': max((t['mtime'] for t in singles_tracks), default=0.0),
        }
        albums.insert(0, singles_alb)
        album_lookup[singles_album_id] = singles_alb

    # Build aggregated Artists & Genres facets
    artist_counts: Dict[str, Dict[str, Any]] = {}
    genre_counts: Dict[str, int] = {}
    for tr in tracks:
        art = (tr.get('artist') or 'Unknown Artist').strip()
        art_key = art.lower()
        ent = artist_counts.get(art_key)
        if ent is None:
            ent = {'name': art, 'tracks_count': 0, 'albums_set': set()}
            artist_counts[art_key] = ent
        ent['tracks_count'] += 1
        ent['albums_set'].add(tr['album_id'])

        gen = (tr.get('genre') or '').strip()
        if gen and len(gen) <= 40:
            genre_counts[gen] = genre_counts.get(gen, 0) + 1

    artists_list = sorted(
        [
            {
                'name': v['name'],
                'tracks_count': v['tracks_count'],
                'albums_count': len(v['albums_set']),
            }
            for v in artist_counts.values()
        ],
        key=lambda x: (-x['tracks_count'], x['name'].lower()),
    )
    genres_list = [
        {'name': g, 'count': c}
        for g, c in sorted(genre_counts.items(), key=lambda x: (-x[1], x[0].lower()))[:80]
    ]

    summary = {
        'total_tracks': len(tracks),
        'total_albums': len(albums),
        'total_artists': len(artists_list),
        'singles_count': len(singles_tracks),
        'zip_albums_count': sum(1 for a in albums if a['container_kind'] == 'zip'),
        'folder_albums_count': sum(1 for a in albums if a['container_kind'] == 'folder'),
        'genres': genres_list,
    }

    disk_payload = {
        'saved_at': time.time(),
        'sig': [list(s) for s in sig],
        'summary': summary,
        'albums': albums,
        'tracks': tracks,
        'artists': artists_list,
    }
    cache_p = _get_music_index_cache_path()
    try:
        tmp_p = cache_p.with_suffix(f'.tmp.{os.getpid()}')
        tmp_p.write_text(json.dumps(disk_payload, ensure_ascii=False), encoding='utf-8')
        tmp_p.replace(cache_p)
    except Exception:
        pass

    mem_data = {
        'summary': summary,
        'albums': albums,
        'tracks': tracks,
        'artists': artists_list,
        'album_by_id': album_lookup,
        'track_by_id': track_lookup,
    }
    _MUSIC_INDEX_CACHE['data'] = mem_data
    _MUSIC_INDEX_CACHE['sig'] = sig
    _MUSIC_INDEX_CACHE['expires_at'] = time.monotonic() + 300.0
    _MUSIC_INDEX_CACHE['_refreshing'] = False
    return mem_data


def _hydrate_mem_from_disk_payload(disk_payload: Dict[str, Any], sig: Tuple[Any, ...], is_fresh: bool) -> Dict[str, Any]:
    albums = disk_payload.get('albums') or []
    tracks = disk_payload.get('tracks') or []
    mem_data = {
        'summary': disk_payload.get('summary') or {},
        'albums': albums,
        'tracks': tracks,
        'artists': disk_payload.get('artists') or [],
        'album_by_id': {a['id']: a for a in albums if isinstance(a, dict) and a.get('id')},
        'track_by_id': {t['id']: t for t in tracks if isinstance(t, dict) and t.get('id')},
    }
    _MUSIC_INDEX_CACHE['data'] = mem_data
    _MUSIC_INDEX_CACHE['sig'] = sig
    _MUSIC_INDEX_CACHE['expires_at'] = (time.monotonic() + 300.0) if is_fresh else 0.01
    return mem_data


def get_music_catalog_index(force_refresh: bool = False, allow_blocking: bool = False) -> Dict[str, Any]:
    """Return the in-memory or disk-cached MP3/Music index with stale-while-revalidate."""
    now_m = time.monotonic()
    roots = get_mp3_roots()
    cur_sig = _compute_roots_signature(roots)

    if (
        not force_refresh
        and _MUSIC_INDEX_CACHE['data'] is not None
        and now_m < _MUSIC_INDEX_CACHE['expires_at']
        and _MUSIC_INDEX_CACHE['sig'] == cur_sig
    ):
        return _MUSIC_INDEX_CACHE['data']

    if not force_refresh and _MUSIC_INDEX_CACHE.get('_refreshing') and _MUSIC_INDEX_CACHE['data'] is not None:
        return _MUSIC_INDEX_CACHE['data']

    if not force_refresh and _MUSIC_INDEX_CACHE['data'] is None:
        cache_p = _get_music_index_cache_path()
        if cache_p.exists():
            try:
                raw = json.loads(cache_p.read_text(encoding='utf-8'))
                if isinstance(raw, dict) and isinstance(raw.get('tracks'), list):
                    disk_sig = tuple(tuple(x) for x in (raw.get('sig') or ()))
                    is_exact = (disk_sig == cur_sig)
                    mem = _hydrate_mem_from_disk_payload(raw, cur_sig if is_exact else disk_sig, is_fresh=is_exact)
                    if is_exact:
                        return mem
            except Exception:
                pass

    if not force_refresh and (_MUSIC_INDEX_CACHE['data'] is not None or not allow_blocking):
        if not _MUSIC_INDEX_CACHE.get('_refreshing'):
            _MUSIC_INDEX_CACHE['_refreshing'] = True

            def _bg():
                try:
                    with _INDEX_BUILD_LOCK:
                        _build_music_index_sync()
                finally:
                    _MUSIC_INDEX_CACHE['_refreshing'] = False

            threading.Thread(target=_bg, daemon=True).start()
        if _MUSIC_INDEX_CACHE['data'] is not None:
            return _MUSIC_INDEX_CACHE['data']
        return {
            'building': True,
            'summary': {'total_tracks': 0, 'total_albums': 0, 'total_artists': 0, 'genres': []},
            'albums': [],
            'tracks': [],
            'artists': [],
            'album_by_id': {},
            'track_by_id': {},
        }

    with _INDEX_BUILD_LOCK:
        if not force_refresh and _MUSIC_INDEX_CACHE['data'] is not None and _MUSIC_INDEX_CACHE['sig'] == cur_sig:
            return _MUSIC_INDEX_CACHE['data']
        return _build_music_index_sync()


def _resolve_root_path(root_key: str) -> Optional[Path]:
    roots = dict(get_mp3_roots())
    return roots.get(root_key) or (next(iter(roots.values())) if roots else None)


def _prune_extracted_music_cache_bg() -> None:
    cache_dir = _get_music_extracted_cache_dir()
    try:
        files = []
        total = 0
        for e in os.scandir(cache_dir):
            if e.is_file() and not e.name.endswith('.part'):
                st = e.stat()
                total += st.st_size
                files.append((st.st_mtime, st.st_size, e.path))
        if total <= MUSIC_EXTRACTED_CACHE_MAX_BYTES:
            return
        files.sort(key=lambda x: x[0])  # oldest first
        for _mt, sz, fp in files:
            try:
                os.unlink(fp)
                total -= sz
                if total <= int(MUSIC_EXTRACTED_CACHE_MAX_BYTES * 0.8):
                    break
            except Exception:
                continue
    except Exception:
        pass


def materialize_music_track_stream(track_id: str) -> Tuple[Optional[Path], str, str]:
    """
    Resolve `(physical_path, content_type, download_filename)` for `track_id`.
    Extracts single `.zip` tracks on-the-fly into `.music_extracted_cache/` (<30ms for ~5MB MP3)
    so HTTP 206 Byte-Range seeking works identically for `.zip` albums and loose MP3s.
    """
    idx = get_music_catalog_index(force_refresh=False)
    tr = (idx.get('track_by_id') or {}).get(track_id)
    if not tr:
        return None, 'audio/mpeg', ''

    root_p = _resolve_root_path(tr.get('root_key') or 'mp3s')
    if not root_p:
        return None, 'audio/mpeg', ''

    kind = tr.get('container_kind')
    rel_p = tr.get('rel_path') or ''
    inner_p = tr.get('inner_path') or ''

    if kind == 'file':
        phys = (root_p / rel_p).resolve()
        if not str(phys).startswith(str(root_p.resolve())) or not phys.is_file():
            return None, 'audio/mpeg', ''
        ext = phys.suffix.lower()
        return phys, AUDIO_MIME_TYPES.get(ext, 'audio/mpeg'), phys.name

    if kind == 'folder':
        phys = (root_p / rel_p / inner_p).resolve()
        if not str(phys).startswith(str(root_p.resolve())) or not phys.is_file():
            return None, 'audio/mpeg', ''
        ext = phys.suffix.lower()
        return phys, AUDIO_MIME_TYPES.get(ext, 'audio/mpeg'), phys.name

    if kind == 'zip':
        zip_phys = (root_p / rel_p).resolve()
        if not str(zip_phys).startswith(str(root_p.resolve())) or not zip_phys.is_file():
            return None, 'audio/mpeg', ''
        ext = os.path.splitext(inner_p)[1].lower() or '.mp3'
        cache_dir = _get_music_extracted_cache_dir()
        cached_file = cache_dir / f'{track_id}{ext}'
        if cached_file.exists() and cached_file.stat().st_size > 0:
            try:
                os.utime(cached_file, None)
            except Exception:
                pass
            return cached_file, AUDIO_MIME_TYPES.get(ext, 'audio/mpeg'), os.path.basename(inner_p)

        with _TRACK_EXTRACT_GUARD:
            lock = _TRACK_EXTRACT_LOCKS.setdefault(track_id, threading.Lock())

        with lock:
            if cached_file.exists() and cached_file.stat().st_size > 0:
                return cached_file, AUDIO_MIME_TYPES.get(ext, 'audio/mpeg'), os.path.basename(inner_p)
            part_file = cache_dir / f'{track_id}{ext}.part.{threading.get_ident()}'
            try:
                with zipfile.ZipFile(zip_phys, 'r') as zf:
                    with zf.open(inner_p, 'r') as src, open(part_file, 'wb') as dst:
                        shutil.copyfileobj(src, dst, length=131072)
                part_file.replace(cached_file)
            except Exception:
                try:
                    if part_file.exists():
                        part_file.unlink()
                except Exception:
                    pass
                return None, 'audio/mpeg', ''

        threading.Thread(target=_prune_extracted_music_cache_bg, daemon=True).start()
        return cached_file, AUDIO_MIME_TYPES.get(ext, 'audio/mpeg'), os.path.basename(inner_p)

    return None, 'audio/mpeg', ''


def extract_music_cover_bytes(album_id: str = '', track_id: str = '') -> Optional[bytes]:
    """Extract and cache album/track cover art (folder image or embedded ID3v2 APIC)."""
    idx = get_music_catalog_index(force_refresh=False)
    cache_dir = _get_music_cover_cache_dir()

    if track_id and not album_id:
        tr = (idx.get('track_by_id') or {}).get(track_id)
        if not tr:
            return None
        if tr.get('container_kind') != 'file':
            album_id = tr.get('album_id') or ''
        else:
            cov_f = cache_dir / f'tr_{track_id}.img'
            neg_f = cache_dir / f'tr_{track_id}.none'
            if cov_f.exists():
                return cov_f.read_bytes()
            if neg_f.exists():
                return None
            root_p = _resolve_root_path(tr.get('root_key') or 'mp3s')
            if not root_p:
                return None
            phys = (root_p / tr['rel_path']).resolve()
            if phys.is_file() and phys.suffix.lower() == '.mp3':
                try:
                    with open(phys, 'rb') as fp:
                        meta = parse_id3v2_metadata(fp.read(524288), extract_apic=True)
                    if meta.get('apic_bytes'):
                        cov_f.write_bytes(meta['apic_bytes'])
                        return meta['apic_bytes']
                except Exception:
                    pass
            try:
                neg_f.write_bytes(b'')
            except Exception:
                pass
            return None

    if not album_id:
        return None

    alb = (idx.get('album_by_id') or {}).get(album_id)
    if not alb or alb.get('container_kind') == 'singles':
        return None

    cov_f = cache_dir / f'alb_{album_id}.img'
    neg_f = cache_dir / f'alb_{album_id}.none'
    if cov_f.exists():
        return cov_f.read_bytes()
    if neg_f.exists():
        return None

    root_p = _resolve_root_path(alb.get('root_key') or 'mp3s')
    if not root_p:
        return None

    img_bytes: Optional[bytes] = None
    kind = alb.get('container_kind')
    rel_p = alb.get('rel_path') or ''

    if kind == 'folder':
        dir_p = (root_p / rel_p).resolve()
        if dir_p.is_dir():
            cand_imgs: List[Path] = []
            first_mp3: Optional[Path] = None
            for r_s, _, f_s in os.walk(dir_p):
                for fn in sorted(f_s):
                    if fn.startswith('._'):
                        continue
                    ext = os.path.splitext(fn)[1].lower()
                    if ext in COVER_IMAGE_EXTENSIONS:
                        cand_imgs.append(Path(r_s) / fn)
                    elif ext == '.mp3' and first_mp3 is None:
                        first_mp3 = Path(r_s) / fn
            if cand_imgs:
                cand_imgs.sort(key=lambda p: (0 if any(k in p.name.lower() for k in ('cover', 'folder', 'front', 'album')) else 1, -p.stat().st_size))
                try:
                    img_bytes = cand_imgs[0].read_bytes()
                except Exception:
                    img_bytes = None
            if not img_bytes and first_mp3:
                try:
                    with open(first_mp3, 'rb') as fp:
                        meta = parse_id3v2_metadata(fp.read(524288), extract_apic=True)
                    img_bytes = meta.get('apic_bytes')
                except Exception:
                    img_bytes = None

    elif kind == 'zip':
        zip_p = (root_p / rel_p).resolve()
        if zip_p.is_file():
            try:
                with zipfile.ZipFile(zip_p, 'r') as zf:
                    infos = [i for i in zf.infolist() if not i.is_dir() and not os.path.basename(i.filename).startswith('._')]
                    imgs = [i for i in infos if os.path.splitext(i.filename)[1].lower() in COVER_IMAGE_EXTENSIONS and 512 <= i.file_size <= 10 * 1024 * 1024]
                    if imgs:
                        imgs.sort(key=lambda i: (0 if any(k in i.filename.lower() for k in ('cover', 'folder', 'front', 'album')) else 1, -i.file_size))
                        img_bytes = zf.read(imgs[0])
                    else:
                        mp3s = [i for i in infos if i.filename.lower().endswith('.mp3')]
                        if mp3s:
                            with zf.open(mp3s[0], 'r') as zfp:
                                meta = parse_id3v2_metadata(zfp.read(524288), extract_apic=True)
                            img_bytes = meta.get('apic_bytes')
            except Exception:
                img_bytes = None

    if img_bytes and len(img_bytes) >= 512:
        try:
            cov_f.write_bytes(img_bytes)
        except Exception:
            pass
        return img_bytes

    try:
        neg_f.write_bytes(b'')
    except Exception:
        pass
    return None


def promote_music_album_to_audiobooks(album_id: str) -> Dict[str, Any]:
    """
    1-Click Triage: Move an album folder or `.zip` from `/mp3s` straight into `/audiobooks`
    (extracting `.zip` archives cleanly into `/audiobooks/<Clean Folder>/`) and refresh the Music index.
    """
    idx = get_music_catalog_index(force_refresh=False)
    alb = (idx.get('album_by_id') or {}).get(album_id)
    if not alb:
        return {'ok': False, 'error': 'Album not found in Music index.'}
    kind = alb.get('container_kind')
    if kind not in ('folder', 'zip'):
        return {'ok': False, 'error': 'Only album folders or .zip archives can be moved to Audiobooks.'}

    root_p = _resolve_root_path(alb.get('root_key') or 'mp3s')
    if not root_p:
        return {'ok': False, 'error': 'MP3 root directory not mounted.'}

    ab_root = None
    for cand in (Path('/audiobooks'), Path('/volume1/common/Media/Audiobooks'), Path(r'U:\Media\Audiobooks')):
        if cand.exists() and cand.is_dir():
            ab_root = cand
            break
    if not ab_root:
        return {'ok': False, 'error': 'Audiobooks root directory (/audiobooks) not mounted.'}

    rel_p = alb.get('rel_path') or ''
    src_phys = (root_p / rel_p).resolve()
    if not str(src_phys).startswith(str(root_p.resolve())) or not src_phys.exists():
        return {'ok': False, 'error': f'Source not found: {rel_p}'}

    if kind == 'folder':
        clean_name = re.sub(r'^\d{1,3}\s*-\s*', '', src_phys.name).strip() or src_phys.name
        dest_dir = ab_root / clean_name
        if dest_dir.exists():
            dest_dir = ab_root / f'{clean_name} (Moved)'
        shutil.move(str(src_phys), str(dest_dir))
    else:
        clean_name = re.sub(r'\.zip$', '', src_phys.name, flags=re.I).strip()
        dest_dir = ab_root / clean_name
        if dest_dir.exists():
            dest_dir = ab_root / f'{clean_name} (Moved)'
        tmp_dir = ab_root / f'.unpack_tmp_{os.getpid()}_{int(time.time())}'
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(src_phys, 'r') as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    rel_m = os.path.normpath(member.filename).lstrip('/\\')
                    if rel_m.startswith('..') or os.path.basename(rel_m).startswith('._'):
                        continue
                    out_f = (tmp_dir / rel_m).resolve()
                    if not str(out_f).startswith(str(tmp_dir.resolve())):
                        continue
                    out_f.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, 'r') as s_in, open(out_f, 'wb') as d_out:
                        shutil.copyfileobj(s_in, d_out, length=131072)
            # Flatten if single wrapper subdirectory
            top_children = [c for c in tmp_dir.iterdir() if not c.name.startswith('.')]
            if len(top_children) == 1 and top_children[0].is_dir():
                shutil.move(str(top_children[0]), str(dest_dir))
                shutil.rmtree(str(tmp_dir), ignore_errors=True)
            else:
                shutil.move(str(tmp_dir), str(dest_dir))
            src_phys.unlink()
        except Exception as exc:
            shutil.rmtree(str(tmp_dir), ignore_errors=True)
            return {'ok': False, 'error': f'Failed to unpack zip into Audiobooks: {exc}'}

    _MUSIC_INDEX_CACHE['expires_at'] = 0.0
    _MUSIC_INDEX_CACHE['data'] = None
    get_music_catalog_index(force_refresh=True)
    try:
        from .opds import auto_sync_nas_audiobooks_if_changed
        auto_sync_nas_audiobooks_if_changed('/audiobooks', run_async=True)
    except Exception:
        pass
    return {
        'ok': True,
        'moved_to': f'/audiobooks/{dest_dir.name}',
        'message': f'Moved "{alb.get("title")}" to /audiobooks/{dest_dir.name}',
    }
