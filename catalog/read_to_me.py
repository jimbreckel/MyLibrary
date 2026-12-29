"""
Read-to-Me Neural Audiobook Generator (Option A: Server-side Edge Neural TTS MP3s)
=================================================================================
Converts ebooks (`.epub`, `.pdf`, `.txt`) in MyLibrary into real chapterized MP3
audiobooks saved directly under `/audiobooks/<Title> - <Author> [Read-to-Me]/`,
with cover art (`cover.jpg`), metadata (`read_to_me.json`), and ID3v2.3 tags,
then automatically registers & cross-references them in MyLibrary Audiobooks.

Uses `edge-tts` if installed, or a built-in pure-Python Edge Neural TTS v2
WebSocket client (`websocket-client` + `certifi`) so it works immediately inside
the existing Docker container with zero extra package installs.
"""

from __future__ import annotations

import asyncio
import email.utils
import html as _html
import json
import os
import re
import secrets
import struct
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from bs4 import BeautifulSoup
from django.db import close_old_connections, connection, models

_READ_TO_ME_TABLE_READY = False
_JOB_THREADS_LOCK = threading.Lock()
_ACTIVE_THREADS: Dict[int, threading.Thread] = {}
_QUEUE_DISPATCHER_THREAD: Optional[threading.Thread] = None
_RTM_QUEUE_ADVISORY_LOCK_KEY = 8842109

AUTO_FEMALE_VOICE_ID = "en-US-AvaMultilingualNeural"
AUTO_MALE_VOICE_ID = "en-US-BrianNeural"

READ_TO_ME_VOICES: List[Dict[str, str]] = [
    {"id": "auto", "label": "✨ Auto — Match Protagonist (Fiction) or Author (Non-Fiction)"},
    {"id": "en-US-AvaMultilingualNeural", "label": "Ava — US Female (Expressive) ★"},
    {"id": "en-US-BrianNeural", "label": "Brian — US Male (Clear, Narrator)"},
    {"id": "en-US-BrianMultilingualNeural", "label": "Brian HD — US Male (Expressive)"},
    {"id": "en-US-EmmaMultilingualNeural", "label": "Emma — US Female (Natural)"},
    {"id": "en-US-AndrewNeural", "label": "Andrew — US Male (Warm, Auto-Failover)"},
    {"id": "en-GB-RyanNeural", "label": "Ryan — UK Male"},
    {"id": "en-GB-SoniaNeural", "label": "Sonia — UK Female"},
    {"id": "en-AU-WilliamNeural", "label": "William — Australian Male"},
]
_VALID_VOICE_IDS = {v["id"] for v in READ_TO_ME_VOICES}
_VOICE_LABEL_BY_ID = {v["id"]: v["label"] for v in READ_TO_ME_VOICES}
_VOICE_RECOMMEND_CACHE: Dict[str, Dict[str, Any]] = {}

_VOICE_FALLBACK_CHAIN: Dict[str, List[str]] = {
    "en-US-AndrewNeural": ["en-US-BrianNeural", "en-US-BrianMultilingualNeural", "en-US-AvaMultilingualNeural"],
    "en-US-AndrewMultilingualNeural": ["en-US-BrianNeural", "en-US-BrianMultilingualNeural", "en-US-AvaMultilingualNeural"],
    "en-US-BrianNeural": ["en-US-BrianMultilingualNeural", "en-US-AvaMultilingualNeural"],
    "en-US-BrianMultilingualNeural": ["en-US-BrianNeural", "en-US-AvaMultilingualNeural"],
    "en-US-EmmaMultilingualNeural": ["en-US-AvaMultilingualNeural", "en-US-BrianNeural"],
    "en-US-AvaMultilingualNeural": ["en-US-EmmaMultilingualNeural", "en-US-BrianNeural"],
    "en-GB-RyanNeural": ["en-US-BrianNeural", "en-GB-SoniaNeural"],
    "en-GB-SoniaNeural": ["en-US-AvaMultilingualNeural", "en-GB-RyanNeural"],
    "en-AU-WilliamNeural": ["en-US-BrianNeural", "en-US-AvaMultilingualNeural"],
}
_ACTIVE_VOICE_FAILOVER: Dict[str, Tuple[str, float]] = {}
_VOICE_FAILOVER_LOCK = threading.Lock()

TRUSTED_CLIENT_TOKEN = "6A5AA1D4EAFF4E9FB37E23D68491D6F4"
CHROMIUM_FULL_VERSION = "143.0.3650.75"
CHROMIUM_MAJOR_VERSION = CHROMIUM_FULL_VERSION.split(".", maxsplit=1)[0]
SEC_MS_GEC_VERSION = f"2-{CHROMIUM_FULL_VERSION}"
_EDGE_CLOCK_SKEW = 0.0

WIN_EPOCH = 11644473600
S_TO_NS = 1e9

# FIPS 180-4:
# https://nvlpubs.nist.gov/nistpubs/FIPS/NIST.FIPS.180-4.pdf
_SHA256_INITIAL = (
    0x6A09E667,
    0xBB67AE85,
    0x3C6EF372,
    0xA54FF53A,
    0x510E527F,
    0x9B05688C,
    0x1F83D9AB,
    0x5BE0CD19,
)
_SHA256_STATE = (
    0xFD9FBEA2,
    0x91243CE7,
    0xBE499094,
    0xCD2E1E0A,
    0x6C006F49,
    0x04BD35AB,
    0xFEB0A7E4,
    0x03EFFBD2,
)
_SHA256_SCHEDULE = (
    0xEB24BF9E,
    0x1558691F,
    0xA0C09EE2,
    0x0CFA32BA,
    0xA622EE8C,
    0xD1DD9491,
    0xC0DD25A0,
    0xF9E70AB6,
    0xF0C31573,
    0x7058CE4E,
    0x7188E606,
    0x00E5AB33,
    0xD258B060,
    0x72766564,
)
_SHA256_ROUND_CONSTANTS = (
    0x428A2F98,
    0x71374491,
    0xB5C0FBCF,
    0xE9B5DBA5,
    0x3956C25B,
    0x59F111F1,
    0x923F82A4,
    0xAB1C5ED5,
    0xD807AA98,
    0x12835B01,
    0x243185BE,
    0x550C7DC3,
    0x72BE5D74,
    0x80DEB1FE,
    0x9BDC06A7,
    0xC19BF174,
    0xE49B69C1,
    0xEFBE4786,
    0x0FC19DC6,
    0x240CA1CC,
    0x2DE92C6F,
    0x4A7484AA,
    0x5CB0A9DC,
    0x76F988DA,
    0x983E5152,
    0xA831C66D,
    0xB00327C8,
    0xBF597FC7,
    0xC6E00BF3,
    0xD5A79147,
    0x06CA6351,
    0x14292967,
    0x27B70A85,
    0x2E1B2138,
    0x4D2C6DFC,
    0x53380D13,
    0x650A7354,
    0x766A0ABB,
    0x81C2C92E,
    0x92722C85,
    0xA2BFE8A1,
    0xA81A664B,
    0xC24B8B70,
    0xC76C51A3,
    0xD192E819,
    0xD6990624,
    0xF40E3585,
    0x106AA070,
    0x19A4C116,
    0x1E376C08,
    0x2748774C,
    0x34B0BCB5,
    0x391C0CB3,
    0x4ED8AA4A,
    0x5B9CCA4F,
    0x682E6FF3,
    0x748F82EE,
    0x78A5636F,
    0x84C87814,
    0x8CC70208,
    0x90BEFFFA,
    0xA4506CEB,
    0xBEF9A3F7,
    0xC67178F2,
)
_SHA256_ADJUSTMENT = 0xC9DC06A7
_SHA256_BLOCK_CONSTANTS = (
    *_SHA256_ROUND_CONSTANTS[:14],
    _SHA256_ADJUSTMENT,
    *_SHA256_ROUND_CONSTANTS[15:],
)
_SHA256_SIGMA0_ADJUSTMENT = 0x059C0B80
_SHA256_SIGMA1_ADJUSTMENT = 0x000B92C0

_CS64_COEFFICIENTS = (
    (0xE82E91B1, 0xB32700D0),
    (0x44DE24C6, 0x88DFF51D),
    (0x3BEB65BC, 0x29514038),
    (0xC89C5933, 0xB328CBDF),
    (0x8D1EC211, 0xD405B4D5),
    (0x314EF5D5, 0x26E55F3C),
    (0xE92491B1, 0x607801C6),
    (0xF0A5B9D5, 0x82B2C1FB),
    (0x06064CF3, 0xFA51A3DA),
    (0xDA79FA60, 0x207CC464),
    (0xBED20560, 0x3C3C74F3),
    (0x89F9C9F8, 0xD2D14B61),
    (0x35FA38C6, 0xBB04A2C1),
    (0xCB49E3C6, 0xC5626167),
)
_CS64_FACTOR = 0x82893933
_CS64_ADJUSTMENT0 = 0xF2F90B1A
_CS64_ADJUSTMENT1 = 0x0B1A0000

_U32_MASK = 0xFFFFFFFF


def _rol16(value: int) -> int:
    """Rotate a 32-bit value left by 16 bits."""
    value &= _U32_MASK
    return ((value << 16) | (value >> 16)) & _U32_MASK


def _words_le4_even(data: bytes) -> list[int]:
    """Split data into little-endian 32-bit words, zero-padded to an even count."""
    padded = data + b"\x00" * ((-len(data)) % 4)
    if not padded:
        return []
    words = list(struct.unpack(f"<{len(padded) // 4}I", padded))
    if len(words) % 2:
        words.append(0)
    return words


def _sigma0(value: int) -> int:
    """SHA-256 small sigma zero, truncating the combined rotations once."""
    return (
        (value >> 7) ^ (value << 25) ^ (value >> 18) ^ (value << 14) ^ (value >> 3)
    ) & _U32_MASK


def _sigma1(value: int) -> int:
    """SHA-256 small sigma one, truncating the combined rotations once."""
    return (
        (value >> 17) ^ (value << 15) ^ (value >> 19) ^ (value << 13) ^ (value >> 10)
    ) & _U32_MASK


def _sha256_rounds(
    state: tuple[int, ...], words: list[int], first_round: int = 0
) -> tuple[int, ...]:
    """Run SHA-256 rounds, optionally resuming inside the first block."""
    a, b, c, d, e, f, g, h = state
    mask = _U32_MASK
    constants = (
        _SHA256_BLOCK_CONSTANTS if first_round == 14 else _SHA256_ROUND_CONSTANTS
    )
    # Multiplying a 32-bit word by 2**32 + 1 repeats it in 64 bits.
    # A right shift then has ROTR's low 32 bits, with no separate left shift.
    # The final additions mask off the unused high bits.
    aligned = min(64, ((first_round + 7) // 8) * 8)
    for index in range(first_round, aligned):
        rot_e = e * 0x100000001
        rot_a = a * 0x100000001
        t1 = (
            h
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (g ^ (e & (f ^ g)))
            + constants[index]
            + words[index]
        )
        t2 = ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22)) + ((a & b) | (c & (a | b)))
        a, b, c, d, e, f, g, h = (t1 + t2) & mask, a, b, c, (d + t1) & mask, e, f, g
    # Eight rounds return the working-register names to their original order.
    # Rotate their roles in the expressions instead of moving eight values
    # after every round; only the two updated registers need assignments.
    for index in range(aligned, 64, 8):
        rot_e = e * 0x100000001
        rot_a = a * 0x100000001
        t1 = (
            h
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (g ^ (e & (f ^ g)))
            + constants[index]
            + words[index]
        )
        d = (d + t1) & mask
        h = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((a & b) | (c & (a | b)))
        ) & mask
        rot_e = d * 0x100000001
        rot_a = h * 0x100000001
        t1 = (
            g
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (f ^ (d & (e ^ f)))
            + constants[index + 1]
            + words[index + 1]
        )
        c = (c + t1) & mask
        g = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((h & a) | (b & (h | a)))
        ) & mask
        rot_e = c * 0x100000001
        rot_a = g * 0x100000001
        t1 = (
            f
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (e ^ (c & (d ^ e)))
            + constants[index + 2]
            + words[index + 2]
        )
        b = (b + t1) & mask
        f = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((g & h) | (a & (g | h)))
        ) & mask
        rot_e = b * 0x100000001
        rot_a = f * 0x100000001
        t1 = (
            e
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (d ^ (b & (c ^ d)))
            + constants[index + 3]
            + words[index + 3]
        )
        a = (a + t1) & mask
        e = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((f & g) | (h & (f | g)))
        ) & mask
        rot_e = a * 0x100000001
        rot_a = e * 0x100000001
        t1 = (
            d
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (c ^ (a & (b ^ c)))
            + constants[index + 4]
            + words[index + 4]
        )
        h = (h + t1) & mask
        d = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((e & f) | (g & (e | f)))
        ) & mask
        rot_e = h * 0x100000001
        rot_a = d * 0x100000001
        t1 = (
            c
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (b ^ (h & (a ^ b)))
            + constants[index + 5]
            + words[index + 5]
        )
        g = (g + t1) & mask
        c = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((d & e) | (f & (d | e)))
        ) & mask
        rot_e = g * 0x100000001
        rot_a = c * 0x100000001
        t1 = (
            b
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (a ^ (g & (h ^ a)))
            + constants[index + 6]
            + words[index + 6]
        )
        f = (f + t1) & mask
        b = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((c & d) | (e & (c | d)))
        ) & mask
        rot_e = f * 0x100000001
        rot_a = b * 0x100000001
        t1 = (
            a
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (h ^ (f & (g ^ h)))
            + constants[index + 7]
            + words[index + 7]
        )
        e = (e + t1) & mask
        a = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((b & c) | (d & (b | c)))
        ) & mask
    return a, b, c, d, e, f, g, h


def _expand_sha256_schedule(words: list[int], first_word: int = 16) -> None:
    """Expand SHA-256 words, combining rotations before modular addition."""
    mask = _U32_MASK
    for index in range(first_word, 64):
        x, y = words[index - 2], words[index - 15]
        # Rotations can retain their high bits until the final sum is masked.
        sigma1 = (x >> 17) ^ (x << 15) ^ (x >> 19) ^ (x << 13) ^ (x >> 10)
        sigma0 = (y >> 7) ^ (y << 25) ^ (y >> 18) ^ (y << 14) ^ (y >> 3)
        words.append((sigma1 + words[index - 7] + sigma0 + words[index - 16]) & mask)


@lru_cache(maxsize=1)
def _sha256_init(data: bytes) -> tuple[int, ...]:
    """Compute the initial SHA-256 state for token data."""
    mask = _U32_MASK
    words = [0] * 14 + [int.from_bytes(data[:3], "big")]
    words.append(int.from_bytes(data[3:7], "big"))
    for index in range(16, 30):
        value = _SHA256_SCHEDULE[index - 16]
        if index - 2 >= 14:
            value += (
                (_sigma1(words[index - 2]) ^ _SHA256_SIGMA1_ADJUSTMENT)
                if index == 16
                else _sigma1(words[index - 2])
            )
        if index - 7 >= 14:
            value += words[index - 7]
        if index - 15 >= 14:
            value += (
                (_sigma0(words[index - 15]) ^ _SHA256_SIGMA0_ADJUSTMENT)
                if index == 29
                else _sigma0(words[index - 15])
            )
        words.append(value & mask)
    words.append(
        (
            _sigma1(words[28])
            + words[23]
            + _sigma0(words[15])
            + words[14]
            + _SHA256_ADJUSTMENT
            - _SHA256_ROUND_CONSTANTS[14]
        )
        & mask
    )
    _expand_sha256_schedule(words, 31)
    working = _sha256_rounds(_SHA256_STATE, words, 14)
    return tuple((x + y) & mask for x, y in zip(_SHA256_INITIAL, working))


