# MyLibrary — Developer & Architecture Guide

This document details the architecture, PostgreSQL `BookDB` schemas, single-pass scanner/enricher pipeline, REST API endpoints, CLI SDK ([`mylibrary_cli.py`](../mylibrary_cli.py)), and MCP server ([`mylibrary_mcp.py`](../mylibrary_mcp.py)).

---

## 1. Technical Stack & Containers

- **Web & API Backend (`mylibrary-web`)**: Django `6.0.7` (Python `3.13`), Django REST Framework `3.17.1`, `psycopg 3.3.4`, `PyMuPDF`, `google-genai`, served by Gunicorn (`--workers 2 --threads 6 --timeout 180`). Note: `DEBUG=True` is kept enabled in Docker so Django serves `/static/` and `/media/` directly.
- **Catalog & Pipeline Database (`BookDB` PostgreSQL)**: Single-source PostgreSQL database shared by `mylibrary-web` and `mylibrary_scanner` over `devstack-net`, storing catalog models (`catalog_catalogitem`, `catalog_filelocation`, `catalog_periodical_toc`) alongside scanner/enrichment tables (`file_states`, `processed_files`, `metadata_cache`, `ai_usage_daily`, `gemini_batch_jobs`, `gemini_batch_items`, `interesting_books`, `bad_metadata_books`, `amazon_purchases`, etc.).
- **Unified Scanner & Enricher (`mylibrary_scanner`)**:
  - `docker_scanner_loop.py` wakes every **4 hours** (`SCAN_INTERVAL_HOURS=4`).
  - At the start of every cycle, `sync_files.py` runs drop-folder organization (`/toBooks` via `orgbooks`, `/toMags` and `/xtoAdult` via `orgperiodicals` with `120`-char / `180`-byte `NAME_MAX` sanitization), syncs newly organized items to `BookDB` (`/api/sync/file/`), and prunes old drop paths (`/api/sync/cleanup/`).
  - `sync_files.py` then performs single `os.walk` passes over `/books`, `/periodicals`, `/xAdult`, and `/audiobooks` (with adaptive `[IO-THROTTLE]` latency yielding when NAS disk contention spikes), classifies files against `BookDB` (`file_states`), runs `EnrichmentSession` (`epubmeta`, `max_files: 4000` per cycle, prioritizing `new_enrich_candidates` before `backfill_enrich_candidates`), and syncs remaining files in 250-file chunks.
- **AI Front-Matter Extraction & Gemini Batch API (`GeminiBookExtractor`)**:
  - Supports real-time calls and asynchronous Gemini 50%-Off Batch API jobs (`gemini_batch_jobs` & `gemini_batch_items`, chunked `<=450` items / `<12 MB` JSONL per job, harvested in low-RAM `700`-item waves).
  - Reads settings live from `nas_scanner/config.json` (edit **in place** inside Docker bind mounts) and maps legacy model names **forward**:
    - `gemini-2.5-flash-lite` → `gemini-3.5-flash-lite`
    - `gemini-2.5-flash` / `gemini-3.8-flash` → `gemini-3.5-flash`
  - Uses compressed JPEG page vision (`quality=82`, `<=1600px`), exponential `2s/5s/10s` retry backoff on `HTTP 503/429`, daily spend tracking in `ai_usage_daily`, `max_daily_cost_usd` (`$3.00/day` enforced on automated runs, bypassed for manual user actions), and optional `daily_cost_bypass_until` overrides.

---

## 2. Repository Structure

