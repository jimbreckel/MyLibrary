# MyLibrary — User Guide

Welcome to the **MyLibrary** User Documentation. This guide covers the Central Web Catalog, Status & AI Usage Dashboards, Unenriched Waterfall, Enriched Duplicates Manager, Chrome Extension, Command-Line Interface (`mylibrary_cli.py`), Model Context Protocol Server (`mylibrary_mcp.py`), and Moon+ Reader OPDS setup.

---

## 1. System Overview

MyLibrary brings your entire digital library together using a single-source PostgreSQL database (`BookDB`):

1. **Central Catalog Web Application (`/mylibrary/`)**: Search and browse books, magazines, conference proceedings, Kindle, Audible, and NAS Audiobooks (`BOOK`, `MAGAZINE`, `KINDLE`, `AUDIBLE`, `AUDIOBOOK`).
2. **Pipeline Status (`/mylibrary/status/`), Unenriched Waterfall (`/mylibrary/unenrichedstatus/`), AI Usage (`/mylibrary/ai-usage/`), and Enriched Duplicates (`/mylibrary/duplicates/`)**: End-to-end observability, live `1h`/`6h`/`24h` ETA pace toggles, Gemini cost controls, and safe duplicate resolution.
3. **Unified NAS Scanner & Enricher (`nas_scanner`)**: Runs on a **4-hour schedule** (`SCAN_INTERVAL_HOURS=4`, `max_files: 4000` per cycle), organizes drop folders (`/toBooks`, `/toMags`, `/xtoAdult`) at the start of every cycle, tracks changed files in `BookDB`, and enriches metadata cleanly.
4. **CLI (`mylibrary_cli.py`), MCP Server (`mylibrary_mcp.py`), & OPDS 1.2 Server (`/mylibrary/opds/?v=2`)**: Full automation and native e-reader integration.

---

## 2. Central Web Catalog (`/mylibrary/`)

Access the main catalog at **`http://192.168.1.43:8080/mylibrary/`**.

### Search, Keywords, Table of Contents (`toc:` / `paper:`) & Keyboard Shortcuts

- **Structured Search Operators** *(click **Keywords Guide** beneath the search bar for all grouped operators)*:
  - **Fields:** `author:`, `title:`, `toc:` / `paper:` (searches extracted TOC articles, stories, conference papers & contributor authors), `cat:`, `tag:`, `pub:`, `isbn:`, `series:`, `file:`, `path:`, `format:`, `type:BOOK|MAGAZINE|KINDLE|AUDIOBOOK`, `word:` / `"word"` (whole word match), `fletter:A` (1st char of filename: `A-Z`, `0-9`, `#`), `tletter:A` (1st char of title)
  - **Years & Directional Ranges:** `1990..2000` (ascending: 1990 first), `2000..1990` (descending: 2000 first), `year:>=2024`, `@2026@`
  - **Flags & Presence:** `is:enriched`, `is:unenriched`, `is:interesting`, `is:badmeta`, `is:review`, `is:quarantined`, `is:kindleplus`, `is:tomags`, `is:annotated`, `has:author|year|toc|desc|asin|drm|bookmark`, `missing:desc|cover|author|year|toc|asin|drm`, `-exclude`, `+enrich`, `sort:newest|updated|title_desc|author_desc`
- **Keyboard Shortcuts:**
  - Press `/` anywhere (outside input fields) to focus the search bar; click `×` inside the search bar to clear quickly.
  - Press `↑` / `↓` / `Enter` to navigate and select live autocomplete suggestions (`/mylibrary/api/suggest/`).
  - Press `Esc` to close any active modal, lightbox, or suggestions menu.
- **Table of Contents Extraction (`catalog_periodical_toc`)**:
  - Extract articles, stories, conference papers, section headings, and contributor authors inside **View Details** (**Extract Table of Contents**, available for all item types), via **📑 TOC** on cards, automatically when **AI Extract TOC** is checked, or in bulk on Periodicals via **📑 Batch AI Extract TOCs** (+ **∞ Auto-Loop**).