def _sha256_digest(data: bytes) -> bytes:
    """Compute the SHA-256 digest for token data."""
    if len(data) < 7:
        raise ValueError("Token salt must contain at least seven bytes")
    mask = _U32_MASK
    length = 57 + len(data)
    padded = data[7:] + b"\x80" + b"\x00" * ((55 - length) % 64)
    padded += struct.pack(">Q", length * 8)
    state = _sha256_init(data[:7])
    for offset in range(0, len(padded), 64):
        words = list(struct.unpack(">16I", padded[offset : offset + 64]))
        _expand_sha256_schedule(words)
        working = _sha256_rounds(state, words)
        state = tuple((x + y) & mask for x, y in zip(state, working))
    return struct.pack(">8I", *state)


def _cs64_digest(data: bytes, digest: bytes) -> tuple[int, int]:
    """Compute the CS64 digest words for token data."""
    mask = _U32_MASK
    key_a, key_b = struct.unpack_from("<II", digest)
    key_a |= 1
    key_b |= 1
    factors = (
        (key_a * _CS64_FACTOR) & mask,
        (key_b * _CS64_FACTOR) & mask,
    )
    terms = [
        (coefficient * factors[index % 2]) & mask
        for index, (coefficient, _) in enumerate(_CS64_COEFFICIENTS)
    ]
    offsets = [offset for _, offset in _CS64_COEFFICIENTS]
    for index, word in enumerate(_words_le4_even(b"\x00" + data)):
        term = word * (key_a if index % 2 == 0 else key_b)
        offset = _rol16(word) * (0xEF0569FB if index % 2 == 0 else 0xC31713DB)
        if index == 0:
            term += _CS64_ADJUSTMENT0 * factors[0]
            offset += _CS64_ADJUSTMENT1
        terms.append(term & mask)
        offsets.append(offset & mask)
    swap_acc = swap_last = state = acc = 0
    for index in range(0, len(terms), 2):
        x, y = terms[index], terms[index + 1]
        t = _rol16((offsets[index] + x) & mask)
        q = (t * 0x76F50F34) & mask
        swap_acc += (_rol16(q) * 0xC3EFEA97 + q) & mask
        t = _rol16((offsets[index + 1] + y) & mask)
        q = (t * 0x1881CE3C) & mask
        swap_last = (_rol16(q) * 0x35BD1EC9 + q) & mask
        swap_acc = (swap_acc + swap_last) & mask

        state = (state * key_a + x) & mask
        state = (_rol16(state) * 0xCF98B111) & mask
        state = (_rol16(state) * 0x87085B9F) & mask
        state = (_rol16(state) * 0x12CEB96D) & mask
        state = (_rol16(state) * 0x257E1D83) & mask
        acc += state
        t = (state * key_b + y) & mask
        t = (_rol16(t) * 0xA27416F5) & mask
        t = (_rol16(t) * 0xD38396FF) & mask
        state = (_rol16((_rol16(t) * 0x7C932B89) & mask) * 0xBFA49F69) & mask
        acc = (acc + state) & mask
    return swap_last ^ state, swap_acc ^ acc


@lru_cache(maxsize=1)
def _token_hash(data: bytes) -> tuple[str, str]:
    """Compute the token hash components."""
    digest = _sha256_digest(data)
    cs64 = struct.pack("<II", *_cs64_digest(data, digest)).hex().upper()
    return cs64, digest.hex().upper()


def _generate_sec_ms_gec_v2(unix_timestamp: Optional[float] = None, clock_skew_seconds: float = 0.0) -> str:
    """
    Generates a v2 Sec-MS-GEC token value.

    The token combines CS64 and SHA256 digests in the format
    "<16 hex>-<64 hex>".

    Args:
        unix_timestamp (float): Value to use instead of the current time, for
            testing.

    Returns:
        str: The generated v2 token value.
    """
    if unix_timestamp is None:
        ticks = time.time() + float(clock_skew_seconds)
    else:
        ticks = float(unix_timestamp)
    ticks += WIN_EPOCH
    ticks -= ticks % 300
    ticks *= S_TO_NS / 100
    str_to_hash = f"{ticks:.0f}{TRUSTED_CLIENT_TOKEN}".encode("ascii")
    cs64, sha256 = _token_hash(str_to_hash)
    return f"{cs64}-{sha256}"


def _ensure_read_to_me_table() -> None:
    global _READ_TO_ME_TABLE_READY
    if _READ_TO_ME_TABLE_READY:
        return
    try:
        with connection.cursor() as cur:
            # Fast read-only schema check first: avoids AccessExclusiveLock behind pg_dump
            cur.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'catalog_read_to_me_jobs'
                """
            )
            existing_cols = {r[0] for r in cur.fetchall()}
            if 'progress_pct_override' in existing_cols:
                _READ_TO_ME_TABLE_READY = True
                return

            cur.execute("SET lock_timeout = '2000ms'")
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS catalog_read_to_me_jobs (
                        id SERIAL PRIMARY KEY,
                        book_item_id VARCHAR(64) NOT NULL,
                        audiobook_item_id VARCHAR(64) DEFAULT '',
                        title VARCHAR(512) DEFAULT '',
                        authors VARCHAR(512) DEFAULT '',
                        voice VARCHAR(128) DEFAULT 'en-US-AndrewNeural',
                        rate VARCHAR(32) DEFAULT '+0%',
                        output_dir TEXT DEFAULT '',
                        status VARCHAR(32) DEFAULT 'queued',
                        total_chapters INTEGER DEFAULT 0,
                        completed_chapters INTEGER DEFAULT 0,
                        current_chapter_title VARCHAR(512) DEFAULT '',
                        error_message TEXT DEFAULT '',
                        progress_pct_override DOUBLE PRECISION DEFAULT NULL,
                        created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                if existing_cols and 'progress_pct_override' not in existing_cols:
                    cur.execute(
                        """
                        ALTER TABLE catalog_read_to_me_jobs
                        ADD COLUMN IF NOT EXISTS progress_pct_override DOUBLE PRECISION DEFAULT NULL
                        """
                    )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_rtm_jobs_book
                    ON catalog_read_to_me_jobs (book_item_id, created_at DESC)
                    """
                )
                _READ_TO_ME_TABLE_READY = True
            finally:
                cur.execute("SET lock_timeout = '0'")
    except Exception:
        pass


def _resolve_audiobooks_root() -> Optional[Path]:
    candidates = [
        Path('/audiobooks'),
        Path('/volume1/common/Media/Audiobooks'),
        Path(r'\\192.168.1.43\common\Media\Audiobooks'),
        Path(r'U:\Media\Audiobooks'),
    ]
    for c in candidates:
        try:
            if c.exists() and c.is_dir():
                return c
        except Exception:
            continue
    return None


def _safe_filename(raw: str, max_len: int = 80) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', ' ', str(raw or '')).strip()
    s = re.sub(r'\s+', ' ', s).strip(' .')
    if len(s) > max_len:
        s = s[:max_len].strip(' .')
    return s or 'Untitled'


def _build_id3v2_tag(title: str, album: str, artist: str, track_num: int, total_tracks: int) -> bytes:
    """Build a compact pure-Python ID3v2.3 header with TIT2, TALB, TPE1, TRCK frames."""
    def _frame(frame_id: str, text: str) -> bytes:
        enc_txt = b'\x01' + ('\ufeff' + str(text or '')).encode('utf-16-le')
        return frame_id.encode('ascii') + struct.pack('>I', len(enc_txt)) + b'\x00\x00' + enc_txt

    frames = (
        _frame('TIT2', title[:200])
        + _frame('TALB', album[:200])
        + _frame('TPE1', artist[:200])
        + _frame('TRCK', f'{track_num}/{max(track_num, total_tracks)}')
    )
    sz = len(frames)
    synchsafe = bytes([
        (sz >> 21) & 0x7F,
        (sz >> 14) & 0x7F,
        (sz >> 7) & 0x7F,
        sz & 0x7F,
    ])
    return b'ID3\x03\x00\x00' + synchsafe + frames


def _split_tts_chunks(text: str, max_chars: int = 2600) -> List[str]:
    clean = re.sub(r'\r\n?', '\n', str(text or ''))
    clean = re.sub(r'[ \t]+', ' ', clean)
    clean = re.sub(r'\n{3,}', '\n\n', clean).strip()
    if not clean:
        return []
    chunks: List[str] = []
    paras = clean.split('\n\n')
    cur = ''
    for p in paras:
        p = p.strip()
        if not p:
            continue
        if len(p) <= max_chars:
            if cur and len(cur) + len(p) + 2 > max_chars:
                chunks.append(cur.strip())
                cur = p
            else:
                cur = f'{cur}\n\n{p}' if cur else p
        else:
            if cur:
                chunks.append(cur.strip())
                cur = ''
            sents = re.split(r'(?<=[.!?])\s+', p)
            s_buf = ''
            for s in sents:
                s = s.strip()
                if not s:
                    continue
                if len(s) > max_chars:
                    if s_buf:
                        chunks.append(s_buf.strip())
                        s_buf = ''
                    for i in range(0, len(s), max_chars):
                        chunks.append(s[i:i + max_chars].strip())
                elif s_buf and len(s_buf) + len(s) + 1 > max_chars:
                    chunks.append(s_buf.strip())
                    s_buf = s
                else:
                    s_buf = f'{s_buf} {s}' if s_buf else s
            if s_buf:
                chunks.append(s_buf.strip())
    if cur:
        chunks.append(cur.strip())
    return [c for c in chunks if c]


def _normalize_rate(rate: str) -> str:
    r = str(rate or '+0%').strip()
    if re.match(r'^[+-]\d+%$', r):
        return r
    try:
        mult = float(r.rstrip('x'))
        pct = int(round((mult - 1.0) * 100))
        pct = max(-50, min(100, pct))
        return f'+{pct}%' if pct >= 0 else f'{pct}%'
    except Exception:
        return '+0%'


class _WsHandshakeError(RuntimeError):
    def __init__(self, message: str, resp_headers: Optional[Dict[str, str]] = None) -> None:
        super().__init__(message)
        self.resp_headers = resp_headers or {}


