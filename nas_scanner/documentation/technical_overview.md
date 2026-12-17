# Technical Overview: NAS Scanner (`nas_scanner`)

This document outlines the architecture, data flows, and mechanics employed by the `nas_scanner` worker container.

---

## System Architecture

`nas_scanner` crawls the mounted NAS shares, organizes incoming drop folders, executes `epubmeta` enrichment and Gemini Batch API harvesting, shares state directly in PostgreSQL `BookDB`, and notifies `mylibrary-web` via authenticated REST sync endpoints.

```text
+-------------------------------------------------------------------+
|                        SYNOLOGY NAS (DevStack)                    |
|                                                                   |
|   /books, /periodicals, /toBooks, /toMags, /xAdult, /audiobooks   |
|                              | (RW Volume Mounts)                 |
|                              v                                    |
|   +-----------------------------------------------------------+   |
|   |               mylibrary_scanner Container                 |   |
|   |                 docker_scanner_loop.py (4h)               |   |
|   |   1. Drop folders: orgbooks / orgperiodicals              |   |
|   |   2. sync_files.py ([IO-THROTTLE] guarded os.walk)        |   |
|   |   3. epubmeta EnrichmentSession (max_files=4000 / Batch)  |   |
|   |   4. sync_audiobooks.py (M4B / MP3 directories)           |   |
|   +--------------+----------------------------+---------------+   |
|                  | REST Sync (/api/sync/...)  | Direct SQL        |
|                  v                            v                   |
|   +--------------+-------+        +-----------+---------------+   |
|   |  mylibrary-web App   |<------>|    PostgreSQL BookDB      |   |
|   +----------------------+        +---------------------------+   |
+-------------------------------------------------------------------+
```

---

## Scanning & Enrichment Mechanics

### 1. Drop-Folder Organization First
At the start of every 4-hour cycle, `/toBooks`, `/toMags`, and `/xtoAdult` are organized (`orgbooks` / `orgperiodicals`), immediately uploaded to `BookDB`, and pruned so newly added periodicals and books show up promptly.

### 2. PostgreSQL `BookDB` State Tracking & `[IO-THROTTLE]` Guard
* Incremental change detection queries `file_states` (`filepath`, `modified_at`, `size`, `hash`) in PostgreSQL `BookDB` (with fallback local cache support). Unchanged files are skipped without hashing or opening.
* When NAS disk latency spikes (e.g., Synology Drive indexing, Btrfs defragmentation, or Data Scrubbing), `_maybe_yield_for_nas_io` emits `[IO-THROTTLE]` notices in `scanner.log` and briefly yields so web requests stay fast.

### 3. `epubmeta` Enrichment & Gemini Batch API
* Eligible `.epub` (and flagged PDF) files are prioritized (`new_enrich_candidates` before `backfill_enrich_candidates`, up to `max_files: 4000` per cycle).
* `GeminiBookExtractor` maps forward model aliases (`gemini-2.5-*` / `gemini-3.8-flash` → `gemini-3.5-flash*`), respects `max_daily_cost_usd` (`$3.00/day` for automated runs), and tracks pending Gemini 50%-Off Batch jobs in `gemini_batch_jobs` / `gemini_batch_items` (`PENDING_AI_BATCH`).

### 4. Audiobook Directory Mapping
* `sync_audiobooks.py` scans `/audiobooks` (`recursive: false` directory mapping and audio metadata) so audiobook titles appear under `AUDIOBOOK` in `BookDB` alongside Moon+/WebDAV playback bookmarks.

---

## REST API Integration (`Authorization: Bearer <SCANNER_API_TOKEN>`)

* `POST /mylibrary/api/sync/file/`: Upserts file location (`FileLocation`), SHA-256 hash, cover thumbnail, and catalog metadata (`CatalogItem`).
* `POST /mylibrary/api/sync/cleanup/`: Sends active paths per library so deleted/moved `FileLocation` rows (and orphaned `CatalogItem` records) are pruned in batches.
* `GET /mylibrary/api/sync/cache/`: Pulls curated `BookDB` skip-hashes and enrichment cache records.
