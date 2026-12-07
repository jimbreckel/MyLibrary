import argparse
import os
import sys
import urllib.request
from pathlib import Path

MERMAID_CDN_URL = "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"


def _ensure_mermaid_js(cache_dir: Path) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    js_path = cache_dir / "mermaid.min.js"
    if not js_path.exists() or js_path.stat().st_size < 100_000:
        print(f"Downloading Mermaid v11 bundle to {js_path}...")
        req = urllib.request.Request(MERMAID_CDN_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            js_path.write_bytes(resp.read())
    return js_path


def render_diagrams_playwright(pairs: list[tuple[Path, Path]], scale: int = 4) -> None:
    from playwright.sync_api import sync_playwright

    cache_dir = Path(__file__).resolve().parent / ".cache"
    mermaid_js = _ensure_mermaid_js(cache_dir)
    mermaid_src = mermaid_js.read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = None
        for ch in ("chrome", "msedge", None):
            try:
                browser = p.chromium.launch(headless=True, channel=ch) if ch else p.chromium.launch(headless=True)
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("No Chromium/Chrome/Edge browser available for Playwright.")
        context = browser.new_context(
            viewport={"width": 2200, "height": 1600},
            device_scale_factor=scale,
        )
        page = context.new_page()

        for mmd_path, png_path in pairs:
            if not mmd_path.exists():
                print(f"Source file not found: {mmd_path}")
                continue
            code = mmd_path.read_text(encoding="utf-8")
            html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  html, body {{
    margin: 0;
    padding: 0;
    background: #ffffff;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }}
  #wrap {{
    display: inline-block;
    padding: 28px;
    background: #ffffff;
  }}
</style>
</head>
<body>
  <div id="wrap"><div id="diagram"></div></div>
  <script>{mermaid_src}</script>
</body>
</html>"""
            page.set_content(html, wait_until="load")
            render_err = page.evaluate(
                """async (code) => {
                    try {
                        mermaid.initialize({
                            startOnLoad: false,
                            theme: 'default',
                            securityLevel: 'loose',
                            flowchart: { useMaxWidth: false, htmlLabels: true, curve: 'basis' },
                            sequence: { useMaxWidth: false, wrap: true },
                            stateDiagram: { useMaxWidth: false },
                        });
                        const { svg } = await mermaid.render('mermaid-svg', code);
                        document.getElementById('diagram').innerHTML = svg;
                        return null;
                    } catch (e) {
                        return String(e && e.message ? e.message : e);
                    }
                }""",
                code,
            )
            if render_err:
                raise RuntimeError(f"Mermaid syntax/render error in {mmd_path.name}: {render_err}")

            page.wait_for_timeout(150)
            wrap = page.locator("#wrap")
            box = wrap.bounding_box()
            if not box:
                raise RuntimeError(f"Failed to measure rendered bounding box for {mmd_path.name}")
            # Resize viewport if diagram is wider or taller than initial viewport so nothing clips
            need_w = max(2200, int(box["width"]) + 80)
            need_h = max(1600, int(box["height"]) + 80)
            if need_w > 2200 or need_h > 1600:
                page.set_viewport_size({"width": need_w, "height": need_h})
                page.wait_for_timeout(100)
            wrap.screenshot(path=str(png_path), type="png")
            # Inspect final pixel size
            from PIL import Image
            Image.MAX_IMAGE_PIXELS = None
            with Image.open(png_path) as im:
                w, h = im.size
            print(f"Rendered {mmd_path.name} -> {png_path.name} ({w}x{h} px, {png_path.stat().st_size // 1024} KB, {scale}x)")

        browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Render Mermaid .mmd diagrams to high-resolution PNGs.")
    parser.add_argument("--scale", type=int, default=4, help="Device scale factor (default: 4 for x4 resolution).")
    parser.add_argument("--only", nargs="*", default=None, help="Optional list of .mmd basenames (with or without .mmd) to render.")
    args = parser.parse_args()

    diag_dir = Path(__file__).resolve().parent / "diagrams"
    if args.only:
        pairs = []
        for item in args.only:
            stem = item[:-4] if item.endswith(".mmd") else item
            pairs.append((diag_dir / f"{stem}.mmd", diag_dir / f"{stem}.png"))
    else:
        mmd_files = sorted(diag_dir.glob("*.mmd"))
        pairs = [(p, p.with_suffix(".png")) for p in mmd_files]

    render_diagrams_playwright(pairs, scale=args.scale)
    return 0


if __name__ == "__main__":
    sys.exit(main())
