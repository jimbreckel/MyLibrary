import json
import os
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


def _is_ai_suspended_for_periodicals(is_manual: bool = False) -> bool:
    """Check global ai_suspended flag in config.json (zero restart required)."""
    for cfg_p in (
        Path("/config/config.json"),
        Path("/app/nas_scanner/config.json"),
        Path("/app/scanner/config.json"),
        Path.cwd() / "config.json",
    ):
        try:
            if cfg_p.exists():
                d = json.loads(cfg_p.read_text(encoding="utf-8", errors="ignore")) or {}
                ep = d.get("epubmeta") or {}
                if bool(ep.get("ai_suspended", False)):
                    mode = str(ep.get("ai_suspend_mode") or "all").strip().lower()
                    if mode == "auto_only":
                        return not is_manual
                    return True
                return False
        except Exception:
            continue
    return False


def _record_periodical_ai_usage(response, model_used: str) -> None:
    """Best-effort log of periodical cover Gemini tokens/cost into BookDB ai_usage_daily."""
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
        tracker.record_ai_usage(input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost)
    except Exception:
        pass


def analyze_cover(
    image_bytes: bytes,
    api_key: str,
    model_name: str = "gemini-3.5-flash-lite",
    is_manual: bool = False,
) -> Tuple[Optional[str], Optional[int]]:
    """
    Calls the Gemini Multimodal API to analyze the cover image.
    Respects global AI suspension and automatically falls back across candidate models
    (`gemini-3.5-flash-lite` -> `gemini-3.5-flash`) on 429 rate limits or 404 model name changes.

    Returns:
        Tuple[title, year]
    """
    if not HAS_GENAI:
        print("Warning: 'google-genai' library is not installed. Gemini cover analysis skipped.")
        return None, None

    if _is_ai_suspended_for_periodicals(is_manual=is_manual):
        print("Gemini AI is currently suspended; skipping periodical cover analysis.")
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
            _record_periodical_ai_usage(response, cur_model)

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