class _StdlibWebSocket:
    """Zero-dependency RFC 6455 TLS WebSocket client using Python stdlib `ssl` + `socket`."""

    OPCODE_CONT = 0x0
    OPCODE_TEXT = 0x1
    OPCODE_BINARY = 0x2
    OPCODE_CLOSE = 0x8
    OPCODE_PING = 0x9
    OPCODE_PONG = 0xA

    def __init__(
        self,
        url: str,
        origin: str,
        headers: Dict[str, str],
        timeout: float = 30.0,
    ) -> None:
        import base64
        import socket
        import ssl

        parsed = urllib.parse.urlsplit(url)
        use_tls = parsed.scheme.lower() in ("wss", "https")
        host = parsed.hostname or ""
        port = parsed.port or (443 if use_tls else 80)
        path_q = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        raw_sock.settimeout(timeout)
        if use_tls:
            try:
                import certifi  # type: ignore
                ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                ctx = ssl.create_default_context()
            self._sock: Any = ctx.wrap_socket(raw_sock, server_hostname=host)
            self._sock.settimeout(timeout)
        else:
            self._sock = raw_sock

        self._buf = bytearray()
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = host if port in (80, 443) else f"{host}:{port}"
        req_lines = [
            f"GET {path_q} HTTP/1.1",
            f"Host: {host_hdr}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {ws_key}",
            "Sec-WebSocket-Version: 13",
            f"Origin: {origin}",
        ]
        for hk, hv in headers.items():
            req_lines.append(f"{hk}: {hv}")
        req_raw = ("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8")
        self._sock.sendall(req_raw)

        # Read HTTP 101 Switching Protocols header block
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                self.close()
                raise _WsHandshakeError("EOF during WebSocket HTTP handshake")
            self._buf.extend(chunk)
            if len(self._buf) > 65536:
                self.close()
                raise _WsHandshakeError("WebSocket HTTP handshake header too large")

        hdr_end = self._buf.index(b"\r\n\r\n")
        hdr_bytes = bytes(self._buf[:hdr_end])
        del self._buf[: hdr_end + 4]

        lines = hdr_bytes.decode("iso-8859-1", errors="replace").split("\r\n")
        status_line = lines[0] if lines else ""
        resp_hdrs: Dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                resp_hdrs[k.strip().lower()] = v.strip()

        parts = status_line.split(" ", 2)
        code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        if code != 101:
            self.close()
            raise _WsHandshakeError(f"WebSocket handshake failed ({status_line})", resp_headers=resp_hdrs)

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("WebSocket connection closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask_key = os.urandom(4)
        plen = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if plen < 126:
            header.append(0x80 | plen)
        elif plen < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", plen))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", plen))
        header.extend(mask_key)

        if plen:
            # Fast 4-byte XOR masking via int.from_bytes
            rem = plen % 4
            padded = payload + (b"\x00" * ((4 - rem) % 4)) if rem else payload
            mask_repeat = mask_key * (len(padded) // 4)
            xored = (int.from_bytes(padded, "big") ^ int.from_bytes(mask_repeat, "big")).to_bytes(len(padded), "big")
            masked_payload = xored[:plen] if rem else xored
            self._sock.sendall(bytes(header) + masked_payload)
        else:
            self._sock.sendall(bytes(header))

    def send(self, text: str) -> None:
        self._send_frame(self.OPCODE_TEXT, text.encode("utf-8"))

    def recv_data(self, deadline: Optional[float] = None) -> Tuple[int, bytes]:
        frag_opcode: Optional[int] = None
        frag_buf = bytearray()
        while True:
            if deadline is not None:
                rem_s = deadline - time.monotonic()
                if rem_s <= 0:
                    raise TimeoutError("Edge TTS chunk wall-clock deadline exceeded")
                try:
                    self._sock.settimeout(max(1.0, min(12.0, rem_s)))
                except Exception:
                    pass
            b0, b1 = self._read_exact(2)
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            plen = b1 & 0x7F
            if plen == 126:
                (plen,) = struct.unpack("!H", self._read_exact(2))
            elif plen == 127:
                (plen,) = struct.unpack("!Q", self._read_exact(8))
            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(plen) if plen else b""
            if masked and plen:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == self.OPCODE_PING:
                if deadline is not None and time.monotonic() > deadline:
                    raise TimeoutError("Edge TTS chunk stalled past deadline on PING")
                try:
                    self._send_frame(self.OPCODE_PONG, payload)
                except Exception:
                    pass
                continue
            if opcode == self.OPCODE_PONG:
                continue
            if opcode == self.OPCODE_CLOSE:
                return self.OPCODE_CLOSE, payload

            if opcode == self.OPCODE_CONT:
                frag_buf.extend(payload)
                if fin:
                    return (frag_opcode if frag_opcode is not None else self.OPCODE_BINARY), bytes(frag_buf)
            else:
                if fin:
                    return opcode, payload
                frag_opcode = opcode
                frag_buf = bytearray(payload)

    def close(self) -> None:
        if getattr(self, "_sock", None) is not None:
            try:
                self._send_frame(self.OPCODE_CLOSE, b"")
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None


def _resolve_healthy_voice(requested_voice: str, attempt: int) -> str:
    now_m = time.monotonic()
    with _VOICE_FAILOVER_LOCK:
        cached = _ACTIVE_VOICE_FAILOVER.get(requested_voice)
        if cached and now_m < cached[1]:
            sticky_v = cached[0]
            if attempt == 0:
                return sticky_v
            chain = [v for v in _VOICE_FALLBACK_CHAIN.get(requested_voice, []) if v != sticky_v]
            if chain:
                return chain[(attempt - 1) % len(chain)]
            return sticky_v

    if attempt == 0:
        return requested_voice
    chain = _VOICE_FALLBACK_CHAIN.get(requested_voice) or ["en-US-BrianNeural", "en-US-AvaMultilingualNeural"]
    return chain[(attempt - 1) % len(chain)]


def _synthesize_chunk_ws_with_meta(text: str, voice: str, rate: str) -> Tuple[bytes, List[Tuple[float, str]]]:
    """Zero-dependency pure-Python Edge Neural TTS v2 WebSocket synthesis returning (MP3 bytes, sentence boundaries)."""
    global _EDGE_CLOCK_SKEW

    clean_xml_txt = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]', ' ', str(text or '')).strip()
    if not clean_xml_txt:
        return b'', []
    escaped = _html.escape(clean_xml_txt, quote=True)

    last_err: Optional[Exception] = None
    for attempt in range(8):
        eff_voice = _resolve_healthy_voice(voice, attempt)
        ssml = (
            "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-US'>"
            f"<voice name='{eff_voice}'>"
            f"<prosody pitch='+0Hz' rate='{rate}' volume='+0%'>{escaped}</prosody>"
            "</voice></speak>"
        )
        try:
            gec = _generate_sec_ms_gec_v2(clock_skew_seconds=_EDGE_CLOCK_SKEW)
            conn_id = uuid.uuid4().hex
            url = (
                "wss://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1"
                f"?TrustedClientToken={TRUSTED_CLIENT_TOKEN}"
                f"&Sec-MS-GEC={gec}"
                f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}"
                f"&ConnectionId={conn_id}"
            )
            headers = {
                "Pragma": "no-cache",
                "Cache-Control": "no-cache",
                "Accept-Language": "en-US,en;q=0.9",
                "User-Agent": (
                    f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    f"(KHTML, like Gecko) Chrome/{CHROMIUM_MAJOR_VERSION}.0.0.0 "
                    f"Safari/537.36 Edg/{CHROMIUM_MAJOR_VERSION}.0.0.0"
                ),
                "Cookie": f"muid={secrets.token_hex(16).upper()};",
            }
            ws = _StdlibWebSocket(
                url,
                origin="chrome-extension://jdiccldimpdaibmpdkjnbmckianbfold",
                headers=headers,
                timeout=15.0,
            )
            try:
                chunk_deadline = time.monotonic() + 55.0
                ts = time.strftime("%a %b %d %Y %H:%M:%S GMT+0000 (Coordinated Universal Time)", time.gmtime())
                ws.send(
                    f"X-Timestamp:{ts}\r\n"
                    "Content-Type:application/json; charset=utf-8\r\n"
                    "Path:speech.config\r\n\r\n"
                    '{"context":{"synthesis":{"audio":{"metadataoptions":'
                    '{"sentenceBoundaryEnabled":"true","wordBoundaryEnabled":"false"},'
                    '"outputFormat":"audio-24khz-48kbitrate-mono-mp3"}}}}\r\n'
                )
                ws.send(
                    f"X-RequestId:{uuid.uuid4().hex}\r\n"
                    "Content-Type:application/ssml+xml\r\n"
                    f"X-Timestamp:{ts}Z\r\n"
                    "Path:ssml\r\n\r\n"
                    f"{ssml}"
                )
                buf = bytearray()
                sentence_events: List[Tuple[float, str]] = []
                saw_turn_end = False
                while True:
                    opcode, data = ws.recv_data(deadline=chunk_deadline)
                    if opcode == _StdlibWebSocket.OPCODE_TEXT:
                        txt_frame = data.decode("utf-8", errors="ignore")
                        if "Path:turn.end" in txt_frame:
                            saw_turn_end = True
                            break
                        if "Path:audio.metadata" in txt_frame and "\r\n\r\n" in txt_frame:
                            try:
                                body_str = txt_frame.split("\r\n\r\n", 1)[1].strip()
                                meta_obj = json.loads(body_str)
                                for ev in (meta_obj.get("Metadata") or []):
                                    if str(ev.get("Type") or "") == "SentenceBoundary":
                                        d_ev = ev.get("Data") or {}
                                        off_ticks = int(d_ev.get("Offset") or 0)
                                        s_txt = str((d_ev.get("text") or {}).get("Text") or "").strip()
                                        if s_txt:
                                            sentence_events.append((round(off_ticks / 10_000_000.0, 2), re.sub(r'\s+', ' ', s_txt)))
                            except Exception:
                                pass
                    elif opcode == _StdlibWebSocket.OPCODE_BINARY and len(data) >= 2:
                        hdr_len = int.from_bytes(data[:2], "big")
                        if b"Path:audio" in data[2:2 + hdr_len]:
                            buf.extend(data[2 + hdr_len:])
                    elif opcode == _StdlibWebSocket.OPCODE_CLOSE:
                        break
                if buf and saw_turn_end:
                    if eff_voice != voice:
                        with _VOICE_FAILOVER_LOCK:
                            _ACTIVE_VOICE_FAILOVER[voice] = (eff_voice, time.monotonic() + 1800.0)
                    return bytes(buf), sentence_events
                last_err = RuntimeError("Edge TTS closed stream before turn.end" if buf else "Edge TTS returned empty audio stream")
            finally:
                try:
                    ws.close()
                except Exception:
                    pass
        except Exception as exc:
            last_err = exc
            resp_hdrs = getattr(exc, 'resp_headers', None) or {}
            srv_date = resp_hdrs.get('date') or resp_hdrs.get('Date')
            if srv_date and attempt == 0:
                try:
                    srv_ts = email.utils.parsedate_to_datetime(srv_date).timestamp()
                    _EDGE_CLOCK_SKEW = srv_ts - time.time()
                except Exception:
                    pass
            time.sleep(min(10.0, 1.0 * (2 ** min(attempt, 3))))
    raise last_err or RuntimeError("Edge TTS synthesis failed")


def _synthesize_chunk_ws(text: str, voice: str, rate: str) -> bytes:
    """Zero-dependency pure-Python Edge Neural TTS v2 WebSocket synthesis returning raw MP3 bytes."""
    mp3_bytes, _ = _synthesize_chunk_ws_with_meta(text, voice, rate)
    return mp3_bytes


def _build_chapter_sync_anchors(
    chunks: List[str],
    chunk_results: List[Tuple[bytes, List[Tuple[float, str]]]],
    moon_start_offset: int,
    moon_end_offset: int,
    spine_index: int,
) -> Dict[str, Any]:
    """
    Build compact sentence/chunk-level `[audio_sec, moon_char_offset, snippet_words]` anchors
    for a synthesized Read-to-Me chapter (`audio-24khz-48kbitrate-mono-mp3` = 6,000 bytes/sec CBR).
    """
    tot_chars = max(1, sum(len(c) for c in chunks))
    moon_span = max(0, int(moon_end_offset) - int(moon_start_offset))
    anchors: List[List[Any]] = []
    cum_sec = 0.0
    cum_chars = 0

    for c_text, (mp3_b, s_events) in zip(chunks, chunk_results):
        c_len = len(c_text)
        c_dur = len(mp3_b) / 6000.0
        chunk_m_start = int(moon_start_offset) + int(round((cum_chars / tot_chars) * moon_span))
        chunk_m_end = int(moon_start_offset) + int(round(((cum_chars + c_len) / tot_chars) * moon_span))

        if s_events:
            c_char_cursor = 0
            last_t = -999.0
            last_off = -999
            for s_idx, (s_off, s_txt) in enumerate(s_events):
                # Locate sentence roughly inside the chunk text to refine its char offset
                probe = s_txt[:24].strip()
                if probe:
                    found_at = c_text.find(probe, c_char_cursor)
                    if found_at >= 0:
                        c_char_cursor = found_at
                s_frac = (c_char_cursor / max(1, c_len)) if c_len > 0 else 0.0
                m_off = chunk_m_start + int(round(s_frac * max(0, chunk_m_end - chunk_m_start)))
                abs_t = round(cum_sec + max(0.0, float(s_off)), 2)
                if s_idx == 0 or (abs_t - last_t) >= 4.0 or (m_off - last_off) >= 100:
                    snip = ' '.join(s_txt.split()[:16])[:120]
                    if snip:
                        anchors.append([abs_t, int(m_off), snip])
                        last_t = abs_t
                        last_off = m_off
                c_char_cursor = min(c_len, c_char_cursor + len(s_txt))
        else:
            words = re.sub(r'\s+', ' ', c_text).strip().split()[:14]
            snip = ' '.join(words)[:120]
            if snip:
                anchors.append([round(cum_sec, 2), int(chunk_m_start), snip])

        cum_sec += c_dur
        cum_chars += c_len

    return {
        'spine_index': int(spine_index),
        'duration_sec': round(cum_sec, 2),
        'anchors': anchors,
    }


