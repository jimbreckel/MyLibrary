import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple, Optional
from pydantic import BaseModel, Field

# We use optional imports to avoid hard crashes if the client library isn't installed yet
try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False


class PeriodicalAIBudgetDeferred(Exception):
    """Raised when automated periodical Gemini cover analysis is deferred due to daily AI cap or suspension."""


class PeriodicalMetadata(BaseModel):
    title: str = Field(
        description="The name of the magazine or publication, e.g., 'Wired' or 'The Economist'. If you cannot find a title, set to an empty string."
    )
    year: int = Field(
        description="The 4-digit year of publication, e.g., 2023. If you cannot find a year, set to 0."
    )


def get_image_mime_type(data: bytes) -> str:
    """Detect mime type based on magic numbers."""
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    elif data.startswith(b'\xff\xd8'):
        return 'image/jpeg'
    elif data.startswith(b'RIFF') and len(data) >= 12 and data[8:12] == b'WEBP':
        return 'image/webp'
    return 'image/png'


def _load_live_epubmeta_cfg() -> dict:
    for cfg_p in (
        Path("/config/config.json"),
        Path("/app/nas_scanner/config.json"),
        Path("/app/scanner/config.json"),
        Path.cwd() / "config.json",
    ):
        try:
            if cfg_p.exists():
                d = json.loads(cfg_p.read_text(encoding="utf-8", errors="ignore")) or {}
                return d.get("epubmeta") or {}
        except Exception:
            continue
    return {}


def _is_ai_suspended_for_periodicals(is_manual: bool = False) -> bool:
    """Check global ai_suspended flag in config.json (zero restart required)."""
    ep = _load_live_epubmeta_cfg()
    if bool(ep.get("ai_suspended", False)):
        mode = str(ep.get("ai_suspend_mode") or "all").strip().lower()
        if mode == "auto_only":
            return not is_manual
        return True
    return False


def _is_auto_budget_exhausted_for_periodicals(is_manual: bool = False) -> bool:
    """Enforce max_daily_cost_usd on automated periodical cover calls (manual calls are exempt)."""
    if is_manual:
        return False
    ep = _load_live_epubmeta_cfg()
    bypass_raw = str(ep.get("daily_cost_bypass_until") or "").strip()
    if bypass_raw:
        try:
            b_dt = datetime.fromisoformat(bypass_raw.replace("Z", "+00:00"))
            if b_dt.tzinfo is None:
                b_dt = b_dt.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) < b_dt.astimezone(timezone.utc):
                return False
        except Exception:
            pass
    if bool(ep.get("daily_cost_bypass_until_full_conversion", False)):
        return False
    raw_cap = ep.get("max_daily_cost_usd")
    if raw_cap is None:
        return False
    max_cap = float(raw_cap)
    if max_cap <= 0.0:
        return True
    try:
        try:
            from epubmeta.state import StateTracker
        except ImportError:
            from nas_scanner.epubmeta.state import StateTracker
        tracker = StateTracker(Path("/app/scanner_state.db"))
        usage = tracker.get_daily_ai_usage()
        auto_spent = float(
            usage.get("auto_cost_usd")
            if "auto_cost_usd" in usage
            else max(0.0, float(usage.get("estimated_cost_usd") or 0.0) - float(usage.get("manual_cost_usd") or 0.0))
        )
        return (auto_spent + 0.001) >= max_cap
    except Exception:
        return False


def _record_periodical_ai_usage(response, model_used: str, is_manual: bool = False) -> None:
    """Best-effort log of periodical cover Gemini tokens/cost into BookDB ai_usage_daily & ai_usage_events."""
    try:
        usage = getattr(response, "usage_metadata", None)
        in_tok = int((getattr(usage, "prompt_token_count", None) if usage else None) or 600)
        out_tok = int((getattr(usage, "candidates_token_count", None) if usage else None) or 60) + int(
            (getattr(usage, "thoughts_token_count", None) if usage else None) or 0
        )
        m_low = (model_used or "").lower()
        in_p, out_p = (0.10, 0.40) if "lite" in m_low else (0.30, 2.50)
        cost = (in_tok / 1_000_000.0) * in_p + (out_tok / 1_000_000.0) * out_p
        try:
            from epubmeta.state import StateTracker
        except ImportError:
            from nas_scanner.epubmeta.state import StateTracker
        tracker = StateTracker(Path("/app/scanner_state.db"))
        try:
            tracker.record_ai_usage(input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost, is_manual=is_manual)
        except TypeError:
            tracker.record_ai_usage(input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost)
        try:
            with tracker._get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO ai_usage_events (
                        source, trigger_type, model, input_tokens, output_tokens,
                        estimated_cost_usd, status, detail
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "orgperiodicals_cover",
                        "manual" if is_manual else "auto",
                        str(model_used or ""),
                        in_tok,
                        out_tok,
                        float(cost),
                        "ok",
                        "periodical cover analysis",
                    ),
                )
        except Exception:
            pass
    except Exception:
        pass


def analyze_cover(
    image_bytes: bytes,
    api_key: str,
    model_name: str = "gemini-3.5-flash-lite",
    is_manual: bool = False,
    raise_on_budget: bool = False,
) -> Tuple[Optional[str], Optional[int]]:
    """
    Calls the Gemini Multimodal API to analyze the cover image.
    Respects global AI suspension and automated daily USD budget cap (manual calls are exempt).
    """
    if not HAS_GENAI:
        print("Warning: 'google-genai' library is not installed. Gemini cover analysis skipped.")
        return None, None

    if _is_ai_suspended_for_periodicals(is_manual=is_manual):
        msg = "Gemini AI is currently suspended; deferring periodical cover analysis."
        if raise_on_budget and not is_manual:
            raise PeriodicalAIBudgetDeferred(msg)
        print(msg)
        return None, None

    if _is_auto_budget_exhausted_for_periodicals(is_manual=is_manual):
        msg = "Daily automated Gemini AI budget cap reached; leaving periodical queued for next day."
        if raise_on_budget and not is_manual:
            raise PeriodicalAIBudgetDeferred(msg)
        print(msg)
        return None, None

    client = genai.Client(api_key=api_key)
    mime_type = get_image_mime_type(image_bytes)
    cand_models = list(dict.fromkeys([model_name or "gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"]))

    for cur_model in cand_models:
        try:
            response = client.models.generate_content(
                model=cur_model,
                contents=[
                    types.Part.from_bytes(
                        data=image_bytes,
                        mime_type=mime_type,
                    ),
                    "Analyze this magazine cover image. Identify the name of the publication (magazine) and its publication year."
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=PeriodicalMetadata,
                    temperature=0.1,
                ),
            )
            _record_periodical_ai_usage(response, cur_model, is_manual=is_manual)

            if not response.text:
                continue

            data = json.loads(response.text)
            title = data.get("title")
            year = data.get("year")

            if title:
                title = title.strip()
                if title.lower() in ("", "unknown", "none", "untitled"):
                    title = None

            if not (year and (1900 <= year <= 2099)):
                year = None

            return title, year

        except Exception as e:
            err_msg = str(e)
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg or "404" in err_msg:
                continue
            print(f"Gemini cover analysis error ({cur_model}): {err_msg}")
            return None, None

    return None, None