```text
MyLibrary/
├── README.md                        # Quick-start & interface overview
├── manage.py                        # Django management entrypoint
├── docker-compose.yml               # Synology NAS DevStack service definitions (web + scanner)
├── requirements.txt                 # Web app Python dependencies (Django 6.0.7, PyMuPDF, google-genai, psycopg)
├── mylibrary_cli.py                 # Zero-dependency CLI & Python Client SDK
├── mylibrary_mcp.py                 # Zero-dependency stdio JSON-RPC 2.0 MCP Server (21 tools, 3 resources)
├── core/
│   ├── settings.py                  # Django, PostgreSQL BookDB, DRF, and token configuration
│   └── urls.py                      # Root URL routing (/mylibrary/...)
├── catalog/
│   ├── models.py                    # CatalogItem & FileLocation ORM models + Archive-X helpers
│   ├── pg_scanner_db.py             # PostgreSQL BookDB connection pool & 30s retry recovery
│   ├── views.py                     # Web views, Status, Unenriched Waterfall, AI Usage, Duplicates & REST APIs
│   ├── opds.py                      # OPDS 1.2 Atom feeds, cover healing, preview/raw streaming & Calibre AJAX
│   ├── security.py                  # ExternalAccessSecurityMiddleware (LAN bypass, proxy header trust, rate limit)
│   ├── api.py                       # Scanner sync endpoints (/api/sync/...)
│   ├── search.py                    # Indexed catalog search, SEARCH_KEYWORDS_SPEC & autocomplete
│   ├── urls.py                      # App URL routing
│   └── static/
│       ├── css/style.css            # Responsive glassmorphic UI, toasts, list view & a11y styles
│       └── js/search.js             # Autocomplete keyboard nav, modal details, enrichment & batch JS
├── calibre_moon_sync.py             # Standalone Two-Pass Calibre & Moon+ Reader WebDAV sync utility
├── templates/catalog/
│   ├── base.html                    # Shared shell, toast container, Back-to-Top, `/` & `Esc` hotkeys
│   ├── _help_modal.html             # Single unified Help / CLI / API / MCP modal shared across dashboards
│   ├── index.html                   # Main Catalog Search & Virtual Shelves UI
│   ├── status_dashboard.html        # Pipeline Status, Charts & Enrichment Review Explorer
│   ├── unenriched_status.html       # 3-Step Unenriched Books Waterfall & 1:1 Reconciliation UI
│   ├── ai_usage.html                # Gemini AI Usage, Budget Cap, Chart & Kill-Switch UI
│   ├── duplicates.html              # Enriched Duplicates Manager & Peek Modal UI
│   └── login.html                   # External Sign-In UI with password visibility toggle
├── scanner/                         # Shared desktop scanner copy (kept synced with nas_scanner/)
├── nas_scanner/                     # Dockerized Synology NAS Scanner & Enricher
│   ├── config.json                  # Scanner, epubmeta, Gemini & email configuration
│   ├── docker-compose.yaml          # Standalone scanner compose configuration (/volume1/... mounts)
│   ├── requirements.txt             # Scanner Python dependencies (+psycopg[binary])
│   ├── docker_scanner_loop.py       # Scheduled 4-hour scan loop daemon
│   ├── sync_files.py                # Unified single-walk scanner + [IO-THROTTLE] + epubmeta integration
│   ├── sync_audiobooks.py           # Audiobook folder scanner
│   └── epubmeta/                    # Embedded epubmeta enrichment & BookDB state package
└── documentation/                   # User, Developer, Deployment, Server & Performance Guides
```

---

## 3. PostgreSQL `BookDB` Schemas (Single Source of Truth)

### A. Catalog & TOC Tables
- **`catalog_catalogitem` (`CatalogItem`)**: `id` (UUID PK), `title`, `authors`, `publisher`, `pub_date`, `isbn`, `asin`, `item_type` (`BOOK`, `MAGAZINE`, `KINDLE`, `AUDIBLE`, `AUDIOBOOK`), `description`, `cover_image_url`, `cover_thumbnail` (base64 data URI), `created_at`, `updated_at`.
- **`catalog_filelocation` (`FileLocation`)**: `id` (UUID PK), `catalog_item_id` (FK), `file_path`, `file_name`, `file_size`, `file_format`, `file_hash` (SHA-256), `is_invalid`, `has_drm`, `library_name`, `scanned_at`.
- **`catalog_periodical_toc`**: `id` (BIGSERIAL PK), `catalog_item_id`, `file_path`, `series_title`, `issue_title`, `pub_year`, `entry_order`, `section`, `article_title` (GIN `pg_trgm`), `article_authors` (GIN `pg_trgm`), `page_number`, `summary` (GIN `pg_trgm`), `extract_method` (`proceedings_toc_parser`, `ai`, `heuristic`, `outline`), `created_at`.

### B. Scanner, Enrichment & AI State Tables (in `BookDB`)
- **`file_states`**: `filepath` (PK), `modified_at`, `size`, `hash`, `synced_at`.
- **`processed_files`**: `file_path` (PK), `file_name`, `file_ext`, `file_size`, `file_mtime`, `file_sha256`, `orig_sha256`, `status` (`SUCCESS`, `NEEDS_REVIEW`, `PENDING_AI_BATCH`, `NO_ISBN`, `QUARANTINED`, `FAILED`, `IGNORED`, `HAS_DRM`), `isbn`, `title`, `author`, `orig_title`, `orig_author`, `orig_isbn`, `match_confidence`, `original_metadata_json`, `updated_metadata_json`, `backup_path`, `quarantine_path`, `error_message`, `updated_at`.
- **`metadata_cache`**, **`ai_usage_daily`**, **`gemini_batch_jobs`**, **`gemini_batch_items`**, **`interesting_books`**, **`bad_metadata_books`**, **`amazon_purchases`**: Shared cleanly across `mylibrary-web` and `mylibrary_scanner` via PostgreSQL `BookDB` (`catalog/pg_scanner_db.py` with 30s retry recovery on transient restarts).

---

## 4. Complete REST API & OPDS Specification