def synthesize_chapter_with_anchors(
    text: str,
    voice: str = 'en-US-AndrewNeural',
    rate: str = '+0%',
    max_workers: int = 2,
    on_chunk_done: Optional[Any] = None,
    cancel_check: Optional[Any] = None,
    spine_index: int = 0,
    moon_start_offset: int = 0,
    moon_end_offset: int = 0,
) -> Tuple[bytes, Dict[str, Any]]:
    """Synthesize a full chapter to CBR MP3 bytes while recording sentence/chunk text anchors."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    clean_voice = voice if voice in _VALID_VOICE_IDS else 'en-US-AndrewNeural'
    clean_rate = _normalize_rate(rate)
    chunks = _split_tts_chunks(text, max_chars=900)
    if not chunks:
        return b'', {'spine_index': int(spine_index), 'duration_sec': 0.0, 'anchors': []}

    total_chunks = len(chunks)
    if on_chunk_done:
        try:
            on_chunk_done(0, total_chunks)
        except Exception:
            pass

    if total_chunks == 1:
        if cancel_check and cancel_check():
            return b'', {'spine_index': int(spine_index), 'duration_sec': 0.0, 'anchors': []}
        part, s_ev = _synthesize_chunk_ws_with_meta(chunks[0], clean_voice, clean_rate)
        if on_chunk_done:
            try:
                on_chunk_done(1, 1)
            except Exception:
                pass
        anch = _build_chapter_sync_anchors(chunks, [(part, s_ev)], moon_start_offset, moon_end_offset, spine_index)
        return part, anch

    workers = max(1, min(int(max_workers or 2), total_chunks, 2))
    results: List[Optional[Tuple[bytes, List[Tuple[float, str]]]]] = [None] * total_chunks
    done_count = 0

    def _work(idx_and_chunk: Tuple[int, str]) -> Tuple[int, bytes, List[Tuple[float, str]]]:
        c_idx, c_txt = idx_and_chunk
        if cancel_check and cancel_check():
            return c_idx, b'', []
        if c_idx > 0 and workers > 1:
            time.sleep(0.22 * (c_idx % workers))
        pb, sev = _synthesize_chunk_ws_with_meta(c_txt, clean_voice, clean_rate)
        return c_idx, pb, sev

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='rtm-ws') as pool:
        futs = [pool.submit(_work, (i, ch)) for i, ch in enumerate(chunks)]
        for fut in as_completed(futs):
            c_idx, part_bytes, sev = fut.result()
            results[c_idx] = (part_bytes, sev)
            done_count += 1
            if cancel_check and cancel_check():
                for pending in futs:
                    pending.cancel()
                return b'', {'spine_index': int(spine_index), 'duration_sec': 0.0, 'anchors': []}
            if on_chunk_done:
                try:
                    on_chunk_done(done_count, total_chunks)
                except Exception:
                    pass

    ordered = [r if r is not None else (b'', []) for r in results]
    joined = b''.join(r[0] for r in ordered if r[0])
    anch = _build_chapter_sync_anchors(chunks, ordered, moon_start_offset, moon_end_offset, spine_index)
    return joined, anch


def synthesize_text_to_mp3_bytes(
    text: str,
    voice: str = 'en-US-AndrewNeural',
    rate: str = '+0%',
    max_workers: int = 2,
    on_chunk_done: Optional[Any] = None,
    cancel_check: Optional[Any] = None,
) -> bytes:
    """Synthesize a full chapter of text to CBR MP3 bytes using up to 2 staggered WS streams."""
    mp3_bytes, _ = synthesize_chapter_with_anchors(
        text=text,
        voice=voice,
        rate=rate,
        max_workers=max_workers,
        on_chunk_done=on_chunk_done,
        cancel_check=cancel_check,
    )
    return mp3_bytes


def _split_long_chapter(title: str, text: str, max_chars: int = 35000) -> List[Dict[str, str]]:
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


def _extract_epub_chapters(epub_path: Path) -> Tuple[List[Dict[str, str]], Optional[bytes]]:
    chapters: List[Dict[str, str]] = []
    cover_bytes: Optional[bytes] = None
    with zipfile.ZipFile(epub_path, 'r') as zf:
        names = zf.namelist()
        names_set = set(names)
        opfs = [n for n in names if n.lower().endswith('.opf')]
        spine_files: List[str] = []
        toc_titles: Dict[str, str] = {}
        manifest_href_by_id: Dict[str, str] = {}
        opf_dir = ''

        if opfs:
            root = ET.fromstring(zf.read(opfs[0]))
            opf_dir = os.path.dirname(opfs[0])
            cover_id = ''
            for meta in root.findall('.//{*}metadata/{*}meta'):
                if str(meta.attrib.get('name') or '').lower() == 'cover':
                    cover_id = str(meta.attrib.get('content') or '')
            for item in root.findall('.//{*}manifest/{*}item'):
                iid = item.attrib.get('id') or ''
                href = urllib.parse.unquote(item.attrib.get('href') or '')
                full_h = (f"{opf_dir}/{href}".lstrip('/') if opf_dir else href)
                manifest_href_by_id[iid] = full_h
                props = str(item.attrib.get('properties') or '').lower()
                mtype = str(item.attrib.get('media-type') or '').lower()
                if cover_bytes is None and ('cover-image' in props or (cover_id and iid == cover_id)) and mtype.startswith('image/'):
                    if full_h in names_set:
                        try:
                            cover_bytes = zf.read(full_h)
                        except Exception:
                            pass

            for itemref in root.findall('.//{*}spine/{*}itemref'):
                h = manifest_href_by_id.get(itemref.attrib.get('idref') or '', '')
                if h and h in names_set:
                    spine_files.append(h)

            for n in names:
                nl = n.lower()
                if nl.endswith('.ncx'):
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

        if not spine_files:
            spine_files = sorted(n for n in names if n.lower().endswith(('.xhtml', '.html', '.htm')))

        spine_entries: List[Dict[str, Any]] = []
        for s_idx, sf in enumerate(spine_files):
            try:
                raw_html = zf.read(sf).decode('utf-8', errors='ignore')
            except Exception:
                continue
            moon_stripped = re.sub(
                r'<[^>]+>',
                '',
                re.sub(r'<(head|style|script)[^>]*>.*?</\1>', '', raw_html, flags=re.S | re.I),
            )
            spine_entries.append({
                'spine_index': s_idx,
                'href': sf,
                'raw_html': raw_html,
                'moon_len': len(moon_stripped),
            })

        total_moon_chars = sum(int(e['moon_len']) for e in spine_entries)
        moon_cum = 0
        for entry in spine_entries:
            s_idx = int(entry['spine_index'])
            sf = str(entry['href'])
            raw_html = str(entry['raw_html'])
            moon_len = int(entry['moon_len'])
            cur_cum_start = moon_cum
            moon_cum += moon_len

            soup = BeautifulSoup(raw_html, 'html.parser')
            for bad in soup(['script', 'style', 'head', 'nav']):
                bad.decompose()
            heading = soup.find(['h1', 'h2', 'h3'])
            h_txt = heading.get_text(' ', strip=True) if heading else ''
            raw_title = (toc_titles.get(sf) or h_txt or '').strip()
            # Skip pure Table-of-Contents link-list spine pages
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
            ch_title = (raw_title or f'Chapter {len(chapters) + 1}')[:120]
            split_parts = _split_long_chapter(ch_title, final_text)
            tot_part_chars = max(1, sum(len(pt.get('text') or '') for pt in split_parts))
            part_cum = 0
            for p_i, pt in enumerate(split_parts):
                p_len = len(pt.get('text') or '')
                f_start = part_cum / tot_part_chars
                f_end = (part_cum + p_len) / tot_part_chars
                part_cum += p_len
                m_start = int(round(f_start * moon_len))
                m_end = int(round(f_end * moon_len))
                pct_s = ((cur_cum_start + m_start) / total_moon_chars * 100.0) if total_moon_chars > 0 else 0.0
                pct_e = ((cur_cum_start + m_end) / total_moon_chars * 100.0) if total_moon_chars > 0 else 0.0
                pt['spine_index'] = s_idx
                pt['part_index'] = p_i
                pt['part_count'] = len(split_parts)
                pt['moon_start_offset'] = m_start
                pt['moon_end_offset'] = m_end
                pt['full_book_start_pct'] = round(pct_s, 4)
                pt['full_book_end_pct'] = round(pct_e, 4)
                chapters.append(pt)

    return chapters, cover_bytes


def _extract_pdf_chapters(pdf_path: Path) -> Tuple[List[Dict[str, str]], Optional[bytes]]:
    chapters: List[Dict[str, str]] = []
    cover_bytes: Optional[bytes] = None
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(str(pdf_path))
        if len(doc) > 0:
            try:
                pix = doc[0].get_pixmap(dpi=110)
                cover_bytes = pix.tobytes('jpeg')
            except Exception:
                pass
        toc = doc.get_toc() or []
        if toc and len(toc) >= 2:
            top_entries = [(max(0, int(t[2]) - 1), str(t[1] or '').strip()) for t in toc if int(t[0] or 1) == 1]
            if not top_entries:
                top_entries = [(max(0, int(t[2]) - 1), str(t[1] or '').strip()) for t in toc[:60]]
            for i, (start_p, t_name) in enumerate(top_entries):
                end_p = top_entries[i + 1][0] if i + 1 < len(top_entries) else len(doc)
                if end_p <= start_p:
                    continue
                txt = '\n\n'.join((doc[p].get_text('text') or '').strip() for p in range(start_p, min(end_p, len(doc))))
                txt = re.sub(r'[ \t]+', ' ', txt).strip()
                if len(txt) >= 40:
                    chapters.extend(_split_long_chapter(t_name or f'Section {i + 1}', txt))
        if not chapters:
            chunk_pages = 15
            for start_p in range(0, len(doc), chunk_pages):
                end_p = min(len(doc), start_p + chunk_pages)
                txt = '\n\n'.join((doc[p].get_text('text') or '').strip() for p in range(start_p, end_p))
                txt = re.sub(r'[ \t]+', ' ', txt).strip()
                if len(txt) >= 40:
                    chapters.extend(_split_long_chapter(f'Pages {start_p + 1}-{end_p}', txt))
        doc.close()
        return chapters, cover_bytes
    except Exception:
        pass

    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        chunk_pages = 15
        for start_p in range(0, len(reader.pages), chunk_pages):
            end_p = min(len(reader.pages), start_p + chunk_pages)
            txt = '\n\n'.join((reader.pages[p].extract_text() or '').strip() for p in range(start_p, end_p))
            txt = re.sub(r'[ \t]+', ' ', txt).strip()
            if len(txt) >= 40:
                chapters.extend(_split_long_chapter(f'Pages {start_p + 1}-{end_p}', txt))
    except Exception:
        pass
    return chapters, cover_bytes


def _extract_txt_chapters(txt_path: Path) -> List[Dict[str, str]]:
    raw = txt_path.read_text(encoding='utf-8', errors='replace')
    parts = re.split(r'(?m)^\s*(chapter\s+(?:\d+|[ivxlcdm]+).*)$', raw, flags=re.IGNORECASE)
    chapters: List[Dict[str, str]] = []
    if len(parts) >= 4:
        preamble = parts[0].strip()
        if len(preamble) >= 80:
            chapters.extend(_split_long_chapter('Opening', preamble))
        for i in range(1, len(parts), 2):
            hdr = parts[i].strip()[:100]
            body = parts[i + 1].strip() if i + 1 < len(parts) else ''
            if len(body) >= 40:
                chapters.extend(_split_long_chapter(hdr, body))
    else:
        chapters.extend(_split_long_chapter('Part 1', raw.strip(), max_chars=12000))
    return chapters


def extract_book_chapters_for_tts(book_item: Any) -> Tuple[List[Dict[str, str]], Optional[bytes], str]:
    from .opds import _resolve_physical_file_path

    files = list(book_item.files.all())
    fmt_rank = {'.epub': 0, '.pdf': 1, '.txt': 2}
    cands: List[Tuple[int, int, Path]] = []
    seen_paths = set()
    for fl in files:
        p = _resolve_physical_file_path(fl.file_path)
        if p and p.exists() and p.suffix.lower() in fmt_rank:
            rp = str(p)
            if rp in seen_paths:
                continue
            seen_paths.add(rp)
            try:
                sz = int(p.stat().st_size)
            except Exception:
                sz = int(getattr(fl, 'file_size', 0) or 0)
            # Sort by format priority first, then LARGEST file first so full/omnibus editions beat Part-1 samplers
            cands.append((fmt_rank[p.suffix.lower()], -sz, p))
    if not cands:
        return [], None, ''
    cands.sort(key=lambda x: (x[0], x[1]))
    best_rank = cands[0][0]
    same_fmt_paths = [c[2] for c in cands if c[0] == best_rank][:6]

    cover_bytes: Optional[bytes] = None
    try:
        from .opds import _extract_cover_for_item
        cov_b = _extract_cover_for_item(book_item)
        if cov_b and len(cov_b) > 256:
            cover_bytes = cov_b
    except Exception:
        pass

    chosen = same_fmt_paths[0]
    ext = chosen.suffix.lower()

    if ext == '.epub':
        if len(same_fmt_paths) == 1:
            chaps, epub_cov = _extract_epub_chapters(chosen)
            return chaps, cover_bytes or epub_cov, chosen.name
        # Multiple EPUBs attached to the same catalog item: pick the most complete edition (most readable text)
        best_chaps: List[Dict[str, str]] = []
        best_cov: Optional[bytes] = None
        best_name = chosen.name
        best_score = -1
        for ep_path in same_fmt_paths:
            try:
                chaps, ep_cov = _extract_epub_chapters(ep_path)
                tot_chars = sum(len(c.get('text') or '') for c in chaps)
                # Prefer greatest total readable text (with chapter count tie-breaker)
                score = tot_chars + (len(chaps) * 250)
                if chaps and score > best_score:
                    best_score = score
                    best_chaps = chaps
                    best_cov = ep_cov
                    best_name = ep_path.name
            except Exception:
                continue
        return best_chaps, cover_bytes or best_cov, best_name
    if ext == '.pdf':
        chaps, pdf_cov = _extract_pdf_chapters(chosen)
        return chaps, cover_bytes or pdf_cov, chosen.name
    return _extract_txt_chapters(chosen), cover_bytes, chosen.name


def _register_read_to_me_folder_in_db(
    out_dir: Path,
    title: str,
    authors: str,
    voice: str,
    source_book_item: Optional[Any] = None,
) -> str:
    """Fast single-folder upsert of the Read-to-Me audiobook in BookDB (<50ms, no full-NAS scan)."""
    import hashlib
    from .models import CatalogItem, FileLocation
    from .opds import (
        _BOOK_AUDIO_CROSSREF_CACHE,
        inspect_audiobook_directory,
        invalidate_audiobook_catalog_cache,
    )
    from .views import _MAIN_DASHBOARD_CACHE

    folder_name = out_dir.name
    norm_dir_path = f'/audiobooks/{folder_name}'
    total_size = 0
    try:
        for entry in os.scandir(out_dir):
            if entry.is_file() and entry.name.lower().endswith('.mp3'):
                total_size += entry.stat().st_size
    except Exception:
        pass

    ab_item_id = ''
    try:
        from django.db import transaction

        fl = FileLocation.objects.filter(file_path=norm_dir_path).select_related('catalog_item').first()
        voice_lbl = next((v['label'] for v in READ_TO_ME_VOICES if v['id'] == voice), voice)
        from .models import clean_html_description
        base_desc = clean_html_description(getattr(source_book_item, 'description', ''), preserve_newlines=True)
        desc_hdr = f"🎧 Read-to-Me Neural Audiobook ({voice_lbl})"
        full_desc = f"{desc_hdr}\n\n{base_desc}" if base_desc else desc_hdr
        cov_thumb = getattr(source_book_item, 'cover_thumbnail', None) if source_book_item else None

        if fl and fl.catalog_item:
            it = fl.catalog_item
            it.title = title
            it.authors = authors
            it.publisher = 'Read-to-Me Neural Audio'
            it.item_type = 'AUDIOBOOK'
            if full_desc:
                it.description = full_desc
            if cov_thumb and not it.cover_thumbnail:
                it.cover_thumbnail = cov_thumb
            it.save()
            fl.file_size = total_size
            fl.file_format = 'MP3'
            fl.library_name = 'Audiobooks'
            fl.library_path = '/audiobooks'
            fl.save(update_fields=['file_size', 'file_format', 'library_name', 'library_path'])
            ab_item_id = str(it.id)
        else:
            with transaction.atomic():
                it = (
                    CatalogItem.objects.filter(
                        item_type='AUDIOBOOK',
                        publisher='Read-to-Me Neural Audio',
                        title=title,
                        authors=authors,
                        files__isnull=True,
                    )
                    .order_by('-created_at')
                    .first()
                )
                if it is None:
                    it = CatalogItem.objects.create(
                        title=title,
                        authors=authors,
                        publisher='Read-to-Me Neural Audio',
                        pub_date=getattr(source_book_item, 'pub_date', None) if source_book_item else None,
                        isbn=getattr(source_book_item, 'isbn', None) if source_book_item else None,
                        asin=getattr(source_book_item, 'asin', None) if source_book_item else None,
                        item_type='AUDIOBOOK',
                        description=full_desc,
                        cover_thumbnail=cov_thumb,
                    )
                FileLocation.objects.create(
                    catalog_item=it,
                    file_path=norm_dir_path,
                    file_name=folder_name,
                    file_format='MP3',
                    file_size=total_size,
                    file_hash=hashlib.sha256(norm_dir_path.encode('utf-8')).hexdigest(),
                    library_name='Audiobooks',
                    library_path='/audiobooks',
                )
                ab_item_id = str(it.id)

        # Index chapters into catalog_periodical_toc so chapter list shows immediately
        info = inspect_audiobook_directory(norm_dir_path, include_cover=False, parse_all_chapters=True)
        ch_list = list(info.get('chapters') or []) if info.get('ok') else []
        if ch_list and ab_item_id:
            toc_rows = [
                [
                    ab_item_id,
                    norm_dir_path,
                    'Audiobooks',
                    title[:250],
                    None,
                    int(i + 1),
                    f"Ch. {i + 1}",
                    str(ch.get('title') or f'Chapter {i + 1}')[:480],
                    authors[:480],
                    str(ch.get('formatted_duration') or '')[:60],
                    '',
                    'audiobook_chapters',
                ]
                for i, ch in enumerate(ch_list)
            ]
            with connection.cursor() as cur:
                cur.execute("DELETE FROM catalog_periodical_toc WHERE catalog_item_id = %s", [ab_item_id])
                cur.executemany(
                    """
                    INSERT INTO catalog_periodical_toc (
                        catalog_item_id, file_path, series_title, issue_title, pub_year,
                        entry_order, section, article_title, article_authors, page_number,
                        summary, extract_method, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    """,
                    toc_rows,
                )
    except Exception:
        pass

    try:
        from .opds import get_audiobook_catalog_index
        invalidate_audiobook_catalog_cache()
        get_audiobook_catalog_index(force_refresh=True)
        _BOOK_AUDIO_CROSSREF_CACHE['expires_at'] = 0.0
        _MAIN_DASHBOARD_CACHE['expires_at'] = 0.0
    except Exception:
        pass
    return ab_item_id


def _is_job_cancelled(job_id: int) -> bool:
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT status FROM catalog_read_to_me_jobs WHERE id = %s", [job_id])
            r = cur.fetchone()
            return bool(r and str(r[0]) == 'cancelled')
    except Exception:
        return False


def _update_job(job_id: int, **fields: Any) -> None:
    if not fields:
        return
    sets = [f"{k} = %s" for k in fields.keys()] + ["updated_at = CURRENT_TIMESTAMP"]
    vals = list(fields.values()) + [job_id]
    try:
        with connection.cursor() as cur:
            cur.execute(f"UPDATE catalog_read_to_me_jobs SET {', '.join(sets)} WHERE id = %s", vals)
    except Exception:
        pass


def _run_read_to_me_worker(job_id: int, book_item_id: str, voice: str, rate: str) -> None:
    close_old_connections()
    try:
        from .opds import resolve_catalog_item_by_id_or_fallback
        book_item = resolve_catalog_item_by_id_or_fallback(book_item_id)
        if not book_item:
            _update_job(job_id, status='failed', error_message='Source book not found.')
            return

        ab_root = _resolve_audiobooks_root()
        if not ab_root:
            _update_job(job_id, status='failed', error_message='Audiobooks directory (/audiobooks) is not accessible.')
            return

        _update_job(job_id, status='extracting', current_chapter_title='Extracting ebook chapters...')
        chapters, cover_bytes, source_file_name = extract_book_chapters_for_tts(book_item)
        if not chapters:
            _update_job(job_id, status='failed', error_message='Could not extract readable text chapters from this book (supports EPUB, PDF, TXT).')
            return

        title = str(book_item.title or 'Untitled').strip()
        authors = str(book_item.authors or 'Unknown Author').strip()
        first_author = authors.split(',')[0].strip() or 'Unknown Author'
        folder_name = f"{_safe_filename(title, 65)} - {_safe_filename(first_author, 35)} [Read-to-Me]"
        out_dir = ab_root / folder_name
        out_dir.mkdir(parents=True, exist_ok=True)

        # Remove any stale MP3 files from an earlier/partial edition whose filenames don't match the new chapter plan
        expected_mp3_names = {
            f"{i:03d} - {_safe_filename(str(c.get('title') or f'Chapter {i}').strip(), 70)}.mp3"
            for i, c in enumerate(chapters, 1)
        }
        prev_voice = ''
        try:
            old_meta_p = out_dir / 'read_to_me.json'
            if old_meta_p.exists():
                old_meta = json.loads(old_meta_p.read_text(encoding='utf-8')) or {}
                prev_voice = str(old_meta.get('voice') or '')
        except Exception:
            pass
        voice_changed = bool(prev_voice and prev_voice != voice)
        try:
            for existing_f in list(out_dir.glob('*.mp3')):
                if voice_changed or existing_f.name not in expected_mp3_names:
                    try:
                        existing_f.unlink()
                    except Exception:
                        pass
        except Exception:
            pass

        if cover_bytes:
            cov_path = out_dir / 'cover.jpg'
            if not cov_path.exists():
                try:
                    cov_path.write_bytes(cover_bytes)
                except Exception:
                    pass

        chapter_map = []
        for c_idx, ch_item in enumerate(chapters):
            if 'spine_index' in ch_item:
                chapter_map.append({
                    'index': c_idx,
                    'title': str(ch_item.get('title') or f'Chapter {c_idx + 1}')[:120],
                    'spine_index': int(ch_item.get('spine_index', 0)),
                    'part_index': int(ch_item.get('part_index', 0)),
                    'part_count': int(ch_item.get('part_count', 1)),
                    'moon_start_offset': int(ch_item.get('moon_start_offset', 0)),
                    'moon_end_offset': int(ch_item.get('moon_end_offset', 0)),
                    'full_book_start_pct': float(ch_item.get('full_book_start_pct', 0.0)),
                    'full_book_end_pct': float(ch_item.get('full_book_end_pct', 0.0)),
                })

        meta_json: Dict[str, Any] = {
            'source_book_item_id': str(book_item.id),
            'source_file_name': source_file_name,
            'title': title,
            'authors': authors,
            'publisher': 'Read-to-Me Neural Audio',
            'description': str(book_item.description or '')[:2000],
            'voice': voice,
            'rate': rate,
            'generated_by': 'MyLibrary Read-to-Me',
            'chapters_count': len(chapters),
        }
        if chapter_map:
            meta_json['chapter_map'] = chapter_map
        (out_dir / 'read_to_me.json').write_text(json.dumps(meta_json, indent=2, ensure_ascii=False), encoding='utf-8')

        _update_job(
            job_id,
            status='synthesizing',
            output_dir=f'/audiobooks/{folder_name}',
            total_chapters=len(chapters),
            completed_chapters=0,
            current_chapter_title=chapters[0]['title'][:500],
        )

        sync_anchors_path = out_dir / 'sync_anchors.json'
        sync_anchors_doc: Dict[str, Any] = {'version': 1, 'chapters': {}}
        if not voice_changed and sync_anchors_path.exists():
            try:
                loaded_sa = json.loads(sync_anchors_path.read_text(encoding='utf-8')) or {}
                if isinstance(loaded_sa, dict) and isinstance(loaded_sa.get('chapters'), dict):
                    sync_anchors_doc = loaded_sa
            except Exception:
                sync_anchors_doc = {'version': 1, 'chapters': {}}

        ab_item_id = ''
        total_ch = len(chapters)
        for idx, ch in enumerate(chapters, 1):
            if _is_job_cancelled(job_id):
                return
            ch_title = str(ch.get('title') or f'Chapter {idx}').strip()
            ch_text = str(ch.get('text') or '').strip()
            out_dir.mkdir(parents=True, exist_ok=True)
            mp3_name = f"{idx:03d} - {_safe_filename(ch_title, 70)}.mp3"
            mp3_path = out_dir / mp3_name

            if not (mp3_path.exists() and mp3_path.stat().st_size > 4096):
                spoken_text = f"{ch_title}.\n\n{ch_text}" if not ch_text.lower().startswith(ch_title.lower()[:20]) else ch_text

                def _on_chunk(done_c: int, tot_c: int, _idx: int = idx, _title: str = ch_title) -> None:
                    frac_pct = round((((_idx - 1) + (done_c / max(1, tot_c))) / max(1, total_ch)) * 100.0, 1)
                    lbl = f"Ch. {_idx}/{total_ch}: {_title[:340]} (chunk {done_c}/{tot_c})"
                    _update_job(job_id, current_chapter_title=lbl[:450], progress_pct_override=frac_pct)

                mp3_audio, ch_anchors = synthesize_chapter_with_anchors(
                    spoken_text,
                    voice=voice,
                    rate=rate,
                    max_workers=4,
                    on_chunk_done=_on_chunk,
                    cancel_check=lambda: _is_job_cancelled(job_id),
                    spine_index=int(ch.get('spine_index', 0)),
                    moon_start_offset=int(ch.get('moon_start_offset', 0)),
                    moon_end_offset=int(ch.get('moon_end_offset', 0)),
                )
                if _is_job_cancelled(job_id):
                    return
                if not mp3_audio:
                    continue
                out_dir.mkdir(parents=True, exist_ok=True)
                tag = _build_id3v2_tag(ch_title, title, authors, idx, total_ch)
                tmp_p = mp3_path.with_suffix('.mp3.tmp')
                tmp_p.write_bytes(tag + mp3_audio)
                tmp_p.replace(mp3_path)
                if 'spine_index' in ch and ch_anchors.get('anchors'):
                    sync_anchors_doc.setdefault('chapters', {})[str(idx - 1)] = ch_anchors
                    try:
                        sa_tmp = sync_anchors_path.with_suffix('.json.tmp')
                        sa_tmp.write_text(json.dumps(sync_anchors_doc, ensure_ascii=False), encoding='utf-8')
                        sa_tmp.replace(sync_anchors_path)
                    except Exception:
                        pass

            done_pct = round((idx / max(1, total_ch)) * 100.0, 1)
            _update_job(
                job_id,
                completed_chapters=idx,
                progress_pct_override=done_pct,
                current_chapter_title=f"Ch. {idx}/{total_ch} done: {ch_title[:380]}",
            )
            if idx == 1 or idx % 5 == 0:
                ab_item_id = _register_read_to_me_folder_in_db(out_dir, title, authors, voice, source_book_item=book_item) or ab_item_id
                if ab_item_id:
                    _update_job(job_id, audiobook_item_id=ab_item_id)

        ab_item_id = _register_read_to_me_folder_in_db(out_dir, title, authors, voice, source_book_item=book_item) or ab_item_id
        _update_job(
            job_id,
            status='completed',
            completed_chapters=total_ch,
            progress_pct_override=100.0,
            current_chapter_title='Complete',
            audiobook_item_id=ab_item_id,
        )
    except Exception as exc:
        _update_job(job_id, status='failed', error_message=str(exc)[:1000])
    finally:
        with _JOB_THREADS_LOCK:
            _ACTIVE_THREADS.pop(job_id, None)
        close_old_connections()


def _row_to_job_dict(r: Tuple[Any, ...]) -> Dict[str, Any]:
    created_dt = r[13]
    updated_dt = r[14]
    total_ch = int(r[9] or 0)
    done_ch = int(r[10] or 0)
    pct_override = r[15] if len(r) > 15 else None
    if pct_override is not None:
        pct = round(max(0.0, min(100.0, float(pct_override))), 1)
    else:
        pct = round((done_ch / total_ch) * 100.0, 1) if total_ch > 0 else 0.0
    return {
        'id': int(r[0]),
        'book_item_id': str(r[1] or ''),
        'audiobook_item_id': str(r[2] or ''),
        'title': str(r[3] or ''),
        'authors': str(r[4] or ''),
        'voice': str(r[5] or 'en-US-AndrewNeural'),
        'rate': str(r[6] or '+0%'),
        'output_dir': str(r[7] or ''),
        'status': str(r[8] or 'queued'),
        'total_chapters': total_ch,
        'completed_chapters': done_ch,
        'progress_pct': pct,
        'current_chapter_title': str(r[11] or ''),
        'error_message': str(r[12] or ''),
        'created_at': created_dt.strftime('%Y-%m-%d %H:%M') if hasattr(created_dt, 'strftime') else str(created_dt or ''),
        'updated_at': updated_dt.strftime('%Y-%m-%d %H:%M') if hasattr(updated_dt, 'strftime') else str(updated_dt or ''),
    }


def _refresh_queued_waiting_labels(active_title: str = '') -> None:
    """Update `current_chapter_title` on waiting `'queued'` jobs with their live FIFO queue position."""
    try:
        with connection.cursor() as cur:
            if not active_title:
                cur.execute(
                    "SELECT title FROM catalog_read_to_me_jobs WHERE status IN ('extracting', 'synthesizing') ORDER BY id ASC LIMIT 1"
                )
                ar = cur.fetchone()
                if ar and ar[0]:
                    active_title = str(ar[0])
            cur.execute(
                "SELECT id FROM catalog_read_to_me_jobs WHERE status = 'queued' ORDER BY created_at ASC, id ASC"
            )
            q_ids = [int(r[0]) for r in cur.fetchall()]
            after_note = f' — after "{active_title[:60]}"' if active_title else ''
            for pos, qid in enumerate(q_ids, 1):
                lbl = f"Queued (#{pos} waiting{after_note})"
                cur.execute(
                    "UPDATE catalog_read_to_me_jobs SET current_chapter_title = %s WHERE id = %s AND status = 'queued'",
                    [lbl[:450], qid],
                )
    except Exception:
        pass


def auto_cancel_queued_read_to_me_jobs_with_real_audiobook(
    book_item_ids: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Auto-cancel any `'queued'` Read-to-Me TTS jobs whose book now has a real
    (non-Read-to-Me) local audiobook in `/audiobooks/`.
    """
    _ensure_read_to_me_table()
    filter_ids = [str(x).strip() for x in (book_item_ids or []) if str(x).strip()] if book_item_ids is not None else None
    try:
        with connection.cursor() as cur:
            if filter_ids:
                cur.execute(
                    """
                    SELECT id, book_item_id, title, authors
                    FROM catalog_read_to_me_jobs
                    WHERE status = 'queued' AND book_item_id = ANY(%s)
                    ORDER BY id ASC
                    """,
                    [filter_ids],
                )
            else:
                cur.execute(
                    """
                    SELECT id, book_item_id, title, authors
                    FROM catalog_read_to_me_jobs
                    WHERE status = 'queued'
                    ORDER BY id ASC
                    """
                )
            queued_rows = cur.fetchall()
    except Exception as exc:
        return {'ok': False, 'error': str(exc), 'cancelled_count': 0, 'cancelled_jobs': []}

    if not queued_rows:
        return {'ok': True, 'cancelled_count': 0, 'cancelled_jobs': []}

    from .models import CatalogItem
    from .opds import _build_local_nas_only_audio_lookup, _match_book_fields_against_audio_dicts
    nas_lk = _build_local_nas_only_audio_lookup(exclude_read_to_me=True)
    ab_code = nas_lk.get('audio_by_code') or {}
    ab_norm = nas_lk.get('audio_by_norm') or {}
    ab_base = nas_lk.get('audio_by_base') or {}
    if not (ab_code or ab_norm or ab_base):
        return {'ok': True, 'cancelled_count': 0, 'cancelled_jobs': []}

    import uuid as _uuid
    valid_uuids = []
    for _jid, b_id, _t, _a in queued_rows:
        try:
            valid_uuids.append(_uuid.UUID(str(b_id or '').strip()))
        except Exception:
            continue
    items_by_id: Dict[str, tuple] = {}
    if valid_uuids:
        try:
            for pk_v, t_v, a_v, asin_v, isbn_v in CatalogItem.objects.filter(id__in=valid_uuids).values_list(
                'id', 'title', 'authors', 'asin', 'isbn'
            ):
                items_by_id[str(pk_v)] = (t_v or '', a_v or '', asin_v or '', isbn_v or '')
        except Exception:
            items_by_id = {}

    cancelled_jobs: List[Dict[str, Any]] = []
    for jid, b_id, j_title, j_authors in queued_rows:
        bid_s = str(b_id or '').strip()
        ci_meta = items_by_id.get(bid_s)
        matched_aids: List[str] = []
        if ci_meta:
            matched_aids = _match_book_fields_against_audio_dicts(
                ci_meta[0], ci_meta[1], ci_meta[2], ci_meta[3], ab_code, ab_norm, ab_base
            )
        if not matched_aids and (j_title or ''):
            matched_aids = _match_book_fields_against_audio_dicts(
                str(j_title or ''), str(j_authors or ''), '', '', ab_code, ab_norm, ab_base
            )
        if matched_aids:
            try:
                with connection.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE catalog_read_to_me_jobs
                        SET status = 'cancelled',
                            error_message = 'Auto-cancelled: real audiobook added to MyLibrary',
                            current_chapter_title = 'Auto-cancelled — real audiobook added',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s AND status = 'queued'
                        """,
                        [int(jid)],
                    )
                    if (cur.rowcount or 0) > 0:
                        cancelled_jobs.append({
                            'id': int(jid),
                            'book_item_id': bid_s,
                            'title': str(j_title or (ci_meta[0] if ci_meta else '')),
                        })
            except Exception:
                pass

    if cancelled_jobs:
        _refresh_queued_waiting_labels()
    return {
        'ok': True,
        'cancelled_count': len(cancelled_jobs),
        'cancelled_jobs': cancelled_jobs,
    }


_SUPERSEDED_RTM_CACHE: Dict[str, Any] = {'expires_at': 0.0, 'data': None, 'refreshing': False}


def find_superseded_read_to_me_audiobooks(force_refresh: bool = False) -> Dict[str, Dict[str, Any]]:
    """
    Find all already-converted `[Read-to-Me]` AUDIOBOOK items that now have a matching
    real (non-Read-to-Me) local audiobook in `/audiobooks/`.
    Returns `{rtm_item_id: {'real_audio_id', 'real_audio_title', 'rtm_dir_path', 'rtm_title'}}`.
    """
    now_m = time.monotonic()
    exp_at = float(_SUPERSEDED_RTM_CACHE.get('expires_at') or 0.0)
    cached_data = _SUPERSEDED_RTM_CACHE.get('data')
    if not force_refresh and cached_data is not None and now_m < exp_at:
        return dict(cached_data)

    if not force_refresh and cached_data is not None and exp_at > 0.0:
        if not _SUPERSEDED_RTM_CACHE.get('refreshing'):
            _SUPERSEDED_RTM_CACHE['refreshing'] = True

            def _bg_sup_rtm():
                try:
                    find_superseded_read_to_me_audiobooks(force_refresh=True)
                except Exception:
                    pass
                finally:
                    _SUPERSEDED_RTM_CACHE['refreshing'] = False
                    try:
                        from .pg_scanner_db import close_thread_scanner_db
                        close_thread_scanner_db()
                    except Exception:
                        pass

            threading.Thread(target=_bg_sup_rtm, daemon=True).start()
        return dict(cached_data)

    from .models import CatalogItem
    from .opds import _build_local_nas_only_audio_lookup, _match_book_fields_against_audio_dicts

    nas_lk = _build_local_nas_only_audio_lookup(exclude_read_to_me=True)
    ab_code = nas_lk.get('audio_by_code') or {}
    ab_norm = nas_lk.get('audio_by_norm') or {}
    ab_base = nas_lk.get('audio_by_base') or {}
    if not (ab_code or ab_norm or ab_base):
        _SUPERSEDED_RTM_CACHE['data'] = {}
        _SUPERSEDED_RTM_CACHE['expires_at'] = now_m + 300.0
        return {}

    rtm_items = list(
        CatalogItem.objects.filter(item_type='AUDIOBOOK')
        .filter(
            models.Q(publisher__icontains='Read-to-Me')
            | models.Q(files__file_path__startswith='/audiobooks/', files__file_path__icontains='[Read-to-Me]')
        )
        .distinct()
        .prefetch_related('files')
        .only('id', 'title', 'authors', 'asin', 'isbn', 'publisher')
    )
    if not rtm_items:
        _SUPERSEDED_RTM_CACHE['data'] = {}
        _SUPERSEDED_RTM_CACHE['expires_at'] = now_m + 300.0
        return {}

    matched_map: Dict[str, Dict[str, Any]] = {}
    real_ids_needed: Set[str] = set()
    for it in rtm_items:
        rtm_id = str(it.id)
        matched_aids = _match_book_fields_against_audio_dicts(
            it.title or '', it.authors or '', it.asin or '', it.isbn or '', ab_code, ab_norm, ab_base
        )
        real_aids = [str(aid) for aid in matched_aids if str(aid) != rtm_id]
        if not real_aids:
            continue
        real_id = real_aids[0]
        real_ids_needed.add(real_id)
        rtm_dir = ''
        for f in it.files.all():
            if f.file_path:
                rtm_dir = f.file_path
                break
        matched_map[rtm_id] = {
            'real_audio_id': real_id,
            'real_audio_title': it.title or '',
            'rtm_dir_path': rtm_dir,
            'rtm_title': it.title or '',
        }

    if real_ids_needed:
        try:
            real_titles = {
                str(pk): str(t or '')
                for pk, t in CatalogItem.objects.filter(id__in=list(real_ids_needed)).values_list('id', 'title')
            }
            for info in matched_map.values():
                if info['real_audio_id'] in real_titles:
                    info['real_audio_title'] = real_titles[info['real_audio_id']]
        except Exception:
            pass

    _SUPERSEDED_RTM_CACHE['data'] = matched_map
    _SUPERSEDED_RTM_CACHE['expires_at'] = now_m + 300.0
    return dict(matched_map)


def transfer_read_to_me_bookmarks_to_real_audiobooks() -> Dict[str, Any]:
    """
    Option A non-destructive bookmark transfer:
    When a real commercial audiobook matches an existing `[Read-to-Me]` copy and the
    real audiobook has NO listening progress yet while the `[Read-to-Me]` copy does,
    copy the equivalent percentage position and linked Moon+ ebook to the real audiobook.
    Never modifies, moves, or deletes the `[Read-to-Me]` files or catalog item.
    """
    from .app_options import is_feature_enabled
    if not is_feature_enabled('rtm_auto_bookmark_transfer', True):
        return {'ok': True, 'transferred_count': 0, 'transferred': [], 'skipped_disabled': True}

    from .models import CatalogItem
    from .opds import (
        get_audiobook_bookmark,
        inspect_audiobook_directory,
        save_audiobook_linked_ebook,
        save_audiobook_position,
    )

    superseded = find_superseded_read_to_me_audiobooks(force_refresh=True)
    transferred: List[Dict[str, Any]] = []
    if not superseded:
        return {'ok': True, 'transferred_count': 0, 'transferred': []}

    for rtm_id, info in superseded.items():
        real_id = info['real_audio_id']
        try:
            rtm_bm = get_audiobook_bookmark(rtm_id, title=info.get('rtm_title', ''), file_path=info.get('rtm_dir_path', '')) or {}
            rtm_pct = float(rtm_bm.get('progress_pct') or 0.0)
            rtm_linked = rtm_bm.get('linked_ebook') if isinstance(rtm_bm.get('linked_ebook'), dict) else None
            if rtm_pct <= 0.5 and not rtm_linked:
                continue

            real_item = CatalogItem.objects.filter(id=real_id).prefetch_related('files').first()
            if not real_item:
                continue
            real_dir = ''
            for f in real_item.files.all():
                if f.file_path:
                    real_dir = f.file_path
                    break
            real_bm = get_audiobook_bookmark(real_id, title=real_item.title or '', file_path=real_dir) or {}
            real_pct = float(real_bm.get('progress_pct') or 0.0)
            real_el = float(real_bm.get('total_elapsed_sec') or 0.0)

            did_transfer = False
            if rtm_pct > 0.5 and real_pct <= 0.1 and real_el <= 5.0 and real_dir:
                ab_info = inspect_audiobook_directory(real_dir, include_cover=False, parse_all_chapters=True)
                chs = ab_info.get('chapters') or []
                tot_dur = float(ab_info.get('total_duration_sec') or 0.0)
                if chs and tot_dur > 0.0:
                    target_el = max(0.0, min(tot_dur, tot_dur * (rtm_pct / 100.0)))
                    target_idx = 0
                    target_pos = 0.0
                    acc = 0.0
                    for idx, ch in enumerate(chs):
                        c_dur = float(ch.get('duration_sec') or 0.0)
                        if target_el <= acc + c_dur or idx == len(chs) - 1:
                            target_idx = idx
                            target_pos = max(0.0, min(c_dur, target_el - acc))
                            break
                        acc += c_dur
                    ch_title = str(chs[target_idx].get('title') or f"Chapter {target_idx + 1}")
                    save_audiobook_position(
                        item_id=real_id,
                        chapter_index=target_idx,
                        chapter_title=ch_title,
                        position_sec=target_pos,
                        total_elapsed_sec=target_el,
                        total_duration_sec=tot_dur,
                        playback_rate=float(rtm_bm.get('playback_rate') or 1.0),
                        sleep_timer_minutes=int(rtm_bm.get('sleep_timer_minutes') or 30),
                        file_path=real_dir,
                        auto_bookmark_label=f"Transferred from Read-to-Me ({rtm_pct:.1f}%)",
                    )
                    did_transfer = True

            if rtm_linked and not real_bm.get('linked_ebook'):
                save_audiobook_linked_ebook(
                    item_id=real_id,
                    linked_ebook=rtm_linked,
                    title=real_item.title or '',
                    authors=real_item.authors or '',
                    file_path=real_dir,
                )
                did_transfer = True

            if did_transfer:
                transferred.append({
                    'rtm_id': rtm_id,
                    'real_audio_id': real_id,
                    'title': real_item.title or info.get('real_audio_title', ''),
                    'transferred_pct': round(rtm_pct, 1),
                })
        except Exception:
            continue

    return {
        'ok': True,
        'transferred_count': len(transferred),
        'transferred': transferred,
    }


def archive_read_to_me_audiobook(rtm_item_id: str) -> Dict[str, Any]:
    """
    Explicit 1-click user action (Option A): safely archive a `[Read-to-Me]` audiobook folder
    into `/audiobooks/_archived_read_to_me/` after transferring any listening progress to its
    matching real commercial audiobook, and remove its duplicate catalog row.
    Refuses to operate on non-Read-to-Me audiobooks.
    """
    import shutil
    from .models import CatalogItem
    from .opds import (
        _AUDIOBOOK_CATALOG_CACHE,
        _BOOK_AUDIO_CROSSREF_CACHE,
        _resolve_audiobooks_root,
    )

    cid = str(rtm_item_id or '').strip()
    if not cid:
        return {'ok': False, 'error': 'item_id is required'}
    item = CatalogItem.objects.filter(id=cid, item_type='AUDIOBOOK').prefetch_related('files').first()
    if not item:
        return {'ok': False, 'error': 'Read-to-Me audiobook not found'}

    fls = list(item.files.all())
    dir_path = next((f.file_path for f in fls if f.file_path), '')
    is_rtm = ('read-to-me' in (item.publisher or '').lower()) or ('[read-to-me]' in dir_path.lower())
    if not is_rtm:
        return {'ok': False, 'error': 'Refusing to archive a non-Read-to-Me commercial audiobook'}

    # Transfer any bookmark first (non-destructive)
    transfer_res = transfer_read_to_me_bookmarks_to_real_audiobooks()

    root_p = _resolve_audiobooks_root()
    archived_to = ''
    if root_p and dir_path.startswith('/audiobooks/'):
        rel_folder = dir_path[len('/audiobooks/'):].strip('/')
        if rel_folder and '/' not in rel_folder and not rel_folder.startswith('_archived'):
            src_dir = root_p / rel_folder
            if src_dir.exists() and src_dir.is_dir():
                arch_root = root_p / '_archived_read_to_me'
                arch_root.mkdir(parents=True, exist_ok=True)
                dest_dir = arch_root / rel_folder
                if dest_dir.exists():
                    dest_dir = arch_root / f"{rel_folder}_{int(time.time())}"
                shutil.move(str(src_dir), str(dest_dir))
                archived_to = str(dest_dir)

    item_title = item.title or cid
    for fl in fls:
        fl.delete()
    item.delete()

    _SUPERSEDED_RTM_CACHE['expires_at'] = 0.0
    _AUDIOBOOK_CATALOG_CACHE['expires_at'] = 0.0
    _BOOK_AUDIO_CROSSREF_CACHE['expires_at'] = 0.0
    _BOOK_AUDIO_CROSSREF_CACHE['audio_expires_at'] = 0.0
    return {
        'ok': True,
        'archived_item_id': cid,
        'title': item_title,
        'archived_to': archived_to,
        'transferred_count': int(transfer_res.get('transferred_count') or 0),
        'message': f'Archived "{item_title}" to _archived_read_to_me.',
    }


def _read_to_me_queue_dispatcher_loop() -> None:
    """
    Cluster-wide single-book FIFO queue runner guarded by PostgreSQL session advisory lock.
    Ensures at most ONE Read-to-Me book synthesizes at a time across all Gunicorn workers,
    drains queued books in FIFO order, and auto-resumes interrupted jobs from saved MP3s.
    """
    global _QUEUE_DISPATCHER_THREAD
    lock_conn = None
    got_lock = False
    try:
        params = connection.get_connection_params()
        lock_conn = connection.get_new_connection(params)
        lock_conn.autocommit = True
        with lock_conn.cursor() as lcur:
            lcur.execute("SELECT pg_try_advisory_lock(%s)", [_RTM_QUEUE_ADVISORY_LOCK_KEY])
            row = lcur.fetchone()
            got_lock = bool(row and row[0])
            if not got_lock:
                # Auto-reclaim orphaned advisory lock if head synthesizing job hasn't updated in >140s
                lcur.execute(
                    """
                    SELECT EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MAX(updated_at)))
                    FROM catalog_read_to_me_jobs
                    WHERE status IN ('extracting', 'synthesizing')
                    """
                )
                r_idle = lcur.fetchone()
                if r_idle and r_idle[0] is not None and float(r_idle[0]) > 140.0:
                    lcur.execute(
                        """
                        SELECT pg_terminate_backend(pid)
                        FROM pg_locks
                        WHERE locktype = 'advisory'
                          AND objid = %s
                          AND pid <> pg_backend_pid()
                        """,
                        [_RTM_QUEUE_ADVISORY_LOCK_KEY],
                    )
                    time.sleep(0.35)
                    lcur.execute("SELECT pg_try_advisory_lock(%s)", [_RTM_QUEUE_ADVISORY_LOCK_KEY])
                    r2 = lcur.fetchone()
                    got_lock = bool(r2 and r2[0])
        if not got_lock:
            return

        while True:
            close_old_connections()
            next_job = None
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, book_item_id, voice, rate, title, status
                    FROM catalog_read_to_me_jobs
                    WHERE status IN ('extracting', 'synthesizing', 'queued')
                    ORDER BY CASE WHEN status IN ('extracting', 'synthesizing') THEN 0 ELSE 1 END, created_at ASC, id ASC
                    LIMIT 1
                    """
                )
                next_job = cur.fetchone()

            if not next_job:
                break

            jid, b_id, j_voice, j_rate, j_title, j_status = (
                int(next_job[0]),
                str(next_job[1] or ''),
                str(next_job[2] or 'en-US-AndrewNeural'),
                str(next_job[3] or '+0%'),
                str(next_job[4] or 'Audiobook'),
                str(next_job[5] or 'queued'),
            )
            if j_status == 'queued':
                chk = auto_cancel_queued_read_to_me_jobs_with_real_audiobook(book_item_ids=[b_id])
                if int(chk.get('cancelled_count') or 0) > 0:
                    continue
            _refresh_queued_waiting_labels(active_title=j_title)
            _run_read_to_me_worker(jid, b_id, j_voice, j_rate)
            _refresh_queued_waiting_labels(active_title='')
    except Exception:
        pass
    finally:
        if lock_conn is not None:
            try:
                if got_lock:
                    with lock_conn.cursor() as lcur:
                        lcur.execute("SELECT pg_advisory_unlock(%s)", [_RTM_QUEUE_ADVISORY_LOCK_KEY])
            except Exception:
                pass
            try:
                lock_conn.close()
            except Exception:
                pass
        with _JOB_THREADS_LOCK:
            if _QUEUE_DISPATCHER_THREAD is threading.current_thread():
                _QUEUE_DISPATCHER_THREAD = None
        close_old_connections()