- **On-Demand Enrichment (`✨ Enrich Now`) & Batch Repair**:
  - Enrich single cards, whole search pages (**✨ Enrich Page** + **∞ Auto-Loop**), or append `+enrich` to any search query.
  - On **In Review** / **No Match**, run **⇄ Check & Fix Switched** or **✨ Batch AI Expand & Synopsis**; manual user AI requests bypass the automated `$3.00/day` budget cap while still recording spend to `ai_usage_daily`.
- **Virtual Bookshelves & Modal Details**:
  - Browse `Interesting Books`, `Bad Metadata`, `Bookmarked & Reading` (`100% Read`, `Unread <100%`, `Reading 1–99%`), `Highlights & Notes (.an)`, `Enriched Books`, `Missing / Text Cover`, `Enriched Duplicates`, `Needs Enriching`, `In Review`, `Quarantined`, `Audiobooks` (with built-in audio player, bookmarks & sleep timer), `Removed Protection (nodrm)`, `Packt Books`, `Moved to toMags`, `Recently Published (1 Yr)`, and `Amazon / Kindle+ / Audible` shelves.
  - Inside **View Details**, click any ISBN/ASIN badge or **Copy Link** to copy straight to your clipboard, zoom covers in full screen, edit fields, find/generate covers, or preview file pages.

---

## 3. Pipeline Status, Unenriched Waterfall, AI Usage & Duplicates Dashboards

- **Status Dashboard (`/mylibrary/status/`):** Live scanner status (`Active` / `Standby`), `[IO-THROTTLE]` contention notices, next-scan countdown, clickable hourly/daily Chart.js curves, BookDB & TOC DB KPIs, `PENDING_AI_BATCH` filter pill, configurable `U:\Media` path prefix, and Before/After Mix-and-Match Review approval.
- **Unenriched Waterfall & ETA (`/mylibrary/unenrichedstatus/`):** 1:1 reconciled accounting across `Verified Complete`, `Pending AI Batch`, `Review / Other`, and `Left to Enrich`, partitioned into 3 mutually-exclusive queues (`missing:author` → `has:author @9999..0000@` → `has:author missing:year fletter:<char>`) with `1h Live`, `6h Sustained`, and `24h Avg` velocity toggles.
- **AI Usage & Spend (`/mylibrary/ai-usage/`):** Monitor 24h cap progress, 7d/30d/all-time USD spend & token counts, switch Gemini models (`gemini-3.5-flash-lite` / `gemini-3.5-flash`), update `max_daily_cost_usd`, or toggle **Suspend Background AI** / **Suspend All AI**.
- **Enriched Duplicates (`/mylibrary/duplicates/`):** Inspect exact SHA-256/size matches, `(#)` splitfiles suffixes, and cross-category copies, peek inside files safely, and archive redundant copies to `/books_bad/duplicates/` while protecting unfinished Moon+ bookmarks (`<100%`).

---

## 4. Command-Line Interface (`mylibrary_cli.py`)

Run `python mylibrary_cli.py help` (use `--url`, `--prefix`, or `--json` as global options):

```powershell
python mylibrary_cli.py status
python mylibrary_cli.py ai-usage
python mylibrary_cli.py unenriched-status
python mylibrary_cli.py search "Dune" --type BOOK --format EPUB --sort newest --limit 10
python mylibrary_cli.py book 29b1bc0f-e3f3-4b68-82c3-33549aed7a96
python mylibrary_cli.py update-book 29b1bc0f-e3f3-4b68-82c3-33549aed7a96 --authors "Frank Herbert" --pub-date 1965-08-01
python mylibrary_cli.py enrich <UUID_or_path> --extract-toc
python mylibrary_cli.py ai-expand <UUID_or_path> --mode all
python mylibrary_cli.py batch-ai-expand --limit 100 --scope all --wait
python mylibrary_cli.py fix-switched --wait
python mylibrary_cli.py toc <UUID> --extract
python mylibrary_cli.py batch-toc --folder Periodicals --limit 50 --wait
python mylibrary_cli.py duplicates --mode exact --format EPUB --page 1
python mylibrary_cli.py wishlist-check --title "Project Hail Mary" --author "Andy Weir"
python mylibrary_cli.py suggest "Foundation"
python mylibrary_cli.py enrichments --status NEEDS_REVIEW --limit 20
python mylibrary_cli.py approve "U:\Media\books\...\Book.epub" --title "Custom Title" --isbn "978..."
python mylibrary_cli.py ignore "U:\Media\books\...\Book.epub"
python mylibrary_cli.py requeue "/books/.../Book.epub"
python mylibrary_cli.py history --granularity hour --series SUCCESS
python mylibrary_cli.py logs --source both --lines 50 --grep "SUCCESS"
```

