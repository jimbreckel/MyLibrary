# MyLibrary — Unified Ebook & Media Catalog, Enricher, OPDS/Calibre Server, CLI & MCP Server

**MyLibrary** is a full-stack digital library catalog, automated metadata enrichment pipeline (`epubmeta`), **Table of Contents (`catalog_periodical_toc`) extraction & contributor search engine**, **OPDS 1.2 & Calibre Content Server emulator**, REST API, Command-Line Interface ([`mylibrary_cli.py`](mylibrary_cli.py)), Model Context Protocol server ([`mylibrary_mcp.py`](mylibrary_mcp.py)), and Calibre/Moon+ Reader sync suite ([`calibre_moon_sync.py`](calibre_moon_sync.py)) powered by a single-source PostgreSQL database (`BookDB`).

---

## Quick Links & Access Points

| Interface | URL / Entrypoint | Purpose |
| :--- | :--- | :--- |
| **Web Catalog Search** | `http://192.168.1.43:8080/mylibrary/` | Search books, magazines, conference proceedings, Kindle, Audible & NAS Audiobooks by title, author, Table of Contents (`toc:` / `paper:`), ISBN, ASIN, publisher, or filename, with one-click **✨ Enrich Now**, **📑 TOC**, and keyboard shortcuts (`/`, `↑`/`↓`, `Esc`) |
| **Pipeline & Status Dashboard** | `http://192.168.1.43:8080/mylibrary/status/` | Live scanner status, `[IO-THROTTLE]` activity, next-scan countdown, Table of Contents (TOC DB) & virtual shelf counters, remaining queues, interactive time-series charts, and `epubmeta` review explorer (including `PENDING_AI_BATCH`) |
| **Unenriched Books Waterfall & ETA** | `http://192.168.1.43:8080/mylibrary/unenrichedstatus/` | 3-step mutually-exclusive enrichment waterfall (`Unknown Author` → `By Publication Year` → `By 1st Filename Character`) with live **Estimate to Completion & Net Book Velocity** (`1h Live`, `6h Sustained`, `24h Avg`) and 1:1 reconciled `BookDB` & Gemini AI Batch Queue counters |
| **Gemini AI Usage & Spend Controls** | `http://192.168.1.43:8080/mylibrary/ai-usage/` | Live 24h cap (`$3.00/day` default), 7d/30d/all-time spend charts, model switcher (`gemini-3.5-flash-lite` / `gemini-3.5-flash`), automated vs. manual touchpoints, and emergency kill-switches |
| **Enriched Duplicates Manager** | `http://192.168.1.43:8080/mylibrary/duplicates/` | Finds duplicate copies of the same format and verified content, automatically scoring the best copy to keep while protecting unfinished Moon+ Reader bookmarks |
| **OPDS 1.2 & Calibre Content Server** | `http://192.168.1.43:8080/mylibrary/opds/?v=2` | Native e-reader catalog for **Moon+ Reader**, KOReader, Calibre Sync, and PocketBook with **automatic on-demand enrichment on download** and Moon+ WebDAV bookmark migration |
| **Chrome Extension (Book Sites, Wishlists & Anna's Archive)** | [`chrome_wishlist_extension/`](chrome_wishlist_extension/) | Checks Amazon Wishlists (highlighting `🏷️ ON SALE` price drops) & Book Pages across Amazon, Barnes & Noble, Simon & Schuster, Springer Link, Goodreads, O'Reilly, No Starch Press, and custom sites against MyLibrary and Anna's Archive |
| **Amazon Kindle, Kindle+ & Audible Sync** | [`scanner/sync_amazon.py`](scanner/sync_amazon.py) | Automated Google Chrome sync for Amazon Kindle purchases, Kindle+ (KU/Prime), Kindle Bookmarks/Highlights, and Audible Audiobooks |
| **External Web Login** | `http://192.168.1.43:8080/mylibrary/login/` | Automatic security guard when accessing MyLibrary outside your home LAN (with HTTP Basic Auth / API key for OPDS & APIs) |
| **Calibre & Moon+ Sync Utility** | [`calibre_moon_sync.py`](calibre_moon_sync.py) | Standalone utility (`moon-only`, `pass1`, `pass2`, `status`, `inspect-an`) for syncing desktop Calibre libraries and Moon+ Reader WebDAV bookmarks |
| **CLI & Python SDK** | [`mylibrary_cli.py`](mylibrary_cli.py) | Terminal commands (`status`, `ai-usage`, `unenriched-status`, `search`, `book`, `update-book`, `suggest`, `enrich`, `ai-expand`, `batch-ai-expand`, `toc`, `batch-toc`, `duplicates`, `wishlist-check`, `enrichments`, `approve`, `ignore`, `requeue`, `fix-switched`, `history`, `logs`, `help`) |
| **MCP Server** | [`mylibrary_mcp.py`](mylibrary_mcp.py) | **21 MCP Tools & 3 Resources** over stdio JSON-RPC 2.0 for AI agents (Antigravity, Claude Desktop, Cursor) |
| **REST API** | `/mylibrary/api/...` | JSON endpoints for catalog search, book details/editing, pipeline status, AI usage/quotas, duplicates, enrichment review, batch Calibre/Moon+ lookup, history curves, and logs |

---

## 1. Web Dashboards & External Security

### A. Catalog Search & On-Demand Enrichment (`/mylibrary/`)
- **Full-Catalog Search Across Books, Periodicals, Conference Papers & Audiobooks:** Search across titles, authors, Table of Contents articles/papers/contributors (`toc:` / `paper:`), ISBN/ASINs, publishers, paths (`path:` / `file:`), and physical filenames with instant keyboard-navigable autocomplete (`/mylibrary/api/suggest/`) and structured operators:
  - **Fields:** `author:`, `title:`, `toc:` / `paper:`, `cat:`, `tag:`, `pub:`, `isbn:`, `series:`, `file:`, `path:`, `format:`, `type:BOOK|MAGAZINE|KINDLE|AUDIOBOOK`, `word:` / `"word"`, `fletter:A` (`A-Z`, `0-9`, `#`), `tletter:A`
  - **Years & Ranges:** `year:2025`, `@2026@`, `1990..2000` (ascending), `2000..1990` (descending)
  - **Flags & Presence:** `is:enriched`, `is:unenriched`, `is:interesting`, `is:badmeta`, `is:review`, `is:quarantined`, `is:kindleplus`, `is:tomags`, `is:annotated`, `has:author|year|toc|desc|asin|drm|bookmark`, `missing:desc|cover|author|year|toc|asin|drm`, `-exclude`, `+enrich`, `sort:newest|updated|title_desc|author_desc`
  - **Keyboard Shortcuts:** Press `/` anywhere (outside inputs) to focus the search bar, `↑`/`↓`/`Enter` to navigate autocomplete suggestions, and `Esc` to close any open modal or lightbox.
- **Table of Contents Extraction (`catalog_periodical_toc`):**
  - Extracts article/story/paper titles, section/session headings, contributor authors, and page numbers into PostgreSQL (`catalog_periodical_toc`) and appends a bulleted `Table of Contents:` to the item's synopsis.
  - Trigger inside **View Details** (**Extract Table of Contents**, available for all item types), via **📑 TOC** on cards, automatically when **AI Extract TOC** is checked or on Conference Proceedings/Periodicals enrichment, or in bulk via **📑 Batch AI Extract TOCs** (+ **∞ Auto-Loop**).
- **One-Click On-Demand Enrichment (`✨ Enrich Now`), AI Title/Author & AI Description Generation:**
  - Click **`✨ Enrich Now`** on any card or inside **View Details** (or **`✨ Enrich Page`** + **`∞ Auto-Loop`**) to run `epubmeta` on demand (`POST /mylibrary/api/enrich/`), or check **"Enrich search results on demand"** / append `+enrich`.
  - **Batch In-Review & No-Match Repair (`⇄ Check & Fix Switched` & `✨ Batch AI Expand & Synopsis`):** Repair swapped Title/Author records or run Gemini AI expansion with compressed JPEG page vision and exponential `503/429` retry backoff.
  - **Manual AI Budget Bypass vs. Automated `$3.00/day` Cap:** Manual user-triggered actions bypass `max_daily_cost_usd` while still logging usage to `ai_usage_daily`; automated scanner and Auto-Loop enrichment strictly enforce `max_daily_cost_usd`.
- **Cover Intelligence, Auto-Healing Composite PDF Covers & White-Border Auto-Crop:**
  - Renders full composite Page 1 covers for publisher PDFs and automatically heals partial top-banner (`width / height >= 0.80`) or legacy `<=200×300` covers on the fly when `/mylibrary/opds/cover/<id>.jpg` is requested.
  - Prefers full-color covers in Web Cover Search (`🖼 Find Cover`), supports custom **AI Cover Generation** (`✨ Generate Cover`, `POST /mylibrary/api/cover-generate/`), crops white borders, and preserves read-only **Tags** in the Book Details & Enrichment Review modals.
- **Virtual Bookshelves & Faceted Filters:** Browse `Interesting Books`, `Bad Metadata`, `Bookmarked & Reading in Moon+` (`100% Read`, `Unread <100%`, `Reading 1–99%`), `Highlights & Notes (.an)`, `Enriched Books`, `Missing / Text Cover`, `Enriched Duplicates`, `Needs Enriching`, `In Review`, `Quarantined`, `Audiobooks`, `Removed Protection (nodrm)`, `Packt Books`, `Moved to toMags`, `Recently Published (1 Yr)`, and `Amazon / Kindle+ / Audible` shelves.

### B. Conversion & Import Status Dashboard (`/mylibrary/status/`) & Unenriched Waterfall (`/mylibrary/unenrichedstatus/`)
- **1:1 Reconciled Enrichment Accounting & 3-Step Waterfall (`/mylibrary/unenrichedstatus/`):** Reconciles all `BOOK` items across `Verified Complete`, `Pending AI Batch (PENDING_AI_BATCH)`, `In Review / No Match / Excluded`, and `Left to Enrich` (`Missing Author` → `Has Author + Year` → `Has Author + No Year by 1st Filename Char`) with live `1h`/`6h`/`24h` Net Book Velocity & Estimate to Completion.
- **Gemini 50%-Off Batch API Queue & Up-Front Drop-Folder Sync:** Drop folders (`/toBooks`, `/toMags`, `/xtoAdult`) run at the start of every 4-hour cycle before backfill enrichment, while Batch AI jobs process in PostgreSQL `BookDB` (`gemini_batch_jobs` / `gemini_batch_items`).
- **Live Pipeline Activity Banner & Explorer:** Tracks `[IO-THROTTLE]` yield notices when NAS disk I/O spikes, next-scan countdown, clickable time-series history charts, configurable `U:\Media` path prefix, `PENDING_AI_BATCH` filtering, and Before/After Mix-and-Match Review approval.

### C. Gemini AI Usage & Spend Dashboard (`/mylibrary/ai-usage/`)
- Monitor daily cap progress, 7-day / 30-day / all-time USD cost & token spend, per-touchpoint status, Batch API queue stats, active model (`gemini-3.5-flash-lite` or `gemini-3.5-flash`), and pause/suspend automated or all AI calls immediately.

### D. External Network Security ([`catalog/security.py`](catalog/security.py))
- **Zero Friction on Home LAN (`WEB_AUTH_MODE=external`, `OPDS_AUTH_MODE=external`):** Direct LAN / Tailscale requests (`192.168.0.0/16`, `10.0.0.0/8`, `172.16.0.0/12`, `100.64.0.0/10`) open without login.
- **Automatic Protection Outside Your Network:** Browsers redirect (`HTTP 302`) to `/mylibrary/login/`; OPDS/API clients use HTTP Basic Auth or `X-API-Key` / `?api_key=`. `X-Forwarded-For` / `X-Real-IP` headers are trusted only when received from trusted LAN proxies, and brute-force lockouts block an IP for 15 minutes after 8 failed attempts.

---

## 2. OPDS 1.2 & Calibre Content Server (`http://192.168.1.43:8080/mylibrary/opds/?v=2`)

MyLibrary natively emulates an **OPDS 1.2 Catalog** and **Calibre Content Server** ([`catalog/opds.py`](catalog/opds.py)) for **Moon+ Reader**, KOReader, Calibre Sync, and PocketBook:
- Includes shelves for Interesting, Bad Metadata, Bookmarked & Reading, Amazon / Kindle+ / Audible, Packt Books (`/mylibrary/opds/packt/`), Tags, Enriched, Recent, Authors (A–Z), Formats, All Books, and OpenSearch (`/mylibrary/opds/search/?q=...`, supporting `+enrich`).
- Downloading any unenriched `.epub` or `.pdf` book automatically enriches it on the fly, updates PostgreSQL `BookDB`, and migrates matching Moon+ WebDAV `.po` and `.an` files cleanly.

---

## 3. Calibre & Moon+ Reader Sync Utility (`calibre_moon_sync.py`)

```powershell
python calibre_moon_sync.py moon-only --apply   # Update Moon+ WebDAV .po & .an files safely
python calibre_moon_sync.py pass1 --apply       # Pass 1: Snapshot bookmarks & tag books in Calibre
python calibre_moon_sync.py pass2 --apply       # Pass 2: Replace Calibre entries & write updated bookmarks
python calibre_moon_sync.py inspect-an "Death_s End"
```

---

## 4. Command-Line Interface (`mylibrary_cli.py`)

Run `python mylibrary_cli.py help` from anywhere (add `--json` to any command for JSON output):

```powershell
python mylibrary_cli.py status
python mylibrary_cli.py ai-usage
python mylibrary_cli.py unenriched-status
python mylibrary_cli.py search "Dune" --type BOOK --format EPUB --sort newest --limit 10
python mylibrary_cli.py book <UUID_or_ISBN>
python mylibrary_cli.py update-book <UUID> --authors "Frank Herbert" --pub-date 1965-08-01
python mylibrary_cli.py enrich <UUID_or_path> --extract-toc
python mylibrary_cli.py ai-expand <UUID_or_path> --mode all
python mylibrary_cli.py batch-ai-expand --limit 100 --scope all --wait
python mylibrary_cli.py fix-switched --wait
python mylibrary_cli.py toc <UUID> --extract
python mylibrary_cli.py batch-toc --folder Periodicals --limit 50 --wait
python mylibrary_cli.py duplicates --mode exact --format EPUB --page 1
python mylibrary_cli.py wishlist-check --title "Project Hail Mary" --author "Andy Weir"
python mylibrary_cli.py enrichments --status NEEDS_REVIEW --limit 20
python mylibrary_cli.py approve "U:\Media\books\...\Book.epub" --title "Custom Title" --isbn "978..."
python mylibrary_cli.py history --granularity hour --series SUCCESS
python mylibrary_cli.py logs --source both --lines 40 --grep "SUCCESS"
```

---

## 5. Model Context Protocol (MCP) Server (`mylibrary_mcp.py`)

`mylibrary_mcp.py` exposes **21 MCP tools and 3 resources** (`mylibrary://status`, `mylibrary://unenriched-waterfall`, `mylibrary://history/hourly`) over stdio JSON-RPC 2.0.

```json
{
  "mcpServers": {
    "mylibrary": {
      "command": "python",
      "args": ["c:\\path\\to\\MyLibrary\\mylibrary_mcp.py"],
      "env": {
        "MYLIBRARY_URL": "http://192.168.1.43:8080/mylibrary",
        "MYLIBRARY_PATH_PREFIX": "U:\\Media"
      }
    }
  }
}
```

---

## 6. Documentation Index

- **[User Documentation](documentation/user_documentation.md)** — Complete guide to the Web UI, Status & AI Usage Dashboards, Unenriched Waterfall + ETA, OPDS Server, Moon+ Reader Device Migration Plan, CLI, and MCP Server.
- **[Developer & Architecture Guide](documentation/developer_documentation.md)** — System architecture, PostgreSQL `BookDB` schemas, OPDS/Security internals, REST API specification, and scanner internals.
- **[Deployment Guide](documentation/deployment.md)** — Synology NAS DevStack Docker Compose deployment, mounts, Gunicorn worker hot-reload, and scanner loop setup.
- **[Catalog Server Settings](documentation/catalog_server.md)** — Quick OPDS, Web, CLI, and MCP connection settings.
- **[Scanner Performance & Efficiencies](documentation/efficiencies.md)** — Single-walk architecture, PostgreSQL state tracking, `[IO-THROTTLE]` contention guard, and Synology Drive notes.
- **[NAS Scanner Instructions](nas_scanner/documentation/instructions.md)** & **[NAS Scanner Technical Overview](nas_scanner/documentation/technical_overview.md)** — Standalone scanner container configuration and mechanics.
