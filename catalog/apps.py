import os
import sys
import threading
import time
from pathlib import Path
from django.apps import AppConfig


class CatalogConfig(AppConfig):
    name = 'catalog'

    def ready(self):
        # Auto-ensure the throttled store-availability background daemon is running inside the NAS web container
        if os.name == 'nt' or not Path('/books').exists():
            return
        argv_str = ' '.join(sys.argv).lower()
        if any(cmd in argv_str for cmd in ('check_store_availability', 'collectstatic', 'makemigrations', 'migrate', 'shell', 'test')):
            return

        def _delayed_boot():
            time.sleep(6.0)
            try:
                from django.db import close_old_connections
                from .store_availability import ensure_store_availability_daemon_running
                close_old_connections()
                ensure_store_availability_daemon_running(force_check=True)
            except Exception:
                pass

        t = threading.Thread(target=_delayed_boot, name='store-avail-boot', daemon=True)
        t.start()
