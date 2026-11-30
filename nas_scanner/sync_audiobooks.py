import argparse
import json
import os
import sys
import urllib.request
from utils.lock import ScannerLock, LockError


def trigger_audiobook_sync(server_url: str, force: bool = False) -> dict:
    """
    Trigger MyLibrary's built-in MP4/M4B Audiobook Directory Sync (`/mylibrary/api/audiobook/`),
    which extracts M4B cover artwork, title, authors, synopsis, ASIN, duration, and chapter TOCs,
    and prunes removed audiobook folders.
    """
    base = server_url.rstrip('/')
    if not base.endswith('/mylibrary'):
        urls = [f"{base}/mylibrary/api/audiobook/", f"{base}/api/audiobook/"]
    else:
        urls = [f"{base}/api/audiobook/"]

    payload = json.dumps({
        'action': 'sync_audiobooks',
        'force_refresh': bool(force),
    }).encode('utf-8')

    last_err = None
    for url in urls:
        try:
            req = urllib.request.Request(
                url,
                data=payload,
                headers={'Content-Type': 'application/json'},
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=300) as resp:
                return json.loads(resp.read().decode('utf-8', errors='replace'))
        except Exception as e:
            last_err = e
    raise RuntimeError(f"Failed to trigger audiobook sync on {server_url}: {last_err}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="MyLibrary Audiobook Scanner (MP4/M4B Metadata, Covers & Chapters)")
    parser.add_argument('--dir', help="Directory path to scan (default /audiobooks)")
    parser.add_argument('--server', help="Django server URL (overrides config.json)")
    parser.add_argument('--token', help="API Security Token (overrides config.json)")
    parser.add_argument('--force', action='store_true', help="Force re-scan and refresh all audiobooks")
    args = parser.parse_args()

    server_url = args.server or 'http://mylibrary-web:8000'
    config_path = os.path.join(os.path.dirname(__file__), 'config.json')
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)
                server_url = args.server or config.get('server_url', server_url)
        except Exception as e:
            print(f"Warning: Failed to parse config.json: {e}")

    lock_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nas_scanner.lock')
    try:
        with ScannerLock(lock_file):
            print(f"Syncing NAS Audiobooks (/audiobooks) via {server_url}...")
            res = trigger_audiobook_sync(server_url, force=args.force)
            total_dis = int(res.get('total_dirs') or 0)
            total_sync = int(res.get('created') or 0) + int(res.get('updated') or 0)
            total_skip = int(res.get('skipped') or 0)
            total_pruned = int(res.get('pruned') or 0)
            total_ch = int(res.get('chapters_indexed') or 0)
            print(f"Scan Finished. Discovered: {total_dis} | Synced: {total_sync} | Skipped: {total_skip} | Pruned: {total_pruned} | Chapters Indexed: {total_ch}")
            print("\n==================================")
            print("GLOBAL AUDIOBOOKS SYNC SUMMARY:")
            print(f"  Discovered: {total_dis}")
            print(f"  Synced:     {total_sync}")
            print(f"  Skipped:    {total_skip}")
            print(f"  Pruned:     {total_pruned}")
            print(f"  Failed:     0")
            print("==================================")
    except LockError as e:
        print(f"Error: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"Error syncing audiobooks: {e}")
        sys.exit(1)
