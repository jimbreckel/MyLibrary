"""
MyLibrary Web App Options & Feature Switches
============================================
Stores global enable/disable flags for major MyLibrary web features in PostgreSQL
(`catalog_app_options`), with a lightweight 60-second in-memory cache that is
invalidated immediately on every write or reset.

No Django migration is required; the table is auto-created safely on first access.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from django.db import connection

_CACHE_TTL_SEC = 60.0
_CACHE_LOCK = threading.Lock()
_TABLE_READY = False
_OPTIONS_CACHE: Dict[str, Any] = {
    'expires_at': 0.0,
    'values': None,
}

APP_OPTION_DEFS: List[Dict[str, Any]] = [
    # ── Health & Monitoring ──
    {
        'key': 'health_alerts_enabled',
        'default': True,
        'group': 'health',
        'group_title': 'Health & Monitoring',
        'group_icon': 'fa-heart-pulse',
        'label': 'Health Alert Banner',
        'description': 'Show warning/error banner on Catalog & Status Dashboard when backups fail/stale, NAS disk space is low, or Read-to-Me jobs fail.',
        'icon': 'fa-triangle-exclamation',
    },
    {
        'key': 'status_rtm_panel_enabled',
        'default': True,
        'group': 'health',
        'group_title': 'Health & Monitoring',
        'group_icon': 'fa-heart-pulse',
        'label': 'Status Dashboard Read-to-Me Panel',
        'description': 'Show the live Read-to-Me conversion status panel and header pill on /mylibrary/status/.',
        'icon': 'fa-wave-square',
    },
    # ── Read-to-Me (Neural TTS Audiobooks) ──
    {
        'key': 'read_to_me_enabled',
        'default': True,
        'group': 'read_to_me',
        'group_title': 'Read-to-Me (Neural TTS)',
        'group_icon': 'fa-microphone-lines',
        'label': 'Read-to-Me Queue & Conversion UI',
        'description': 'Show the Read-to-Me Queue header pill, "Send to Read-to-Me" buttons, and bulk Read-to-Me queue action.',
        'icon': 'fa-microphone-lines',
    },
    {
        'key': 'rtm_superseded_banner_enabled',
        'default': True,
        'group': 'read_to_me',
        'group_title': 'Read-to-Me (Neural TTS)',
        'group_icon': 'fa-microphone-lines',
        'label': 'Superseded Read-to-Me Banner',
        'description': 'Highlight [Read-to-Me] cards when a commercial audiobook exists with 1-click "Open Real" / "Archive TTS" controls.',
        'icon': 'fa-box-archive',
    },
    {
        'key': 'rtm_auto_bookmark_transfer',
        'default': True,
        'group': 'read_to_me',
        'group_title': 'Read-to-Me (Neural TTS)',
        'group_icon': 'fa-microphone-lines',
        'label': 'Auto Bookmark Transfer to Real Audiobooks',
        'description': 'Automatically copy [Read-to-Me] listening progress & Moon+ ebook link onto newly ingested commercial audiobooks.',
        'icon': 'fa-right-left',
    },
    # ── Kindle+, Audible & Matchmaker ──
    {
        'key': 'store_avail_badges_enabled',
        'default': True,
        'group': 'amazon_store',
        'group_title': 'Kindle+, Audible & Matchmaker',
        'group_icon': 'fa-headphones',
        'label': 'Kindle+ & Audible Store Availability Badges & Worker',
        'description': 'Display Kindle+, Kindle+ Audio, and Audible purchasable badges on cards and run the background availability worker.',
        'icon': 'fa-bolt',
    },
    {
        'key': 'matchmaker_deals_enabled',
        'default': True,
        'group': 'amazon_store',
        'group_title': 'Kindle+, Audible & Matchmaker',
        'group_icon': 'fa-headphones',
        'label': 'Audible Matchmaker Deals & Price-Drop Badges',
        'description': 'Show the Matchmaker Deals shelf, price tier filters (≤ $3.99, ≤ $7.49, ↓ Price Dropped), and ↓ Was $X.XX card tags.',
        'icon': 'fa-tags',
    },
    {
        'key': 'ku_borrow_return_guard_enabled',
        'default': True,
        'group': 'amazon_store',
        'group_title': 'Kindle+, Audible & Matchmaker',
        'group_icon': 'fa-headphones',
        'label': 'Kindle+ Borrow-to-Return Safety Checklist',
        'description': 'Show the Archived/Pending summary pill, "Pending Only" filter, and pre-return unarchived confirmation warning.',
        'icon': 'fa-clipboard-check',
    },
    # ── Series & Catalog Organization ──
    {
        'key': 'series_indicators_enabled',
        'default': True,
        'group': 'organization',
        'group_title': 'Series & Catalog Organization',
        'group_icon': 'fa-layer-group',
        'label': 'Series Indicators & "Next Up in Series" Shelf',
        'description': 'Show series book-number pills (green for Next Up, grey for others) and the "Next Up in Series" smart shelf.',
        'icon': 'fa-layer-group',
    },
    {
        'key': 'bulk_actions_enabled',
        'default': True,
        'group': 'organization',
        'group_title': 'Series & Catalog Organization',
        'group_icon': 'fa-layer-group',
        'label': 'Bulk Card Select & Action Bar',
        'description': 'Enable the card multi-select toggle button and floating action bar (Interesting, Add Tag, Queue Read-to-Me).',
        'icon': 'fa-square-check',
    },
    {
        'key': 'open_access_catalog_enabled',
        'default': True,
        'group': 'organization',
        'group_title': 'Series & Catalog Organization',
        'group_icon': 'fa-layer-group',
        'label': 'Open-Access & Public-Domain Book Discovery',
        'description': 'Search and 1-click import DRM-free EPUB/PDF books from Standard Ebooks, Project Gutenberg, Open Library / Internet Archive, and DOAB / OpenAlex directly to your NAS.',
        'icon': 'fa-globe',
    },
    {
        'key': 'video_courses_enabled',
        'default': True,
        'group': 'organization',
        'group_title': 'Series & Catalog Organization',
        'group_icon': 'fa-layer-group',
        'label': 'Video Courses Shelf, Web Video Player & Android Sync',
        'description': 'Show the Video Courses shelf, auto-parse Packt Video .zip archives into streamable lessons, and sync resume bookmarks & notes with the MyLibrary Video Android app.',
        'icon': 'fa-film',
    },
    # ── Moon+ Sync & Gemini AI Tools ──
    {
        'key': 'moon_sync_enabled',
        'default': True,
        'group': 'integrations',
        'group_title': 'Moon+ Sync & Gemini AI Tools',
        'group_icon': 'fa-wand-magic-sparkles',
        'label': 'Moon+ Reader ↔ Audiobook Bookmark Sync UI',
        'description': 'Show Moon+ sync buttons, drawers, and "Moon+ is Ahead" banners in the web catalog & web audiobook player.',
        'icon': 'fa-arrows-rotate',
    },
    {
        'key': 'text_anchor_sync_enabled',
        'default': True,
        'group': 'integrations',
        'group_title': 'Moon+ Sync & Gemini AI Tools',
        'group_icon': 'fa-wand-magic-sparkles',
        'label': 'Exact Text-Anchored Bookmark Sync',
        'description': 'Record sentence-level Read-to-Me text anchors, show exact passage snippets for Audio & Ebook positions, and enable on-demand spoken-word pinpoint sync.',
        'icon': 'fa-quote-left',
    },
    {
        'key': 'scene_illustrations_enabled',
        'default': True,
        'group': 'integrations',
        'group_title': 'Moon+ Sync & Gemini AI Tools',
        'group_icon': 'fa-wand-magic-sparkles',
        'label': 'AI Scene Illustrations & Visual Companion',
        'description': 'Generate reversible illustrated EPUB editions and display synchronized scene artwork during Web & Android audiobook playback.',
        'icon': 'fa-palette',
    },
    {
        'key': 'ai_tools_enabled',
        'default': True,
        'group': 'integrations',
        'group_title': 'Moon+ Sync & Gemini AI Tools',
        'group_icon': 'fa-wand-magic-sparkles',
        'label': 'Gemini AI Metadata & Cover Tools',
        'description': 'Show AI Generate Title/Author, AI Generate Description, AI Cover Generation, and search-bar AI checkboxes.',
        'icon': 'fa-wand-magic-sparkles',
    },
]

_OPTION_BY_KEY: Dict[str, Dict[str, Any]] = {d['key']: d for d in APP_OPTION_DEFS}


def ensure_app_options_table() -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    with _CACHE_LOCK:
        if _TABLE_READY:
            return
        with connection.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS catalog_app_options (
                    key TEXT PRIMARY KEY,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        _TABLE_READY = True


def _defaults_map() -> Dict[str, bool]:
    return {d['key']: bool(d.get('default', True)) for d in APP_OPTION_DEFS}


def _invalidate_cache() -> None:
    with _CACHE_LOCK:
        _OPTIONS_CACHE['expires_at'] = 0.0
        _OPTIONS_CACHE['values'] = None


def get_app_options(force_refresh: bool = False) -> Dict[str, bool]:
    now_m = time.monotonic()
    if not force_refresh:
        with _CACHE_LOCK:
            cached = _OPTIONS_CACHE.get('values')
            if cached is not None and now_m < float(_OPTIONS_CACHE.get('expires_at') or 0.0):
                return dict(cached)

    opts = _defaults_map()
    try:
        ensure_app_options_table()
        with connection.cursor() as cur:
            cur.execute("SELECT key, enabled FROM catalog_app_options")
            for k, v in cur.fetchall():
                if k in _OPTION_BY_KEY:
                    opts[str(k)] = bool(v)
    except Exception:
        # Fail-open to defaults so a transient DB glitch never hides UI
        return opts

    with _CACHE_LOCK:
        _OPTIONS_CACHE['values'] = dict(opts)
        _OPTIONS_CACHE['expires_at'] = now_m + _CACHE_TTL_SEC
    return opts


def is_feature_enabled(key: str, default: bool = True) -> bool:
    opts = get_app_options()
    return bool(opts.get(key, default))


def _sync_store_avail_worker(enabled: bool) -> None:
    """Best-effort sync of the Store Availability background worker state."""
    try:
        from . import store_availability as sa
        sa.set_worker_control(enabled=bool(enabled))
    except Exception:
        pass


def set_app_options(updates: Dict[str, Any]) -> Dict[str, bool]:
    clean: Dict[str, bool] = {}
    for k, v in (updates or {}).items():
        ks = str(k).strip()
        if ks in _OPTION_BY_KEY:
            if isinstance(v, str):
                clean[ks] = v.strip().lower() in ('1', 'true', 'yes', 'on')
            else:
                clean[ks] = bool(v)

    if not clean:
        return get_app_options()

    ensure_app_options_table()
    with connection.cursor() as cur:
        for k, val in clean.items():
            cur.execute(
                """
                INSERT INTO catalog_app_options (key, enabled, updated_at)
                VALUES (%s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (key) DO UPDATE
                SET enabled = EXCLUDED.enabled,
                    updated_at = CURRENT_TIMESTAMP
                """,
                [k, val],
            )
    _invalidate_cache()

    if 'store_avail_badges_enabled' in clean:
        _sync_store_avail_worker(clean['store_avail_badges_enabled'])

    return get_app_options(force_refresh=True)


def reset_app_options() -> Dict[str, bool]:
    defaults = _defaults_map()
    return set_app_options(defaults)


def get_app_option_groups(opts: Optional[Dict[str, bool]] = None) -> List[Dict[str, Any]]:
    if opts is None:
        opts = get_app_options()
    groups: List[Dict[str, Any]] = []
    by_group: Dict[str, Dict[str, Any]] = {}
    for d in APP_OPTION_DEFS:
        gid = d['group']
        if gid not in by_group:
            grp = {
                'id': gid,
                'title': d['group_title'],
                'icon': d['group_icon'],
                'items': [],
            }
            by_group[gid] = grp
            groups.append(grp)
        by_group[gid]['items'].append({
            'key': d['key'],
            'label': d['label'],
            'description': d['description'],
            'icon': d['icon'],
            'default': bool(d.get('default', True)),
            'enabled': bool(opts.get(d['key'], d.get('default', True))),
        })
    return groups