def _ensure_queue_dispatcher_running() -> None:
    """Start the local queue-dispatcher daemon thread if not already alive in this process."""
    global _QUEUE_DISPATCHER_THREAD
    with _JOB_THREADS_LOCK:
        if _QUEUE_DISPATCHER_THREAD is not None and _QUEUE_DISPATCHER_THREAD.is_alive():
            return
        t = threading.Thread(
            target=_read_to_me_queue_dispatcher_loop,
            name='read-to-me-queue-dispatcher',
            daemon=True,
        )
        _QUEUE_DISPATCHER_THREAD = t
        t.start()


def _get_active_queue_snapshot() -> List[Dict[str, Any]]:
    cols = (
        "id, book_item_id, audiobook_item_id, title, authors, voice, rate, "
        "output_dir, status, total_chapters, completed_chapters, "
        "current_chapter_title, error_message, created_at, updated_at, progress_pct_override"
    )
    out: List[Dict[str, Any]] = []
    try:
        with connection.cursor() as cur:
            cur.execute(
                f"""
                SELECT {cols}, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - updated_at)) AS idle_sec
                FROM catalog_read_to_me_jobs
                WHERE status IN ('extracting', 'synthesizing', 'queued')
                ORDER BY CASE WHEN status IN ('extracting', 'synthesizing') THEN 0 ELSE 1 END, created_at ASC, id ASC
                LIMIT 25
                """
            )
            rows = cur.fetchall()
        needs_wake = False
        wait_pos = 0
        for idx, r in enumerate(rows):
            jd = _row_to_job_dict(r[:16])
            idle_s = float(r[16] or 0.0)
            if idx == 0 and jd['status'] in ('extracting', 'synthesizing'):
                jd['queue_position'] = 0
                if idle_s > 45.0:
                    needs_wake = True
            else:
                wait_pos += 1
                jd['queue_position'] = wait_pos
                if idx == 0 and jd['status'] == 'queued':
                    needs_wake = True
            out.append(jd)
        if rows:
            _ensure_queue_dispatcher_running()
    except Exception:
        pass
    return out


