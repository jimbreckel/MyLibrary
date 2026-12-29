"""
Gunicorn configuration for MyLibrary (`mylibrary-web`).

Binds `0.0.0.0:8000` immediately (`preload_app = False`) so restarts have near-zero downtime,
while non-blocking disk summary counts + staggered background cache hydration serve HTTP 200
in sub-second time right from worker startup.
"""

import os
import threading
import time
from pathlib import Path

bind = "0.0.0.0:8000"
worker_class = "gthread"
workers = 3
threads = 8
timeout = 180
graceful_timeout = 30
keepalive = 5
max_requests = 25000
max_requests_jitter = 2500
preload_app = False


def post_fork(server, worker):
    os.environ["MYLIBRARY_GUNICORN_WORKER_AGE"] = str(getattr(worker, "age", 0) or 0)
    try:
        from catalog.pg_scanner_db import close_thread_scanner_db
        close_thread_scanner_db()
    except Exception:
        pass
