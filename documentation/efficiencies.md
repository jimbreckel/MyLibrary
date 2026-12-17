# MyLibrary — Sync Scanner Performance & Efficiencies

This document outlines the performance optimizations implemented in [`nas_scanner/sync_files.py`](../nas_scanner/sync_files.py) (and [`scanner/sync_files.py`](../scanner/sync_files.py)) to scan, organize, enrich, and synchronize **1.7M+ files** efficiently on the Synology NAS without saturating disk I/O or memory.

---

## 1. Core Single-Walk & PostgreSQL `BookDB` Architecture

Rather than scanning directories twice (once to index files and again to find enrichment candidates), `sync_files.py` performs a single walk per root library and tracks all file state directly in PostgreSQL `BookDB` (`file_states`, `processed_files`, `metadata_cache`, `gemini_batch_jobs`).

```mermaid
graph TD
    A["1. Drop-Folder Sync (/toBooks, /toMags, /xtoAdult)"] --> B["2. Single os.walk() + BookDB file_states Filter"]
    B -->|"Adaptive [IO-THROTTLE] Guard"| C["3. Priority Enrichment (new_enrich_candidates -> backfill up to max_files=4000)"]
    C -->|"ProcessPoolExecutor + Chunked 250-File Sync"| D["4. Concurrent /api/sync/file/ & /api/sync/cleanup/"]
    D --> E[("PostgreSQL BookDB")]
```

---

## 2. Key Optimization Phases

### Phase 1: Drop-Folder Organization First
* `/toBooks`, `/toMags`, and `/xtoAdult` are organized at the start of every 4-hour cycle, immediately synced to `BookDB`, and pruned so newly added periodicals appear in the catalog right away without waiting behind large `/books` backfill batches.

### Phase 2: Indexed State Filtering & `[IO-THROTTLE]` Disk Contention Guard
* **Minimal Stat Filtering**: Compares path, size, and `mtime` against PostgreSQL `file_states` to skip unchanged files in memory without reading or SHA-256 hashing them.
* **Adaptive `[IO-THROTTLE]` Pause/Yield (`_maybe_yield_for_nas_io`)**: Monitors directory-walk and deleted-path stat latency. When Synology volume contention spikes (e.g., during Synology Drive indexing, Btrfs defragmentation, or Data Scrubbing), the scanner logs `[IO-THROTTLE]` and briefly pauses/yields until disk latency returns to normal so Nginx and web UI queries remain responsive.

### Phase 3: Parallel Metadata Extraction & Chunked Concurrent Uploads
* **CPU-Bound Parsing**: Uses a `ProcessPoolExecutor` to parse EPUB/PDF/MOBI headers and hashes in parallel (with sequential fallback).
* **Bounded Chunks & Concurrent HTTP**: Extracts and uploads changed files in 250-file chunks via `ThreadPoolExecutor(max_workers=8)`, keeping peak container memory well inside `mylibrary_scanner`'s `3584m` ceiling.

### Phase 4: Prioritized Enrichment & Gemini 50%-Off Batch API
* New/modified files jump ahead of the backfill queue (`new_enrich_candidates` before `backfill_enrich_candidates`, capped at `max_files: 4000` per cycle).
* Unknown-ISBN/ambiguous candidates can be queued asynchronously into `PENDING_AI_BATCH` (`gemini_batch_jobs` / `gemini_batch_items` in `BookDB`) and harvested in memory-safe 700-item waves at 50% batch pricing within `max_daily_cost_usd`.

---

## 3. PostgreSQL `BookDB` Sharing & Failover
* Both `mylibrary-web` and `mylibrary_scanner` read and write the shared `BookDB` tables over `devstack-net`, eliminating multi-writer SQLite lock contention.
* If `BookDB` is temporarily unavailable during a restart, [`catalog/pg_scanner_db.py`](../catalog/pg_scanner_db.py) retries automatically after a 30-second cooldown instead of permanently latching fallback state.
