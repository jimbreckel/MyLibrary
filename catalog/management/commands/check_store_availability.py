"""
Prioritized Background Daemon & CLI Command for Amazon Kindle+, Kindle+ w/ Audiobook,
and Audible Purchasability Checking.

Usage:
  python manage.py check_store_availability --daemon
  python manage.py check_store_availability --limit 25
  python manage.py check_store_availability --item-id <uuid>
"""

from __future__ import annotations

import os
import random
import time
from pathlib import Path
from typing import Any, Optional

import requests
from django.core.management.base import BaseCommand
from django.db import close_old_connections, connection
from django.utils import timezone

from catalog.models import CatalogItem
from catalog.store_availability import (
    check_and_save_item_store_availability,
    ensure_store_availability_tables,
    select_next_unchecked_books_batch,
)


def _acquire_exclusive_worker_lock():
    """Acquire an OS-level exclusive non-blocking flock so two daemon workers never overlap."""
    if os.name == 'nt':
        return None
    import fcntl
    lock_dir = Path('/books_bad') if Path('/books_bad').exists() else Path('/tmp')
    lock_file = lock_dir / '.store_avail_worker.lock'
    fh = open(lock_file, 'a+', encoding='utf-8')
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        return fh
    except OSError:
        fh.close()
        return False


