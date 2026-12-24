#!/usr/bin/env python3
"""
MyLibrary Direct Automated Amazon Kindle, Kindle+ & Audible Sync (`scanner/sync_amazon.py`)
===========================================================================================
Automatically fetches:
  1. Purchased Amazon Kindle books & Kindle+ (Kindle Unlimited / Prime Reading) titles
     directly from `https://read.amazon.com/kindle-library` (including reading progress % and recency).
  2. Amazon Kindle Bookmarks, Highlights & Notes from `https://read.amazon.com/notebook`
     (including last-read/annotated dates).
  3. Purchased Audible Audiobooks & Audible Plus titles from `https://www.audible.com/library/titles`
     (or via the `audible` API).

Uses a persistent local browser profile (`.amazon_session_profile`) via Playwright (Microsoft Edge / Chrome)
so you only log in to Amazon once; subsequent refreshes run automatically.

Usage:
  python scanner/sync_amazon.py                  # Sync both Kindle (books + bookmarks) & Audible
  python scanner/sync_amazon.py kindle           # Sync Kindle Cloud Library & Kindle Notebook bookmarks
  python scanner/sync_amazon.py audible          # Sync Audible library
  python scanner/sync_amazon.py import-file FILE # Import from a saved JSON/CSV file
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

DEFAULT_SERVER_URL = os.environ.get("MYLIBRARY_URL", "http://192.168.1.43:8080/mylibrary").rstrip("/")
DEFAULT_API_TOKEN = os.environ.get("SCANNER_API_TOKEN", "super-secret-sync-token-12345")
PROFILE_DIR = Path(__file__).resolve().parent.parent / ".amazon_session_profile"
EXPORT_JSON_PATH = Path(__file__).resolve().parent.parent / "amazon_library_export.json"


def _clean_author(raw: Any) -> str:
    if isinstance(raw, list):
        cleaned = [str(a).strip().rstrip(":").strip() for a in raw if a]
        return ", ".join(c for c in cleaned if c) or "Unknown Author"
    s = str(raw or "").strip().rstrip(":").strip()
    return s or "Unknown Author"


def _classify_kindle_origin(origin_type: str) -> Dict[str, Any]:
    """
    Map Amazon's `originType` from `read.amazon.com/kindle-library/search` into
    clear user-facing badges for Purchased on Amazon vs Kindle+ (Kindle Unlimited / Prime).
    """
    ot = (origin_type or "PURCHASE").strip().upper()
    if ot in ("KINDLE_UNLIMITED", "KU"):
        return {
            "origin_type": "KINDLE_UNLIMITED",
            "is_kindle_plus": True,
            "badge_label": "Kindle+ (Kindle Unlimited)",
            "short_badge": "Kindle+",
        }
    if ot in ("PRIME", "PRIME_READING", "KOLL"):
        return {
            "origin_type": "PRIME_READING",
            "is_kindle_plus": True,
            "badge_label": "Kindle+ (Prime Reading)",
            "short_badge": "Kindle+",
        }
    if ot in ("COMIXOLOGY", "COMIXOLOGY_UNLIMITED"):
        return {
            "origin_type": "COMIXOLOGY",
            "is_kindle_plus": True,
            "badge_label": "Kindle+ (ComiXology)",
            "short_badge": "Kindle+",
        }
    if ot == "SAMPLE":
        return {
            "origin_type": "SAMPLE",
            "is_kindle_plus": False,
            "badge_label": "Kindle Sample",
            "short_badge": "Kindle Sample",
        }
    return {
        "origin_type": "PURCHASE",
        "is_kindle_plus": False,
        "badge_label": "Purchased on Amazon",
        "short_badge": "Purchased on Amazon",
    }


def _parse_human_date(date_str: str) -> str:
    """Convert 'October 20, 2026' or 'Tuesday, October 20, 2026' into '2026-10-20'."""
    if not date_str:
        return ""
    s = str(date_str).strip()
    if "," in s and s.count(",") >= 2:
        # Strip leading weekday: "Tuesday, October 20, 2026" -> "October 20, 2026"
        s = s.split(",", 1)[1].strip()
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s


def _wait_for_stable_page(page: Any, settle_sec: float = 1.5) -> None:
    """Wait for any in-flight navigation or client-side redirect to settle."""
    for state in ("domcontentloaded", "load"):
        try:
            page.wait_for_load_state(state, timeout=15000)
        except Exception:
            pass
    try:
        page.wait_for_load_state("networkidle", timeout=4000)
    except Exception:
        pass
    if settle_sec > 0:
        time.sleep(settle_sec)


def _safe_evaluate(page: Any, expression: str, arg: Any = None, retries: int = 6) -> Any:
    """
    Run page.evaluate() resiliently, retrying if a late post-login or SPA navigation
    destroys the frame execution context mid-call.
    """
    last_err: Optional[Exception] = None
    for _ in range(retries):
        try:
            if arg is None:
                return page.evaluate(expression)
            return page.evaluate(expression, arg)
        except Exception as exc:
            last_err = exc
            msg = str(exc).lower()
            if (
                "execution context was destroyed" in msg
                or "navigation" in msg
                or "cannot find context" in msg
            ):
                _wait_for_stable_page(page, settle_sec=2.0)
                continue
            raise
    if last_err:
        raise last_err
    return None


def fetch_amazon_via_browser(
    fetch_kindle: bool = True,
    fetch_audible: bool = True,
    fetch_matchmaker: bool = False,
    matchmaker_out: Optional[List[Dict[str, Any]]] = None,
    headless: bool = False,
    browser_channel: str = "chrome",
    max_notebook_details: int = 75,
) -> List[Dict[str, Any]]:
    """
    Launch Google Chrome (preferred) or Microsoft Edge with a persistent profile, ensure the user is signed in
    to Amazon, and fetch:
      1. Full Kindle Cloud Library (`read.amazon.com/kindle-library/search`)
      2. Kindle Notebook Bookmarks & Highlights (`read.amazon.com/notebook`)
      3. Full Audible Audiobook Library (`www.audible.com/library/titles`)
    """
    from playwright.sync_api import sync_playwright

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    all_items: Dict[str, Dict[str, Any]] = {}

    print("=" * 88)
    print(" DIRECT AUTOMATED AMAZON KINDLE, KINDLE+ & AUDIBLE LIBRARY FETCH")
    print("=" * 88)
    print(f" Persistent Browser Profile : {PROFILE_DIR}")

    channels = [browser_channel] + [c for c in ("chrome", "msedge") if c != browser_channel]

    with sync_playwright() as p:
        context = None
        for ch in channels:
            try:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR),
                    channel=ch,
                    headless=headless,
                    viewport={"width": 1280, "height": 900},
                )
                print(f" Browser Engine             : {ch} ({'headless' if headless else 'interactive window'})")
                break
            except Exception:
                continue

        if context is None:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=headless,
                viewport={"width": 1280, "height": 900},
            )

        page = context.pages[0] if context.pages else context.new_page()

        if fetch_kindle:
            print("\n[1/3] Connecting to Amazon Kindle Cloud Reader (https://read.amazon.com/kindle-library)...")
            try:
                page.goto("https://read.amazon.com/kindle-library", wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass
            time.sleep(3)

            # Check if we landed on `read.amazon.com/landing` and click its Sign-In button if present
            if "landing" in page.url.lower():
                try:
                    sign_in_btn = page.locator("#top-sign-in-btn, a:has-text('Sign in'), button:has-text('Sign in')").first
                    if sign_in_btn.count() > 0:
                        sign_in_btn.click()
                        time.sleep(3)
                except Exception:
                    pass

            # Verify whether the Kindle Cloud Reader API is authenticated yet
            def _is_kindle_api_ready(target_pg) -> bool:
                u_cur = (target_pg.url or "").lower()
                if "read.amazon.com" not in u_cur or "signin" in u_cur or "/ap/" in u_cur or "landing" in u_cur:
                    return False
                try:
                    return bool(
                        target_pg.evaluate(
                            """async () => {
                                try {
                                    const r = await fetch('https://read.amazon.com/kindle-library/search?query=&libraryType=BOOKS&sortType=recency&querySize=1', { credentials: 'include' });
                                    return r.ok;
                                } catch (e) {
                                    return false;
                                }
                            }"""
                        )
                    )
                except Exception:
                    return False

            if not _is_kindle_api_ready(page):
                print("\n" + "!" * 80)
                print(" AMAZON SIGN-IN REQUIRED IN THE OPENED BROWSER WINDOW")
                print(" Please sign in to your Amazon account in the Chrome window that just opened.")
                print(" (Your session will be saved in `.amazon_session_profile` for future automatic runs!)")
                print("!" * 80 + "\n", flush=True)
                for wait_idx in range(300):
                    time.sleep(2)
                    # Check all tabs in case clicking Sign In opened a second tab or redirected to www.amazon.com
                    open_pages = [pg for pg in context.pages if not pg.is_closed()]
                    if open_pages:
                        page = open_pages[-1]
                    u_low = (page.url or "").lower()
                    if any(_is_kindle_api_ready(pg) for pg in open_pages):
                        for pg in open_pages:
                            if _is_kindle_api_ready(pg):
                                page = pg
                                break
                        print("  [OK] Kindle Cloud Reader session authenticated!", flush=True)
                        break
                    # If user completed login and Amazon redirected to www.amazon.com homepage instead of read.amazon.com
                    if "amazon.com" in u_low and "read.amazon.com" not in u_low and "signin" not in u_low and "/ap/" not in u_low and "cvf/" not in u_low:
                        print("  [-> ] Sign-in completed on amazon.com — redirecting back to Kindle Cloud Reader...", flush=True)
                        try:
                            page.goto("https://read.amazon.com/kindle-library", wait_until="domcontentloaded", timeout=60000)
                        except Exception:
                            pass
                        time.sleep(2)
                        if _is_kindle_api_ready(page):
                            print("  [OK] Kindle Cloud Reader session authenticated!", flush=True)
                            break
                    if "landing" in u_low and wait_idx % 4 == 0:
                        try:
                            btn = page.locator("#top-sign-in-btn, a:has-text('Sign in'), button:has-text('Sign in')").first
                            if btn.count() > 0:
                                btn.click()
                                time.sleep(2)
                        except Exception:
                            pass
                    if wait_idx > 0 and wait_idx % 3 == 0:
                        short_u = (page.url or "").split("?")[0][:85]
                        print(f"  [Waiting for sign-in... ({wait_idx * 2}s) active tab: {short_u}]", flush=True)
                _wait_for_stable_page(page, settle_sec=2.5)

            # Ensure post-login redirects have settled on `read.amazon.com`
            _wait_for_stable_page(page, settle_sec=1.5)

            # Paginate page-by-page so any late SPA reload/redirect only retries a single batch
            print("  Fetching purchased Kindle & Kindle+ books via Kindle Cloud Reader API...")
            raw_kindle_books: List[Dict[str, Any]] = []
            pagination_token: Optional[str] = None
            for page_idx in range(1, 101):
                if "read.amazon.com" not in page.url:
                    try:
                        page.goto("https://read.amazon.com/kindle-library", wait_until="domcontentloaded", timeout=60000)
                    except Exception:
                        pass
                    _wait_for_stable_page(page, settle_sec=2.0)

                batch = None
                for fetch_attempt in range(3):
                    batch = _safe_evaluate(
                        page,
                        """async (token) => {
                            let url = 'https://read.amazon.com/kindle-library/search?query=&libraryType=BOOKS&sortType=recency&querySize=50';
                            if (token) {
                                url += '&paginationToken=' + encodeURIComponent(token);
                            }
                            try {
                                const resp = await fetch(url, { credentials: 'include' });
                                if (!resp.ok) return { ok: false, status: resp.status, items: [], nextToken: null };
                                const data = await resp.json();
                                return {
                                    ok: true,
                                    status: resp.status,
                                    items: data.itemsList || [],
                                    nextToken: data.paginationToken || null,
                                };
                            } catch (err) {
                                return { ok: false, status: 0, items: [], nextToken: null };
                            }
                        }""",
                        pagination_token,
                    )
                    if batch and batch.get("ok"):
                        break
                    if fetch_attempt < 2:
                        _wait_for_stable_page(page, settle_sec=2.0)

                if not batch or not batch.get("ok"):
                    break
                page_items = batch.get("items") or []
                raw_kindle_books.extend(page_items)
                pagination_token = batch.get("nextToken")
                if page_idx == 1 or page_idx % 5 == 0 or not pagination_token:
                    print(f"    -> Fetched {len(raw_kindle_books):,} Kindle books so far...")
                if not pagination_token or not page_items:
                    break

            print(f"  Discovered {len(raw_kindle_books):,} Kindle / Kindle+ books in your Amazon library.")
            for idx, kb in enumerate(raw_kindle_books, start=1):
                asin = str(kb.get("asin") or "").strip()
                if not asin:
                    continue
                title = str(kb.get("title") or "Untitled").strip()
                authors = _clean_author(kb.get("authors"))
                cover_url = str(kb.get("productUrl") or kb.get("imageUrl") or "").strip()
                pct_read = kb.get("percentageRead")
                try:
                    pct_int = int(pct_read) if pct_read is not None else 0
                except (ValueError, TypeError):
                    pct_int = 0

                origin_info = _classify_kindle_origin(kb.get("originType") or "PURCHASE")
                all_items[asin] = {
                    "asin": asin,
                    "title": title,
                    "authors": authors,
                    "item_type": "KINDLE",
                    "origin_type": origin_info["origin_type"],
                    "is_kindle_plus": origin_info["is_kindle_plus"],
                    "badge_label": origin_info["badge_label"],
                    "short_badge": origin_info["short_badge"],
                    "cover_image_url": cover_url,
                    "percentage_read": pct_int,
                    "recency_rank": idx,
                    "has_bookmarks": pct_int > 0,
                    "annotations_count": 0,
                    "last_annotated_date": "",
                    "notes_preview": "",
                    "web_reader_url": str(kb.get("webReaderUrl") or f"https://read.amazon.com/?asin={asin}"),
                }

            # Step 2: Fetch Kindle Notebook Highlights & Bookmarks (`https://read.amazon.com/notebook`)
            print("\n[2/3] Fetching Kindle Bookmarks, Highlights & Notes (https://read.amazon.com/notebook)...")
            try:
                try:
                    page.goto("https://read.amazon.com/notebook", wait_until="domcontentloaded", timeout=60000)
                except Exception:
                    time.sleep(3)
                _wait_for_stable_page(page, settle_sec=2.0)
                if "signin" in page.url.lower():
                    print("  Waiting for Kindle Notebook SSO / sign-in redirect...")
                    for _ in range(90):
                        time.sleep(1)
                        if "read.amazon.com/notebook" in page.url and "signin" not in page.url.lower():
                            break
                    _wait_for_stable_page(page, settle_sec=2.0)
                notebook_books = _safe_evaluate(
                    page,
                    """() => {
                        const rows = [];
                        const els = document.querySelectorAll('.kp-notebook-library-each-book');
                        els.forEach((el, idx) => {
                            const asin = (el.getAttribute('id') || '').trim();
                            const titleEl = el.querySelector('h2.kp-notebook-searchable');
                            const authorEl = el.querySelector('p.kp-notebook-searchable');
                            const dateInput = el.querySelector('input[id^="kp-notebook-annotated-date-"]');
                            rows.push({
                                asin: asin,
                                title: titleEl ? titleEl.innerText.trim() : '',
                                author: authorEl ? authorEl.innerText.replace(/^By:\\s*/i, '').trim() : '',
                                annotated_date: dateInput ? dateInput.value.trim() : '',
                                notebook_rank: idx + 1,
                            });
                        });
                        return rows;
                    }""",
                ) or []
                print(f"  Found {len(notebook_books):,} Kindle books with saved Highlights / Notes / Bookmarks.")

                for nb in notebook_books[:max_notebook_details]:
                    asin = nb.get("asin") or ""
                    if not asin:
                        continue
                    iso_date = _parse_human_date(nb.get("annotated_date") or "")
                    rec = all_items.get(asin)
                    if not rec:
                        rec = {
                            "asin": asin,
                            "title": nb.get("title") or "Untitled",
                            "authors": _clean_author(nb.get("author")),
                            "item_type": "KINDLE",
                            "origin_type": "PURCHASE",
                            "is_kindle_plus": False,
                            "badge_label": "Purchased on Amazon",
                            "short_badge": "Purchased on Amazon",
                            "cover_image_url": "",
                            "percentage_read": 0,
                            "recency_rank": nb.get("notebook_rank", 9999),
                            "has_bookmarks": True,
                            "annotations_count": 1,
                            "last_annotated_date": iso_date,
                            "notes_preview": "",
                            "web_reader_url": f"https://read.amazon.com/?asin={asin}",
                        }
                        all_items[asin] = rec
                    else:
                        rec["has_bookmarks"] = True
                        rec["last_annotated_date"] = iso_date
                        if rec["annotations_count"] == 0:
                            rec["annotations_count"] = 1
            except Exception as e:
                print(f"  [WARN] Could not inspect Kindle Notebook page: {e}")

        if fetch_audible:
            print("\n[3/3] Fetching Purchased Audible Audiobooks — Books Only, No Podcasts (https://www.audible.com/library/audiobooks)...", flush=True)
            try:
                def _audible_url_is_library_path(raw_url: str) -> bool:
                    try:
                        sp = urllib.parse.urlsplit(raw_url or "")
                        host = (sp.netloc or "").lower()
                        path = (sp.path or "").lower()
                        return (
                            "audible." in host
                            and path.startswith("/library")
                            and "sign-in" not in path
                            and "signin" not in path
                            and "/ap/" not in path
                        )
                    except Exception:
                        return False

                def _is_audible_dom_authenticated(target_pg) -> bool:
                    if not _audible_url_is_library_path(target_pg.url or ""):
                        return False
                    try:
                        return bool(
                            target_pg.evaluate(
                                """() => {
                                    if (document.querySelector('form[name="signIn"], input#ap_email, input#ap_password')) {
                                        return false;
                                    }
                                    const signInLinks = Array.from(document.querySelectorAll('a[href*="/sign-in"], a[href*="/ap/signin"]'));
                                    const rows = document.querySelectorAll('div[id^="adbl-library-content-row-"], .adbl-library-content-row');
                                    if (rows.length > 0) return true;
                                    if (signInLinks.length > 0) return false;
                                    return Boolean(document.querySelector('#adbl-library-content-main, .adbl-library-content-main'));
                                }"""
                            )
                        )
                    except Exception:
                        return False

                page.goto("https://www.audible.com/library/audiobooks?pageSize=50", wait_until="domcontentloaded", timeout=60000)
                _wait_for_stable_page(page, settle_sec=2.5)
                if not _is_audible_dom_authenticated(page):
                    # If landed on audible.com marketing/header page with a Sign In link, click it automatically
                    try:
                        sp0 = urllib.parse.urlsplit(page.url or "")
                        p0 = (sp0.path or "").lower()
                        if "sign-in" not in p0 and "signin" not in p0 and "/ap/" not in p0:
                            si_btn = page.locator('a[href*="/sign-in"], a[href*="/ap/signin"], a:has-text("Sign in")').first
                            if si_btn.count() > 0:
                                si_btn.click()
                                time.sleep(2)
                    except Exception:
                        pass

                    print("\n" + "!" * 80)
                    print(" AUDIBLE SIGN-IN REQUIRED IN THE OPENED CHROME WINDOW")
                    print(" Please complete Audible / Amazon sign-in in Chrome if prompted.")
                    print("!" * 80 + "\n", flush=True)
                    for aud_wait in range(300):
                        time.sleep(2)
                        open_pages = [pg for pg in context.pages if not pg.is_closed()]
                        if open_pages:
                            page = open_pages[-1]
                        if any(_is_audible_dom_authenticated(pg) for pg in open_pages):
                            for pg in open_pages:
                                if _is_audible_dom_authenticated(pg):
                                    page = pg
                                    break
                            print("  [OK] Audible Library authenticated!", flush=True)
                            break
                        sp_cur = urllib.parse.urlsplit(page.url or "")
                        host_cur = (sp_cur.netloc or "").lower()
                        path_cur = (sp_cur.path or "").lower()
                        is_auth_flow = any(x in path_cur for x in ("sign-in", "signin", "/ap/", "/cvf/", "auth", "mfa", "otp"))
                        if "audible." in host_cur and not path_cur.startswith("/library") and not is_auth_flow:
                            print("  [-> ] Sign-in completed on audible.com — opening Audible Library...", flush=True)
                            try:
                                page.goto("https://www.audible.com/library/audiobooks?pageSize=50", wait_until="domcontentloaded", timeout=60000)
                            except Exception:
                                pass
                            time.sleep(2)
                            if _is_audible_dom_authenticated(page):
                                print("  [OK] Audible Library authenticated!", flush=True)
                                break
                        if aud_wait > 0 and aud_wait % 3 == 0:
                            print(f"  [Waiting for Audible sign-in... ({aud_wait * 2}s) active tab: {host_cur}{path_cur[:60]}]", flush=True)
                    _wait_for_stable_page(page, settle_sec=2.5)
                try:
                    page.wait_for_selector('div[id^="adbl-library-content-row-"], .adbl-library-content-row', timeout=12000)
                except Exception:
                    pass

                audible_count = 0
                for page_num in range(1, 80):
                    if page_num > 1:
                        page.goto(
                            f"https://www.audible.com/library/audiobooks?pageSize=50&page={page_num}",
                            wait_until="domcontentloaded",
                            timeout=45000,
                        )
                        _wait_for_stable_page(page, settle_sec=1.5)

                    eval_res = _safe_evaluate(
                        page,
                        r"""() => {
                            const items = [];
                            const isInsideHidden = (el) => Boolean(el && el.closest && el.closest('.bc-hidden, [hidden], [aria-hidden="true"], script, style'));
                            const bookRows = document.querySelectorAll('div[id^="adbl-library-content-row-"], .adbl-library-content-row');
                            bookRows.forEach((row) => {
                                const pdLinks = Array.from(row.querySelectorAll('a[href*="/pd/"], a[href*="/podcast/"]'));
                                const hasPodcastHref = pdLinks.some((a) => /\/podcast\/|-Podcast\/[A-Z0-9]{10}/i.test(a.getAttribute('href') || ''));
                                const rowText = row.innerText || '';
                                if (hasPodcastHref || /\\bView\\s+episodes\\b|\\bPodcast\\s+episodes\\b/i.test(rowText)) {
                                    return;
                                }
                                const asinEl = Array.from(row.querySelectorAll('[data-asin]')).find((el) => (el.getAttribute('data-asin') || '').trim().length > 0);
                                let asin = (
                                    (row.getAttribute('data-asin') || '').trim() ||
                                    (asinEl ? (asinEl.getAttribute('data-asin') || '').trim() : '') ||
                                    ((row.id || '').replace(/^adbl-library-content-row-/i, '').trim())
                                );
                                if (!asin) {
                                    for (const a of pdLinks) {
                                        const m = (a.getAttribute('href') || '').match(/\/pd\/[^/?#]*?([A-Z0-9]{10})(?:[/?#]|$)/i);
                                        if (m) { asin = m[1].toUpperCase(); break; }
                                    }
                                }
                                const badgeAndBtnEls = Array.from(
                                    row.querySelectorAll('button, a.bc-button, span.bc-button-text, span.bc-text, [id*="unavailable" i], [class*="unavailable" i], [id*="remove-from-library" i]')
                                ).filter((el) => !isInsideHidden(el));
                                const hasUnavailableBadge =
                                    Boolean(row.querySelector('input[name*="isUnavailable" i][value="true" i]')) ||
                                    badgeAndBtnEls.some((el) => /^Unavailable$/i.test((el.textContent || '').replace(/\\s+/g, ' ').trim()));
                                if (hasUnavailableBadge) {
                                    return;
                                }
                                const hasDownloadLink = Boolean(row.querySelector('a[href*="/download" i], a[href*="cds.audible" i]'));
                                const hasRemoveBtn = badgeAndBtnEls.some((el) => /^Remove(\\s+from\\s+library)?$/i.test((el.textContent || '').replace(/\\s+/g, ' ').trim()));
                                const isPlus = /Included in Plus|Audible Plus/i.test(rowText) || (hasRemoveBtn && !hasDownloadLink);
                                const titleCandidates = Array.from(
                                    row.querySelectorAll('.bc-size-headline3, .bc-list-item a[href*="/pd/"], a[href*="/pd/"]:not(:has(img)), a[href*="/pd/"], .bc-text-bold')
                                );
                                const titleEl = titleCandidates.find((el) => ((el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().length > 0));
                                const authorEl = row.querySelector('.authorLabel a, li.authorLabel');
                                const imgEl = row.querySelector('img.bc-pub-block, img');
                                const isFinished = /\\bFinished\\b/i.test(rowText) && !/\\bMark as finished\\b/i.test(rowText);
                                const timeLeftMatch = rowText.match(/(\\d+h\\s*\\d*m|\\d+m)\\s+left/i);
                                const cleanTitle = titleEl ? (titleEl.innerText || titleEl.textContent || '').replace(/\\s+/g, ' ').trim() : '';
                                if (cleanTitle) {
                                    items.push({
                                        asin: asin,
                                        title: cleanTitle,
                                        author: authorEl ? (authorEl.innerText || authorEl.textContent || '').replace(/^By:\\s*/i, '').replace(/\\s+/g, ' ').trim() : 'Unknown Author',
                                        cover_url: imgEl ? (imgEl.getAttribute('src') || '') : '',
                                        is_plus: isPlus,
                                        is_finished: isFinished,
                                        time_left: timeLeftMatch ? timeLeftMatch[0] : '',
                                    });
                                }
                            });
                            const nextEl = document.querySelector(
                                '.nextButton a:not(.bc-button-disabled):not([aria-disabled="true"]), ' +
                                'span.nextButton a:not(.bc-button-disabled):not([aria-disabled="true"]), ' +
                                'a[aria-label*="Next"]:not([aria-disabled="true"]):not(.bc-button-disabled)'
                            );
                            const hasNext = Boolean(nextEl && !nextEl.closest('.bc-button-disabled'));
                            return { rows: items, hasNext: hasNext, rawRowCount: bookRows.length };
                        }""",
                    ) or {}
                    rows = eval_res.get("rows") if isinstance(eval_res, dict) else (eval_res or [])
                    has_next = bool(eval_res.get("hasNext")) if isinstance(eval_res, dict) else False
                    if not rows:
                        break
                    new_on_page = 0
                    for r in rows:
                        key = r.get("asin") or f"AUDIBLE:{r.get('title')}"
                        if key in all_items:
                            continue
                        new_on_page += 1
                        audible_count += 1
                        is_plus = bool(r.get("is_plus"))
                        is_fin = bool(r.get("is_finished"))
                        t_left = r.get("time_left") or ""
                        all_items[key] = {
                            "asin": r.get("asin") or "",
                            "title": r.get("title") or "Untitled",
                            "authors": _clean_author(r.get("author")),
                            "item_type": "AUDIBLE",
                            "origin_type": "AUDIBLE_PLUS" if is_plus else "AUDIBLE_PURCHASE",
                            "is_kindle_plus": is_plus,
                            "badge_label": "Audible+ (Plus Catalog)" if is_plus else "Purchased on Audible",
                            "short_badge": "Audible+" if is_plus else "Purchased on Audible",
                            "cover_image_url": r.get("cover_url") or "",
                            "percentage_read": 100 if is_fin else (50 if t_left else 0),
                            "recency_rank": audible_count,
                            "has_bookmarks": bool(is_fin or t_left),
                            "annotations_count": 0,
                            "last_annotated_date": "",
                            "notes_preview": "Finished" if is_fin else t_left,
                            "web_reader_url": f"https://www.audible.com/pd/{r.get('asin')}" if r.get("asin") else "",
                        }
                    print(
                        f"    -> [Audible Page {page_num}] +{new_on_page} audiobooks ({audible_count:,} total so far)...",
                        flush=True,
                    )
                    if new_on_page == 0 or not has_next:
                        break
                print(f"  Discovered {audible_count:,} Audible audiobooks.", flush=True)
            except Exception as e:
                print(f"  [WARN] Could not inspect Audible library page: {e}")

        if fetch_matchmaker:
            print("\n[4/4] Scanning Amazon Audible Matchmaker Upgrade Deals (https://www.amazon.com/hz/audible/matchmaker)...", flush=True)
            try:
                page.goto(
                    "https://www.amazon.com/hz/audible/matchmaker?ie=UTF8&*Version*=1&*entries*=0&",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                _wait_for_stable_page(page, settle_sec=2.8)
                cur_u = (page.url or "").lower()
                if "/ap/signin" in cur_u:
                    print("\n  [Amazon Sign-In required for Matchmaker — please sign in in the opened Chrome window...]", flush=True)
                    for mm_wait in range(150):
                        time.sleep(2)
                        if "/ap/signin" not in (page.url or "").lower():
                            _wait_for_stable_page(page, settle_sec=2.5)
                            break

                is_gate = bool(
                    _safe_evaluate(
                        page,
                        r"""() => {
                            const u = (location.href || '').toLowerCase();
                            if (u.includes('/checkpoint/') || u.includes('validatecaptcha')) return true;
                            const t = (document.body ? (document.body.innerText || '') : '');
                            return /\bI am human\b|Enter the characters you see below/i.test(t) &&
                                   !document.querySelector('.mm-upgrade-row[data-asin]');
                        }""",
                    )
                )
                if is_gate:
                    print(
                        "\n  [PAUSE] Amazon displayed a human verification prompt on Matchmaker.\n"
                        "  If you want to refresh Matchmaker now, complete it manually in the Chrome window (waiting up to 90s)...",
                        flush=True,
                    )
                    for _gw in range(45):
                        time.sleep(2)
                        has_cards = int(_safe_evaluate(page, "() => document.querySelectorAll('.mm-upgrade-row[data-asin]').length") or 0)
                        if has_cards > 0:
                            _wait_for_stable_page(page, settle_sec=2.0)
                            break

                # Wait briefly for Matchmaker's initial library scan & click '#adbl-mm-load-more' until all offers load
                _safe_evaluate(page, "() => window.scrollTo(0, document.body.scrollHeight)")
                time.sleep(1.2)
                for step_idx in range(120):
                    before_cnt = int(_safe_evaluate(page, "() => document.querySelectorAll('.mm-upgrade-row[data-asin]').length") or 0)
                    clicked_more = bool(
                        _safe_evaluate(
                            page,
                            r"""() => {
                                const wrap = document.getElementById('adbl-mm-load-more');
                                if (!wrap || wrap.offsetParent === null || wrap.classList.contains('aok-hidden') || wrap.classList.contains('a-hidden')) {
                                    return false;
                                }
                                const cs = window.getComputedStyle(wrap);
                                if (!cs || cs.display === 'none' || cs.visibility === 'hidden') {
                                    return false;
                                }
                                wrap.scrollIntoView({ block: 'center' });
                                const btn = wrap.querySelector('input, button, a, .a-button-inner') || wrap;
                                btn.click();
                                return true;
                            }""",
                        )
                    )
                    if not clicked_more:
                        break
                    grew = False
                    for _w in range(24):
                        time.sleep(0.35)
                        after_cnt = int(_safe_evaluate(page, "() => document.querySelectorAll('.mm-upgrade-row[data-asin]').length") or 0)
                        if after_cnt > before_cnt:
                            grew = True
                            print(f"    -> [Matchmaker Batch {step_idx + 1}] {after_cnt:,} upgrade offers loaded...", flush=True)
                            break
                    if not grew:
                        break
                    time.sleep(0.35)

                mm_rows = _safe_evaluate(
                    page,
                    r"""() => {
                        const out = [];
                        const seen = new Set();
                        document.querySelectorAll('.mm-upgrade-row[data-asin]').forEach((upgRow) => {
                            const asin = (upgRow.getAttribute('data-asin') || '').trim().toUpperCase();
                            if (!asin || seen.has(asin)) return;
                            seen.add(asin);
                            const upgradeBox = upgRow.closest('.adbl-mm-upgrade') || upgRow.parentElement;
                            const cardEl = upgRow.closest('.a-column.a-span5') || upgRow.closest('.l-mm-upgrade') || upgradeBox;
                            const titleEl = cardEl ? cardEl.querySelector(`[id="mm-title-${asin}"], [id^="mm-title-"], h4`) : null;
                            const h4Title = ((titleEl && titleEl.textContent) || '').replace(/\s+/g, ' ').trim();
                            const attrTitle = (upgRow.getAttribute('data-title') || '').replace(/\s+/g, ' ').trim();
                            const title = (attrTitle && (h4Title.endsWith('...') || attrTitle.length > h4Title.length)) ? attrTitle : (h4Title || attrTitle);
                            if (!title) return;

                            let author = '';
                            let narrator = '';
                            const bylineEl = upgradeBox ? upgradeBox.querySelector('span.a-color-secondary') : null;
                            if (bylineEl) {
                                const lines = (bylineEl.innerText || bylineEl.textContent || '')
                                    .split(/\r?\n/)
                                    .map((s) => s.replace(/\s+/g, ' ').trim())
                                    .filter(Boolean);
                                for (const ln of lines) {
                                    if (/^by\s+/i.test(ln) && !author) author = ln.replace(/^by\s+/i, '').trim();
                                    else if (/^narrated\s+by\s+/i.test(ln) && !narrator) narrator = ln.replace(/^narrated\s+by\s+/i, '').trim();
                                }
                            }
                            const upgPriceEl = cardEl ? cardEl.querySelector(`[id="mm-upgrade-price-${asin}"], [id^="mm-upgrade-price-"]`) : null;
                            const listPriceEl = cardEl ? cardEl.querySelector(`[id="mm-list-price-${asin}"], [id^="mm-list-price-"]`) : null;
                            const saveEl = upgradeBox ? upgradeBox.querySelector('.adbl-upgrade-price .a-size-small.a-color-price') : null;
                            const upgradePrice = upgPriceEl ? upgPriceEl.textContent.replace(/\s+/g, ' ').trim() : '';
                            const listPrice = listPriceEl ? listPriceEl.textContent.replace(/\s+/g, ' ').trim() : '';
                            const savings = saveEl ? saveEl.textContent.replace(/\s+/g, ' ').trim() : '';

                            const altAsins = [];
                            if (cardEl) {
                                const sampleSpan = cardEl.querySelector('[data-play-audiosample-cloud-player]');
                                if (sampleSpan) {
                                    const rawJson = sampleSpan.getAttribute('data-play-audiosample-cloud-player') || '';
                                    const matches = rawJson.match(/\b(B[0-9A-Z]{9})\b/gi) || [];
                                    matches.forEach((m) => {
                                        const up = m.toUpperCase();
                                        if (up !== asin && !altAsins.includes(up)) altAsins.push(up);
                                    });
                                }
                            }
                            out.push({
                                asin,
                                alt_asins: altAsins,
                                title,
                                author: author || 'Unknown Author',
                                narrator,
                                upgrade_price: upgradePrice,
                                list_price: listPrice,
                                savings
                            });
                        });
                        return out;
                    }""",
                ) or []
                print(f"  Discovered {len(mm_rows):,} Amazon Audible Matchmaker upgrade deal(s).", flush=True)
                mm_json_path = EXPORT_JSON_PATH.parent / "amazon_matchmaker_deals.json"
                if mm_rows:
                    mm_json_path.write_text(json.dumps(mm_rows, indent=2, ensure_ascii=False), encoding="utf-8")
                    if matchmaker_out is not None:
                        matchmaker_out.extend(mm_rows)
                elif mm_json_path.exists():
                    print(f"  [INFO] No Matchmaker cards captured in this pass; keeping existing snapshot {mm_json_path.name}.", flush=True)
            except Exception as e:
                print(f"  [WARN] Could not inspect Amazon Matchmaker page: {e}")

        context.close()

    items_list = list(all_items.values())
    if not fetch_kindle and not fetch_audible:
        return items_list
    merged_snapshot = list(items_list)
    if EXPORT_JSON_PATH.exists() and not (fetch_kindle and fetch_audible):
        try:
            prev_items = json.loads(EXPORT_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(prev_items, list):
                fetched_types = {("AUDIBLE" if fetch_audible and not fetch_kindle else "KINDLE")}
                if fetch_kindle:
                    fetched_types.add("KINDLE")
                if fetch_audible:
                    fetched_types.add("AUDIBLE")
                kept_prev = [
                    x for x in prev_items
                    if isinstance(x, dict) and str(x.get("item_type") or "KINDLE").upper() not in fetched_types
                ]
                merged_snapshot = kept_prev + items_list
        except Exception:
            pass
    EXPORT_JSON_PATH.write_text(json.dumps(merged_snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved local snapshot of {len(merged_snapshot):,} Amazon/Kindle/Audible items to: {EXPORT_JSON_PATH}")
    return items_list


KU_AUDIOLIST_DIR = Path(__file__).resolve().parent.parent / "documentation" / "audiolist"
KU_AUDIOLIST_CSV = KU_AUDIOLIST_DIR / "ku_audiolist.csv"


def _parse_ku_loans_html_py(html: str) -> List[Dict[str, Any]]:
    """Parse Amazon `/kindle-dbs/hz/ajax/getLoans` HTML into structured KU item dicts."""
    import html as _html

    out: List[Dict[str, Any]] = []
    if not html:
        return out
    blocks = re.split(r'(?=<div\s+id="item-[A-Z0-9]{10}")', html, flags=re.IGNORECASE)
    for blk in blocks:
        m_id = re.search(r'<div\s+id="item-([A-Z0-9]{10})"', blk, flags=re.IGNORECASE)
        if not m_id:
            continue
        asin = m_id.group(1).upper()
        title = ""
        m_hid = re.search(rf'id="itemTitle-{re.escape(asin)}"[^>]*>([\s\S]*?)</span>', blk, flags=re.IGNORECASE)
        if m_hid:
            title = _html.unescape(re.sub(r"<[^>]+>", "", m_hid.group(1))).strip()
        if not title:
            m_alt = re.search(r'class="[^"]*kuCoverImageLink[^"]*"[\s\S]*?<img[^>]+alt="([^"]+)"', blk, flags=re.IGNORECASE)
            if m_alt:
                title = re.sub(r",\s*\d+\s+of\s+\d+\s*$", "", _html.unescape(m_alt.group(1))).strip()
        if not title:
            m_sp = re.search(r'class="[^"]*a-size-base-plus[^"]*a-text-bold[^"]*"[^>]*>([\s\S]*?)</span>', blk, flags=re.IGNORECASE)
            if m_sp:
                title = _html.unescape(re.sub(r"<[^>]+>", "", m_sp.group(1))).strip()
        if not title:
            continue

        author = "Unknown Author"
        m_auth = re.search(r'<span[^>]*class="[^"]*a-size-base[^"]*"[^>]*>\s*by\s+([^<]+)</span>', blk, flags=re.IGNORECASE)
        if m_auth:
            author = _html.unescape(m_auth.group(1)).strip() or "Unknown Author"

        has_audiobook = bool(re.search(r"21I32Rj92SL", blk, flags=re.IGNORECASE))
        m_date = re.search(r"Borrowed\s+on:\s*([^<\n]+)", blk, flags=re.IGNORECASE)
        borrowed_on = _html.unescape(m_date.group(1)).strip() if m_date else ""
        is_returned = bool(re.search(r">\s*Returned\s*<", blk, flags=re.IGNORECASE))
        status_str = "Returned" if is_returned else ("Current" if re.search(r"returnActionContainer-|readNowButton", blk, flags=re.IGNORECASE) else "Returned")

        out.append({
            "asin": asin,
            "title": re.sub(r"\s+", " ", title),
            "author": re.sub(r"\s+", " ", author),
            "has_audiobook": has_audiobook,
            "borrowed_on": borrowed_on,
            "status": status_str,
        })
    return out


def fetch_and_sync_ku_history(
    server_url: str,
    api_token: str,
    incremental: bool = True,
    stop_after_known: int = 5,
    headless: bool = False,
    browser_channel: str = "chrome",
    csv_output: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Fetch Kindle+ Central (`https://www.amazon.com/gp/kindle/ku/ku_central`) borrowed history
    in newest-first order via Amazon's paginated `getLoans` endpoint.
    When `incremental=True`, automatically stops once `stop_after_known` consecutive already-processed
    items are encountered, pushes new items to `/api/sync/ku-history/`, and writes the semicolon-delimited
    audiolist CSV to `documentation/audiolist/ku_audiolist.csv`.
    """
    from playwright.sync_api import sync_playwright

    ku_url = f"{server_url.rstrip('/')}/api/sync/ku-history/"
    headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}

    known_keys: set = set()
    known_asins: set = set()
    if incremental:
        try:
            r_cp = requests.get(f"{ku_url}?include_items=0", headers=headers, timeout=30)
            if r_cp.ok:
                d_cp = r_cp.json()
                known_keys = {str(k).upper() for k in (d_cp.get("known_keys") or [])}
                known_asins = {str(a).upper() for a in (d_cp.get("known_asins") or [])}
                print(f"Loaded {len(known_asins):,} already-processed KU items from MyLibrary (incremental mode).")
        except Exception as e:
            print(f"[WARN] Could not load existing KU checkpoints from MyLibrary: {e}")

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    channels = [browser_channel] + [c for c in ("chrome", "msedge") if c != browser_channel]
    collected: List[Dict[str, Any]] = []
    seen_local: set = set()
    consecutive_known = 0
    stopped_early = False

    with sync_playwright() as p:
        context = None
        for ch in channels:
            try:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR),
                    channel=ch,
                    headless=headless,
                    viewport={"width": 1280, "height": 900},
                )
                break
            except Exception:
                continue
        if context is None:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=headless,
                viewport={"width": 1280, "height": 900},
            )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://www.amazon.com/gp/kindle/ku/ku_central?ref_=nav_AccountFlyout_ku", wait_until="domcontentloaded", timeout=60000)
        _wait_for_stable_page(page, settle_sec=2.0)

        if "signin" in page.url.lower() or "ap/signin" in page.url.lower():
            print("Please sign in to Amazon in the opened browser window to sync Kindle+ Central...")
            for _ in range(300):
                time.sleep(2)
                if "ku_central" in page.url.lower() and "signin" not in page.url.lower():
                    break
            _wait_for_stable_page(page, settle_sec=2.0)

        page_html = page.content()
        csrf_token = ""
        for pat in (
            r'name=["\']anti-csrftoken-a2z["\'][^>]+value=["\']([^"\']+)["\']',
            r'value=["\']([^"\']+)["\'][^>]+name=["\']anti-csrftoken-a2z["\']',
            r'["\']x-csrftoken["\']\s*[:=]\s*["\']([^"\']+)["\']',
            r'csrfToken\s*[:=]\s*["\']([^"\']+)["\']',
        ):
            m_c = re.search(pat, page_html, flags=re.IGNORECASE)
            if m_c:
                csrf_token = m_c.group(1)
                break

        max_pages = 100 if incremental else 500
        for page_idx in range(max_pages):
            start_idx = page_idx * 20
            res = _safe_evaluate(
                page,
                """async ({ startIndex, csrfToken }) => {
                    const headers = {
                        'Content-Type': 'application/json',
                        'Accept': 'text/html, */*; q=0.01',
                        'X-Requested-With': 'XMLHttpRequest'
                    };
                    if (csrfToken) headers['x-csrftoken'] = csrfToken;
                    const r = await fetch('https://www.amazon.com/kindle-dbs/hz/ajax/getLoans', {
                        method: 'POST',
                        headers,
                        credentials: 'include',
                        body: JSON.stringify({
                            programChannelPairs: [{ programName: 'KINDLE_UNLIMITED', channelName: 'ALL_YOU_CAN_READ' }],
                            includeActive: true,
                            includeExpired: true,
                            startIndex,
                            sortField: 'DATE',
                            sortDirection: 'DESCENDING',
                            queryToken: null
                        })
                    });
                    return { ok: r.ok, status: r.status, html: await r.text() };
                }""",
                {"startIndex": start_idx, "csrfToken": csrf_token},
            )
            if not res or not res.get("ok"):
                if page_idx == 0:
                    batch = _parse_ku_loans_html_py(page_html)
                else:
                    break
            else:
                batch = _parse_ku_loans_html_py(res.get("html") or "")

            if not batch:
                break

            for it in batch:
                k_up = f"{it['asin']}|{it['borrowed_on']}".upper()
                if k_up in seen_local:
                    continue
                seen_local.add(k_up)
                collected.append(it)
                if incremental and (k_up in known_keys or (not it["borrowed_on"] and it["asin"] in known_asins)):
                    consecutive_known += 1
                    if consecutive_known >= stop_after_known:
                        stopped_early = True
                        break
                else:
                    consecutive_known = 0

            if page_idx == 0 or (page_idx + 1) % 5 == 0 or stopped_early:
                print(f"  -> Page {page_idx + 1}: {len(collected):,} KU items fetched so far...")
            if stopped_early or len(batch) < 20:
                break
            time.sleep(0.2)

        context.close()

    if stopped_early:
        print(f"Stopped early after encountering {stop_after_known} consecutive already-processed items.")

    last_res: Dict[str, Any] = {}
    chunk_size = 500
    for i in range(0, len(collected), chunk_size):
        chunk = collected[i : i + chunk_size]
        is_final = (i + chunk_size) >= len(collected)
        r_post = requests.post(
            ku_url,
            json={"items": chunk, "incremental": incremental, "reconcile": is_final},
            headers=headers,
            timeout=300,
        )
        if r_post.ok:
            last_res = r_post.json()

    # Download authoritative semicolon-delimited CSV (including In MyLibrary Book / Audiobook flags)
    target_csv = csv_output or KU_AUDIOLIST_CSV
    target_csv.parent.mkdir(parents=True, exist_ok=True)
    r_csv = requests.get(f"{ku_url}?export=csv", headers=headers, timeout=60)
    if r_csv.ok:
        target_csv.write_text(r_csv.text, encoding="utf-8")
        print(f"Wrote semicolon-delimited KU audiolist CSV to: {target_csv}")

    cnts = last_res.get("counts") or {}
    print(
        f"KU Sync Complete: fetched={len(collected):,} | total_tracked={cnts.get('total', 0):,} | "
        f"with_audiobook={cnts.get('with_audiobook', 0):,} | "
        f"in_mylibrary_book={cnts.get('in_mylibrary_book', 0):,} | "
        f"in_mylibrary_audiobook={cnts.get('in_mylibrary_audiobook', 0):,}"
    )
    return last_res


