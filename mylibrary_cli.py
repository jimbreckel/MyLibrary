#!/usr/bin/env python3
"""
MyLibrary CLI & Python Client SDK (`mylibrary_cli.py`)
======================================================
Command-line interface and programmatic client for all functions in MyLibrary:
  - Catalog Search, Virtual Shelves (`--enrich-status`, `--folder`), Autocomplete & Book Details (1.33M+ items)
  - Metadata Editing in BookDB
  - Live Pipeline, Scanner Schedule, Gemini AI Batch Queue & Daily Spend (`status`)
  - 3-Step Unenriched Books Waterfall + 1h/6h/24h Velocity & Estimate to Completion (`unenriched-status`)
  - On-Demand Book Enrichment (`enrich`) & Manual Gemini AI Synopsis / Title & Author Expansion (`ai-expand`)
  - Batch AI Expand & Synopsis (`batch-ai-expand`) and Batch Switched Title/Author Repair (`fix-switched`)
  - Table of Contents (`catalog_periodical_toc`) Inspection, AI Extraction & Batch TOC Extraction (`toc`, `batch-toc`)
  - Enriched Duplicates Manager Listing & Safe Resolution (`duplicates`)
  - Wishlist / Book Site Ownership Verification (`wishlist-check`)
  - epubmeta Enrichment Explorer (`NEEDS_REVIEW`, `QUARANTINED`, `NO_ISBN`, `SUCCESS`, `FAILED`, `IGNORED`)
  - Interactive / Mix-and-Match Field Approval, Keep Original (`ignore`), and Re-queue (`requeue`)
  - Time-Series Enrichment History (Hourly / Daily curves & terminal bar charts)
  - Live Scanner & epubmeta Log Tailing

Environment Variables:
  - MYLIBRARY_URL         (default: http://192.168.1.43:8080/mylibrary)
  - MYLIBRARY_PATH_PREFIX (default: U:\\Media)
  - MYLIBRARY_API_TOKEN   (optional: for direct scanner sync endpoints)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

DEFAULT_BASE_URL = os.environ.get("MYLIBRARY_URL", "http://192.168.1.43:8080/mylibrary").rstrip("/")
DEFAULT_PATH_PREFIX = os.environ.get("MYLIBRARY_PATH_PREFIX", r"U:\Media")


def map_container_path(container_path: str, prefix: str = DEFAULT_PATH_PREFIX) -> str:
    """Convert container path `/books/...` to mapped host path `U:\\Media\\books\\...`."""
    if not container_path:
        return ""
    if not prefix or not container_path.startswith("/"):
        return container_path
    clean_prefix = prefix.rstrip("/\\")
    sep = "\\" if ("\\" in clean_prefix or ":" in clean_prefix) else "/"
    rel = container_path.lstrip("/").replace("/", sep).replace("\\", sep)
    return f"{clean_prefix}{sep}{rel}"


def normalize_to_container_path(user_path: str, prefix: str = DEFAULT_PATH_PREFIX) -> str:
    """Allow passing either `/books/...` or `U:\\Media\\books\\...` to CLI/MCP actions."""
    p = (user_path or "").strip()
    if not p:
        return ""
    if p.startswith("/"):
        return p
    clean_prefix = (prefix or "").rstrip("/\\")
    if clean_prefix and p.lower().startswith(clean_prefix.lower()):
        rel = p[len(clean_prefix):].lstrip("/\\").replace("\\", "/")
        return f"/{rel}"
    return p.replace("\\", "/")


def _looks_like_uuid(val: str) -> bool:
    import re as _re
    return bool(_re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", (val or "").strip()))


class MyLibraryClient:
    """Zero-dependency HTTP client for the MyLibrary REST API."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        path_prefix: str = DEFAULT_PATH_PREFIX,
        api_token: Optional[str] = None,
        timeout: int = 90,
    ):
        self.base_url = base_url.rstrip("/")
        self.path_prefix = path_prefix
        self.api_token = api_token or os.environ.get("MYLIBRARY_API_TOKEN", "")
        self.timeout = timeout

    def _request(
        self,
        path: str,
        method: str = "GET",
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        timeout: Optional[int] = None,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        if params:
            clean_params: List[tuple[str, str]] = []
            for k, v in params.items():
                if v is None or v == "":
                    continue
                if isinstance(v, (list, tuple)):
                    for item in v:
                        if item is not None and item != "":
                            clean_params.append((k, str(item)))
                else:
                    clean_params.append((k, str(v)))
            if clean_params:
                url = f"{url}?{urllib.parse.urlencode(clean_params)}"

        headers = {"Accept": "application/json"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"

        data_bytes = None
        if json_body is not None:
            headers["Content-Type"] = "application/json"
            data_bytes = json.dumps(json_body).encode("utf-8")

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            try:
                err_json = json.loads(err_body)
                msg = err_json.get("error") or err_json.get("detail") or err_body
            except Exception:
                msg = err_body or str(e)
            raise RuntimeError(f"HTTP {e.code} from {url}: {msg}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Connection error to {url}: {e.reason}") from e

    # --- Status, Pipeline & Unenriched Waterfall ---
    def get_status(self) -> Dict[str, Any]:
        return self._request("/api/status/")

    def get_unenriched_status(self, refresh: bool = False) -> Dict[str, Any]:
        return self._request(
            "/api/unenriched-status/",
            params={"refresh": "1" if refresh else ""},
        )

    # --- Catalog Search, Suggest & Detail ---
    def search_catalog(
        self,
        query: str = "",
        item_type: Optional[str] = None,
        file_format: Optional[str] = None,
        isbn: Optional[str] = None,
        author: Optional[str] = None,
        enrich_status: Optional[str] = None,
        folder: Optional[str] = None,
        sort: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
        include_cover: bool = False,
    ) -> Dict[str, Any]:
        return self._request(
            "/api/catalog/",
            params={
                "q": query,
                "type": item_type,
                "format": file_format,
                "isbn": isbn,
                "author": author,
                "enrich_status": enrich_status,
                "folder": folder,
                "sort": sort,
                "limit": limit,
                "offset": offset,
                "path_prefix": self.path_prefix,
                "include_cover": "true" if include_cover else "false",
            },
        )

    def get_book(self, identifier: str, include_cover: bool = False) -> Dict[str, Any]:
        norm_id = normalize_to_container_path(identifier, self.path_prefix) if ("\\" in identifier or identifier.startswith("/")) else identifier
        enc = urllib.parse.quote(norm_id, safe="")
        return self._request(
            f"/api/catalog/{enc}/",
            params={
                "path_prefix": self.path_prefix,
                "include_cover": "true" if include_cover else "false",
            },
        )

    def update_book(self, identifier: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        enc = urllib.parse.quote(identifier.strip(), safe="")
        return self._request(f"/api/catalog/{enc}/", method="PATCH", json_body=updates)

    def suggest(self, query: str) -> List[Dict[str, Any]]:
        return self._request("/api/suggest/", params={"q": query})

    # --- On-Demand Enrichment & Manual AI Expansion ---
    def enrich_item(
        self,
        identifier: str,
        force: bool = False,
        re_enrich: bool = False,
        extract_toc_ai: bool = False,
        ai_describe_no_match: bool = False,
        hint_title: str = "",
        hint_authors: str = "",
        hint_isbn: str = "",
    ) -> Dict[str, Any]:
        ident = (identifier or "").strip()
        body: Dict[str, Any] = {
            "force": bool(force),
            "re_enrich": bool(re_enrich),
            "extract_toc_ai": bool(extract_toc_ai),
            "ai_describe_no_match": bool(ai_describe_no_match),
        }
        if hint_title:
            body["hint_title"] = hint_title
        if hint_authors:
            body["hint_authors"] = hint_authors
        if hint_isbn:
            body["hint_isbn"] = hint_isbn
        if "\\" in ident or ident.startswith("/"):
            body["file_path"] = normalize_to_container_path(ident, self.path_prefix)
        else:
            body["item_id"] = ident
        return self._request("/api/enrich/", method="POST", json_body=body, timeout=150)

    def ai_expand_item(
        self,
        identifier: str,
        mode: str = "all",
        apply_immediately: bool = True,
        title: str = "",
        authors: str = "",
        publisher: str = "",
        isbn: str = "",
    ) -> Dict[str, Any]:
        """
        Manual Gemini AI Content Synopsis / Title & Author / All-metadata generator.
        Manual calls automatically bypass `max_daily_cost_usd` while still logging usage to `ai_usage_daily`.
        """
        ident = (identifier or "").strip()
        body: Dict[str, Any] = {
            "mode": (mode or "all").strip().lower(),
            "apply_immediately": bool(apply_immediately),
        }
        if title:
            body["title"] = title
        if authors:
            body["authors"] = authors
        if publisher:
            body["publisher"] = publisher
        if isbn:
            body["isbn"] = isbn
        if "\\" in ident or ident.startswith("/"):
            body["file_path"] = normalize_to_container_path(ident, self.path_prefix)
        elif _looks_like_uuid(ident):
            body["item_id"] = ident
        else:
            body["isbn"] = body.get("isbn") or ident
        endpoint = "/api/ai-title-author/" if body["mode"] == "title_author" else "/api/ai-description/"
        return self._request(endpoint, method="POST", json_body=body, timeout=150)

    # --- Batch AI Expand & Switched Title/Author Batch ---
    def ai_expand_batch(
        self,
        action: str = "start",
        limit: int = 100,
        mark_enriched: bool = True,
        only_missing_desc: bool = True,
        target_scope: str = "all",
    ) -> Dict[str, Any]:
        act = (action or "start").strip().lower()
        api_action = (
            "stop_ai_nomatch"
            if act == "stop"
            else ("ai_nomatch_status" if act == "status" else "batch_ai_nomatch")
        )
        return self._request(
            "/api/enrich/",
            method="POST",
            json_body={
                "action": api_action,
                "sub_action": act,
                "limit": int(limit or 0),
                "mark_enriched": bool(mark_enriched),
                "only_missing_desc": bool(only_missing_desc),
                "target_scope": (target_scope or "all").strip().lower(),
            },
        )

    def fix_switched_batch(
        self,
        action: str = "start",
        dry_run: bool = False,
        limit: int = 0,
        only_likely: bool = False,
    ) -> Dict[str, Any]:
        act = (action or "start").strip().lower()
        api_action = (
            "stop_fix_switched"
            if act == "stop"
            else ("fix_switched_status" if act == "status" else "batch_fix_switched")
        )
        return self._request(
            "/api/enrich/",
            method="POST",
            json_body={
                "action": api_action,
                "sub_action": act,
                "dry_run": bool(dry_run),
                "limit": int(limit or 0),
                "only_likely": bool(only_likely),
            },
        )

    # --- Table of Contents (`catalog_periodical_toc`) ---
    def get_toc(self, item_id: str) -> Dict[str, Any]:
        return self._request(
            "/api/enrich/",
            method="POST",
            json_body={"action": "get_magazine_toc", "item_id": item_id.strip()},
        )

    def extract_toc(self, item_id: str, force_refresh: bool = True) -> Dict[str, Any]:
        return self._request(
            "/api/enrich/",
            method="POST",
            json_body={
                "action": "extract_magazine_toc",
                "item_id": item_id.strip(),
                "force_refresh": bool(force_refresh),
            },
            timeout=150,
        )

    def batch_magazine_toc(
        self,
        action: str = "start",
        limit: int = 100,
        folder: str = "Periodicals",
        series: str = "",
        query: str = "",
        only_missing_toc: bool = True,
        use_batch_api: bool = True,
    ) -> Dict[str, Any]:
        act = (action or "start").strip().lower()
        api_action = (
            "stop_magazine_toc"
            if act == "stop"
            else ("magazine_toc_status" if act == "status" else "batch_magazine_toc")
        )
        return self._request(
            "/api/enrich/",
            method="POST",
            json_body={
                "action": api_action,
                "sub_action": act,
                "limit": int(limit or 0),
                "folder": folder,
                "series": series,
                "q": query,
                "only_missing_toc": bool(only_missing_toc),
                "use_batch_api": bool(use_batch_api),
            },
        )

    # --- Enriched Duplicates & Wishlist Check ---
    def list_duplicates(
        self,
        mode: str = "all",
        file_format: str = "",
        query: str = "",
        exclude_unfinished_bookmarks: bool = True,
        require_all_enriched: bool = False,
        page: int = 1,
        page_size: int = 25,
        refresh: bool = False,
    ) -> Dict[str, Any]:
        mode_map = {"exact_hash": "exact", "same_isbn": "all"}
        norm_mode = mode_map.get(mode, mode)
        return self._request(
            "/api/duplicates/",
            params={
                "mode": norm_mode,
                "format": file_format,
                "q": query,
                "exclude_bm": "1" if exclude_unfinished_bookmarks else "0",
                "all_enr": "1" if require_all_enriched else "0",
                "page": page,
                "page_size": page_size,
                "refresh": "1" if refresh else "0",
            },
        )

    def resolve_duplicate(
        self,
        keep_file_id: str,
        remove_file_ids: List[str],
        allow_unfinished_bookmark: bool = False,
    ) -> Dict[str, Any]:
        return self._request(
            "/api/duplicates/",
            method="POST",
            json_body={
                "action": "resolve_one",
                "keep_file_id": keep_file_id.strip(),
                "remove_file_ids": [x.strip() for x in remove_file_ids if x and x.strip()],
                "allow_unfinished_bookmark": bool(allow_unfinished_bookmark),
            },
        )

    def check_wishlist(self, books: List[Dict[str, Any]]) -> Dict[str, Any]:
        return self._request(
            "/api/wishlist/check/",
            method="POST",
            json_body={"books": books},
        )

    # --- epubmeta Enrichments & Review Workflow ---
    def list_enrichments(
        self,
        status: str = "ALL",
        search: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        res = self._request(
            "/api/status/items/",
            params={
                "status": status.upper(),
                "q": search,
                "limit": limit,
                "offset": offset,
            },
        )
        for item in res.get("items", []):
            item["mapped_path"] = map_container_path(item.get("file_path", ""), self.path_prefix)
        return res

    def approve_enrichment(
        self,
        file_path: str,
        selected_metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        container_path = normalize_to_container_path(file_path, self.path_prefix)
        body: Dict[str, Any] = {"action": "approve", "file_path": container_path}
        if selected_metadata:
            body["selected_metadata"] = selected_metadata
        return self._request("/api/status/items/", method="POST", json_body=body)

    def ignore_enrichment(self, file_path: str) -> Dict[str, Any]:
        container_path = normalize_to_container_path(file_path, self.path_prefix)
        return self._request(
            "/api/status/items/",
            method="POST",
            json_body={"action": "ignore", "file_path": container_path},
        )

    def requeue_enrichment(self, file_path: str) -> Dict[str, Any]:
        container_path = normalize_to_container_path(file_path, self.path_prefix)
        return self._request(
            "/api/status/items/",
            method="POST",
            json_body={"action": "requeue", "file_path": container_path},
        )

    # --- Time-Series History & Logs ---
    def get_history(self, granularity: str = "hour") -> Dict[str, Any]:
        return self._request("/api/status/history/", params={"granularity": granularity})

    def get_logs(
        self,
        source: str = "both",
        lines: int = 60,
        grep: str = "",
    ) -> Dict[str, Any]:
        return self._request(
            "/api/logs/",
            params={"source": source, "lines": lines, "grep": grep},
        )

    # --- AI Usage & Cost Control ---
    def get_ai_usage(self, days: int = 30) -> Dict[str, Any]:
        return self._request("/api/ai-usage/", params={"days": days})

    def update_ai_usage_settings(
        self,
        suspend_mode: Optional[str] = None,
        daily_cap_usd: Optional[float] = None,
        gemini_model: Optional[str] = None,
        bypass_days: Optional[int] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if suspend_mode is not None:
            body["action"] = "set_suspend"
            body["mode"] = suspend_mode
        if daily_cap_usd is not None:
            body["max_daily_cost_usd"] = daily_cap_usd
        if gemini_model is not None:
            body["gemini_model"] = gemini_model
        if bypass_days is not None:
            body["bypass_days"] = bypass_days
        return self._request("/api/ai-usage/", method="POST", json_body=body)


# ==============================================================================
# CLI Output Formatting Helpers
# ==============================================================================

def _print_status(data: Dict[str, Any]) -> None:
    sc = data.get("scanner", {})
    cat = data.get("catalog", {})
    conv = data.get("conversion", {})
    feat = data.get("features", {})
    counts = conv.get("status_counts", {})
    ai_usage = conv.get("ai_usage") or {}

    state_str = "ACTIVE (Scanning)" if sc.get("is_scanning") else ("STANDBY" if sc.get("daemon_active") else "IDLE")
    print("=" * 78)
    print(f" MYLIBRARY PIPELINE & CATALOG STATUS   [{data.get('generated_at', '')}]")
    print("=" * 78)
    print(f" Scanner State   : {state_str}")
    print(f" Activity        : {sc.get('current_activity', '')}")
    print(f" Next Scan       : {sc.get('next_scan_at', 'N/A')} ({sc.get('next_scan_countdown', '—')}) | Interval: {sc.get('scan_interval_hours', 4)}h")
    print(f" Last Log Event  : {sc.get('last_log_update', 'N/A')}")
    print("-" * 78)
    print(" CATALOG & FEATURE METRICS (PostgreSQL BookDB)")
    print(f"   Catalog Items        : {cat.get('total_items', 0):,}")
    print(f"   Physical Files       : {cat.get('total_files', 0):,} (Valid: {cat.get('valid_files', 0):,} | DRM: {cat.get('drm_files', 0):,} | Invalid: {cat.get('invalid_files', 0):,})")
    print(f"   Tracked File States  : {conv.get('tracked_files_count', 0):,} (Discovered on NAS: {conv.get('discovered_files_total', 0):,})")
    print(f"   Remaining to Catalog : {conv.get('remaining_to_catalog', 0):,} {conv.get('catalog_sync_chunk_info', '')}")
    print(f"   Local Metadata Cache : {conv.get('metadata_cache_count', 0):,}")
    print(f"   Rich Metadata Cover  : {cat.get('complete_metadata_pct', 0)}% complete | ISBN: {cat.get('with_isbn', 0):,} | Covers: {cat.get('with_cover', 0):,}")
    if feat:
        print(f"   Table of Contents DB : {feat.get('toc_total_entries', 0):,} entries across {feat.get('toc_total_items', 0):,} items ({feat.get('toc_distinct_authors', 0):,} authors)")
    print("-" * 78)
    print(" EPUBMETA & GEMINI AI ENRICHMENT QUEUE")
    print(f"   Total Processed      : {conv.get('total_processed', 0):,} (Success Rate: {conv.get('success_rate', 0)}%)")
    print(f"     - Enriched (OK)    : {counts.get('SUCCESS', 0):,}")
    print(f"     - Pending AI Batch : {counts.get('PENDING_AI_BATCH', 0):,}")
    print(f"     - Needs Review     : {counts.get('NEEDS_REVIEW', 0):,}")
    print(f"     - No Match / ISBN  : {(counts.get('NO_ISBN', 0) + counts.get('NOT_FOUND', 0)):,}")
    print(f"     - Quarantined      : {counts.get('QUARANTINED', 0):,}")
    print(f"     - Failed / Ignored : {counts.get('FAILED', 0):,} / {counts.get('IGNORED', 0):,}")
    print(f"   Remaining to Enrich  : {conv.get('remaining_to_enrich', 0):,}")
    if ai_usage:
        cap_v = ai_usage.get("max_daily_cost_usd")
        cap_s = f"${float(cap_v):.2f}" if cap_v is not None else "No Cap"
        print(f"   Gemini AI Today      : ${float(ai_usage.get('estimated_cost_usd') or 0.0):.4f} / {cap_s} ({ai_usage.get('requests_count', 0):,} reqs)")
    print("=" * 78)


def _print_unenriched_status(data: Dict[str, Any]) -> None:
    rec = data.get("reconciliation") or {}
    eta = data.get("eta") or {}
    tot = data.get("totals") or {}
    s1 = data.get("step1_unknown_author") or {}
    s2 = data.get("step2_has_year") or {}
    s3 = data.get("step3_no_year") or {}
    wins = eta.get("windows") or {}

    print("=" * 84)
    print(f" UNENRICHED BOOKS WATERFALL & ESTIMATE TO COMPLETION  [{data.get('generated_at', '')}]")
    print("=" * 84)
    print(
        f" BookDB Total Books : {rec.get('total_books', 0):,}  |  Complete/Enriched: {rec.get('verified_complete_books', 0):,} "
        f"({rec.get('verified_complete_pct', 0)}%)"
    )
    print(
        f" Left to Enrich     : {tot.get('total', 0):,}  |  AI Batch Queue: {rec.get('pending_ai_books', 0):,}  |  "
        f"In Review: {rec.get('in_review_books', 0):,}  |  No Match: {rec.get('no_match_books', 0):,}"
    )
    print("-" * 84)
    print(
        f" ESTIMATE TO COMPLETION ({eta.get('default_window', '6h').upper()} PACE: "
        f"{eta.get('active_books_per_hour', 0):,.1f} books/hr | ~{eta.get('active_books_per_day', 0):,}/day)"
    )
    print(f"   • Left to Enrich ETA      : {eta.get('eta_str', '—')}  (Target: {eta.get('finish_at', '—')})")
    print(f"   • Including AI Queue ETA  : {eta.get('with_ai_eta_str', '—')}  (Target: {eta.get('with_ai_finish_at', '—')})")
    for wk in ("1h", "6h", "24h"):
        w = wins.get(wk) or {}
        if w:
            print(
                f"   • [{w.get('label', wk):<15}] {w.get('books_per_hour', 0):>7,.1f} books/hr "
                f"({w.get('books_per_day', 0):>8,}/day) -> ETA {w.get('left_eta_str', '—')} ({w.get('left_finish_short', '—')})"
            )
    print("-" * 84)
    print(" 3-STEP MUTUALLY-EXCLUSIVE WATERFALL")
    print(
        f"   Step 1 (Unknown Author)           : {s1.get('total', 0):>9,} books ({s1.get('pct_of_total', 0):>5.1f}%) | "
        f"Est: {s1.get('eta_str', '—'):<10} | Query: `missing:author`"
    )
    print(
        f"   Step 2 (Known Author + Pub Year)  : {s2.get('total', 0):>9,} books ({s2.get('pct_of_total', 0):>5.1f}%) | "
        f"Est: {s2.get('eta_str', '—'):<10} | Query: `has:author @9999..0000@`"
    )
    print(
        f"   Step 3 (Known Author + No Year)   : {s3.get('total', 0):>9,} books ({s3.get('pct_of_total', 0):>5.1f}%) | "
        f"Est: {s3.get('eta_str', '—'):<10} | Query: `has:author missing:year`"
    )
    print("=" * 84)


def _print_search_results(data: Dict[str, Any]) -> None:
    items = data.get("items", [])
    total = data.get("total", 0)
    offset = data.get("offset", 0)
    print(f"Found {total:,} catalog items (showing {offset + 1}..{offset + len(items)}):")
    print("-" * 90)
    for idx, it in enumerate(items, start=offset + 1):
        isbn_str = f" | ISBN: {it['isbn']}" if it.get("isbn") else (f" | ASIN: {it['asin']}" if it.get("asin") else "")
        pub_str = f" | {it['publisher']}" if it.get("publisher") else ""
        print(f"[{idx}] {it.get('title')} — {it.get('authors')} ({it.get('item_type')}){isbn_str}{pub_str}")
        print(f"    ID: {it.get('id')}")
        for f in it.get("files", []):
            flags = []
            if f.get("has_drm"):
                flags.append("DRM")
            if f.get("is_invalid"):
                flags.append("INVALID")
            flag_str = f" [{'/'.join(flags)}]" if flags else ""
            print(f"    File [{f.get('file_format')} {f.get('file_size_mb')} MB]{flag_str}: {f.get('mapped_path')}")
        print()


def _print_book_detail(data: Dict[str, Any]) -> None:
    it = data.get("item", {})
    print("=" * 84)
    print(f" {it.get('title')}")
    print("=" * 84)
    print(f" ID        : {it.get('id')}")
    print(f" Authors   : {it.get('authors')}")
    print(f" Publisher : {it.get('publisher') or '—'}")
    print(f" Pub Date  : {it.get('pub_date') or '—'}")
    print(f" ISBN/ASIN : {it.get('isbn') or '—'} / {it.get('asin') or '—'}")
    print(f" Type      : {it.get('item_type')} | Has Cover: {it.get('has_cover')}")
    if it.get("description"):
        print("-" * 84)
        print(" Description:")
        print(f"   {it['description'][:1200]}")
    print("-" * 84)
    print(f" Physical Files ({len(it.get('files', []))}):")
    for f in it.get("files", []):
        print(f"   • [{f.get('file_format')}] {f.get('mapped_path')} ({f.get('file_size_mb')} MB)")
        print(f"     Container Path : {f.get('file_path')}")
        print(f"     SHA-256        : {f.get('file_hash')}")
    if it.get("enrichment_records"):
        print("-" * 84)
        print(" epubmeta Enrichment History:")
        for rec in it["enrichment_records"]:
            print(f"   • [{rec.get('status')}] {rec.get('updated_at')} | Confidence: {rec.get('match_confidence')}%")
            print(f"     Before: {rec.get('orig_title') or '—'} by {rec.get('orig_author') or '—'} (ISBN: {rec.get('orig_isbn') or '—'})")
            print(f"     After : {rec.get('title') or '—'} by {rec.get('author') or '—'} (ISBN: {rec.get('isbn') or '—'})")
            if rec.get("error_message"):
                print(f"     Note  : {rec.get('error_message')}")
    print("=" * 84)


def _print_enrichments(data: Dict[str, Any]) -> None:
    items = data.get("items", [])
    total = data.get("total", 0)
    offset = data.get("offset", 0)
    st = data.get("status", "ALL")
    print(f"epubmeta Enrichments [Filter: {st}] — Total: {total:,} (showing {offset + 1}..{offset + len(items)}):")
    print("-" * 95)
    for idx, item in enumerate(items, start=offset + 1):
        conf = f"{item['match_confidence']}%" if item.get("match_confidence") is not None else "—"
        print(f"[{idx}] [{item.get('status')}] (Conf: {conf}) {item.get('file_name')}  [{item.get('updated_at')}]")
        print(f"    Mapped Path    : {item.get('mapped_path')}")
        print(f"    Container Path : {item.get('file_path')}")
        print(f"    BEFORE : Title='{item.get('orig_title') or '—'}' | Author='{item.get('orig_author') or '—'}' | Pub='{item.get('orig_publisher') or '—'}' | ISBN={item.get('orig_isbn') or '—'}")
        print(f"    AFTER  : Title='{item.get('title') or '—'}' | Author='{item.get('author') or '—'}' | Pub='{item.get('publisher') or '—'}' | ISBN={item.get('isbn') or '—'}")
        if item.get("error_message"):
            print(f"    Note   : {item.get('error_message')}")
        print()


def _print_history(data: Dict[str, Any], series: str = "ALL") -> None:
    labels = data.get("labels", [])
    per_period = data.get("per_period", {}).get(series, [])
    cumulative = data.get("cumulative", {}).get(series, [])
    gran = data.get("granularity", "hour")
    if not labels:
        print("No history buckets recorded yet.")
        return

    max_rate = max(per_period) if per_period else 1
    print(f"Enrichment History Over Time (Series: {series}, Granularity: {gran})")
    print("-" * 80)
    print(f"{'Bucket':<18} | {'Rate':>8} | {'Cumulative':>10} | Rate Chart")
    print("-" * 80)
    for lbl, rate, cum in zip(labels, per_period, cumulative):
        bar_len = int((rate / max_rate) * 32) if max_rate > 0 else 0
        bar = "#" * bar_len
        print(f"{lbl:<18} | {rate:>8,} | {cum:>10,} | {bar}")
    print("-" * 80)


# ==============================================================================
# Main CLI Entrypoint
# ==============================================================================

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mylibrary",
        description="CLI for MyLibrary Catalog Search, Waterfall ETA, AI Expansion, TOC DB, Duplicates, and Enrichments.",
    )
    parser.add_argument("--url", default=DEFAULT_BASE_URL, help=f"MyLibrary base URL (default: {DEFAULT_BASE_URL})")
    parser.add_argument("--prefix", default=DEFAULT_PATH_PREFIX, help=f"Local/mapped path prefix for NAS files (default: {DEFAULT_PATH_PREFIX})")
    parser.add_argument("--json", action="store_true", help="Output raw JSON response")

    sub = parser.add_subparsers(dest="command", required=True)

    # 1. status & unenriched-status
    sub.add_parser("status", help="Show live pipeline status, AI batch queue, daily spend, and catalog KPIs")

    p_unr = sub.add_parser("unenriched-status", help="Show 3-step Unenriched Waterfall, 1h/6h/24h velocity, and Estimate to Completion")
    p_unr.add_argument("--refresh", action="store_true", help="Force live DB recomputation instead of cached snapshot")

    # 2. search
    p_search = sub.add_parser("search", help="Search and filter the BookDB catalog and virtual shelves")
    p_search.add_argument("query", nargs="?", default="", help="Search query (supports author:, toc:, cat:, has:author, fletter:, yyyy..zzzz, etc.)")
    p_search.add_argument("--type", dest="item_type", help="Filter by type: BOOK, MAGAZINE, KINDLE, AUDIBLE, AUDIOBOOK")
    p_search.add_argument("--format", dest="file_format", help="Filter by file format: EPUB, PDF, MOBI, AZW3, MP3, M4B")
    p_search.add_argument("--isbn", help="Filter by exact ISBN or ASIN")
    p_search.add_argument("--author", help="Filter by author name")
    p_search.add_argument(
        "--enrich-status",
        dest="enrich_status",
        help="Filter by shelf: enriched, needs_enriching, in_review, no_match, missing_cover, interesting, bad_metadata, removed_protection, tomags",
    )
    p_search.add_argument("--folder", help="Filter by collection/folder (e.g. Periodicals, Packt, Role Playing Games)")
    p_search.add_argument("--sort", help="Sort order: newest, oldest, title, author, updated")
    p_search.add_argument("--limit", type=int, default=20, help="Number of results (default: 20, max: 200)")
    p_search.add_argument("--offset", type=int, default=0, help="Pagination offset (default: 0)")

    # 3. book & update-book
    p_book = sub.add_parser("book", help="Get full details, file locations, and enrichment history for a book")
    p_book.add_argument("identifier", help="Book UUID, ISBN, ASIN, SHA-256 hash, or file path")

    p_upd = sub.add_parser("update-book", help="Update a catalog item's metadata in BookDB")
    p_upd.add_argument("identifier", help="Book UUID, ISBN, or ASIN")
    p_upd.add_argument("--title", help="New title")
    p_upd.add_argument("--authors", help="New author(s)")
    p_upd.add_argument("--publisher", help="New publisher")
    p_upd.add_argument("--isbn", help="New ISBN")
    p_upd.add_argument("--asin", help="New ASIN")
    p_upd.add_argument("--pub-date", dest="pub_date", help="New publication date (YYYY-MM-DD or YYYY, or empty to clear)")
    p_upd.add_argument("--description", help="New description/synopsis")

    # 4. suggest
    p_sug = sub.add_parser("suggest", help="Get fast autocomplete suggestions for a title/author prefix")
    p_sug.add_argument("query", help="Prefix string (at least 2 characters)")

    # 5. enrich & ai-expand & batch-ai-expand
    p_enr_one = sub.add_parser("enrich", help="Run on-demand epubmeta enrichment on a book UUID or file path")
    p_enr_one.add_argument("identifier", help="Book UUID or container/mapped file path")
    p_enr_one.add_argument("--force", action="store_true", help="Force re-evaluation even if already processed")
    p_enr_one.add_argument("--re-enrich", action="store_true", help="Re-enrich an already enriched item")
    p_enr_one.add_argument("--extract-toc", action="store_true", help="Also extract Table of Contents via AI")
    p_enr_one.add_argument("--ai-describe", action="store_true", help="Generate AI synopsis if No Match")
    p_enr_one.add_argument("--hint-title", default="", help="Optional title hint")
    p_enr_one.add_argument("--hint-authors", default="", help="Optional author(s) hint")
    p_enr_one.add_argument("--hint-isbn", default="", help="Optional ISBN hint")

    p_ai = sub.add_parser(
        "ai-expand",
        help="Manual Gemini AI content synopsis / title & author expansion (bypasses automated daily budget cap)",
    )
    p_ai.add_argument("identifier", help="Book UUID, ISBN, or container/mapped file path")
    p_ai.add_argument("--mode", choices=["all", "description", "title_author"], default="all", help="Expansion mode (default: all)")
    p_ai.add_argument("--dry-run", action="store_true", help="Preview extracted metadata/synopsis without saving to BookDB")

    p_bai = sub.add_parser(
        "batch-ai-expand",
        help="Start, poll, or stop Batch AI Expand & Synopsis across In Review / No Match books",
    )
    p_bai.add_argument("--limit", type=int, default=100, help="Max items to process (0 = all, default: 100)")
    p_bai.add_argument("--scope", choices=["all", "in_review", "no_match"], default="all", help="Target shelf scope (default: all)")
    p_bai.add_argument("--status", action="store_true", help="Check current/last batch status without starting a new run")
    p_bai.add_argument("--stop", action="store_true", help="Stop a running Batch AI Expand worker cleanly")
    p_bai.add_argument("--wait", action="store_true", help="Poll and display live progress until batch finishes")

    # 6. toc & batch-toc
    p_toc = sub.add_parser("toc", help="View or AI-extract Table of Contents (`catalog_periodical_toc`) for an item")
    p_toc.add_argument("item_id", help="CatalogItem UUID")
    p_toc.add_argument("--extract", action="store_true", help="Run AI Table of Contents extraction and save to BookDB")
    p_toc.add_argument("--force", action="store_true", help="Force re-extraction even if TOC entries already exist")

    p_btoc = sub.add_parser("batch-toc", help="Start, poll, or stop Batch AI Extract TOCs for periodicals/series")
    p_btoc.add_argument("--limit", type=int, default=100, help="Max issues to extract (0 = all in view, default: 100)")
    p_btoc.add_argument("--folder", default="Periodicals", help="Folder filter (default: Periodicals)")
    p_btoc.add_argument("--series", default="", help="Optional magazine series filter")
    p_btoc.add_argument("--search", "-q", default="", help="Optional search query filter")
    p_btoc.add_argument("--status", action="store_true", help="Check current/last TOC batch status")
    p_btoc.add_argument("--stop", action="store_true", help="Stop running TOC batch")
    p_btoc.add_argument("--wait", action="store_true", help="Poll live progress until batch finishes")

    # 7. duplicates & wishlist-check
    p_dup = sub.add_parser("duplicates", help="List or resolve Enriched Duplicate book groups")
    p_dup.add_argument("--mode", default="all", choices=["all", "exact", "suffix", "dir_fit", "bookmarked", "exact_hash", "same_isbn"], help="Duplicate grouping mode (all, exact, suffix, dir_fit, bookmarked)")
    p_dup.add_argument("--format", dest="file_format", default="", help="Filter by format (EPUB, PDF, MOBI, AZW3)")
    p_dup.add_argument("--search", "-q", default="", help="Search duplicate title/author/ISBN")
    p_dup.add_argument("--page", type=int, default=1, help="Page number (default: 1)")
    p_dup.add_argument("--refresh", action="store_true", help="Force duplicate scan refresh")
    p_dup.add_argument("--resolve-keep", default="", help="FileLocation UUID to keep when resolving a duplicate group")
    p_dup.add_argument("--resolve-remove", default="", help="Comma-separated FileLocation UUID(s) to move to /books_bad/duplicates/")

    p_wl = sub.add_parser("wishlist-check", help="Check whether a book already exists in MyLibrary")
    p_wl.add_argument("--title", default="", help="Book title")
    p_wl.add_argument("--author", default="", help="Book author")
    p_wl.add_argument("--isbn", default="", help="ISBN-13 or ISBN-10")
    p_wl.add_argument("--asin", default="", help="Amazon ASIN")
    p_wl.add_argument("--year", default="", help="Publication year")

    # 8. enrichments, approve, ignore, requeue
    p_enr = sub.add_parser("enrichments", help="List and search epubmeta conversion/enrichment items")
    p_enr.add_argument(
        "--status",
        default="NEEDS_REVIEW",
        choices=["ALL", "SUCCESS", "NEEDS_REVIEW", "PENDING_AI_BATCH", "NO_ISBN", "NOT_FOUND", "QUARANTINED", "FAILED", "IGNORED"],
        help="Status filter (default: NEEDS_REVIEW)",
    )
    p_enr.add_argument("--search", "-q", default="", help="Search filename, title, author, ISBN, or error note")
    p_enr.add_argument("--limit", type=int, default=25, help="Max items to return (default: 25)")
    p_enr.add_argument("--offset", type=int, default=0, help="Pagination offset (default: 0)")

    p_app = sub.add_parser(
        "approve",
        help="Approve a NEEDS_REVIEW or NO_ISBN enrichment item (supports full approval or mix-and-match field overrides)",
    )
    p_app.add_argument("file_path", help="Container path (/books/...) or mapped path (U:\\Media\\books\\...)")
    p_app.add_argument("--title", help="Override title to save")
    p_app.add_argument("--author", help="Override author to save")
    p_app.add_argument("--publisher", help="Override publisher to save")
    p_app.add_argument("--isbn", help="Override ISBN to save")
    p_app.add_argument("--description", help="Override description to save")
    p_app.add_argument("--cover", help="Override cover URL/data URI to save")

    p_ign = sub.add_parser("ignore", help="Keep original metadata and mark item as IGNORED")
    p_ign.add_argument("file_path", help="Container path (/books/...) or mapped path (U:\\Media\\books\\...)")

    p_req = sub.add_parser("requeue", help="Re-queue a file in BookDB processed_files for the next epubmeta scan cycle")
    p_req.add_argument("file_path", help="Container path (/books/...) or mapped path (U:\\Media\\books\\...)")

    # 9. history, logs, fix-switched, help
    p_hist = sub.add_parser("history", help="View hourly or daily enrichment history over time")
    p_hist.add_argument("--granularity", choices=["hour", "day"], default="hour", help="Time bucket granularity")
    p_hist.add_argument(
        "--series",
        choices=["ALL", "SUCCESS", "NEEDS_REVIEW", "NO_ISBN", "QUARANTINED", "FAILED", "IGNORED", "CACHE"],
        default="ALL",
        help="Metric series to chart",
    )

    p_logs = sub.add_parser("logs", help="Tail live scanner.log and epubmeta.log")
    p_logs.add_argument("--source", choices=["scanner", "epubmeta", "both"], default="both", help="Log source")
    p_logs.add_argument("--lines", type=int, default=50, help="Number of lines to tail (default: 50)")
    p_logs.add_argument("--grep", default="", help="Optional case-insensitive filter keyword")

    p_sw = sub.add_parser(
        "fix-switched",
        help="Batch check No Match items for switched Title/Author and enrich/fix verified matches",
    )
    p_sw.add_argument("--dry-run", action="store_true", help="Only check & report matches without modifying files/DB")
    p_sw.add_argument("--limit", type=int, default=0, help="Optional max candidates to check (0 = all)")
    p_sw.add_argument("--only-likely", action="store_true", help="Only check high-probability switched candidates")
    p_sw.add_argument("--status", action="store_true", help="Check current/last batch status without starting a new run")
    p_sw.add_argument("--stop", action="store_true", help="Request a running batch to stop cleanly")
    p_sw.add_argument("--wait", action="store_true", help="Poll and display live progress until batch finishes")

    p_ai_use = sub.add_parser("ai-usage", help="Inspect Gemini AI usage/costs and configure suspend mode, daily budget cap, or model")
    p_ai_use.add_argument("--days", type=int, default=30, help="Lookback window in days (default: 30)")
    p_ai_use.add_argument("--suspend", choices=["all", "auto", "none"], default=None, help="Set AI suspend mode: all, auto (Auto-Only), or none (Resume)")
    p_ai_use.add_argument("--daily-cap", type=float, default=None, help="Set max daily automated Gemini budget in USD")
    p_ai_use.add_argument("--model", default=None, help="Set active Gemini model (e.g. gemini-3.5-flash-lite, gemini-3.5-flash)")

    sub.add_parser("help", help="Show complete CLI, REST API, and MCP Server guide with examples")

    return parser


def _print_detailed_help() -> None:
    print(
        """================================================================================
 MYLIBRARY CLI, REST API & MCP SERVER — COMPLETE QUICK REFERENCE
================================================================================

1. GLOBAL OPTIONS & ENVIRONMENT VARIABLES
   --url <URL>         Base URL (default: $MYLIBRARY_URL or http://192.168.1.43:8080/mylibrary)
   --prefix <PATH>     Local NAS path prefix (default: $MYLIBRARY_PATH_PREFIX or U:\\Media)
   --json              Output raw JSON on any command for scripting

2. CLI COMMAND EXAMPLES
   • Pipeline Status, Unenriched Waterfall & Live Estimate to Completion:
     python mylibrary_cli.py status
     python mylibrary_cli.py unenriched-status
     python mylibrary_cli.py unenriched-status --refresh

   • Search the 1.33M+ BookDB Catalog & Virtual Shelves:
     python mylibrary_cli.py search "Dune" --type BOOK --format EPUB --limit 10
     python mylibrary_cli.py search "has:author @9999..0000@" --enrich-status needs_enriching
     python mylibrary_cli.py search "" --enrich-status in_review
     python mylibrary_cli.py search "toc:Willis" --type MAGAZINE

   • On-Demand Enrichment & Manual Gemini AI Expansion (bypasses daily automated cap):
     python mylibrary_cli.py enrich <UUID_or_path> --extract-toc
     python mylibrary_cli.py ai-expand <UUID_or_path> --mode all
     python mylibrary_cli.py batch-ai-expand --limit 100 --scope all --wait
     python mylibrary_cli.py fix-switched --wait

   • Table of Contents (`catalog_periodical_toc`), Duplicates & Wishlist Check:
     python mylibrary_cli.py toc <UUID> --extract
     python mylibrary_cli.py batch-toc --folder Periodicals --series "Asimov's" --limit 50 --wait
     python mylibrary_cli.py duplicates --format EPUB
     python mylibrary_cli.py wishlist-check --title "Project Hail Mary" --author "Andy Weir"

   • Inspect / Edit Books & Review Enrichments:
     python mylibrary_cli.py book <UUID_ISBN_SHA256_or_path>
     python mylibrary_cli.py update-book <UUID_or_ISBN> --title "..." --authors "..."
     python mylibrary_cli.py enrichments --status NEEDS_REVIEW --limit 20
     python mylibrary_cli.py approve "U:\\Media\\books\\...\\Book.epub" --title "Custom Title"
     python mylibrary_cli.py ignore "/books/.../Book.epub"
     python mylibrary_cli.py requeue "/books/.../Book.epub"
     python mylibrary_cli.py history --granularity hour --series SUCCESS
     python mylibrary_cli.py logs --source both --lines 50 --grep "SUCCESS"

3. REST API, OPDS 1.2 & CALIBRE CONTENT SERVER ENDPOINTS
   GET          /mylibrary/opds/?v=2                   OPDS 1.2 Root Catalog (Moon+ Reader / KOReader)
   GET          /mylibrary/api/status/                 Live pipeline, AI spend, TOC DB & queue metrics
   GET          /mylibrary/api/unenriched-status/      3-step Unenriched Waterfall + 1h/6h/24h Velocity & ETA
   GET          /mylibrary/api/catalog/                Search & filter (?q=&type=&format=&enrich_status=&folder=&sort=)
   GET|PATCH    /mylibrary/api/catalog/<identifier>/   Book detail, physical files, enrichment history & update
   POST         /mylibrary/api/enrich/                 On-demand enrich, TOC extract & Batch AI / Switched / TOC jobs
   POST         /mylibrary/api/ai-description/         Manual AI Content Synopsis & Metadata (bypasses daily auto cap)
   POST         /mylibrary/api/ai-title-author/        Manual AI Title & Author extraction from cover/front-matter
   GET|POST     /mylibrary/api/duplicates/             Enriched Duplicates Manager scan & safe resolution API
   POST         /mylibrary/api/wishlist/check/         Batch/single book ownership check (Wishlists & Book Sites)
   GET|POST     /mylibrary/api/status/items/           Enrichment explorer + approve / ignore / requeue actions
   GET          /mylibrary/api/status/history/         Hourly/daily time-series (?granularity=hour|day)
   GET          /mylibrary/api/logs/                   Tail scanner.log & epubmeta.log (?source=both&lines=60)
   GET|POST     /mylibrary/api/cover-search/           Multi-source full-color web cover search & apply
   POST         /mylibrary/api/cover-generate/         AI custom cover generator & revert to original cover
   GET          /mylibrary/api/book-preview/           Inside-book page/cover preview & ISBN detection
   GET|POST     /mylibrary/api/audiobook/              Audiobook chapter metadata, streaming & bookmark sync

4. MODEL CONTEXT PROTOCOL (MCP) SERVER (`mylibrary_mcp.py` — 19 Tools & 3 Resources)
   Add to `mcp_config.json` / `claude_desktop_config.json`:
   {
     "mcpServers": {
       "mylibrary": {
         "command": "python",
         "args": ["c:\\\\Users\\\\jpbr230\\\\Repo_Pers\\\\notgithub\\\\MyLibrary\\\\mylibrary_mcp.py"],
         "env": {
           "MYLIBRARY_URL": "http://192.168.1.43:8080/mylibrary",
           "MYLIBRARY_PATH_PREFIX": "U:\\\\Media"
         }
       }
     }
   }
================================================================================"""
    )


def main(argv: Optional[List[str]] = None) -> int:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    client = MyLibraryClient(base_url=args.url, path_prefix=args.prefix)

    try:
        if args.command == "help":
            _print_detailed_help()
            return 0

        if args.command == "status":
            res = client.get_status()
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                _print_status(res)

        elif args.command == "unenriched-status":
            res = client.get_unenriched_status(refresh=args.refresh)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                _print_unenriched_status(res)

        elif args.command == "search":
            res = client.search_catalog(
                query=args.query,
                item_type=args.item_type,
                file_format=args.file_format,
                isbn=args.isbn,
                author=args.author,
                enrich_status=args.enrich_status,
                folder=args.folder,
                sort=args.sort,
                limit=args.limit,
                offset=args.offset,
            )
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                _print_search_results(res)

        elif args.command == "book":
            res = client.get_book(args.identifier)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                _print_book_detail(res)

        elif args.command == "update-book":
            updates = {}
            for k in ("title", "authors", "publisher", "isbn", "asin", "pub_date", "description"):
                val = getattr(args, k, None)
                if val is not None:
                    updates[k] = val
            res = client.update_book(args.identifier, updates)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"Updated book {res['item']['id']} fields: {', '.join(res.get('updated_fields', []))}")

        elif args.command == "suggest":
            res = client.suggest(args.query)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                for s in res:
                    print(f"• {s.get('title')} — {s.get('authors')} ({s.get('type')})")

        elif args.command == "enrich":
            res = client.enrich_item(
                args.identifier,
                force=args.force,
                re_enrich=args.re_enrich,
                extract_toc_ai=args.extract_toc,
                ai_describe_no_match=args.ai_describe,
                hint_title=args.hint_title,
                hint_authors=args.hint_authors,
                hint_isbn=args.hint_isbn,
            )
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"Enrich [{res.get('status') or ('OK' if res.get('ok') else 'ERR')}]: {res.get('title') or args.identifier} — {res.get('authors') or ''}")
                if res.get("message") or res.get("error"):
                    print(f"  Note: {res.get('message') or res.get('error')}")

        elif args.command == "ai-expand":
            res = client.ai_expand_item(
                args.identifier,
                mode=args.mode,
                apply_immediately=(not args.dry_run),
            )
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"AI Expand [{'DRY RUN' if args.dry_run else 'SAVED'}] (gemini_used={res.get('gemini_used')}):")
                print(f"  Title       : {res.get('suggested_title') or res.get('title') or '—'}")
                print(f"  Authors     : {res.get('suggested_authors') or res.get('authors') or '—'}")
                print(f"  ISBN        : {res.get('suggested_isbn') or res.get('isbn') or '—'}")
                print(f"  Description : {res.get('description') or '—'}")

        elif args.command == "batch-ai-expand":
            sub_act = "stop" if args.stop else ("status" if args.status else "start")
            res = client.ai_expand_batch(action=sub_act, limit=args.limit, target_scope=args.scope)
            if args.wait and not args.status and not args.stop:
                while res.get("running"):
                    if not args.json:
                        print(
                            f"\r[Batch AI Expand] Checked {res.get('checked', 0)}/{res.get('candidates_total', 0)} | "
                            f"Expanded: {res.get('expanded_count', 0)} | Skipped: {res.get('skipped_count', 0)} | "
                            f"{str(res.get('current_item') or '')[:48]:<48}",
                            end="",
                            flush=True,
                        )
                    time.sleep(2.0)
                    res = client.ai_expand_batch(action="status")
                if not args.json:
                    print()
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                st_lbl = (
                    "RUNNING"
                    if res.get("running")
                    else ("PAUSED (QUOTA)" if res.get("quota_paused") else ("FINISHED" if res.get("finished") else "IDLE"))
                )
                print(f"Batch AI Expand & Synopsis — State: {st_lbl}")
                print(
                    f"  Processed : {res.get('checked', 0):,} / {res.get('candidates_total', 0):,} | "
                    f"Expanded: {res.get('expanded_count', 0):,} | Skipped: {res.get('skipped_count', 0):,}"
                )
                print(
                    f"  Upgrades  : New ISBNs: {res.get('isbn_found_count', 0):,} | "
                    f"Catalog Matches: {res.get('catalog_upgraded_count', 0):,} | Covers: {res.get('cover_upgraded_count', 0):,}"
                )
                if res.get("quota_message"):
                    print(f"  Quota     : {res.get('quota_message')}")
                if res.get("current_item"):
                    print(f"  Status    : {res.get('current_item')}")

        elif args.command == "toc":
            res = client.extract_toc(args.item_id, force_refresh=args.force) if args.extract else client.get_toc(args.item_id)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                entries = res.get("toc_entries") or []
                print(f"Table of Contents ({len(entries)} entries) for {args.item_id}:")
                for idx, e in enumerate(entries, 1):
                    pg_v = e.get("page") or e.get("page_label")
                    tit_v = e.get("title") or e.get("entry_title")
                    pg = f" (p. {pg_v})" if pg_v else ""
                    au = f" — {e['authors']}" if e.get("authors") else ""
                    sec = f"[{e['section']}] " if e.get("section") else ""
                    print(f"  {idx:>2}. {sec}{tit_v}{au}{pg}")

        elif args.command == "batch-toc":
            sub_act = "stop" if args.stop else ("status" if args.status else "start")
            res = client.batch_magazine_toc(
                action=sub_act,
                limit=args.limit,
                folder=args.folder,
                series=args.series,
                query=args.search,
            )
            if args.wait and not args.status and not args.stop:
                while res.get("running"):
                    if not args.json:
                        print(
                            f"\r[Batch TOC] Checked {res.get('checked', 0)}/{res.get('candidates_total', 0)} | "
                            f"Extracted: {res.get('extracted_count', 0)} | {str(res.get('current_item') or '')[:50]:<50}",
                            end="",
                            flush=True,
                        )
                    time.sleep(2.0)
                    res = client.batch_magazine_toc(action="status")
                if not args.json:
                    print()
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"Batch Magazine/Proceedings TOC — Running: {res.get('running')} | Checked: {res.get('checked', 0)}/{res.get('candidates_total', 0)} | Extracted: {res.get('extracted_count', 0)}")
                if res.get("current_item"):
                    print(f"  Status: {res.get('current_item')}")

        elif args.command == "duplicates":
            if args.resolve_keep and args.resolve_remove:
                rem_list = [x.strip() for x in args.resolve_remove.split(",") if x.strip()]
                res = client.resolve_duplicate(args.resolve_keep, rem_list)
                if args.json:
                    print(json.dumps(res, indent=2))
                else:
                    print(f"Resolved duplicate group (ok={res.get('ok')}): removed {res.get('removed_count', 0)} file(s)")
            else:
                res = client.list_duplicates(
                    mode=args.mode,
                    file_format=args.file_format,
                    query=args.search,
                    page=args.page,
                    refresh=args.refresh,
                )
                if args.json:
                    print(json.dumps(res, indent=2))
                else:
                    summ = res.get("summary") or {}
                    groups = res.get("groups") or []
                    print(f"Enriched Duplicates — Groups: {summ.get('total_groups', len(groups)):,} | Redundant Files: {summ.get('redundant_files', 0):,} ({summ.get('reclaimable_mb', 0)} MB)")
                    for g in groups[:20]:
                        print(f"  • {g.get('title')} — {g.get('authors')} [{g.get('file_format')}] ({len(g.get('files') or [])} copies)")

        elif args.command == "wishlist-check":
            res = client.check_wishlist([{
                "title": args.title,
                "author": args.author,
                "isbn": args.isbn,
                "asin": args.asin,
                "pub_year": args.year,
                "year": args.year,
            }])
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                r0 = (res.get("results") or [{}])[0]
                owned = r0.get("in_library") or r0.get("owned") or bool(r0.get("owned_sources"))
                print(f"{'IN MYLIBRARY' if owned else 'NOT IN MYLIBRARY'}: {args.title or args.isbn or args.asin}")
                matches = r0.get("matches") or []
                if matches:
                    m0 = matches[0]
                    print(f"  Matched: {m0.get('title')} — {m0.get('authors')} (ID: {m0.get('id')})")
                elif r0.get("matched_title"):
                    print(f"  Matched: {r0.get('matched_title')} — {r0.get('matched_authors')} (ID: {r0.get('item_id')})")
                if r0.get("owned_sources"):
                    print(f"  Owned Sources: {', '.join(r0.get('owned_sources') or [])}")

        elif args.command == "enrichments":
            res = client.list_enrichments(
                status=args.status,
                search=args.search,
                limit=args.limit,
                offset=args.offset,
            )
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                _print_enrichments(res)

        elif args.command == "approve":
            sel = {}
            for k in ("title", "author", "publisher", "isbn", "description", "cover"):
                val = getattr(args, k, None)
                if val is not None:
                    sel[k] = val
            res = client.approve_enrichment(args.file_path, selected_metadata=sel if sel else None)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                st_out = res.get("action") or res.get("status")
                au_out = res.get("authors") or res.get("author")
                print(f"Approved: {res.get('file_path')} -> action={st_out} (title='{res.get('title')}', authors='{au_out}', isbn='{res.get('isbn')}')")

        elif args.command == "ignore":
            res = client.ignore_enrichment(args.file_path)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"Marked IGNORED (keeping original): {res.get('file_path')}")

        elif args.command == "requeue":
            res = client.requeue_enrichment(args.file_path)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"Re-queued for next scan cycle: {res.get('file_path')}")

        elif args.command == "history":
            res = client.get_history(granularity=args.granularity)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                _print_history(res, series=args.series)

        elif args.command == "ai-usage":
            if any(x is not None for x in (args.suspend, args.daily_cap, args.model)):
                res = client.update_ai_usage_settings(
                    suspend_mode=args.suspend,
                    daily_cap_usd=args.daily_cap,
                    gemini_model=args.model,
                )
            else:
                res = client.get_ai_usage(days=args.days)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                cfg = res.get("config") or {}
                susp = res.get("suspend_state") or {}
                totals = res.get("totals") or {}
                print("=" * 72)
                print(f" GEMINI AI USAGE & CONTROLS (Model: {cfg.get('gemini_model', '—')} | Cap: ${cfg.get('max_daily_cost_usd', 0):.2f}/day)")
                print("=" * 72)
                print(f" Suspend Mode : {susp.get('mode', 'none')} | Active Requests: {totals.get('calls', 0):,} | Est. Cost: ${totals.get('cost_usd', 0):.4f}")
                print("=" * 72)

        elif args.command == "logs":
            res = client.get_logs(source=args.source, lines=args.lines, grep=args.grep)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                if "scanner_log" in res:
                    print("=== scanner.log ===")
                    for ln in res["scanner_log"]:
                        print(ln)
                if "epubmeta_log" in res:
                    if "scanner_log" in res:
                        print()
                    print("=== epubmeta.log ===")
                    for ln in res["epubmeta_log"]:
                        print(ln)

        elif args.command == "fix-switched":
            sub_act = "stop" if args.stop else ("status" if args.status else "start")
            res = client.fix_switched_batch(
                action=sub_act,
                dry_run=args.dry_run,
                limit=args.limit,
                only_likely=args.only_likely,
            )
            if args.wait and not args.status and not args.stop:
                while res.get("running"):
                    checked = res.get("checked", 0)
                    tot = res.get("candidates_total", 0)
                    fixed = res.get("matched_count" if res.get("dry_run") else "fixed_count", 0)
                    cur_it = res.get("current_item", "")
                    if not args.json:
                        print(
                            f"\r[Switched Batch] Checked {checked}/{tot} | Fixed/Matched: {fixed} | {cur_it[:55]:<55}",
                            end="",
                            flush=True,
                        )
                    time.sleep(2.0)
                    res = client.fix_switched_batch(action="status")
                if not args.json:
                    print()
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                mode_lbl = "DRY RUN" if res.get("dry_run") else "LIVE"
                state_lbl = "RUNNING" if res.get("running") else ("FINISHED" if res.get("finished") else "IDLE")
                print(f"Switched Title/Author Batch [{mode_lbl}] — State: {state_lbl}")
                print(f"  Candidates : {res.get('checked', 0):,} / {res.get('candidates_total', 0):,} checked ({res.get('likely_switched_total', 0):,} high-probability)")
                print(f"  Matched    : {res.get('matched_count', 0):,} | Fixed: {res.get('fixed_count', 0):,}")
                if res.get("current_item"):
                    print(f"  Note       : {res.get('current_item')}")
                for fx in (res.get("recent_fixes") or [])[:15]:
                    print(
                        f"  ✓ '{fx.get('orig_title')}' by '{fx.get('orig_authors')}'  ==>  "
                        f"'{fx.get('new_title')}' by {fx.get('new_authors')} ({fx.get('confidence', 0)}%)"
                    )

        return 0
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
