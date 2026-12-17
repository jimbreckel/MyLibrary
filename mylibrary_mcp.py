#!/usr/bin/env python3
"""
MyLibrary Model Context Protocol (MCP) Server (`mylibrary_mcp.py`)
==================================================================
Exposes all MyLibrary Catalog, Unenriched Waterfall + ETA, AI Expansion, TOC DB,
Duplicates, Wishlist Check, Pipeline Status, and epubmeta Enrichment functions
as 19 MCP Tools and 3 Resources for AI agents (Antigravity, Claude Desktop, Cursor, etc.).

Works zero-dependency over stdio using built-in JSON-RPC 2.0 MCP protocol.

MCP Configuration Example (`mcp_config.json` / `claude_desktop_config.json`):
{
  "mcpServers": {
    "mylibrary": {
      "command": "python",
      "args": ["c:\\Users\\jpbr230\\Repo_Pers\\notgithub\\MyLibrary\\mylibrary_mcp.py"],
      "env": {
        "MYLIBRARY_URL": "http://192.168.1.43:8080/mylibrary",
        "MYLIBRARY_PATH_PREFIX": "U:\\\\Media"
      }
    }
  }
}
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional

from mylibrary_cli import DEFAULT_BASE_URL, DEFAULT_PATH_PREFIX, MyLibraryClient

SERVER_NAME = "mylibrary-mcp"
SERVER_VERSION = "1.2.0"

client = MyLibraryClient(
    base_url=os.environ.get("MYLIBRARY_URL", DEFAULT_BASE_URL),
    path_prefix=os.environ.get("MYLIBRARY_PATH_PREFIX", DEFAULT_PATH_PREFIX),
)


# ==============================================================================
# Tool Definitions & Execution Dispatcher (19 Tools)
# ==============================================================================

TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "mylibrary_get_status",
        "description": (
            "Get live MyLibrary pipeline status, scanner state (Active/Standby/Idle), "
            "next scheduled scan countdown, Gemini AI Batch Queue (`PENDING_AI_BATCH`), daily AI spend vs cap, "
            "Table of Contents (`catalog_periodical_toc`) stats, remaining queues, and BookDB KPIs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "mylibrary_get_unenriched_waterfall",
        "description": (
            "Get the 1:1 reconciled Unenriched Books Waterfall breakdown (`Step 1: Unknown Author`, "
            "`Step 2: Known Author + Year`, `Step 3: Known Author + No Year by 1st Filename Character`), "
            "live Net Book Velocity (`1h Live`, `6h Sustained`, `24h Rolling Avg`), and Estimate to Completion (ETA)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "refresh": {
                    "type": "boolean",
                    "default": False,
                    "description": "Force live DB recomputation instead of cached snapshot",
                },
            },
        },
    },
    {
        "name": "mylibrary_search_catalog",
        "description": (
            "Search and filter the 1.33M+ item MyLibrary BookDB catalog and virtual shelves by keyword query "
            "(title, author, ISBN, description, toc:, cat:, tag:, fletter:, tletter:, missing:desc, has:desc, has:author, missing:author, missing:year, "
            "directional year ranges like 1990..2000 [ascending] or 2000..1990 [descending], @yyyy@, is:enriched), "
            "item type, file format, virtual shelf (`enrich_status`), folder, or sort order."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query and structured operators"},
                "item_type": {
                    "type": "string",
                    "description": "Optional item type filter: BOOK, MAGAZINE, KINDLE, AUDIBLE, AUDIOBOOK",
                },
                "file_format": {
                    "type": "string",
                    "description": "Optional file format filter: EPUB, PDF, MOBI, AZW3, MP3, M4B",
                },
                "isbn": {"type": "string", "description": "Optional exact ISBN or ASIN filter"},
                "author": {"type": "string", "description": "Optional author substring filter"},
                "enrich_status": {
                    "type": "string",
                    "description": (
                        "Optional virtual shelf filter: enriched, needs_enriching, in_review, no_match, "
                        "missing_cover, interesting, bad_metadata, removed_protection, tomags"
                    ),
                },
                "folder": {"type": "string", "description": "Optional folder/collection filter (e.g. Periodicals, Packt)"},
                "sort": {"type": "string", "description": "Optional sort order: newest, oldest, title, author, updated"},
                "limit": {"type": "integer", "description": "Max items to return (default 20, max 200)", "default": 20},
                "offset": {"type": "integer", "description": "Pagination offset (default 0)", "default": 0},
            },
        },
    },
    {
        "name": "mylibrary_get_book",
        "description": (
            "Retrieve full details for a single book in MyLibrary by UUID, ISBN, ASIN, SHA-256 hash, "
            "or file path, including synopsis, all physical file locations, and epubmeta enrichment history."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "identifier": {
                    "type": "string",
                    "description": "Book UUID, ISBN, ASIN, SHA-256 file hash, or file path",
                },
            },
            "required": ["identifier"],
        },
    },
    {
        "name": "mylibrary_update_book",
        "description": "Update a book's metadata fields (title, authors, publisher, isbn, asin, pub_date, description) in BookDB.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "identifier": {"type": "string", "description": "Book UUID, ISBN, or ASIN"},
                "title": {"type": "string", "description": "Updated title"},
                "authors": {"type": "string", "description": "Updated author(s)"},
                "publisher": {"type": "string", "description": "Updated publisher"},
                "isbn": {"type": "string", "description": "Updated ISBN"},
                "asin": {"type": "string", "description": "Updated ASIN"},
                "pub_date": {"type": "string", "description": "Updated publication date (YYYY-MM-DD or YYYY, or empty string to clear)"},
                "description": {"type": "string", "description": "Updated description/synopsis"},
            },
            "required": ["identifier"],
        },
    },
    {
        "name": "mylibrary_suggest",
        "description": "Get fast autocomplete title/author suggestions for a search prefix.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search prefix (at least 2 characters)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "mylibrary_enrich_book",
        "description": (
            "Run on-demand `epubmeta` enrichment on a single book or file by UUID or path, "
            "with optional title/author/ISBN hints and AI Table of Contents or synopsis extraction."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "identifier": {"type": "string", "description": "CatalogItem UUID or container/mapped file path"},
                "force": {"type": "boolean", "default": False, "description": "Force re-evaluation"},
                "re_enrich": {"type": "boolean", "default": False, "description": "Re-enrich an already enriched book"},
                "extract_toc_ai": {"type": "boolean", "default": False, "description": "Extract Table of Contents via AI"},
                "ai_describe_no_match": {"type": "boolean", "default": False, "description": "Generate AI synopsis on No Match"},
                "hint_title": {"type": "string", "description": "Optional title hint"},
                "hint_authors": {"type": "string", "description": "Optional author(s) hint"},
                "hint_isbn": {"type": "string", "description": "Optional ISBN hint"},
            },
            "required": ["identifier"],
        },
    },
    {
        "name": "mylibrary_ai_expand_book",
        "description": (
            "Run manual Gemini AI content-based expansion (`mode`: `all`, `description`, or `title_author`) "
            "on a book/document from its front-matter text and rendered cover/page images. "
            "Bypasses the automated daily cost cap while still recording token/USD usage."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "identifier": {"type": "string", "description": "Book UUID, ISBN, or container/mapped file path"},
                "mode": {
                    "type": "string",
                    "enum": ["all", "description", "title_author"],
                    "default": "all",
                    "description": "Fields to extract/expand (`all`, `description`, or `title_author`)",
                },
                "apply_immediately": {
                    "type": "boolean",
                    "default": True,
                    "description": "Save extracted metadata/synopsis directly to BookDB (`false` for dry-run preview)",
                },
            },
            "required": ["identifier"],
        },
    },
    {
        "name": "mylibrary_batch_ai_expand",
        "description": (
            "Start, poll status, or stop the background `Batch AI Expand & Synopsis` worker across "
            "`In Review` (`NEEDS_REVIEW`) and/or `No Match` (`NO_ISBN`, `NOT_FOUND`, `FAILED`) books."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "status", "stop"],
                    "default": "status",
                    "description": "Batch action (`start`, `status`, or `stop`)",
                },
                "limit": {"type": "integer", "default": 100, "description": "Max items to process (0 = all)"},
                "target_scope": {
                    "type": "string",
                    "enum": ["all", "in_review", "no_match"],
                    "default": "all",
                    "description": "Target shelf scope",
                },
                "mark_enriched": {"type": "boolean", "default": True},
                "only_missing_desc": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "mylibrary_batch_fix_switched",
        "description": (
            "Start, poll status, or stop the background `Switched Title/Author` batch checker & fixer "
            "for No Match / In Review items."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "status", "stop"],
                    "default": "status",
                },
                "dry_run": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 0},
                "only_likely": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "mylibrary_manage_toc",
        "description": (
            "Read (`get`), AI-extract (`extract`), or run/poll/stop batch extraction (`batch_start`, `batch_status`, `batch_stop`) "
            "for Table of Contents (`catalog_periodical_toc`) across magazines, conference proceedings, and books."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get", "extract", "batch_start", "batch_status", "batch_stop"],
                    "default": "get",
                },
                "item_id": {"type": "string", "description": "CatalogItem UUID (required for `get` and `extract`)"},
                "force_refresh": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 100, "description": "Batch limit (for `batch_start`)"},
                "folder": {"type": "string", "default": "Periodicals"},
                "series": {"type": "string", "default": ""},
                "query": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "mylibrary_list_duplicates",
        "description": "List Enriched Duplicate book groups from `/api/duplicates/` with best-copy scoring and Moon+ bookmark protection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["all", "exact", "suffix", "dir_fit", "bookmarked"], "default": "all"},
                "file_format": {"type": "string", "description": "Optional format filter (EPUB, PDF, MOBI, AZW3)"},
                "query": {"type": "string", "description": "Optional title/author/ISBN search filter"},
                "page": {"type": "integer", "default": 1},
                "page_size": {"type": "integer", "default": 25},
                "refresh": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "mylibrary_resolve_duplicate",
        "description": "Safely keep the best file in a duplicate group and move redundant file(s) to `/books_bad/duplicates/`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keep_file_id": {"type": "string", "description": "FileLocation UUID of the copy to keep"},
                "remove_file_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of redundant FileLocation UUIDs to move to /books_bad/duplicates/",
                },
                "allow_unfinished_bookmark": {"type": "boolean", "default": False},
            },
            "required": ["keep_file_id", "remove_file_ids"],
        },
    },
    {
        "name": "mylibrary_check_wishlist",
        "description": (
            "Check whether one or more books (by title, author, ISBN, ASIN, and optional year) "
            "already exist in MyLibrary (`POST /api/wishlist/check/`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "books": {
                    "type": "array",
                    "description": "List of book dicts `{title, author, isbn, asin, year}` to verify against MyLibrary",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "author": {"type": "string"},
                            "isbn": {"type": "string"},
                            "asin": {"type": "string"},
                            "year": {"type": "string"},
                        },
                    },
                },
            },
            "required": ["books"],
        },
    },
    {
        "name": "mylibrary_list_enrichments",
        "description": (
            "List and search epubmeta conversion/enrichment records from BookDB `processed_files` "
            "with Before vs. After metadata comparison. "
            "Filter by status: NEEDS_REVIEW, QUARANTINED, NO_ISBN, NOT_FOUND, SUCCESS, FAILED, IGNORED, or ALL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["ALL", "SUCCESS", "NEEDS_REVIEW", "PENDING_AI_BATCH", "NO_ISBN", "NOT_FOUND", "QUARANTINED", "FAILED", "IGNORED"],
                    "default": "NEEDS_REVIEW",
                    "description": "Enrichment status filter",
                },
                "search": {
                    "type": "string",
                    "description": "Optional search filter across filename, path, title, author, ISBN, or diagnostic note",
                },
                "limit": {"type": "integer", "default": 25, "description": "Max records to return (default 25)"},
                "offset": {"type": "integer", "default": 0, "description": "Pagination offset (default 0)"},
            },
        },
    },
    {
        "name": "mylibrary_approve_enrichment",
        "description": (
            "Approve a NEEDS_REVIEW or NO_ISBN enrichment item in BookDB. "
            "Supports full candidate approval or mix-and-match field selection (passing custom/original "
            "title, author, publisher, isbn, description, or cover)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Container path (/books/...) or mapped path (U:\\Media\\books\\...)",
                },
                "title": {"type": "string", "description": "Optional selected/edited title to save"},
                "author": {"type": "string", "description": "Optional selected/edited author to save"},
                "publisher": {"type": "string", "description": "Optional selected/edited publisher to save"},
                "isbn": {"type": "string", "description": "Optional selected/edited ISBN to save"},
                "description": {"type": "string", "description": "Optional selected/edited description to save"},
                "cover": {"type": "string", "description": "Optional selected cover URL or data URI to save"},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "mylibrary_ignore_enrichment",
        "description": "Keep original file metadata and mark an enrichment item as IGNORED so it is not flagged for review.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Container path (/books/...) or mapped path (U:\\Media\\books\\...)",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "mylibrary_requeue_enrichment",
        "description": "Remove a file from processed_files in BookDB so epubmeta re-scans it on the next cycle.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Container path (/books/...) or mapped path (U:\\Media\\books\\...)",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "mylibrary_get_enrichment_history",
        "description": (
            "Get hourly or daily time-series history (both per-period rate and cumulative totals) "
            "for ALL, SUCCESS, NEEDS_REVIEW, NO_ISBN, QUARANTINED, FAILED, IGNORED, and CACHE."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "granularity": {
                    "type": "string",
                    "enum": ["hour", "day"],
                    "default": "hour",
                    "description": "Time bucket granularity ('hour' or 'day')",
                },
            },
        },
    },
    {
        "name": "mylibrary_get_logs",
        "description": "Tail live scanner.log and/or epubmeta.log with optional keyword filtering.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "enum": ["scanner", "epubmeta", "both"],
                    "default": "both",
                    "description": "Which log file(s) to tail",
                },
                "lines": {"type": "integer", "default": 50, "description": "Number of lines to return (max 500)"},
                "grep": {"type": "string", "description": "Optional case-insensitive filter substring"},
            },
        },
    },
    {
        "name": "mylibrary_ai_usage",
        "description": (
            "View Gemini AI spending/usage analytics (`GET /api/ai-usage/`) or update AI kill-switch/budget settings "
            "(`suspend_mode`: all|auto|none, `daily_cap_usd`, `gemini_model`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "update"], "default": "status"},
                "days": {"type": "integer", "default": 30},
                "suspend_mode": {"type": "string", "enum": ["all", "auto", "none"], "description": "Instant AI suspend toggle"},
                "daily_cap_usd": {"type": "number", "description": "Daily automated budget cap in USD"},
                "gemini_model": {"type": "string", "description": "Model name (e.g. gemini-3.5-flash-lite, gemini-3.5-flash)"},
            },
        },
    },
]


def execute_tool(name: str, arguments: Dict[str, Any]) -> Any:
    args = arguments or {}
    if name == "mylibrary_get_status":
        return client.get_status()
    if name == "mylibrary_get_unenriched_waterfall":
        return client.get_unenriched_status(refresh=bool(args.get("refresh", False)))
    if name == "mylibrary_search_catalog":
        return client.search_catalog(
            query=args.get("query", ""),
            item_type=args.get("item_type"),
            file_format=args.get("file_format"),
            isbn=args.get("isbn"),
            author=args.get("author"),
            enrich_status=args.get("enrich_status"),
            folder=args.get("folder"),
            sort=args.get("sort"),
            limit=int(args.get("limit", 20)),
            offset=int(args.get("offset", 0)),
        )
    if name == "mylibrary_get_book":
        return client.get_book(args["identifier"])
    if name == "mylibrary_update_book":
        updates = {
            k: args[k]
            for k in ("title", "authors", "publisher", "isbn", "asin", "pub_date", "description")
            if k in args and args[k] is not None
        }
        return client.update_book(args["identifier"], updates)
    if name == "mylibrary_suggest":
        return client.suggest(args["query"])
    if name == "mylibrary_enrich_book":
        return client.enrich_item(
            args["identifier"],
            force=bool(args.get("force", False)),
            re_enrich=bool(args.get("re_enrich", False)),
            extract_toc_ai=bool(args.get("extract_toc_ai", False)),
            ai_describe_no_match=bool(args.get("ai_describe_no_match", False)),
            hint_title=str(args.get("hint_title") or ""),
            hint_authors=str(args.get("hint_authors") or ""),
            hint_isbn=str(args.get("hint_isbn") or ""),
        )
    if name == "mylibrary_ai_expand_book":
        return client.ai_expand_item(
            args["identifier"],
            mode=str(args.get("mode") or "all"),
            apply_immediately=bool(args.get("apply_immediately", True)),
        )
    if name == "mylibrary_batch_ai_expand":
        return client.ai_expand_batch(
            action=str(args.get("action") or "status"),
            limit=int(args.get("limit", 100)),
            mark_enriched=bool(args.get("mark_enriched", True)),
            only_missing_desc=bool(args.get("only_missing_desc", True)),
            target_scope=str(args.get("target_scope") or "all"),
        )
    if name == "mylibrary_batch_fix_switched":
        return client.fix_switched_batch(
            action=str(args.get("action") or "status"),
            dry_run=bool(args.get("dry_run", False)),
            limit=int(args.get("limit", 0)),
            only_likely=bool(args.get("only_likely", False)),
        )
    if name == "mylibrary_manage_toc":
        act = str(args.get("action") or "get").strip().lower()
        if act == "get":
            return client.get_toc(str(args.get("item_id") or ""))
        if act == "extract":
            return client.extract_toc(
                str(args.get("item_id") or ""),
                force_refresh=bool(args.get("force_refresh", True)),
            )
        sub_map = {"batch_start": "start", "batch_status": "status", "batch_stop": "stop"}
        return client.batch_magazine_toc(
            action=sub_map.get(act, "status"),
            limit=int(args.get("limit", 100)),
            folder=str(args.get("folder") or "Periodicals"),
            series=str(args.get("series") or ""),
            query=str(args.get("query") or ""),
        )
    if name == "mylibrary_list_duplicates":
        return client.list_duplicates(
            mode=str(args.get("mode") or "all"),
            file_format=str(args.get("file_format") or ""),
            query=str(args.get("query") or ""),
            page=int(args.get("page", 1)),
            page_size=int(args.get("page_size", 25)),
            refresh=bool(args.get("refresh", False)),
        )
    if name == "mylibrary_resolve_duplicate":
        return client.resolve_duplicate(
            keep_file_id=str(args.get("keep_file_id") or ""),
            remove_file_ids=list(args.get("remove_file_ids") or []),
            allow_unfinished_bookmark=bool(args.get("allow_unfinished_bookmark", False)),
        )
    if name == "mylibrary_check_wishlist":
        norm_books = []
        for b in list(args.get("books") or []):
            nb = dict(b)
            if nb.get("year") and not nb.get("pub_year"):
                nb["pub_year"] = nb["year"]
            norm_books.append(nb)
        return client.check_wishlist(norm_books)
    if name == "mylibrary_list_enrichments":
        return client.list_enrichments(
            status=args.get("status", "NEEDS_REVIEW"),
            search=args.get("search", ""),
            limit=int(args.get("limit", 25)),
            offset=int(args.get("offset", 0)),
        )
    if name == "mylibrary_approve_enrichment":
        selected = {
            k: args[k]
            for k in ("title", "author", "publisher", "isbn", "description", "cover")
            if k in args and args[k] is not None
        }
        return client.approve_enrichment(
            args["file_path"],
            selected_metadata=selected if selected else None,
        )
    if name == "mylibrary_ignore_enrichment":
        return client.ignore_enrichment(args["file_path"])
    if name == "mylibrary_requeue_enrichment":
        return client.requeue_enrichment(args["file_path"])
    if name == "mylibrary_get_enrichment_history":
        return client.get_history(granularity=args.get("granularity", "hour"))
    if name == "mylibrary_get_logs":
        return client.get_logs(
            source=args.get("source", "both"),
            lines=int(args.get("lines", 50)),
            grep=args.get("grep", ""),
        )
    if name == "mylibrary_ai_usage":
        if str(args.get("action") or "status").lower() == "update" or any(
            args.get(k) is not None for k in ("suspend_mode", "daily_cap_usd", "gemini_model")
        ):
            return client.update_ai_usage_settings(
                suspend_mode=args.get("suspend_mode"),
                daily_cap_usd=args.get("daily_cap_usd"),
                gemini_model=args.get("gemini_model"),
            )
        return client.get_ai_usage(days=int(args.get("days", 30)))
    raise ValueError(f"Unknown tool: {name}")


# ==============================================================================
# Zero-Dependency JSON-RPC 2.0 Stdio MCP Loop
# ==============================================================================

def _send_response(msg_id: Any, result: Any = None, error: Optional[Dict[str, Any]] = None) -> None:
    payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def handle_rpc_message(msg: Dict[str, Any]) -> None:
    method = msg.get("method", "")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if msg_id is None:
        return

    if method == "initialize":
        protocol_version = params.get("protocolVersion", "2024-11-05")
        _send_response(
            msg_id,
            {
                "protocolVersion": protocol_version,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        )
    elif method == "ping":
        _send_response(msg_id, {})
    elif method == "tools/list":
        _send_response(msg_id, {"tools": TOOLS_SPEC})
    elif method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            res = execute_tool(tool_name, tool_args)
            _send_response(
                msg_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(res, indent=2),
                        }
                    ],
                    "isError": False,
                },
            )
        except Exception as exc:
            _send_response(
                msg_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"ok": False, "error": str(exc)}, indent=2),
                        }
                    ],
                    "isError": True,
                },
            )
    elif method == "resources/list":
        _send_response(
            msg_id,
            {
                "resources": [
                    {
                        "uri": "mylibrary://status",
                        "name": "MyLibrary Pipeline & Catalog Status",
                        "description": "Live scanner state, next scan schedule, AI batch queue, daily spend, TOC DB, and BookDB KPIs",
                        "mimeType": "application/json",
                    },
                    {
                        "uri": "mylibrary://unenriched-waterfall",
                        "name": "MyLibrary Unenriched Books Waterfall & ETA",
                        "description": "3-step Unenriched Books Waterfall, 1h/6h/24h Net Book Velocity, and Estimate to Completion",
                        "mimeType": "application/json",
                    },
                    {
                        "uri": "mylibrary://history/hourly",
                        "name": "MyLibrary Hourly Enrichment History",
                        "description": "Hourly time-series counts of epubmeta enrichments and metadata cache",
                        "mimeType": "application/json",
                    },
                ]
            },
        )
    elif method == "resources/read":
        uri = params.get("uri", "")
        try:
            if uri == "mylibrary://status":
                data = client.get_status()
            elif uri == "mylibrary://unenriched-waterfall":
                data = client.get_unenriched_status(refresh=False)
            elif uri == "mylibrary://history/hourly":
                data = client.get_history("hour")
            else:
                raise ValueError(f"Unknown resource URI: {uri}")
            _send_response(
                msg_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(data, indent=2),
                        }
                    ]
                },
            )
        except Exception as exc:
            _send_response(msg_id, error={"code": -32602, "message": str(exc)})
    else:
        _send_response(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main() -> None:
    try:
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            if isinstance(msg, dict):
                handle_rpc_message(msg)
        except Exception as exc:
            sys.stderr.write(f"[mylibrary-mcp] Error parsing message: {exc}\n")
            sys.stderr.flush()


if __name__ == "__main__":
    main()