def push_items_to_mylibrary(server_url: str, api_token: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Push the batch of Amazon Kindle / Kindle+ / Audible items & bookmarks to MyLibrary in safe chunks."""
    url = f"{server_url.rstrip('/')}/api/sync/amazon/"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    print(f"Syncing {len(items):,} Amazon/Kindle/Audible records to {url}...")
    chunk_size = 500
    last_res: Dict[str, Any] = {}
    synced_types = sorted({str(it.get("item_type") or "KINDLE").upper() for it in items})

    for start_idx in range(0, len(items), chunk_size):
        chunk = items[start_idx : start_idx + chunk_size]
        is_final = (start_idx + chunk_size) >= len(items)
        if len(items) > chunk_size:
            print(f"  -> Uploading batch {start_idx + 1:,}..{start_idx + len(chunk):,} of {len(items):,}...")
        resp = requests.post(
            url,
            json={
                "items": chunk,
                "synced_types": synced_types if is_final else [],
                "is_final_chunk": is_final,
            },
            headers=headers,
            timeout=300,
        )
        if resp.status_code in (200, 201):
            last_res = resp.json()
        else:
            print(f"Error from server ({resp.status_code}): {resp.text[:500]}", file=sys.stderr)
            return {"ok": False, "status_code": resp.status_code}

    print("=" * 88)
    print(" AMAZON LIBRARY & BOOKMARK SYNC COMPLETE")
    print("=" * 88)
    print(f" Total Synced             : {last_res.get('total_synced', len(items)):,}")
    print(f" Purchased on Amazon      : {last_res.get('kindle_purchased', 0):,}")
    print(f" Kindle+ (KU / Prime)     : {last_res.get('kindle_plus', 0):,}")
    print(f" Audible Audiobooks       : {last_res.get('audible_total', 0):,}")
    print(f" Missing Owned (Removed)  : {last_res.get('amazon_missing_owned', 0):,}")
    print(f" With Kindle Bookmarks    : {last_res.get('with_bookmarks', 0):,}")
    print(f" Matched to NAS Books     : {last_res.get('matched_catalog_items', 0):,}")
    print("=" * 88)
    return last_res


def push_matchmaker_deals_to_mylibrary(server_url: str, api_token: str, deals: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Push scraped Amazon Audible Matchmaker discounted upgrade offers to MyLibrary `/api/sync/amazon/`."""
    url = f"{server_url.rstrip('/')}/api/sync/amazon/"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    print(f"\nSyncing {len(deals):,} Amazon Matchmaker upgrade deal(s) to {url}...", flush=True)
    chunk_size = 500
    last_res: Dict[str, Any] = {}
    if not deals:
        resp = requests.post(
            url,
            json={"matchmaker_deals": [], "reset_matchmaker": True, "is_final_matchmaker_chunk": True},
            headers=headers,
            timeout=120,
        )
        return resp.json() if resp.ok else {"ok": False}

    for start_idx in range(0, len(deals), chunk_size):
        chunk = deals[start_idx : start_idx + chunk_size]
        is_final = (start_idx + chunk_size) >= len(deals)
        resp = requests.post(
            url,
            json={
                "matchmaker_deals": chunk,
                "reset_matchmaker": (start_idx == 0),
                "is_final_matchmaker_chunk": is_final,
            },
            headers=headers,
            timeout=300,
        )
        if resp.status_code in (200, 201):
            last_res = resp.json()
        else:
            print(f"Error pushing Matchmaker deals ({resp.status_code}): {resp.text[:400]}", file=sys.stderr)
            return {"ok": False, "status_code": resp.status_code}

    mm_info = last_res.get("matchmaker_sync") or {}
    print("=" * 88)
    print(" AMAZON AUDIBLE MATCHMAKER DEALS SYNC COMPLETE")
    print("=" * 88)
    print(f" Total Matchmaker Offers  : {mm_info.get('total_offers', len(deals)):,}")
    print(f" Matched to Catalog Books : {mm_info.get('matched_catalog_books', 0):,}")
    print(f" Active Deals (Need Audio): {mm_info.get('active_matchmaker_deals', 0):,}")
    print(f" Already Have Audiobook   : {mm_info.get('already_have_audio', 0):,}")
    print(f" Free in Kindle+ w/ Audio : {mm_info.get('free_in_ku_audio', 0):,}")
    print("=" * 88)
    return last_res


def sync_kindle_from_file(filepath: str, server_url: str, api_token: str) -> None:
    """Import Kindle/Audible items from an exported JSON or CSV file and push to `/api/sync/amazon/`."""
    p = Path(filepath)
    if not p.exists():
        print(f"Error: File does not exist: {filepath}", file=sys.stderr)
        return

    items: List[Dict[str, Any]] = []
    if p.suffix.lower() == ".json":
        raw = json.loads(p.read_text(encoding="utf-8"))
        for idx, r in enumerate(raw, start=1):
            origin_info = _classify_kindle_origin(r.get("origin_type") or r.get("originType") or "PURCHASE")
            itype = (r.get("item_type") or "KINDLE").upper()
            items.append({
                "asin": r.get("asin") or "",
                "title": r.get("title") or "Untitled",
                "authors": _clean_author(r.get("authors") or r.get("author")),
                "item_type": itype,
                "origin_type": r.get("origin_type") or origin_info["origin_type"],
                "is_kindle_plus": bool(r.get("is_kindle_plus", origin_info["is_kindle_plus"])),
                "badge_label": r.get("badge_label") or origin_info["badge_label"],
                "short_badge": r.get("short_badge") or origin_info["short_badge"],
                "cover_image_url": r.get("cover_image_url") or r.get("productUrl") or "",
                "percentage_read": int(r.get("percentage_read") or r.get("percentageRead") or 0),
                "recency_rank": int(r.get("recency_rank") or idx),
                "has_bookmarks": bool(r.get("has_bookmarks") or r.get("last_annotated_date") or (r.get("percentage_read") or 0) > 0),
                "annotations_count": int(r.get("annotations_count") or 0),
                "last_annotated_date": r.get("last_annotated_date") or "",
                "notes_preview": r.get("notes_preview") or "",
                "web_reader_url": r.get("web_reader_url") or "",
            })
    elif p.suffix.lower() == ".csv":
        with p.open("r", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f)
            for idx, row in enumerate(reader, start=1):
                title = row.get("Title") or row.get("title")
                if not title:
                    continue
                origin_info = _classify_kindle_origin(row.get("OriginType") or row.get("origin_type") or "PURCHASE")
                items.append({
                    "asin": row.get("ASIN") or row.get("asin") or "",
                    "title": title.strip(),
                    "authors": _clean_author(row.get("Author") or row.get("authors")),
                    "item_type": (row.get("ItemType") or "KINDLE").upper(),
                    "origin_type": origin_info["origin_type"],
                    "is_kindle_plus": origin_info["is_kindle_plus"],
                    "badge_label": origin_info["badge_label"],
                    "short_badge": origin_info["short_badge"],
                    "cover_image_url": row.get("CoverUrl") or "",
                    "percentage_read": int(row.get("PercentageRead") or 0),
                    "recency_rank": idx,
                    "has_bookmarks": bool(row.get("LastAnnotatedDate")),
                    "annotations_count": 0,
                    "last_annotated_date": row.get("LastAnnotatedDate") or "",
                    "notes_preview": "",
                    "web_reader_url": "",
                })

    if items:
        push_items_to_mylibrary(server_url, api_token, items)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Direct Automated Amazon Kindle, Kindle+ & Audible Library & Bookmark Sync"
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="sync",
        choices=["sync", "kindle", "kindle-cloud", "audible", "matchmaker", "import-matchmaker", "ku", "ku-history", "import-file"],
        help="Sync mode: 'sync' (Kindle + Audible + Matchmaker), 'kindle', 'audible', 'matchmaker' (Audible Matchmaker upgrade deals), 'import-matchmaker', 'ku' (Kindle+ Central history), or 'import-file'",
    )
    parser.add_argument("file", nargs="?", default="", help="JSON/CSV file path when using 'import-file'")
    parser.add_argument("--server", default=DEFAULT_SERVER_URL, help=f"MyLibrary base URL (default: {DEFAULT_SERVER_URL})")
    parser.add_argument("--token", default=DEFAULT_API_TOKEN, help="Scanner API token")
    parser.add_argument("--browser", default="chrome", choices=["chrome", "msedge"], help="Browser to use (default: chrome)")
    parser.add_argument("--headless", action="store_true", help="Run browser in headless mode (after initial login)")
    parser.add_argument("--full", action="store_true", help="For 'ku' mode: sweep entire Kindle+ borrow history instead of stopping at already-processed items")
    args = parser.parse_args()

    if args.command in ("ku", "ku-history"):
        fetch_and_sync_ku_history(
            server_url=args.server,
            api_token=args.token,
            incremental=(not args.full),
            headless=args.headless,
            browser_channel=args.browser,
        )
        return 0

    if args.command == "import-file":
        target_file = args.file or str(EXPORT_JSON_PATH)
        sync_kindle_from_file(target_file, args.server, args.token)
        return 0

    if args.command == "import-matchmaker":
        mm_file = Path(args.file) if args.file else (EXPORT_JSON_PATH.parent / "amazon_matchmaker_deals.json")
        if not mm_file.exists():
            print(f"[ERROR] Matchmaker JSON file not found: {mm_file}")
            return 1
        saved_deals = json.loads(mm_file.read_text(encoding="utf-8"))
        push_matchmaker_deals_to_mylibrary(args.server, args.token, saved_deals)
        return 0

    do_kindle = args.command in ("sync", "kindle", "kindle-cloud")
    do_audible = args.command in ("sync", "audible")
    do_matchmaker = args.command in ("sync", "matchmaker")
    mm_deals: List[Dict[str, Any]] = []

    items = fetch_amazon_via_browser(
        fetch_kindle=do_kindle,
        fetch_audible=do_audible,
        fetch_matchmaker=do_matchmaker,
        matchmaker_out=mm_deals,
        headless=args.headless,
        browser_channel=args.browser,
    )
    if items:
        push_items_to_mylibrary(args.server, args.token, items)
    if do_matchmaker and mm_deals:
        push_matchmaker_deals_to_mylibrary(args.server, args.token, mm_deals)
    return 0


if __name__ == "__main__":
    sys.exit(main())
