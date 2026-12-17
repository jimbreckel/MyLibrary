# Deployment Guide: Synology NAS & DevStack Multi-Container Setup

This document details the production container architecture of **MyLibrary** running on the Synology NAS (`192.168.1.43`) alongside the shared **DevStack** infrastructure (`PostgreSQL BookDB`, `Nginx` reverse proxy on port `8080`).

---

## 1. System Architecture

Both `mylibrary-web` and `mylibrary_scanner` mount the NAS media shares directly in read-write mode (so on-demand enrichment, cover healing, retag/move operations, and scanner pruning operate against live storage) and share a single PostgreSQL database (`BookDB`) over the external `devstack-net` Docker network.

```mermaid
graph TD
    subgraph Synology NAS Host Storage
        Books["/volume1/common/Media/Books, Periodicals, toBooks, toMags"]
        XMedia["/volume1/jims_documents/Media/xAdult, xtoAdult"]
        Audio["/volume1/common/Media/Audiobooks & Videos"]
        WebDAV["/volume1/common/webdav"]
    end

    subgraph DevStack Docker Network ("devstack-net")
        Nginx["Nginx Gateway (:8080/mylibrary/)"] --> Web["mylibrary-web (Django 6.0.7 + Gunicorn :8000)"]
        Web <--> PG[("PostgreSQL BookDB :5432")]
        Scanner["mylibrary_scanner (4-hour loop)"] <--> PG
        Scanner -->|"REST Sync & Cleanup"| Web
    end

    Books --> Web
    Books --> Scanner
    XMedia --> Web
    XMedia --> Scanner
    Audio --> Web
    Audio --> Scanner
    WebDAV --> Web
```

---

## 2. Container Roles & Configuration

### A. Web & API Service (`mylibrary-web` in [`docker-compose.yml`](../docker-compose.yml))
- **Runtime:** Django `6.0.7` (Python `3.13`), DRF, `psycopg`, served by Gunicorn:
  ```bash
  gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 6 --timeout 180 --max-requests 1500 --max-requests-jitter 200 core.wsgi:application
  ```
- **Memory Limit:** `6144m` (`DEBUG=True` intentionally enabled so `core/urls.py` serves `/static/` and `/media/` directly without a separate static file server).
- **Host Port:** `8000:8000` (proxied externally via DevStack Nginx at `http://192.168.1.43:8080/mylibrary/`).
- **Volume Mounts:**
  - `.` → `/app` (live mirrored code from `\\192.168.1.43\common\MyLibrary`)
  - `/volume1/common/Media/Books` → `/books` (RW)
  - `/volume1/common/Media/Books_bad` → `/books_bad` (RW, quarantine & duplicate archive)
  - `/volume1/common/Media/Periodicals` → `/periodicals` (RW)
  - `/volume1/common/Media/toMags` → `/toMags` (RW)
  - `/volume1/common/Media/toBooks` → `/toBooks` (RW)
  - `/volume1/jims_documents/Media/xAdult` → `/xAdult` (RW)
  - `/volume1/jims_documents/Media/xtoAdult` → `/xtoAdult` (RW)
  - `/volume1/common/Media/Audiobooks` → `/audiobooks` (RO in `web`, RW in `scanner`)
  - `/volume1/common/Media/Videos` → `/videos` (RO)
  - `/volume1/common/webdav` → `/webdav` (RW, Moon+ Reader `.po`/`.an` migration)

### B. NAS Scanner & Enricher Service (`mylibrary_scanner`)
- **Schedule:** `SCAN_INTERVAL_HOURS=4` (`docker_scanner_loop.py`).
- **Memory Limit:** `3584m`.
- **Single-Source Database (`BookDB`):** Scanner file state (`file_states`), enrichment results (`processed_files`), metadata cache (`metadata_cache`), Gemini Batch jobs (`gemini_batch_jobs` / `gemini_batch_items`), and daily AI spend (`ai_usage_daily`) are stored directly in PostgreSQL `BookDB` (with legacy `scanner_state.db` mounted only for fallback compatibility).
- **Live Config Reload Warning:** Both `mylibrary-web` and `mylibrary_scanner` read `nas_scanner/config.json`. Always **edit `config.json` in place** rather than atomic temp-file renames, because single-file Docker bind mounts track the original host inode.

---

## 3. Operational Commands

### Starting / Rebuilding Containers
```bash
cd /volume1/common/MyLibrary
docker compose up -d
# Rebuild after dependency changes in requirements.txt or nas_scanner/requirements.txt:
docker compose up -d --build
```

### Hot-Reloading Python / Template Changes (No Container Restart Needed)
When mirroring updated `.py`, `.html`, `.js`, or `.css` files to `\\192.168.1.43\common\MyLibrary\`, gracefully reload Gunicorn workers from the LAN in ~2 seconds:
```bash
curl "http://192.168.1.43:8080/mylibrary/api/suggest/?reload_workers=1"
# Expected: {"reloaded": true, ...}
```

### NAS Disk I/O & Synology Drive Note
- Heavy background tasks on the Synology volume (such as **Synology Drive indexing**, Btrfs **File System Defragmentation**, or **Data Scrubbing**) can cause temporary `[IO-THROTTLE]` warnings in `scanner.log` or HTTP `502` timeouts during large directory walks. Pause or schedule Synology volume maintenance overnight if `[IO-THROTTLE]` pauses appear frequently.
