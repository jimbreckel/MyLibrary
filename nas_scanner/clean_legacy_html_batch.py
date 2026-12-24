"""
Gentle, checkpointed overnight cleanup for legacy HTML/entity descriptions in BookDB.

Processes a bounded ctid heap-page window and at most `--max-updates` rows per run
in small unnest() batches with pauses between batches so daytime web traffic and WAL
stay completely unaffected.

Example (inside mylibrary-web container via Synology Task Scheduler at 3:15 AM):
    docker exec mylibrary-web python /app/nas_scanner/clean_legacy_html_batch.py
    docker exec mylibrary-web python /app/nas_scanner/clean_legacy_html_batch.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

RAW_HTML_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9:_-]*(?:\s[^<>]*?)?/?>")
ENTITY_RE = re.compile(
    r"&(?:lt|gt|nbsp|amp|quot|apos|hellip|mdash|ndash|rsquo|lsquo|rdquo|ldquo|[a-zA-Z]{2,10}|#[0-9]{1,6}|#x[0-9a-fA-F]{1,5});"
)
DEFAULT_CURSOR_PATH = Path("/tmp/legacy_html_cursor.json")
START_PAGE_DEFAULT = 20000  # Pages 0..20,000 already cleaned


def _setup_django():
    app_dir = str(Path(__file__).resolve().parent.parent)
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
    import django
    django.setup()


def _load_cursor(cursor_path: Path) -> dict:
    if cursor_path.exists():
        try:
            d = json.loads(cursor_path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {"next_page": START_PAGE_DEFAULT, "total_updated": 0, "runs": 0, "complete": False}


def _save_cursor(cursor_path: Path, state: dict) -> None:
    tmp = cursor_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, cursor_path)


def run_batch(
    cursor_path: Path,
    page_step: int = 2500,
    max_updates: int = 2500,
    batch_size: int = 300,
    pause_sec: float = 0.5,
    dry_run: bool = False,
) -> dict:
    _setup_django()
    from django.db import connection
    from catalog.models import clean_html_description

    state = _load_cursor(cursor_path)
    if state.get("complete") and not dry_run:
        print("COMPLETE — all pages already cleaned.")
        return {"ok": True, "complete": True, "updated": 0}

    with connection.cursor() as cur:
        cur.execute(
            "SELECT (pg_relation_size('catalog_catalogitem') / current_setting('block_size')::bigint)::int"
        )
        total_pages = int((cur.fetchone() or [0])[0] or 0) + 100

    p_start = int(state.get("next_page") or START_PAGE_DEFAULT)
    if p_start >= total_pages:
        state["complete"] = True
        if not dry_run:
            _save_cursor(cursor_path, state)
        print(f"COMPLETE — cursor {p_start:,} >= total_pages {total_pages:,}.")
        return {"ok": True, "complete": True, "updated": 0}

    p_end = min(total_pages, p_start + page_step)
    t0 = time.time()
    scanned = 0
    matched = 0
    updated = 0
    pending: list[tuple[str, str]] = []

    def flush():
        nonlocal updated
        if not pending or dry_run:
            pending.clear()
            return
        ids = [r[0] for r in pending]
        descs = [r[1] for r in pending]
        with connection.cursor() as ucur:
            ucur.execute(
                """
                UPDATE catalog_catalogitem AS ci
                SET description = v.new_desc
                FROM unnest(%s::uuid[], %s::text[]) AS v(id, new_desc)
                WHERE ci.id = v.id
                """,
                [ids, descs],
            )
        connection.commit()
        updated += len(pending)
        pending.clear()
        if pause_sec > 0:
            time.sleep(pause_sec)

    with connection.cursor() as rcur:
        rcur.execute(
            """
            SELECT id, description
            FROM catalog_catalogitem
            WHERE ctid >= %s::tid AND ctid < %s::tid
              AND description IS NOT NULL AND description <> ''
              AND (
                description LIKE '%%&lt;%%' OR description LIKE '%%&gt;%%'
                OR description ~* '</?[a-z][a-z0-9:_-]*(\\s[^<>]*?)?/?>'
                OR description ~ '&(lt|gt|nbsp|amp|quot|apos|hellip|mdash|ndash|rsquo|lsquo|rdquo|ldquo|[a-zA-Z]{2,10}|#[0-9]{1,6}|#x[0-9a-fA-F]{1,5});'
              )
            """,
            [f"({p_start},0)", f"({p_end},0)"],
        )
        rows = rcur.fetchall()

    for rid, desc in rows:
        scanned += 1
        if not (
            ("&lt;" in desc)
            or ("&gt;" in desc)
            or RAW_HTML_RE.search(desc)
            or ENTITY_RE.search(desc)
        ):
            continue
        cleaned = clean_html_description(desc, preserve_newlines=True)
        if cleaned == desc:
            continue
        matched += 1
        pending.append((str(rid), cleaned))
        if len(pending) >= batch_size:
            flush()
        if matched >= max_updates:
            break

    flush()
    elapsed = round(time.time() - t0, 2)
    summary = {
        "ok": True,
        "dry_run": dry_run,
        "page_start": p_start,
        "page_end": p_end,
        "total_pages": total_pages,
        "scanned": scanned,
        "matched": matched,
        "updated": updated,
        "elapsed_sec": elapsed,
        "complete": p_end >= total_pages and matched < max_updates,
    }
    if not dry_run:
        state["next_page"] = p_end if matched < max_updates else p_start + max(250, page_step // 2)
        state["total_updated"] = int(state.get("total_updated") or 0) + updated
        state["runs"] = int(state.get("runs") or 0) + 1
        state["last_run_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        state["complete"] = bool(summary["complete"])
        _save_cursor(cursor_path, state)
    print(json.dumps(summary))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Gentle overnight legacy HTML description cleaner")
    parser.add_argument("--cursor", default=str(DEFAULT_CURSOR_PATH))
    parser.add_argument("--page-step", type=int, default=2500)
    parser.add_argument("--max-updates", type=int, default=2500)
    parser.add_argument("--batch-size", type=int, default=300)
    parser.add_argument("--pause-sec", type=float, default=0.5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    run_batch(
        cursor_path=Path(args.cursor),
        page_step=args.page_step,
        max_updates=args.max_updates,
        batch_size=args.batch_size,
        pause_sec=args.pause_sec,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