_COMMON_FEMALE_FIRST_NAMES = {
    'abigail', 'ada', 'adriana', 'alice', 'alicia', 'alison', 'allison', 'amanda', 'amber', 'amelia',
    'amy', 'ana', 'andrea', 'angela', 'ann', 'anna', 'anne', 'annie', 'aria', 'ariana', 'ashley',
    'audrey', 'ava', 'barbara', 'beatrice', 'becky', 'bella', 'beth', 'betty', 'beverly', 'bonnie',
    'brenda', 'bridget', 'brittany', 'brooke', 'camila', 'candace', 'carla', 'carmen', 'carol',
    'caroline', 'carolyn', 'carrie', 'cassandra', 'catherine', 'cathy', 'cecilia', 'charlotte',
    'chelsea', 'cheryl', 'chloe', 'christina', 'christine', 'cindy', 'claire', 'clara', 'claudia',
    'colleen', 'connie', 'courtney', 'crystal', 'cynthia', 'daisy', 'dana', 'danielle', 'dawn',
    'deborah', 'debra', 'denise', 'diana', 'diane', 'donna', 'doris', 'dorothy', 'edith', 'eileen',
    'elaine', 'eleanor', 'elena', 'eliza', 'elizabeth', 'ella', 'ellen', 'eloise', 'elsa', 'emily',
    'emma', 'erica', 'erin', 'esther', 'eva', 'evelyn', 'faith', 'fiona', 'florence', 'frances',
    'gabriella', 'gabrielle', 'gail', 'georgia', 'gina', 'gloria', 'grace', 'gwen', 'hailey',
    'hannah', 'harriet', 'hazel', 'heather', 'heidi', 'helen', 'helena', 'hilary', 'holly', 'hope',
    'irene', 'iris', 'isabel', 'isabella', 'ivy', 'jacqueline', 'jade', 'jane', 'janet', 'janice',
    'jasmine', 'jean', 'jenna', 'jennifer', 'jenny', 'jessica', 'jill', 'joan', 'joanna', 'joanne',
    'jocelyn', 'jodi', 'josephine', 'joy', 'joyce', 'judith', 'judy', 'julia', 'julie', 'juliet',
    'juliette', 'june', 'karen', 'kate', 'katherine', 'kathleen', 'kathryn', 'kathy', 'katie',
    'kayla', 'kelly', 'kelsey', 'kim', 'kimberly', 'kristen', 'kristin', 'kristina', 'laura',
    'lauren', 'leah', 'lena', 'leslie', 'lillian', 'lily', 'linda', 'lindsay', 'lisa', 'lois',
    'lori', 'louise', 'lucia', 'lucy', 'lydia', 'madeline', 'madison', 'maggie', 'margaret',
    'maria', 'marie', 'marilyn', 'marina', 'martha', 'mary', 'maureen', 'maya', 'megan', 'melanie',
    'melissa', 'meredith', 'mia', 'michelle', 'mildred', 'mindy', 'miranda', 'miriam', 'molly',
    'monica', 'nadia', 'nancy', 'naomi', 'natalie', 'natasha', 'nicole', 'nina', 'nora', 'norma',
    'octavia', 'olivia', 'paige', 'pamela', 'patricia', 'paula', 'pauline', 'penelope', 'phyllis',
    'phoebe', 'priscilla', 'rachel', 'rebecca', 'regina', 'renee', 'rhonda', 'rita', 'roberta',
    'robin', 'rosa', 'rose', 'rosemary', 'ruby', 'ruth', 'sabrina', 'sally', 'samantha', 'sandra',
    'sara', 'sarah', 'savannah', 'scarlett', 'serena', 'shannon', 'sharon', 'sheila', 'shelley',
    'sherry', 'shirley', 'sierra', 'simone', 'sofia', 'sonia', 'sophia', 'sophie', 'stacey',
    'stella', 'stephanie', 'susan', 'suzanne', 'sylvia', 'tamara', 'tammy', 'tanya', 'tara',
    'teresa', 'theresa', 'tiffany', 'tina', 'tracy', 'ursula', 'valerie', 'vanessa', 'vera',
    'veronica', 'victoria', 'violet', 'virginia', 'vivian', 'wanda', 'wendy', 'whitney', 'yvonne',
    'zoe',
}

