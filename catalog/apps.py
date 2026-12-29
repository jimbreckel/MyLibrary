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
            time.sleep(4.0)
            try:
                from django.db import close_old_connections
                close_old_connections()
                # Pre-seed /audiobooks mtime marker if audiobooks are already synced so worker boots don't re-scan 1,076 folders
                mtime_marker = Path('/books_bad/.audiobooks_dir_mtime.txt') if Path('/books_bad').exists() else Path('/tmp/mylibrary_audiobooks_dir_mtime.txt')
                ab_dir = Path('/audiobooks')
                if ab_dir.exists() and not mtime_marker.exists():
                    try:
                        from .models import CatalogItem
                        if CatalogItem.objects.filter(item_type='AUDIOBOOK').exists():
                            mtime_marker.write_text(f"{ab_dir.stat().st_mtime:.6f}", encoding='utf-8')
                    except Exception:
                        pass
                from .store_availability import ensure_store_availability_daemon_running
                ensure_store_availability_daemon_running(force_check=True)
                try:
                    from .read_to_me import get_read_to_me_status
                    get_read_to_me_status(active_only=True)
                except Exception:
                    pass
            except Exception:
                pass
            finally:
                try:
                    from .pg_scanner_db import close_thread_scanner_db
                    close_thread_scanner_db()
                except Exception:
                    pass

        t = threading.Thread(target=_delayed_boot, name='store-avail-boot', daemon=True)
        t.start()