### A. UI, CLI & MCP Endpoints
1. **`GET | POST /mylibrary/api/status/` (`StatusDashboardAPIView`)**: Pipeline state, next scan countdown, BookDB KPIs, TOC DB totals, or `POST {"action": "start_scan"}` to trigger an immediate scan.
2. **`GET /mylibrary/api/catalog/` (`CatalogSearchAPIView`)**: Search catalog with `q`, `type`, `format`, `isbn`, `author`, `enrich_status`, `folder` (using indexed `build_top_folder_q_filter`), `sort` (`newest`, `oldest`, `title`, `title_desc`, `author`, `author_desc`, `updated`), `limit`, `offset`, `path_prefix`, `include_cover`.
3. **`GET | PATCH | POST /mylibrary/api/catalog/<path:identifier>/` (`CatalogItemDetailAPIView`)**: Resolves by UUID, ISBN, ASIN, SHA-256 `file_hash`, or `file_path`; enforces Archive-X unlock guards; validates `item_type` (`BOOK|MAGAZINE|KINDLE|AUDIBLE|AUDIOBOOK`) and `pub_date` updates.
4. **`GET /mylibrary/api/suggest/?q=<prefix>` (`SuggestAPIView`)**: Returns keyword & book/author autocomplete suggestions (with `Archive-X` filtered unless unlocked, and LAN-restricted `?reload_workers=1` / `?repair_covers=start` admin triggers).
5. **`GET | POST /mylibrary/api/status/items/` (`ConversionItemsAPIView`)**: Inspects `processed_files` (`ALL`, `SUCCESS`, `NEEDS_REVIEW`, `PENDING_AI_BATCH`, `NO_ISBN`, `QUARANTINED`, `FAILED`, `IGNORED`) and supports `approve`, `ignore`, and `requeue`.
6. **`GET | POST /mylibrary/api/ai-usage/` (`AIUsageAPIView`)**: Telemetry, 30-day series, touchpoints, active Gemini Batch jobs, model selection, daily cap, and suspend/resume controls.
7. **`GET /mylibrary/api/status/history/?granularity=hour|day`**, **`GET /mylibrary/api/logs/`**, **`GET /mylibrary/api/unenriched-status/`**.
8. **`GET | POST /mylibrary/api/calibre/check-enriched/`**, **`GET | POST /mylibrary/api/wishlist/check/`**, **`POST /mylibrary/api/interesting/`**, **`POST /mylibrary/api/bad-metadata/`**, **`POST /mylibrary/api/quarantined-missing/`**.
9. **`GET | POST /mylibrary/api/duplicates/`**, **`GET | POST /mylibrary/api/cover-search/`**, **`POST /mylibrary/api/cover-apply/`**, **`POST /mylibrary/api/cover-generate/`**, **`POST /mylibrary/api/ai-description/`**, **`POST /mylibrary/api/ai-title-author/`**, **`POST /mylibrary/api/enrich/`**, **`GET | POST /mylibrary/api/book-preview/`**, and **`GET /mylibrary/api/book-preview/raw/`** (path-traversal guarded via `Path.is_relative_to()` + Archive-X 403 checks).

### B. OPDS 1.2 & Calibre Content Server (`catalog/opds.py`)
Supports `/mylibrary/opds/`, `/opds/opensearch.xml`, `/opds/search/`, `/opds/interesting/`, `/opds/bad-metadata/`, `/opds/bookmarked/`, `/opds/amazon/`, `/opds/packt/`, `/opds/tags/`, `/opds/enriched/`, `/opds/recent/`, `/opds/authors/`, `/opds/formats/`, `/opds/all/`, `/opds/cover/<id>.jpg` (with automatic PDF cover self-healing), `/opds/download/<file_id>/<filename>`, and Calibre AJAX endpoints.

### C. External Security & Scanner Sync (`catalog/security.py`, `catalog/api.py`)
- `ExternalAccessSecurityMiddleware` only trusts `X-Forwarded-For` / `X-Real-IP` headers from `TRUSTED_LAN_CIDRS`, enforces external auth across web/OPDS/API routes (including `/api/sync/amazon/`, `/api/sync/owned/`, `/api/sync/ku-history/` when remote without scanner token/auth), bounds `_FAILED_ATTEMPTS` lockouts cleanly, and avoids mutating anonymous sessions on HTTP Basic Auth requests.
- `IsScannerTokenAuthenticated` validates `Authorization: Bearer <SCANNER_API_TOKEN>` in constant time via `hmac.compare_digest`.

---

## 5. Database Maintenance & Storage Notes (`BookDB` PostgreSQL)

- Partial B-tree indexes (`idx_catalogitem_incomp_title`, `idx_catalogitem_incomp_pubdate`) + `idx_filelocation_fmt_item` keep sparse `Needs Enriching` windows fast (`<1s`).
- `max_parallel_workers_per_gather = 0` prevents `/dev/shm` exhaustion in Docker; routine `VACUUM (ANALYZE)` and low autovacuum scale factors (`0.02` / `0.01`) maintain index health online with zero downtime.
