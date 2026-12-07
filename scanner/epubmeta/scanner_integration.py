"""Unified single-pass integration between epubmeta and MyLibrary's sync_files.py scanner."""

from __future__ import annotations
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .exceptions import RateLimitExceededError
from .external_dbs import (
    MyLibraryClient,
    ScannerStateBridge,
    seed_cache_from_calibre_db,
)
from .isbn.ai_extractor import GeminiBookExtractor
from .processor import BookProcessor
from .providers.aggregator import MetadataAggregator
from .providers.amazon_goodreads import AmazonGoodreadsProvider
from .providers.google_books import GoogleBooksProvider
from .providers.open_library import OpenLibraryProvider
from .readers import SUPPORTED_EXTENSIONS
from .state import StateTracker
from .throttler import Throttler

logger = logging.getLogger(__name__)


def _ensure_file_logger(log_file_path: Optional[str]) -> None:
    if not log_file_path:
        return
    try:
        lp = Path(log_file_path)
        lp.parent.mkdir(parents=True, exist_ok=True)
        root_logger = logging.getLogger("epubmeta")
        root_logger.setLevel(logging.INFO)
        abs_lp = str(lp.resolve())
        has_handler = any(
            isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", None) == abs_lp
            for h in root_logger.handlers
        )
        if not has_handler:
            fh = logging.FileHandler(lp, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
            root_logger.addHandler(fh)
    except Exception as e:
        logger.debug("Could not attach epubmeta file logger (%s): %s", log_file_path, e)


class EnrichmentSession:
    """
    Coordinates single-pass metadata enrichment inside MyLibrary's `sync_files.py`.
    Consolidates state tracking into `scanner_state.db` and avoids a second directory walk.
    """

    def __init__(
        self,
        scanner_db_path: str | Path,
        server_url: str,
        api_token: str,
        epubmeta_config: Optional[Dict[str, Any]] = None,
        calibre_libraries: Optional[List[Dict[str, Any]]] = None,
    ):
        self.cfg = epubmeta_config or {}
        self.enabled = bool(self.cfg.get("enabled", False))
        self.scanner_db_path = Path(scanner_db_path).resolve()
        self.server_url = server_url
        self.api_token = api_token

        self.ignore_pdfs = bool(self.cfg.get("ignore_pdfs", True))
        self.pdf_only = bool(self.cfg.get("pdf_only", False))
        self.pdf_require_isbn = bool(self.cfg.get("pdf_require_isbn", True))
        self.skip_complete = bool(self.cfg.get("skip_complete", True))
        self.retry_failed = bool(self.cfg.get("retry_failed", False))
        self.backup = bool(self.cfg.get("backup", True))
        self.update_cover = bool(self.cfg.get("update_cover", False))
        self.min_confidence = float(self.cfg.get("min_confidence", 0.50))
        raw_max_files = int(self.cfg["max_files"]) if self.cfg.get("max_files") else None
        if raw_max_files == 2500:
            raw_max_files = 4000
        self.max_files: Optional[int] = raw_max_files
        self.delay = float(self.cfg.get("delay", 0.15))
        self.ai_delay = float(self.cfg.get("ai_delay", 1.5))
        self.batch_size = int(self.cfg.get("batch_size", 50))
        self.batch_pause = float(self.cfg.get("batch_pause", 1.0))
        self.ai_batch_mode = bool(self.cfg.get("ai_batch_mode", True))
        self.ai_describe_no_match = bool(self.cfg.get("ai_describe_no_match", False))

        self.allowed_exts: Set[str] = set(SUPPORTED_EXTENSIONS)
        if self.ignore_pdfs:
            self.allowed_exts.discard(".pdf")
        if self.pdf_only:
            self.allowed_exts = {".pdf"}

        self.quarantine_dir: Optional[Path] = (
            Path(self.cfg["quarantine_dir"]) if self.cfg.get("quarantine_dir") else None
        )
        self.backup_dir: Optional[Path] = (
            Path(self.cfg["backup_dir"]) if self.cfg.get("backup_dir") else None
        )

        self.tracker: Optional[StateTracker] = None
        self.scanner_bridge: Optional[ScannerStateBridge] = None
        self.mylibrary_client: Optional[MyLibraryClient] = None
        self.processed_map: Dict[str, str] = {}
        self.skipped_by_mylibrary_count = 0
        self.skipped_by_state_count = 0

        if not self.enabled:
            return

        _ensure_file_logger(self.cfg.get("log_file", "logs/epubmeta.log"))

        # Use unified scanner_state.db for both file_states and epubmeta tables (processed_files, metadata_cache)
        self.tracker = StateTracker(self.scanner_db_path)
        self.scanner_bridge = ScannerStateBridge(self.scanner_db_path)

        # Auto-migrate legacy .epubmeta_state.db if present
        legacy_db_str = self.cfg.get("state_db")
        if legacy_db_str:
            migrated_p, migrated_c = self.tracker.migrate_legacy_epubmeta_db(Path(legacy_db_str))
            if migrated_p or migrated_c:
                print(
                    f"  [epubmeta] Migrated legacy state DB ({legacy_db_str} -> {self.scanner_db_path.name}): "
                    f"{migrated_p} processed file(s), {migrated_c} cached book(s).",
                    flush=True,
                )

        # Seed cache and skip sets from MyLibrary BookDB
        if self.server_url and self.api_token:
            self.mylibrary_client = MyLibraryClient(
                server_url=self.server_url,
                api_token=self.api_token,
            )
            seeded_ml, skip_reg = self.mylibrary_client.pull_and_seed_cache(
                tracker=self.tracker,
                skip_complete=self.skip_complete,
            )
            if seeded_ml or skip_reg:
                print(
                    f"MyLibrary BookDB: seeded {seeded_ml} curated book(s) into local cache; "
                    f"registered {skip_reg} corrupt/DRM/complete file(s) to skip.",
                    flush=True,
                )

        # Seed from configured Calibre libraries if present
        if calibre_libraries:
            cal_seeded = 0
            for lib in calibre_libraries:
                lib_path = lib.get("path")
                if lib_path and os.path.exists(lib_path):
                    cal_seeded += seed_cache_from_calibre_db(Path(lib_path), self.tracker)
            if cal_seeded:
                print(
                    f"Calibre metadata.db: seeded {cal_seeded} curated book(s) into local cache.",
                    flush=True,
                )

        self.processed_map = self.tracker.load_processed_status_map()

    def get_excluded_dirs(self) -> Set[str]:
        """Return lowercase directory names to exclude during os.walk."""
        excluded = {
            "_quarantine",
            "quarantine",
            "bak",
            "books_bad",
            "@eadir",
            "#recycle",
            ".recycle",
            "$recycle.bin",
            ".appledouble",
            ".trashes",
            ".spotlight-v100",
        }
        for d in self.cfg.get("exclude_dirs", []):
            if d and str(d).strip():
                excluded.add(str(d).strip().lower())
        if self.quarantine_dir:
            excluded.add(self.quarantine_dir.name.lower())
        if self.backup_dir:
            excluded.add(self.backup_dir.name.lower())
        return excluded

    def is_eligible_for_enrichment(
        self,
        abspath: str,
        cached_hash: Optional[str] = None,
        force: bool = False,
    ) -> bool:
        """
        Check during the single os.walk pass whether a file should be queued for epubmeta enrichment.
        """
        if not self.enabled:
            return False
        ext = os.path.splitext(abspath)[1].lower()
        if ext not in self.allowed_exts:
            return False
        if force:
            return True

        excl_dirs = self.get_excluded_dirs()
        if excl_dirs:
            path_parts = [seg.lower() for seg in Path(abspath).parent.parts if seg]
            if any(seg in excl_dirs for seg in path_parts):
                return False

        if self.mylibrary_client:
            skip_ml, _ = self.mylibrary_client.should_skip_file(
                Path(abspath),
                sha256_hash=cached_hash,
                skip_complete=self.skip_complete,
            )
            if skip_ml:
                self.skipped_by_mylibrary_count += 1
                return False

        if self.processed_map:
            status = StateTracker.lookup_status_in_map(abspath, self.processed_map)
            if status in ("SUCCESS", "QUARANTINED", "HAS_DRM", "IGNORED", "NO_ISBN", "PENDING_AI_BATCH"):
                self.skipped_by_state_count += 1
                return False
            if status in ("FAILED", "NOT_FOUND", "NEEDS_REVIEW") and not self.retry_failed:
                self.skipped_by_state_count += 1
                return False

        return True

    def run_enrichment_batch(
        self,
        new_candidates: List[str],
        backfill_candidates: List[str],
        scan_root: str | Path,
        total_backfill_eligible: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Run throttled metadata enrichment on new/modified files first, then backfill candidates
        up to `max_files`, prioritizing pure Books ahead of magazine-like subfolders.
        Returns a summary dictionary with:
          - `enriched_synced_paths`: set of abspaths already enriched and synced to BookDB & file_states
          - `quarantined_paths`: list of abspaths moved to quarantine (to be pruned from BookDB)
          - `success_count`: number of enriched books
          - `fail_count`: number of deferred/not-found/quarantined books
        """
        enriched_synced_paths: Set[str] = set()
        quarantined_paths: List[str] = []

        has_pending_ai_work = bool(
            self.enabled
            and self.ai_batch_mode
            and self.tracker
            and (
                self.tracker.get_active_ai_batch_jobs()
                or self.tracker.get_queued_ai_batch_items(limit=1)
            )
        )

        if not self.enabled or (not new_candidates and not backfill_candidates and not has_pending_ai_work):
            if self.enabled and not new_candidates and not backfill_candidates and not has_pending_ai_work:
                try:
                    if GeminiBookExtractor.clear_daily_cost_bypass_if_full_conversion():
                        print(
                            "[QUOTA RESUME] Full enrichment conversion reached (0 remaining eligible books). "
                            "Resumed daily AI budget cap.",
                            flush=True,
                        )
                except Exception:
                    pass
            return {
                "enriched_synced_paths": enriched_synced_paths,
                "quarantined_paths": quarantined_paths,
                "success_count": 0,
                "fail_count": 0,
            }

        # Sort pure Books first, magazine-like subfolders inside /books (e.g. Computer Mags & FAQ) second,
        # and EPUBs before PDFs within each tier.
        def _sort_key(p: str) -> Tuple[int, int, str]:
            p_low = p.lower()
            is_mag_sub = 1 if ("computer mags" in p_low or "/periodicals/" in p_low or "/tomags/" in p_low) else 0
            is_pdf = 1 if p_low.endswith(".pdf") else 0
            return (is_mag_sub, is_pdf, p_low)

        sorted_new = sorted(new_candidates, key=_sort_key)
        sorted_backfill = sorted(backfill_candidates, key=_sort_key)
        eff_backfill_total = max(len(sorted_backfill), int(total_backfill_eligible or 0))
        total_eligible = len(sorted_new) + eff_backfill_total
        max_slice = max((self.max_files or 4000) * 3, 12000) if (self.max_files and self.max_files > 0) else len(sorted_new) + len(sorted_backfill)
        combined_strs = (sorted_new + sorted_backfill)[:max_slice]
        new_cnt = len(sorted_new)
        del sorted_new
        del sorted_backfill

        cap_desc = f"up to {self.max_files} external lookups (+ unlimited cache hits)" if (self.max_files and self.max_files > 0) else f"{total_eligible}"

        print(
            f"\n--- Running Unified epubmeta Enrichment Pass ---\n"
            f"Files to process: {cap_desc} (out of {total_eligible} eligible: "
            f"{new_cnt} new/changed, {eff_backfill_total} backfill; "
            f"skipped {self.skipped_by_state_count} previously processed, "
            f"{self.skipped_by_mylibrary_count} complete/DRM/invalid in MyLibrary).",
            flush=True,
        )

        gemini_key = self.cfg.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY")
        gemini_model = self.cfg.get("gemini_model") or os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
        google_key = self.cfg.get("google_api_key") or os.environ.get("GOOGLE_BOOKS_API_KEY")
        max_daily_cost = self.cfg.get("max_daily_cost_usd")
        if max_daily_cost is None and os.environ.get("GEMINI_MAX_DAILY_COST_USD"):
            max_daily_cost = float(os.environ["GEMINI_MAX_DAILY_COST_USD"])

        providers = [
            OpenLibraryProvider(raise_on_quota=True),
            GoogleBooksProvider(api_key=google_key, raise_on_quota=True),
            AmazonGoodreadsProvider(),
        ]
        aggregator = MetadataAggregator(providers=providers)
        ai = GeminiBookExtractor(
            api_key=gemini_key,
            model=gemini_model,
            raise_on_quota=True,
            state_tracker=self.tracker,
            max_daily_cost_usd=max_daily_cost,
            batch_mode=self.ai_batch_mode,
        )

        throttler = Throttler(
            delay_seconds=self.delay,
            ai_delay_seconds=self.ai_delay,
            batch_size=self.batch_size,
            batch_pause_seconds=self.batch_pause,
        )

        scan_root_path = Path(scan_root).resolve()
        resolved_quarantine = self.quarantine_dir or (scan_root_path / "_quarantine")

        processor = BookProcessor(
            aggregator=aggregator,
            ai_extractor=ai,
            state_tracker=self.tracker,
            quarantine_dir=resolved_quarantine,
            backup_dir=self.backup_dir,
            scan_root=scan_root_path,
            dry_run=False,
            backup=self.backup,
            update_cover=self.update_cover,
            min_confidence=self.min_confidence,
            pdf_require_isbn=self.pdf_require_isbn,
            ai_describe_no_match=self.ai_describe_no_match,
            scanner_bridge=self.scanner_bridge,
            mylibrary_client=self.mylibrary_client,
        )

        start_time = time.time()
        success_count = 0
        fail_count = 0
        ai_calls_count = 0
        ai_batch_queued_count = 0
        ai_batch_harvested_count = 0
        catalog_calls_count = 0
        local_resolved_count = 0
        network_lookups_count = 0

        def _clear_proc_file(fp: Path) -> None:
            k = str(fp.resolve())
            processor._orig_hashes.pop(k, None)
            processor._orig_sha256.pop(k, None)
            processor._orig_sizes.pop(k, None)
            processor._orig_metadata.pop(k, None)
            processor._match_scores.pop(k, None)
            processor._front_texts.pop(k, None)
            processor._front_matter_isbns.clear()

        # Step 0: Harvest completed asynchronous Gemini Batch API jobs in bounded low-RAM waves (700 items/wave,
        # clearing per-book front-matter caches + gc.collect() so NAS RAM stays flat under <100 MB),
        # AND immediately submit any waiting QUEUED batch items.
        if self.ai_batch_mode:
            import gc as _gc
            rate_limited_harvest = False
            for _wave_idx in range(6):
                harvested_items = ai.check_and_harvest_batch_jobs(max_harvest_items=700)
                if not harvested_items:
                    break
                print(
                    f"  [Gemini Batch API] Wave {_wave_idx + 1}: Harvesting {len(harvested_items)} completed AI book inspection(s)...",
                    flush=True,
                )
                for h_idx, h_item in enumerate(harvested_items):
                    h_path = Path(h_item["file_path"])
                    if not h_path.exists():
                        continue
                    ai_res = h_item.get("ai_result") or {}
                    print(
                        f"  [Batch Harvest {h_idx + 1}/{len(harvested_items)}] Applying AI result for {h_path.name}...",
                        flush=True,
                    )
                    try:
                        reader, embedded_meta, target_meta, isbn, match_result, err = processor.prepare_metadata(
                            h_path, precomputed_ai_result=ai_res
                        )
                    except RateLimitExceededError as rle:
                        _clear_proc_file(h_path)
                        print(
                            f"[LIMIT REACHED] {rle.provider} quota/rate limit hit during batch harvest ({rle}).",
                            flush=True,
                        )
                        rate_limited_harvest = True
                        break

                    if not target_meta or not reader:
                        _clear_proc_file(h_path)
                        msg = err or f"No ISBN or catalog metadata found after Gemini Batch inspection for {h_path.name}"
                        fail_count += 1
                        print(f"    -> NO_ISBN: {msg}", flush=True)
                        if self.tracker:
                            self.tracker.record_failure(
                                h_path,
                                msg,
                                status="NO_ISBN",
                                original_metadata=embedded_meta,
                            )
                        continue

                    if match_result and not match_result.is_confident:
                        _clear_proc_file(h_path)
                        cand_isbn = isbn or target_meta.isbn13 or target_meta.isbn10
                        has_plausible = bool(cand_isbn and target_meta.title and match_result.percentage >= 20)
                        fail_status = "NEEDS_REVIEW" if has_plausible else "NO_ISBN"
                        msg = (
                            f"Low match confidence ({match_result.percentage}% < {int(self.min_confidence * 100)}%) after Gemini Batch inspection."
                            if has_plausible
                            else f"No verifiable ISBN or confident catalog match ({match_result.percentage}%) after Gemini Batch inspection."
                        )
                        fail_count += 1
                        print(f"    -> {fail_status}: {msg}", flush=True)
                        if self.tracker:
                            self.tracker.record_failure(
                                h_path,
                                msg,
                                status=fail_status,
                                original_metadata=embedded_meta,
                                candidate_metadata=target_meta if has_plausible else None,
                                match_confidence=match_result.score,
                            )
                        continue

                    res = processor.apply_metadata(h_path, reader, target_meta, isbn)
                    _clear_proc_file(h_path)
                    if res.get("status") == "SUCCESS":
                        success_count += 1
                        ai_batch_harvested_count += 1
                        print(f"    -> SUCCESS [AI-BATCH]: {res.get('title')} by {res.get('author')}", flush=True)
                        if res.get("pushed_to_mylibrary"):
                            enriched_synced_paths.add(str(h_path))
                            enriched_synced_paths.add(str(h_path.resolve()))
                    else:
                        fail_count += 1
                        print(f"    -> FAILED: {res.get('message')}", flush=True)
                    throttler.wait_for_next(
                        is_last=(h_idx == len(harvested_items) - 1 and not combined_strs),
                        ai_used=False,
                        catalog_called=True,
                    )
                got_cnt = len(harvested_items)
                del harvested_items
                _gc.collect()
                if rate_limited_harvest or got_cnt < 700:
                    break

            early_submitted = ai.submit_queued_batch_jobs(chunk_size=250)
            if early_submitted:
                print(
                    f"  [Gemini Batch API] Submitted {len(early_submitted)} backlog batch job(s) at cycle start "
                    f"({', '.join(early_submitted)}) at 50% token cost.",
                    flush=True,
                )

        for idx, raw_file_path in enumerate(combined_strs):
            file_path = Path(raw_file_path)
            if self.max_files and self.max_files > 0 and network_lookups_count >= self.max_files:
                print(
                    f"[BATCH CAP REACHED] Completed {network_lookups_count} external lookups "
                    f"(plus {local_resolved_count} local cache hits). Stopping pass for this cycle.",
                    flush=True,
                )
                break

            orig_abspath = raw_file_path
            print(f"[{idx + 1}/{total_eligible} | net:{network_lookups_count}/{self.max_files or 'all'}] Inspecting {file_path.name}...", flush=True)
            try:
                reader, embedded_meta, target_meta, isbn, match_result, err = processor.prepare_metadata(file_path)
            except RateLimitExceededError as rle:
                _clear_proc_file(file_path)
                print(
                    f"[LIMIT REACHED] {rle.provider} quota/rate limit hit ({rle}). "
                    f"Stopping enrichment pass cleanly for this cycle.",
                    flush=True,
                )
                break

            if not target_meta or not reader:
                _clear_proc_file(file_path)
                msg = err or f"No ISBN or catalog metadata found for {file_path.name} — keeping original file as-is."
                if err and "gemini batch api" in err.lower():
                    ai_batch_queued_count += 1
                    network_lookups_count += 1
                    catalog_calls_count += 1
                    print(f"  -> PENDING_AI_BATCH: {msg}", flush=True)
                    throttler.wait_for_next(
                        is_last=(idx == len(combined_strs) - 1),
                        ai_used=False,
                        catalog_called=True,
                    )
                    continue
                fail_count += 1
                if err and "quarantine" in err.lower():
                    fail_status = "QUARANTINED"
                    quarantined_paths.append(orig_abspath)
                elif err and "drm-protected" in err.lower():
                    fail_status = "HAS_DRM"
                else:
                    fail_status = "NO_ISBN"
                    if not (err and "skipped pdf" in err.lower()):
                        network_lookups_count += 1
                        catalog_calls_count += 1
                print(f"  -> {fail_status}: {msg}", flush=True)
                if self.tracker and fail_status not in ("QUARANTINED", "HAS_DRM"):
                    self.tracker.record_failure(
                        file_path,
                        msg,
                        status=fail_status,
                        original_metadata=embedded_meta,
                    )
                if fail_status == "NO_ISBN" and not (err and "skipped pdf" in err.lower()):
                    throttler.wait_for_next(
                        is_last=(idx == len(combined_strs) - 1),
                        ai_used=False,
                        catalog_called=True,
                    )
                continue

            was_cached = bool(target_meta.source and target_meta.source.startswith("local-cache"))

            if match_result and not match_result.is_confident:
                _clear_proc_file(file_path)
                cand_isbn = isbn or target_meta.isbn13 or target_meta.isbn10
                has_plausible_candidate = bool(
                    cand_isbn
                    and target_meta.title
                    and match_result.percentage >= 20
                )
                if not has_plausible_candidate:
                    fail_status = "NO_ISBN"
                    msg = (
                        f"No verifiable ISBN or confident catalog match ({match_result.percentage}%) — "
                        f"keeping original file as-is."
                    )
                    cand_to_store = None
                else:
                    fail_status = "NEEDS_REVIEW"
                    msg = (
                        f"Low match confidence ({match_result.percentage}% < {int(self.min_confidence * 100)}%). "
                        f"Deferring for manual checking."
                    )
                    cand_to_store = target_meta

                fail_count += 1
                if not was_cached:
                    network_lookups_count += 1
                    catalog_calls_count += 1
                print(f"  -> {fail_status}: {msg}", flush=True)
                if self.tracker:
                    self.tracker.record_failure(
                        file_path,
                        msg,
                        status=fail_status,
                        original_metadata=embedded_meta,
                        candidate_metadata=cand_to_store,
                        match_confidence=match_result.score,
                    )
                if not was_cached:
                    throttler.wait_for_next(
                        is_last=(idx == len(combined_strs) - 1),
                        ai_used=bool(target_meta.ai_used),
                        catalog_called=True,
                    )
                continue

            res = processor.apply_metadata(file_path, reader, target_meta, isbn)
            _clear_proc_file(file_path)
            status = res.get("status", "FAILED")
            if status == "SUCCESS":
                success_count += 1
                cache_tag = " [CACHED]" if was_cached else ""
                print(f"  -> SUCCESS{cache_tag}: {res.get('title')} by {res.get('author')}", flush=True)
                if res.get("pushed_to_mylibrary"):
                    enriched_synced_paths.add(orig_abspath)
                    enriched_synced_paths.add(str(file_path.resolve()))
            else:
                fail_count += 1
                print(f"  -> {status}: {res.get('message')}", flush=True)

            was_ai_used = bool(target_meta.ai_used and not was_cached)
            was_catalog = bool(
                not was_cached
                and target_meta.source
                and any(p in target_meta.source for p in ("open-library", "google-books", "amazon", "goodreads"))
            )
            if was_ai_used:
                ai_calls_count += 1
                network_lookups_count += 1
            elif was_catalog:
                catalog_calls_count += 1
                network_lookups_count += 1
            else:
                local_resolved_count += 1

            is_last = idx == len(combined_strs) - 1 or (
                bool(self.max_files and self.max_files > 0 and network_lookups_count >= self.max_files)
            )
            throttler.wait_for_next(
                is_last=is_last,
                ai_used=was_ai_used,
                catalog_called=was_catalog,
            )

        # Also ensure check_and_harvest_batch_jobs uses live paid keys from config.json
        if self.ai_batch_mode and hasattr(ai, "_discover_live_api_keys"):
            live_k = ai._discover_live_api_keys()
            if live_k and live_k[0] != ai.api_key:
                ai.api_key = live_k[0]
                ai._client = None

        # Step 2: Submit any newly queued items as an asynchronous Gemini Batch API job (50% token discount)
        if self.ai_batch_mode:
            submitted_jobs = ai.submit_queued_batch_jobs()
            if submitted_jobs:
                print(
                    f"  [Gemini Batch API] Submitted {len(submitted_jobs)} asynchronous batch job(s) "
                    f"({', '.join(submitted_jobs)}) at 50% token cost.",
                    flush=True,
                )

        # If we just finished all eligible books and have no pending/active AI batch work,
        # full conversion has been reached -> automatically resume the daily AI budget cap.
        try:
            rem_pending_ai = bool(
                self.ai_batch_mode
                and self.tracker
                and (
                    self.tracker.get_active_ai_batch_jobs()
                    or self.tracker.get_queued_ai_batch_items(limit=1)
                )
            )
            if total_eligible <= (success_count + fail_count + len(quarantined_paths)) and not rem_pending_ai:
                if GeminiBookExtractor.clear_daily_cost_bypass_if_full_conversion():
                    print(
                        "[QUOTA RESUME] Full enrichment conversion reached (0 remaining eligible books). "
                        "Resumed daily AI budget cap.",
                        flush=True,
                    )
        except Exception:
            pass

        elapsed = time.time() - start_time
        ai_spend_str = ""
        if self.tracker and hasattr(self.tracker, "get_daily_ai_usage"):
            daily_ai = self.tracker.get_daily_ai_usage()
            spent_today = float(daily_ai.get("estimated_cost_usd") or 0.0)
            reqs_today = int(daily_ai.get("requests_count") or 0)
            if ai._is_daily_budget_bypassed():
                cap_part = " [quota paused]"
            else:
                cap_part = f"/${float(max_daily_cost):.2f}" if max_daily_cost is not None else ""
            ai_spend_str = f" (${spent_today:.4f}{cap_part} today, {reqs_today} reqs)"

        print(
            f"[SUMMARY] epubmeta Enrichment Finished in {elapsed:.1f}s | "
            f"Enriched: {success_count} (BatchHarvested: {ai_batch_harvested_count}) | "
            f"AI-Batch-Queued: {ai_batch_queued_count} | Deferred/NotFound: {fail_count} | "
            f"Quarantined: {len(quarantined_paths)} | "
            f"Fast/Cache: {local_resolved_count} | Catalog: {catalog_calls_count} | AI: {ai_calls_count}{ai_spend_str}",
            flush=True,
        )

        return {
            "enriched_synced_paths": enriched_synced_paths,
            "quarantined_paths": quarantined_paths,
            "success_count": success_count,
            "fail_count": fail_count,
        }