_COMMON_MALE_FIRST_NAMES = {
    'aaron', 'abraham', 'adam', 'adrian', 'alan', 'albert', 'alec', 'alex', 'alexander', 'alfred',
    'ali', 'allen', 'andrew', 'andy', 'anthony', 'antonio', 'arthur', 'austin', 'barry', 'ben',
    'benjamin', 'bernard', 'bill', 'billy', 'blake', 'bob', 'bobby', 'brad', 'bradley', 'brandon',
    'brendan', 'brent', 'brett', 'brian', 'bruce', 'bryan', 'caleb', 'calvin', 'cameron', 'carl',
    'carlos', 'chad', 'charles', 'charlie', 'chris', 'christian', 'christopher', 'clark', 'clifford',
    'clint', 'cody', 'colin', 'connor', 'corey', 'craig', 'curtis', 'cyril', 'dale', 'damon', 'dan',
    'daniel', 'danny', 'darren', 'dave', 'david', 'dean', 'dennis', 'derek', 'devin', 'donald',
    'doug', 'douglas', 'drew', 'dustin', 'dylan', 'earl', 'ed', 'eddie', 'edgar', 'edward', 'edwin',
    'eli', 'elijah', 'elliot', 'elliott', 'elon', 'eric', 'erik', 'ernest', 'ethan', 'eugene',
    'evan', 'farzad', 'felix', 'francis', 'frank', 'fred', 'frederick', 'gabriel', 'gary', 'gavin',
    'gene', 'geoffrey', 'george', 'gerald', 'gilbert', 'glen', 'glenn', 'gordon', 'graham', 'grant',
    'greg', 'gregory', 'guy', 'harold', 'harry', 'harvey', 'henry', 'herbert', 'howard', 'hugh',
    'hunter', 'ian', 'isaac', 'ivan', 'jack', 'jacob', 'jake', 'james', 'jamie', 'jared', 'jason',
    'jay', 'jeff', 'jeffrey', 'jeremy', 'jerome', 'jerry', 'jesse', 'jim', 'jimmy', 'joe', 'joel',
    'john', 'johnny', 'jon', 'jonathan', 'jordan', 'jorge', 'jose', 'joseph', 'josh', 'joshua',
    'juan', 'julian', 'justin', 'karl', 'keith', 'ken', 'kenneth', 'kevin', 'kirk', 'kurt', 'kyle',
    'lance', 'larry', 'lawrence', 'lee', 'leo', 'leon', 'leonard', 'lewis', 'liam', 'lloyd',
    'logan', 'louis', 'lucas', 'luis', 'luke', 'malcolm', 'marc', 'marcus', 'mario', 'mark',
    'marshall', 'martin', 'marvin', 'mason', 'matt', 'matthew', 'maurice', 'max', 'michael', 'mike',
    'mitchell', 'nathan', 'nathaniel', 'neil', 'nelson', 'nicholas', 'nick', 'noah', 'norman',
    'oliver', 'oscar', 'owen', 'patrick', 'paul', 'peter', 'phil', 'philip', 'phillip', 'ralph',
    'randall', 'randy', 'ray', 'raymond', 'richard', 'rick', 'rob', 'robert', 'rodney', 'roger',
    'roland', 'ron', 'ronald', 'ross', 'roy', 'russell', 'ryan', 'sam', 'samuel', 'scott', 'sean',
    'seth', 'shane', 'shaun', 'shawn', 'simon', 'spencer', 'stanley', 'stephen', 'steve', 'steven',
    'stuart', 'ted', 'terry', 'theo', 'theodore', 'thomas', 'tim', 'timothy', 'todd', 'tom',
    'tommy', 'tony', 'travis', 'trevor', 'troy', 'tyler', 'victor', 'vincent', 'walter', 'warren',
    'wayne', 'wesley', 'will', 'william', 'zachary',
}


def _peek_opening_chapter_excerpt(book_item: Any, max_chars: int = 1800) -> str:
    """Fast `<40ms` peek at the first substantive chapter's prose in an EPUB/TXT for protagonist cues."""
    try:
        best_loc, best_phys = _select_best_ebook_source_file(book_item)
        if not best_phys or not best_phys.exists():
            return ''
        ext = best_phys.suffix.lower()
        if ext == '.txt':
            return best_phys.read_text(encoding='utf-8', errors='ignore')[:max_chars].strip()
        if ext == '.epub':
            with zipfile.ZipFile(best_phys, 'r') as zf:
                html_names = [n for n in zf.namelist() if n.lower().endswith(('.xhtml', '.html', '.htm'))]
                for hn in html_names[:14]:
                    low_n = hn.lower()
                    if any(skip in low_n for skip in ('cover', 'toc', 'nav', 'copyright', 'titlepage', 'dedication', 'ack')):
                        continue
                    raw = zf.read(hn).decode('utf-8', errors='ignore')
                    txt = re.sub(r'<[^>]+>', ' ', raw)
                    txt = _html.unescape(re.sub(r'\s+', ' ', txt)).strip()
                    if len(txt) >= 550:
                        return txt[:max_chars]
    except Exception:
        pass
    return ''


def _heuristic_voice_for_book(
    title: str,
    primary_author: str,
    tags_list: List[str],
    desc: str,
    excerpt: str,
) -> Dict[str, Any]:
    blob_meta = f"{title} {' '.join(tags_list)} {desc[:900]}".lower()
    fiction_kws = (
        'fiction', 'novel', 'thriller', 'mystery', 'fantasy', 'sci-fi', 'science fiction',
        'romance', 'horror', 'dystopian', 'adventure', 'detective', 'crime', 'suspense', 'saga',
    )
    nonfiction_kws = (
        'non-fiction', 'nonfiction', 'programming', 'software', 'computer', 'engineering',
        'economics', 'business', 'finance', 'investing', 'history', 'biography', 'memoir',
        'philosophy', 'psychology', 'textbook', 'handbook', 'manual', 'reference', 'guide',
        'cookbook', 'mathematics', 'physics', 'robotics', 'civilization', 'architecture', 'how to',
    )
    fic_hits = sum(1 for k in fiction_kws if k in blob_meta)
    nonfic_hits = sum(1 for k in nonfiction_kws if k in blob_meta)
    # Strong non-fiction subtitle cues ("What You'll Learn", "Framework", "Chapters covering", etc.)
    if any(p in desc.lower() for p in ("what you'll learn", 'practical guide', 'step-by-step', 'edition', 'table of contents', 'chapters covering')):
        nonfic_hits += 3

    is_fiction = fic_hits > nonfic_hits
    if fic_hits == 0 and nonfic_hits == 0:
        # Check narrative dialogue / story cues in synopsis or opening prose
        prose = f"{desc} {excerpt[:900]}"
        if re.search(r'["“][^"”]{8,120}["”]', prose) or any(w in desc.lower() for w in ('detective', 'murder', 'kingdom', 'galaxy', 'silo', 'detective', 'agent')):
            is_fiction = True

    if is_fiction:
        # Score protagonist gender (weighting synopsis 2x over raw opening excerpt, and earliest sentences higher)
        fem_pat = r'\b(she|her|hers|herself|woman|girl|daughter|mother|wife|sister|widow|queen|princess|heroine|lady|aunt|niece)\b'
        mal_pat = r'\b(he|him|his|himself|man|boy|son|father|husband|brother|widower|king|prince|hero|lord|uncle|nephew)\b'
        lead_synopsis = desc[:450].lower()
        rest_prose = f"{desc[450:]} {excerpt[:1000]}".lower()
        fem_score = 3 * len(re.findall(fem_pat, lead_synopsis)) + len(re.findall(fem_pat, rest_prose))
        mal_score = 3 * len(re.findall(mal_pat, lead_synopsis)) + len(re.findall(mal_pat, rest_prose))

        # Check named characters in synopsis first sentence
        for tok in re.findall(r'\b[A-Z][a-z]{2,14}\b', desc[:350]):
            tl = tok.lower()
            if tl in _COMMON_FEMALE_FIRST_NAMES:
                fem_score += 4
            elif tl in _COMMON_MALE_FIRST_NAMES:
                mal_score += 4

        if fem_score > 0 or mal_score > 0:
            gender = 'female' if fem_score >= mal_score else 'male'
            reason = f"Fiction — {'female' if gender == 'female' else 'male'} protagonist"
            return {
                'is_fiction': True,
                'matched_target': 'protagonist',
                'target_name': '',
                'gender': gender,
                'reason': reason,
                'source': 'heuristic',
            }

    # Non-fiction (or fiction with no pronoun signal in metadata): match primary author's gender
    clean_auth = re.sub(r'\b(dr|prof|mr|mrs|ms|miss|sir|dame|jr|sr|phd|md)\.?\b', ' ', primary_author, flags=re.I).strip()
    tokens = [re.sub(r'[^a-z]', '', t.lower()) for t in clean_auth.split() if re.sub(r'[^a-z]', '', t.lower())]
    first_tok = next((t for t in tokens if len(t) >= 2), '')
    if first_tok in _COMMON_FEMALE_FIRST_NAMES:
        gender = 'female'
    elif first_tok in _COMMON_MALE_FIRST_NAMES:
        gender = 'male'
    elif re.search(r'\b(mr|sir)\b', primary_author, flags=re.I):
        gender = 'male'
    elif re.search(r'\b(mrs|ms|miss|dame)\b', primary_author, flags=re.I):
        gender = 'female'
    elif first_tok.endswith(('a', 'ia', 'na', 'elle', 'ette', 'ine', 'yn')) and first_tok not in ('joshua', 'ezra', 'luca', 'nikita', 'mustafa'):
        gender = 'female'
    else:
        gender = 'male'

    kind_lbl = 'Fiction (author fallback)' if is_fiction else 'Non-fiction'
    auth_disp = primary_author or 'Unknown Author'
    return {
        'is_fiction': is_fiction,
        'matched_target': 'author',
        'target_name': auth_disp,
        'gender': gender,
        'reason': f"{kind_lbl} — {gender} author ({auth_disp})",
        'source': 'heuristic',
    }


