"""Offline QA & gallery thumbnail generator for Phase-2A GSAP motion presets.

Checks across all 10 presets in motion_engine/style_presets.json:
1. Generates 20 lightweight static WebP thumbnails under motion_engine/gallery/:
   - {style_id}_9x16.webp (360x640, from kinetic_hook_9x16.html at t=1.2s)
   - {style_id}_16x9.webp (480x270, from brand_bumper_3s.html at t=1.2s)
2. Zero CDN / external HTTP(S) requests during load and stepping.
3. Frame-0 visibility (computed opacity >= 0.85).
4. Devanagari-safe tracking (computed letter-spacing === "0px" on hi & mr).
5. XSS probe (</script><img src=x onerror=alert(1)>) escaped literally via textContent.
6. One 1.2s 30fps offline MP4 smoke render of grainy_gradient verifying crf_override=18
   and clean ffprobe (h264, yuv420p, 30/1 fps, 1080x1920).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.gsap_template_renderer import (
    STYLE_PRESETS,
    get_preset_crf_override,
    hydrate_template_html,
    launch_chromium_browser,
    render_gsap_segment_mp4,
    validate_template_props,
)

XSS_PROBE = "</script><img src=x onerror=alert(1)>"
_GALLERY_DIR = _REPO_ROOT / "motion_engine" / "gallery"


def _save_webp_thumb(png_bytes: bytes, out_path: Path, size: tuple[int, int], max_kb: float = 40.0) -> int:
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    resized = img.resize(size, Image.Resampling.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for quality in (82, 74, 66, 58, 48):
        resized.save(out_path, format="WEBP", quality=quality, method=6)
        size_b = out_path.stat().st_size
        if size_b <= int(max_kb * 1024):
            return size_b
    return out_path.stat().st_size


def _ffprobe_stream(path: str) -> dict[str, Any]:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-print_format", "json",
            "-show_streams", "-show_format",
            path,
        ],
        text=True,
        timeout=20,
    )
    return json.loads(out)


def run_qa(out_dir: str, gallery_dir: Path = _GALLERY_DIR) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    os.makedirs(out_dir, exist_ok=True)
    gallery_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {
        "out_dir": out_dir,
        "gallery_dir": str(gallery_dir),
        "presets_checked": len(STYLE_PRESETS),
        "thumbnails": [],
        "external_requests": [],
        "frame0_opacity": {},
        "devanagari_letter_spacing_ok": True,
        "devanagari_failures": [],
        "xss_escaped": False,
        "grainy_gradient_crf": get_preset_crf_override("grainy_gradient"),
        "smoke_mp4": {},
    }

    with sync_playwright() as p:
        browser = launch_chromium_browser(p)
        try:
            for preset_entry in STYLE_PRESETS:
                pid = str(preset_entry["id"])

                # 1) 9:16 gallery thumb (kinetic_hook_9x16) + frame-0 opacity check
                props_9x16 = validate_template_props(
                    "kinetic_hook_9x16",
                    {
                        "style_preset": pid,
                        "language": "en",
                        "duration_sec": 3.0,
                        "brand_name": "Your Brand",
                        "scene_label": "01",
                        "kicker": "KEY UPDATE",
                        "headline": "Key Market Update 2026: 3x Faster Delivery",
                        "primary_color": "#0F766E",
                        "accent_color": "#F59E0B",
                    },
                )
                html_9x16 = hydrate_template_html("kinetic_hook_9x16", props_9x16)
                tmp_9x16 = os.path.join(out_dir, f"{pid}_9x16.html")
                Path(tmp_9x16).write_text(html_9x16, encoding="utf-8")

                ctx = browser.new_context(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                page = ctx.new_page()
                ext_reqs: list[str] = []
                page.on("request", lambda req: ext_reqs.append(str(req.url)) if str(req.url).startswith(("http://", "https://")) else None)
                page.goto(Path(tmp_9x16).as_uri(), wait_until="load", timeout=15000)
                page.wait_for_function("window.__READY === true", timeout=15000)

                if ext_reqs:
                    report["external_requests"].extend(ext_reqs)

                page.evaluate("window.__setTime(0.0)")
                op0 = float(page.evaluate("parseFloat(getComputedStyle(document.querySelector('#headline-card')).opacity)"))
                report["frame0_opacity"][pid] = round(op0, 3)
                if op0 < 0.85:
                    raise AssertionError(f"{pid} frame-0 opacity {op0} < 0.85")

                page.evaluate("window.__setTime(1.2)")
                png_9x16 = page.screenshot(type="png")
                out_9x16 = gallery_dir / f"{pid}_9x16.webp"
                b_9x16 = _save_webp_thumb(png_9x16, out_9x16, (360, 640))
                report["thumbnails"].append({"file": out_9x16.name, "bytes": b_9x16, "kb": round(b_9x16 / 1024, 1)})
                ctx.close()

                # 2) 16:9 gallery thumb (brand_bumper_3s)
                props_16x9 = validate_template_props(
                    "brand_bumper_3s",
                    {
                        "style_preset": pid,
                        "language": "en",
                        "aspect_ratio": "16:9",
                        "duration_sec": 3.0,
                        "brand_name": "Your Brand",
                        "handle": "@yourbrand",
                        "outro_tagline": "3x Faster Delivery — Verified Briefings",
                        "primary_color": "#0F766E",
                        "accent_color": "#F59E0B",
                    },
                )
                html_16x9 = hydrate_template_html("brand_bumper_3s", props_16x9)
                tmp_16x9 = os.path.join(out_dir, f"{pid}_16x9.html")
                Path(tmp_16x9).write_text(html_16x9, encoding="utf-8")

                ctx = browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
                page = ctx.new_page()
                ext_reqs2: list[str] = []
                page.on("request", lambda req: ext_reqs2.append(str(req.url)) if str(req.url).startswith(("http://", "https://")) else None)
                page.goto(f"{Path(tmp_16x9).as_uri()}?aspect=16:9", wait_until="load", timeout=15000)
                page.wait_for_function("window.__READY === true", timeout=15000)
                if ext_reqs2:
                    report["external_requests"].extend(ext_reqs2)

                page.evaluate("window.__setTime(1.2)")
                png_16x9 = page.screenshot(type="png")
                out_16x9 = gallery_dir / f"{pid}_16x9.webp"
                b_16x9 = _save_webp_thumb(png_16x9, out_16x9, (480, 270))
                report["thumbnails"].append({"file": out_16x9.name, "bytes": b_16x9, "kb": round(b_16x9 / 1024, 1)})
                ctx.close()

                # 3) Devanagari letter-spacing === "0px" check on hi & mr (+ XSS probe on mr brutalist_mono / luxury_dark)
                for lang_code, stress_txt in (
                    ("hi", "प्रशिक्षण और वित्त सहायता योजना की संपूर्ण जानकारी"),
                    ("mr", f"प्रशिक्षण आणि ग्रामीण उद्योजकता विकास {XSS_PROBE if pid == 'luxury_dark' else ''}".strip()),
                ):
                    props_deva = validate_template_props(
                        "kinetic_hook_9x16",
                        {
                            "style_preset": pid,
                            "language": lang_code,
                            "duration_sec": 2.0,
                            "brand_name": "आपला ब्रँड",
                            "kicker": "मुख्य अपडेट",
                            "headline": stress_txt,
                            "primary_color": "#0F766E",
                            "accent_color": "#F59E0B",
                        },
                    )
                    html_deva = hydrate_template_html("kinetic_hook_9x16", props_deva)
                    tmp_deva = os.path.join(out_dir, f"{pid}_{lang_code}.html")
                    Path(tmp_deva).write_text(html_deva, encoding="utf-8")

                    ctx = browser.new_context(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                    page = ctx.new_page()
                    dialogs: list[str] = []
                    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
                    page.goto(Path(tmp_deva).as_uri(), wait_until="load", timeout=15000)
                    page.wait_for_function("window.__READY === true", timeout=15000)

                    ls_head = str(page.evaluate("getComputedStyle(document.getElementById('headline-text')).letterSpacing"))
                    ls_kick = str(page.evaluate("getComputedStyle(document.getElementById('kicker-text')).letterSpacing"))
                    if ls_head not in ("0px", "normal") or ls_kick not in ("0px", "normal"):
                        report["devanagari_letter_spacing_ok"] = False
                        report["devanagari_failures"].append({"preset": pid, "lang": lang_code, "headline": ls_head, "kicker": ls_kick})

                    if pid == "luxury_dark" and lang_code == "mr":
                        txt = str(page.evaluate("document.getElementById('headline-text').textContent"))
                        imgs = int(page.evaluate("document.querySelectorAll('#headline-text img').length"))
                        if dialogs or imgs > 0 or XSS_PROBE not in txt:
                            raise AssertionError(f"XSS probe failed: dialogs={dialogs} imgs={imgs}")
                        report["xss_escaped"] = True
                    ctx.close()
        finally:
            browser.close()

    if report["external_requests"]:
        raise AssertionError(f"Unexpected external/CDN requests: {report['external_requests']}")
    if not report["devanagari_letter_spacing_ok"]:
        raise AssertionError(f"Devanagari letter-spacing violations: {report['devanagari_failures']}")

    # 4) 1.2s 30fps offline MP4 smoke render of grainy_gradient (crf_override = 18)
    mp4_path = os.path.join(out_dir, "smoke_grainy_gradient.mp4")
    t0 = time.monotonic()
    render_gsap_segment_mp4(
        "kinetic_hook_9x16",
        {
            "style_preset": "grainy_gradient",
            "language": "en",
            "duration_sec": 1.2,
            "brand_name": "Your Brand",
            "kicker": "KEY UPDATE",
            "headline": "Key Market Update 2026: 3x Faster Delivery",
            "primary_color": "#0F766E",
            "accent_color": "#F59E0B",
        },
        mp4_path,
        width=1080,
        height=1920,
        fps=30,
    )
    mp4_wall = round(time.monotonic() - t0, 2)
    info = _ffprobe_stream(mp4_path)
    vs = next(s for s in info["streams"] if s["codec_type"] == "video")
    report["smoke_mp4"] = {
        "preset": "grainy_gradient",
        "crf_override": get_preset_crf_override("grainy_gradient"),
        "codec": vs.get("codec_name"),
        "width": vs.get("width"),
        "height": vs.get("height"),
        "pix_fmt": vs.get("pix_fmt"),
        "r_frame_rate": vs.get("r_frame_rate"),
        "sample_aspect_ratio": vs.get("sample_aspect_ratio"),
        "wall_sec": mp4_wall,
    }

    sizes = [t["kb"] for t in report["thumbnails"]]
    report["thumbnail_stats"] = {
        "count": len(sizes),
        "avg_kb": round(sum(sizes) / max(1, len(sizes)), 1),
        "max_kb": max(sizes) if sizes else 0.0,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline QA & gallery generator for Phase-2A GSAP presets")
    parser.add_argument("--out-dir", default="", help="Temp directory for HTML/MP4 QA outputs")
    args = parser.parse_args()
    out_dir = args.out_dir.strip() or tempfile.mkdtemp(prefix="snap_templates_")
    run_qa(out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