class Command(BaseCommand):
    help = (
        "Checks eligible BOOK catalog items (not already Kindle+, Kindle+ w/ Audio, or linked to an Audiobook) "
        "against Amazon Kindle+ and Audible, saving flags to catalog_book_availability."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--daemon',
            action='store_true',
            help='Run continuously as a polite, throttled background worker prioritized by Interesting -> Bookmarked -> Recent -> All.',
        )
        parser.add_argument(
            '--limit',
            type=int,
            default=20,
            help='Number of books to check in one-shot mode (ignored when --daemon is set).',
        )
        parser.add_argument(
            '--item-id',
            type=str,
            default='',
            help='Check a single CatalogItem UUID immediately and exit.',
        )
        parser.add_argument(
            '--delay',
            type=float,
            default=2.0,
            help='Polite delay (seconds) between items in one-shot --limit mode.',
        )

    def handle(self, *args, **options):
        ensure_store_availability_tables()
        sess = requests.Session()

        single_id = (options.get('item_id') or '').strip()
        if single_id:
            item = CatalogItem.objects.filter(id=single_id).first()
            if not item:
                self.stderr.write(self.style.ERROR(f"CatalogItem not found: {single_id}"))
                return
            res = check_and_save_item_store_availability(item, check_amazon=True, session=sess)
            self.stdout.write(self.style.SUCCESS(f"Checked '{item.title}': {res}"))
            return

        if not options.get('daemon'):
            limit = max(1, int(options.get('limit') or 20))
            delay_s = max(0.8, float(options.get('delay') or 2.0))
            tier, batch = select_next_unchecked_books_batch(limit=limit)
            self.stdout.write(f"[One-Shot] Tier='{tier}' | Selected {len(batch)} book(s)")
            for idx, item in enumerate(batch, start=1):
                res = check_and_save_item_store_availability(item, check_amazon=True, session=sess)
                av = res.get('availability') or {}
                flags = []
                if av.get('is_kindle_plus_audio'):
                    flags.append('KU+Audio')
                elif av.get('is_kindle_plus'):
                    flags.append('KU')
                if av.get('is_audible_purchasable'):
                    flags.append(f"Audible({av.get('audible_price') or 'Buy'})")
                flag_str = ', '.join(flags) if flags else ('SKIPPED' if res.get('skipped') else 'none')
                self.stdout.write(f"  [{idx}/{len(batch)}] {item.title[:65]} -> {flag_str}")
                if res.get('throttled'):
                    self.stderr.write(self.style.WARNING("Amazon rate-limit detected; stopping one-shot batch politely."))
                    break
                if idx < len(batch):
                    time.sleep(delay_s)
            return

        # Daemon mode: acquire singleton flock
        lock_fh = _acquire_exclusive_worker_lock()
        if lock_fh is False:
            self.stdout.write("Another check_store_availability --daemon instance already holds the lock. Exiting.")
            return

        my_pid = os.getpid()
        self.stdout.write(self.style.SUCCESS(f"[StoreAvailabilityDaemon] Started PID={my_pid}"))

        def _read_worker_cfg():
            close_old_connections()
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT enabled, delay_min_sec, delay_max_sec, amz_cooldown_until
                      FROM catalog_book_availability_worker
                     WHERE id = 1
                    """
                )
                return cur.fetchone()

        def _update_worker_state(
            status: str,
            tier: Optional[str] = None,
            title: Optional[str] = None,
            inc_checked: int = 0,
            set_cooldown_min: int = 0,
            last_error: Optional[str] = None,
        ):
            close_old_connections()
            sets = [
                'worker_pid = %s',
                'worker_status = %s',
                'heartbeat_at = CURRENT_TIMESTAMP',
                'updated_at = CURRENT_TIMESTAMP',
            ]
            params: list[Any] = [my_pid, status]
            if tier is not None:
                sets.append('current_tier = %s')
                params.append(tier[:64])
            if title is not None:
                sets.append('current_title = %s')
                params.append(title[:300])
            if inc_checked > 0:
                sets.append('checked_session = checked_session + %s')
                params.append(int(inc_checked))
            if set_cooldown_min > 0:
                sets.append(f"amz_cooldown_until = CURRENT_TIMESTAMP + INTERVAL '{int(set_cooldown_min)} minutes'")
            if last_error is not None:
                sets.append('last_error = %s')
                params.append(last_error[:500])
            with connection.cursor() as cur:
                cur.execute(
                    f"UPDATE catalog_book_availability_worker SET {', '.join(sets)} WHERE id = 1",
                    params,
                )

        while True:
            try:
                cfg = _read_worker_cfg()
                if not cfg:
                    ensure_store_availability_tables()
                    time.sleep(5.0)
                    continue

                enabled, d_min, d_max, cooldown_until = (
                    bool(cfg[0]),
                    max(1.5, float(cfg[1] or 3.5)),
                    max(2.5, float(cfg[2] or 6.0)),
                    cfg[3],
                )
                if d_max < d_min:
                    d_max = d_min + 1.0

                if not enabled:
                    _update_worker_state('PAUSED', title='')
                    time.sleep(6.0)
                    continue

                now_utc = timezone.now()
                if cooldown_until and cooldown_until > now_utc:
                    rem_s = int((cooldown_until - now_utc).total_seconds())
                    _update_worker_state('AMZ_COOLDOWN', title=f'Cooling down ({max(1, rem_s // 60)}m remaining)')
                    time.sleep(min(20.0, max(5.0, float(rem_s))))
                    continue

                tier, batch = select_next_unchecked_books_batch(limit=15)
                if not batch:
                    _update_worker_state('SLEEPING_DONE', tier='Completed', title='All eligible catalog books checked')
                    time.sleep(120.0)
                    continue

                for item in batch:
                    cfg_inner = _read_worker_cfg()
                    if cfg_inner and not bool(cfg_inner[0]):
                        _update_worker_state('PAUSED', title='')
                        break

                    _update_worker_state('RUNNING', tier=tier, title=item.title or '')
                    res = check_and_save_item_store_availability(item, check_amazon=True, session=sess)

                    if res.get('throttled'):
                        self.stderr.write(
                            f"[StoreAvailabilityDaemon] Amazon rate-limit detected on '{item.title[:50]}' — entering 20m polite cooldown."
                        )
                        _update_worker_state(
                            'AMZ_COOLDOWN',
                            tier=tier,
                            title=item.title or '',
                            set_cooldown_min=20,
                            last_error='Amazon rate-limit detected — automatic 20m polite cooldown active',
                        )
                        # Reset session cookies before next post-cooldown attempt
                        sess.close()
                        sess = requests.Session()
                        break

                    _update_worker_state('RUNNING', tier=tier, title=item.title or '', inc_checked=1, last_error='')
                    if not res.get('skipped'):
                        time.sleep(random.uniform(d_min, d_max))

            except KeyboardInterrupt:
                _update_worker_state('STOPPED', title='')
                break
            except Exception as exc:
                try:
                    _update_worker_state('ERROR_RETRY', last_error=str(exc))
                except Exception:
                    pass
                time.sleep(15.0)