def recommend_voice_for_book(book_item_or_id: Any) -> Dict[str, Any]:
    """
    Auto-select the ideal Read-to-Me narrator voice for a book:
      - Fiction / books with a protagonist -> match the primary protagonist's gender
      - Non-fiction / books without a protagonist -> match the primary author's gender
    Female -> `en-US-AvaMultilingualNeural` (Ava Expressive)
    Male   -> `en-US-BrianNeural` (Brian Clear Narrator)
    """
    from .opds import _load_scanner_epubmeta_config, record_ai_usage_event, resolve_catalog_item_by_id_or_fallback

    book_item = (
        resolve_catalog_item_by_id_or_fallback(str(book_item_or_id).strip())
        if isinstance(book_item_or_id, str)
        else book_item_or_id
    )
    if not book_item:
        return {
            'ok': False,
            'voice_id': AUTO_FEMALE_VOICE_ID,
            'voice_short': 'Ava — US Female (Expressive)',
            'gender': 'female',
            'matched_target': 'default',
            'target_name': '',
            'is_fiction': False,
            'reason': 'Default voice',
            'source': 'default',
        }

    bid = str(book_item.id)
    cached = _VOICE_RECOMMEND_CACHE.get(bid)
    if cached:
        return cached

    title = str(book_item.title or '').strip()
    try:
        auth_list = list(book_item.author_list or [])
    except Exception:
        auth_list = []
    primary_author = (auth_list[0] if auth_list else str(book_item.authors or '').split(',')[0]).strip()
    if primary_author.lower() in ('unknown author', 'unknown'):
        primary_author = ''

    tags_list: List[str] = []
    try:
        tf = str(getattr(book_item, 'top_folder', '') or '').strip()
        if tf:
            tags_list.append(tf)
        if hasattr(book_item, 'tags'):
            for tg in book_item.tags.all():
                tn = str(getattr(tg, 'name', tg) or '').strip()
                if tn:
                    tags_list.append(tn)
    except Exception:
        pass

    desc = str(book_item.description or '').strip()
    excerpt = _peek_opening_chapter_excerpt(book_item, max_chars=1600) if len(desc) < 280 else ''

    ai_decision: Optional[Dict[str, Any]] = None
    try:
        import requests
        cfg = _load_scanner_epubmeta_config() or {}
        gemini_key = cfg.get('gemini_api_key') or os.environ.get('GEMINI_API_KEY')
        raw_gm = str(cfg.get('gemini_model') or os.environ.get('GEMINI_MODEL') or 'gemini-3.5-flash-lite').strip()
        gm_map = {
            'gemini-2.5-flash-lite': 'gemini-3.5-flash-lite',
            'gemini-2.5-flash': 'gemini-3.5-flash',
            'gemini-3.8-flash': 'gemini-3.5-flash',
        }
        gemini_model = gm_map.get(raw_gm.lower(), raw_gm)

        if gemini_key:
            prompt = (
                "Choose the audiobook narrator gender for this book using THIS EXACT RULE:\n"
                "1. If the book is FICTION or narrative with a main protagonist, match the PRIMARY PROTAGONIST's gender ('female' or 'male'). "
                "(If an ensemble with equal female & male leads, prefer 'female'.)\n"
                "2. If the book is NON-FICTION or has NO protagonist (e.g. technology, business, economics, science, history, reference, essays, guides), "
                "match the PRIMARY AUTHOR's gender ('female' or 'male').\n\n"
                f"Title: {title}\n"
                f"Author(s): {', '.join(auth_list) if auth_list else (book_item.authors or 'Unknown')}\n"
                f"Shelves/Tags: {', '.join(tags_list) if tags_list else 'None'}\n"
                f"Synopsis: {desc[:1400] if desc else '(none)'}\n"
            )
            if excerpt:
                prompt += f"Opening Chapter Excerpt: {excerpt[:1200]}\n"
            prompt += (
                "\nReturn ONLY a valid JSON object:\n"
                '{"is_fiction_with_protagonist": true/false, "matched_target": "protagonist"|"author", '
                '"target_name": "name of protagonist or author", "gender": "female"|"male", '
                '"reason": "concise 4-9 word reason, e.g. \'Fiction — female protagonist Juliette Nichols\' or \'Non-fiction — male author Farzad Mesbahi\'"}'
            )

            models_to_try = []
            for m_cand in ('gemini-3.5-flash-lite', gemini_model, 'gemini-3.5-flash'):
                if m_cand and m_cand not in models_to_try:
                    models_to_try.append(m_cand)

            for cand_model in models_to_try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand_model}:generateContent?key={gemini_key}"
                resp = requests.post(
                    url,
                    json={
                        'contents': [{'parts': [{'text': prompt}]}],
                        'generationConfig': {'temperature': 0.1, 'maxOutputTokens': 180},
                    },
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    rj = resp.json()
                    cand_txt = (
                        ((rj.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [{}]
                    )[0].get('text') or ''
                    m_obj = re.search(r'\{[\s\S]*\}', cand_txt)
                    if m_obj:
                        parsed_ai = json.loads(m_obj.group(0))
                        g_val = str(parsed_ai.get('gender') or '').strip().lower()
                        if g_val in ('female', 'male'):
                            try:
                                um = rj.get('usageMetadata') or {}
                                in_tok = int(um.get('promptTokenCount') or max(len(prompt) // 4, 150))
                                out_tok = int(um.get('candidatesTokenCount') or 45)
                                _in_r, _out_r = (0.10, 0.40) if 'lite' in cand_model.lower() else (0.30, 2.50)
                                c_est = (in_tok / 1_000_000.0) * _in_r + (out_tok / 1_000_000.0) * _out_r
                                record_ai_usage_event(
                                    source='read_to_me_voice_match',
                                    trigger_type='auto',
                                    model=cand_model,
                                    input_tokens=in_tok,
                                    output_tokens=out_tok,
                                    cost_usd=c_est,
                                    status='ok',
                                    detail=f"Voice match ({g_val}): {title[:90]}",
                                    also_record_daily=True,
                                )
                            except Exception:
                                pass
                            ai_decision = {
                                'is_fiction': bool(parsed_ai.get('is_fiction_with_protagonist')),
                                'matched_target': 'protagonist' if str(parsed_ai.get('matched_target') or '').lower() == 'protagonist' else 'author',
                                'target_name': str(parsed_ai.get('target_name') or '').strip(),
                                'gender': g_val,
                                'reason': str(parsed_ai.get('reason') or '').strip(),
                                'source': 'ai',
                            }
                            break
    except Exception:
        ai_decision = None

    dec = ai_decision or _heuristic_voice_for_book(title, primary_author, tags_list, desc, excerpt)
    gender = 'female' if dec.get('gender') == 'female' else 'male'
    voice_id = AUTO_FEMALE_VOICE_ID if gender == 'female' else AUTO_MALE_VOICE_ID
    voice_short = 'Ava — US Female (Expressive)' if gender == 'female' else 'Brian — US Male (Clear, Narrator)'
    reason = str(dec.get('reason') or '').strip()
    if not reason:
        t_lbl = 'protagonist' if dec.get('matched_target') == 'protagonist' else 'author'
        reason = f"{'Fiction' if dec.get('is_fiction') else 'Non-fiction'} — {gender} {t_lbl}"

    result = {
        'ok': True,
        'voice_id': voice_id,
        'voice_short': voice_short,
        'gender': gender,
        'matched_target': dec.get('matched_target', 'author'),
        'target_name': dec.get('target_name', ''),
        'is_fiction': bool(dec.get('is_fiction')),
        'reason': reason,
        'source': dec.get('source', 'heuristic'),
    }
    _VOICE_RECOMMEND_CACHE[bid] = result
    return result


def start_read_to_me_job(book_item_id: str, voice: str = 'auto', rate: str = '+0%') -> Dict[str, Any]:
    from .opds import resolve_catalog_item_by_id_or_fallback

    _ensure_read_to_me_table()
    bid = str(book_item_id or '').strip()
    if not bid:
        return {'ok': False, 'error': 'book_item_id is required.'}
    book_item = resolve_catalog_item_by_id_or_fallback(bid)
    if not book_item:
        return {'ok': False, 'error': f'Book not found: {bid}'}

    req_voice = str(voice or 'auto').strip()
    used_auto = (req_voice.lower() in ('', 'auto')) or (req_voice not in _VALID_VOICE_IDS)
    voice_rec: Optional[Dict[str, Any]] = None
    if used_auto:
        voice_rec = recommend_voice_for_book(book_item)
        clean_voice = str(voice_rec.get('voice_id') or AUTO_FEMALE_VOICE_ID)
    else:
        clean_voice = req_voice
    clean_rate = _normalize_rate(rate)

    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT id, book_item_id, audiobook_item_id, title, authors, voice, rate,
                   output_dir, status, total_chapters, completed_chapters,
                   current_chapter_title, error_message, created_at, updated_at,
                   progress_pct_override
            FROM catalog_read_to_me_jobs
            WHERE book_item_id = %s AND status IN ('queued', 'extracting', 'synthesizing')
            ORDER BY id DESC LIMIT 1
            """,
            [str(book_item.id)],
        )
        existing = cur.fetchone()
        if existing:
            _ensure_queue_dispatcher_running()
            q_snap = _get_active_queue_snapshot()
            ex_dict = next((j for j in q_snap if j['id'] == int(existing[0])), _row_to_job_dict(existing))
            return {
                'ok': True,
                'already_running': True,
                'queued': ex_dict.get('status') == 'queued' and int(ex_dict.get('queue_position') or 0) > 0,
                'job': ex_dict,
                'active_queue': q_snap,
                'voices': READ_TO_ME_VOICES,
            }

        # Prune older cancelled/failed attempts for this same book so history stays clean
        cur.execute(
            """
            DELETE FROM catalog_read_to_me_jobs
            WHERE book_item_id = %s AND status IN ('cancelled', 'failed')
            """,
            [str(book_item.id)],
        )

        # Check if another book is currently converting or ahead in the queue
        cur.execute(
            """
            SELECT title FROM catalog_read_to_me_jobs
            WHERE status IN ('extracting', 'synthesizing', 'queued')
            ORDER BY CASE WHEN status IN ('extracting', 'synthesizing') THEN 0 ELSE 1 END, created_at ASC, id ASC
            """
        )
        ahead_rows = cur.fetchall()
        ahead_cnt = len(ahead_rows)
        active_title = str(ahead_rows[0][0] or '') if ahead_rows else ''
        voice_note = ''
        if voice_rec:
            v_short = str(voice_rec.get('voice_short') or clean_voice).split('—')[0].strip()
            voice_note = f" [✨ Auto: {v_short} • {voice_rec.get('reason', '')}]"
        init_lbl = (
            f'Queued (#{ahead_cnt} waiting — after "{active_title[:52]}"){voice_note}'
            if ahead_cnt > 0
            else f'Starting conversion...{voice_note}'
        )

        cur.execute(
            """
            INSERT INTO catalog_read_to_me_jobs (
                book_item_id, title, authors, voice, rate, status, current_chapter_title, progress_pct_override
            )
            VALUES (%s, %s, %s, %s, %s, 'queued', %s, 0.0)
            RETURNING id, book_item_id, audiobook_item_id, title, authors, voice, rate,
                      output_dir, status, total_chapters, completed_chapters,
                      current_chapter_title, error_message, created_at, updated_at, progress_pct_override
            """,
            [
                str(book_item.id),
                str(book_item.title or '')[:500],
                str(book_item.authors or '')[:500],
                clean_voice,
                clean_rate,
                init_lbl[:450],
            ],
        )
        row = cur.fetchone()

    job_dict = _row_to_job_dict(row)
    job_dict['queue_position'] = ahead_cnt
    _ensure_queue_dispatcher_running()
    q_snap = _get_active_queue_snapshot()
    matched_j = next((j for j in q_snap if j['id'] == job_dict['id']), job_dict)
    return {
        'ok': True,
        'queued': ahead_cnt > 0,
        'job': matched_j,
        'active_queue': q_snap,
        'voices': READ_TO_ME_VOICES,
        'selected_mode': 'auto' if used_auto else 'manual',
        'voice_recommendation': voice_rec,
    }


def get_read_to_me_status(
    book_item_id: str = '',
    job_id: Optional[int] = None,
    active_only: bool = False,
    recommend_voice: bool = False,
) -> Dict[str, Any]:
    _ensure_read_to_me_table()
    active_queue = _get_active_queue_snapshot()
    q_pos_by_id = {int(j['id']): int(j.get('queue_position') or 0) for j in active_queue}

    cols = (
        "id, book_item_id, audiobook_item_id, title, authors, voice, rate, "
        "output_dir, status, total_chapters, completed_chapters, "
        "current_chapter_title, error_message, created_at, updated_at, progress_pct_override"
    )
    jobs: List[Dict[str, Any]] = []
    try:
        with connection.cursor() as cur:
            if job_id is not None:
                cur.execute(f"SELECT {cols} FROM catalog_read_to_me_jobs WHERE id = %s", [int(job_id)])
            elif book_item_id:
                cur.execute(
                    f"SELECT {cols} FROM catalog_read_to_me_jobs WHERE book_item_id = %s ORDER BY id DESC LIMIT 5",
                    [str(book_item_id)],
                )
            elif active_only:
                return {
                    'ok': True,
                    'job': active_queue[0] if active_queue else None,
                    'jobs': active_queue,
                    'active_queue': active_queue,
                    'voices': READ_TO_ME_VOICES,
                }
            else:
                cur.execute(f"SELECT {cols} FROM catalog_read_to_me_jobs ORDER BY id DESC LIMIT 20")
            for r in cur.fetchall():
                jd = _row_to_job_dict(r)
                if jd['id'] in q_pos_by_id:
                    jd['queue_position'] = q_pos_by_id[jd['id']]
                jobs.append(jd)
    except Exception:
        pass
    voice_rec = recommend_voice_for_book(book_item_id) if (recommend_voice and book_item_id) else None
    return {
        'ok': True,
        'job': jobs[0] if jobs else None,
        'jobs': jobs,
        'active_queue': active_queue,
        'voices': READ_TO_ME_VOICES,
        'voice_recommendation': voice_rec,
    }


def move_read_to_me_job_to_front(job_id: int) -> Dict[str, Any]:
    """Move a waiting `'queued'` Read-to-Me job to #1 in the waiting queue (next to run)."""
    _ensure_read_to_me_table()
    try:
        jid = int(job_id)
    except (ValueError, TypeError):
        return {'ok': False, 'error': 'Invalid job_id.'}
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                UPDATE catalog_read_to_me_jobs
                SET created_at = (
                        SELECT COALESCE(MIN(created_at), CURRENT_TIMESTAMP) - INTERVAL '1 second'
                        FROM catalog_read_to_me_jobs
                        WHERE status = 'queued'
                    ),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s AND status = 'queued'
                """,
                [jid],
            )
        _refresh_queued_waiting_labels()
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}
    return get_read_to_me_status()


def cancel_read_to_me_job(job_id: int) -> Dict[str, Any]:
    _ensure_read_to_me_table()
    try:
        jid = int(job_id)
    except (ValueError, TypeError):
        return {'ok': False, 'error': 'Invalid job_id.'}
    _update_job(jid, status='cancelled', current_chapter_title='Cancelled by user')
    _refresh_queued_waiting_labels()
    _ensure_queue_dispatcher_running()
    return get_read_to_me_status(job_id=jid)


def delete_read_to_me_history(job_id: Optional[Any] = None, scope: str = 'single') -> Dict[str, Any]:
    """
    Remove finished Read-to-Me job history rows from `catalog_read_to_me_jobs` without touching
    active/queued conversions or any generated audiobook MP3 files on disk.
      - `scope == 'single'`: delete specific `job_id` (if not active/queued).
      - `scope == 'failed_cancelled'`: delete all `cancelled`/`failed` rows plus older superseded
        rows for books that already have a newer job.
      - `scope == 'all_history'`: delete all finished rows (`completed`, `cancelled`, `failed`).
    """
    _ensure_read_to_me_table()
    deleted_cnt = 0
    try:
        with connection.cursor() as cur:
            if scope == 'single':
                try:
                    jid = int(job_id)
                except (ValueError, TypeError):
                    return {'ok': False, 'error': 'Invalid job_id.'}
                cur.execute(
                    """
                    DELETE FROM catalog_read_to_me_jobs
                    WHERE id = %s AND status NOT IN ('queued', 'extracting', 'synthesizing')
                    """,
                    [jid],
                )
                deleted_cnt = cur.rowcount or 0
            elif scope == 'failed_cancelled':
                cur.execute(
                    """
                    DELETE FROM catalog_read_to_me_jobs j
                    WHERE j.status NOT IN ('queued', 'extracting', 'synthesizing')
                      AND (
                          j.status IN ('cancelled', 'failed')
                          OR EXISTS (
                              SELECT 1 FROM catalog_read_to_me_jobs newer
                              WHERE newer.book_item_id = j.book_item_id
                                AND newer.id > j.id
                          )
                      )
                    """
                )
                deleted_cnt = cur.rowcount or 0
            elif scope == 'all_history':
                cur.execute(
                    """
                    DELETE FROM catalog_read_to_me_jobs
                    WHERE status NOT IN ('queued', 'extracting', 'synthesizing')
                    """
                )
                deleted_cnt = cur.rowcount or 0
            else:
                return {'ok': False, 'error': f'Unknown cleanup scope: {scope}'}
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}

    res = get_read_to_me_status()
    res['deleted_count'] = int(deleted_cnt)
    return res