---

## 5. Model Context Protocol (MCP) Server (`mylibrary_mcp.py`)

`mylibrary_mcp.py` exposes **21 native MCP tools and 3 resources** (`mylibrary://status`, `mylibrary://unenriched-waterfall`, `mylibrary://history/hourly`) over stdio JSON-RPC 2.0:

- `mylibrary_get_status`, `mylibrary_ai_usage`, `mylibrary_get_unenriched_waterfall`, `mylibrary_search_catalog`, `mylibrary_get_book`, `mylibrary_update_book`, `mylibrary_suggest`, `mylibrary_enrich_book`, `mylibrary_ai_expand_book`, `mylibrary_batch_ai_expand`, `mylibrary_batch_fix_switched`, `mylibrary_manage_toc`, `mylibrary_list_duplicates`, `mylibrary_resolve_duplicate`, `mylibrary_check_wishlist`, `mylibrary_list_enrichments`, `mylibrary_approve_enrichment`, `mylibrary_ignore_enrichment`, `mylibrary_requeue_enrichment`, `mylibrary_get_enrichment_history`, `mylibrary_get_logs`.

---

## 6. OPDS 1.2 & Calibre Content Server (`/mylibrary/opds/?v=2`)

Point **Moon+ Reader** (or KOReader / Calibre Sync / PocketBook) at `http://192.168.1.43:8080/mylibrary/opds/?v=2`:
- Browse Interesting, Bad Metadata, Bookmarked & Reading, Amazon / Kindle+ / Audible, Packt Books (`/opds/packt/`), Tags, Enriched, Recent, Authors (A–Z), Formats, All Books, and OpenSearch (`/opds/search/?q=...`, supporting `+enrich`).
- Downloads automatically enrich unenriched `.epub`/`.pdf` items on the fly, stream `<Title> - <FirstAuthor>.<ext>`, and migrate matching `.po` / `.an` files in `/webdav/Apps/Books/.Moon+/Cache`.

---

## 7. External Network Security & Moon+ Reader Device Migration

- **LAN Bypass (`WEB_AUTH_MODE=external`, `OPDS_AUTH_MODE=external`):** Requests from your home LAN or Tailscale open directly; external access prompts `/mylibrary/login/` (Web) or HTTP Basic Auth / `X-API-Key` (OPDS/API) with 15-minute brute-force lockouts after 8 failures.
- **Moon+ Device Migration:** Run `python calibre_moon_sync.py moon-only --apply` to snapshot/migrate existing WebDAV `.po`/`.an` files before connecting Moon+ Reader to `http://192.168.1.43:8080/mylibrary/opds/?v=2`.

---

## 8. Chrome Extension (`chrome_wishlist_extension/`)

Load unpacked from [`chrome_wishlist_extension/`](../chrome_wishlist_extension/) (or `U:\MyLibrary\chrome_wishlist_extension`) via `chrome://extensions/` → **Developer mode** → **Load unpacked**:
- Checks Amazon Wishlists (highlighting **`🏷️ ON SALE`** price drops, checking `/dp/<ASIN>` edition/year/ISBN to prevent false positives, **✕ False Positive** button, Anna's Archive checker & CSV export) and individual book pages across Amazon, Barnes & Noble, Simon & Schuster, Springer Link, Goodreads, O'Reilly, No Starch Press, and custom sites.
