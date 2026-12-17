# Instructions: Deploying the Synology NAS Scanner (`nas_scanner`)

This guide walks through deploying and operating the `nas_scanner` worker container alongside `mylibrary-web` on your Synology NAS (`192.168.1.43` / `devstack-net`).

---

## Prerequisites
* **Docker** and **Docker Compose** installed on the Synology NAS.
* Running `DevStack` network (`devstack-net`) hosting PostgreSQL `BookDB` and Nginx.

---

## Deployment Steps

### 1. Compose Service Configuration ([`docker-compose.yaml`](../docker-compose.yaml))
The standalone scanner service connects to `devstack-net`, mounts Synology `/volume1/...` media directories in read-write mode (needed for on-demand/automated EPUB/PDF metadata updates, drop-folder organization, and quarantine moves), and runs `docker_scanner_loop.py` on a 4-hour schedule:

```yaml
  scanner:
    build: .
    container_name: mylibrary_scanner
    restart: always
    environment:
      - SCAN_INTERVAL_HOURS=4
      - TZ=America/New_York
      - TIME_ZONE=America/New_York
    volumes:
      - ./config.json:/config/config.json
      - ./scanner_state.db:/app/scanner_state.db
      - ./logs:/app/logs
      - ./epubmeta:/app/epubmeta
      - ./orgperiodicals:/app/orgperiodicals
      - ./orgbooks:/app/orgbooks
      - ./utils:/app/utils
      - ./sync_files.py:/app/sync_files.py
      - ./docker_scanner_loop.py:/app/docker_scanner_loop.py
      - /volume1/common/Media/Books:/books
      - /volume1/common/Media/Books_bad:/books_bad
      - /volume1/common/Media/Periodicals:/periodicals
      - /volume1/common/Media/toMags:/toMags
      - /volume1/common/Media/toBooks:/toBooks
      - /volume1/jims_documents/Media/xAdult:/xAdult
      - /volume1/jims_documents/Media/xtoAdult:/xtoAdult
      - /volume1/common/Media/Audiobooks:/audiobooks
    networks:
      - default
```

### 2. Configure [`config.json`](../config.json)
* `server_url`: `http://mylibrary-web:8000`
* `database_url`: PostgreSQL `BookDB` connection string on `devstack-net` (`postgres://<user>:<password>@postgres:5432/BookDB`).
* `api_token`: Matching scanner Bearer token (`SCANNER_API_TOKEN` in Django settings).
* `scan_interval_hours`: `4`
* `epubmeta`: Configures `max_files` (`4000`), `max_daily_cost_usd` (`3.0`), `ai_batch_mode` (`true`), `gemini_model` (`gemini-3.5-flash-lite`), and `gemini_api_key`.
* **Important Bind-Mount Note:** Always edit `config.json` **in place** rather than replacing it with atomic rename (`mv tmp config.json`), because Docker single-file bind mounts track the original host inode.

### 3. Build, Launch & Verify
From the root repository directory (`/volume1/common/MyLibrary`):
```bash
docker compose up -d --build scanner
docker compose logs -f scanner
```

To trigger an immediate scan outside the 4-hour schedule, either click **Start Scan Now** on `http://192.168.1.43:8080/mylibrary/status/` or run:
```bash
docker exec mylibrary_scanner python sync_files.py
```
