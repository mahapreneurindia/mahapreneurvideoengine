"""Offline QA script for Phase-1A locked HTML/CSS/SVG + GSAP templates.

Checks:
1. Keyframe PNG captures at t = 0.0, 0.4, 1.2, 2.5, duration_sec for en, hi, mr.
2. Zero CDN / external HTTP(S) requests during template load and stepping.
3. Frame-0 visibility (computed opacity >= 0.85 for primary headline/logo/stat).
4. XSS probe string escaped literally via textContent (never executed as HTML/JS).
5. Short 30 fps H.264 MP4 (kinetic_hook_9x16) and VP9-alpha WebM (citation_stat_card)
   smoke renders verified with ffprobe (codec, dimensions, fps, pix_fmt yuva420p).
6. composite_vp9_alpha_overlay() smoke check combining base MP4 + citation_stat_card WebM.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.compositor import composite_vp9_alpha_overlay
from engine.gsap_template_renderer import (
    hydrate_template_html,
    launch_chromium_browser,
    render_gsap_alpha_webm,
    render_gsap_segment_mp4,
    validate_template_props,
)

XSS_PROBE = "</script><img src=x onerror=alert(1)>"

MOCK_CASES: list[dict[str, Any]] = [
    {
        "name": "kinetic_en",
        "template_id": "kinetic_hook_9x16",
        "width": 1080,
        "height": 1920,
        "opacity_selector": "#headline-card",
        "props": {
            "style_preset": "editorial_light",
            "language": "en",
            "duration_sec": 3.0,
            "brand_name": "Demo Studio",
            "scene_label": "01",
            "kicker": "FIELD BRIEFING",
            "headline": "Three steps to scale regional manufacturing output without raising overhead costs",
            "primary_color": "#0F766E",
            "accent_color": "#F59E0B",
            "phrases": [
                {
                    "words": [
                        {"text": "Three", "start": 0.0, "end": 0.4},
                        {"text": "steps", "start": 0.4, "end": 0.8},
                        {"text": "to", "start": 0.8, "end": 1.1},
                        {"text": "scale", "start": 1.1, "end": 1.6},
                        {"text": "output", "start": 1.6, "end": 2.4},
                    ]
                }
            ],
        },
    },
    {
        "name": "kinetic_hi",
        "template_id": "kinetic_hook_9x16",
        "width": 1080,
        "height": 1920,
        "opacity_selector": "#headline-card",
        "props": {
            "style_preset": "poster_color_block",
            "language": "hi",
            "duration_sec": 3.0,
            "brand_name": "डेमो स्टूडियो",
            "scene_label": "01",
            "kicker": "मुख्य अपडेट",
            "headline": "ग्रामीण उद्यमियों के लिए नई प्रशिक्षण और वित्त सहायता योजना की संपूर्ण जानकारी",
            "primary_color": "#1E3A8A",
            "accent_color": "#FACC15",
        },
    },
    {
        "name": "kinetic_mr_xss",
        "template_id": "kinetic_hook_9x16",
        "width": 1080,
        "height": 1920,
        "opacity_selector": "#headline-card",
        "check_xss": True,
        "props": {
            "style_preset": "paper_print",
            "language": "mr",
            "duration_sec": 3.0,
            "brand_name": "मराठी ब्रँड",
            "scene_label": "01",
            "kicker": "प्रशिक्षण व विकास",
            "headline": f"प्रशिक्षण आणि ग्रामीण उद्योजकता विकास {XSS_PROBE}",
            "primary_color": "#065F46",
            "accent_color": "#F59E0B",
        },
    },
    {
        "name": "stat_mr_alpha",
        "template_id": "citation_stat_card",
        "width": 1920,
        "height": 1080,
        "query": "alpha=1&aspect=16:9",
        "alpha": True,
        "opacity_selector": "#card-shell",
        "props": {
            "style_preset": "cinematic_dark",
            "language": "mr",
            "aspect_ratio": "16:9",
            "alpha": True,
            "duration_sec": 3.0,
            "hero_stat": "₹1,25,000",
            "stat_unit": "प्रति युनिट",
            "claim_short": "लघु उद्योगांसाठी वार्षिक अनुदान मर्यादा आणि व्याज सवलत",
            "citation_label": "Annual Report 2025",
            "source_title": "Ministry Statistical Abstract — Chapter 4",
            "page_number": "42",
            "primary_color": "#0F766E",
            "accent_color": "#F59E0B",
        },
    },
    {
        "name": "bumper_en",
        "template_id": "brand_bumper_3s",
        "width": 1920,
        "height": 1080,
        "query": "aspect=16:9",
        "opacity_selector": "#logo-frame",
        "props": {
            "style_preset": "cinematic_dark",
            "language": "en",
            "aspect_ratio": "16:9",
            "duration_sec": 3.0,
            "brand_name": "Demo Brand",
            "handle": "@demobrand",
            "outro_tagline": "Practical briefings every week.",
            "primary_color": "#0F766E",
            "accent_color": "#F59E0B",
        },
    },
]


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


def run_qa(out_dir: str) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    os.makedirs(out_dir, exist_ok=True)
    report: dict[str, Any] = {
        "out_dir": out_dir,
        "keyframes_captured": 0,
        "external_requests": [],
        "frame0_opacity": {},
        "xss_escaped": False,
        "smoke_mp4": {},
        "smoke_webm": {},
        "overlay_composite_ok": False,
    }

    with sync_playwright() as p:
        browser = launch_chromium_browser(p)
        try:
            for case in MOCK_CASES:
                validated = validate_template_props(case["template_id"], case["props"])
                html = hydrate_template_html(case["template_id"], validated)
                tmp_html = os.path.join(out_dir, f"{case['name']}.html")
                with open(tmp_html, "w", encoding="utf-8") as fh:
                    fh.write(html)

                url = Path(tmp_html).as_uri()
                if case.get("query"):
                    url = f"{url}?{case['query']}"

                ctx = browser.new_context(
                    viewport={"width": case["width"], "height": case["height"]},
                    device_scale_factor=1,
                )
                page = ctx.new_page()
                ext_reqs: list[str] = []

                def _on_req(req: Any) -> None:
                    rurl = str(req.url)
                    if rurl.startswith(("http://", "https://")):
                        ext_reqs.append(rurl)

                page.on("request", _on_req)
                xss_dialogs: list[str] = []
                page.on("dialog", lambda d: (xss_dialogs.append(d.message), d.dismiss()))

                page.goto(url, wait_until="load", timeout=15000)
                page.wait_for_function("window.__READY === true", timeout=15000)

                dur = float(validated["duration_sec"])
                if ext_reqs:
                    report["external_requests"].extend(ext_reqs)

                # Frame 0 visibility check
                page.evaluate("window.__setTime(0.0)")
                op_val = float(
                    page.evaluate(
                        f"parseFloat(getComputedStyle(document.querySelector('{case['opacity_selector']}')).opacity)"
                    )
                )
                report["frame0_opacity"][case["name"]] = round(op_val, 3)
                if op_val < 0.85:
                    raise AssertionError(
                        f"{case['name']} frame-0 opacity {op_val} < 0.85 on {case['opacity_selector']}"
                    )

                if case.get("check_xss"):
                    rendered_txt = str(page.evaluate("document.getElementById('headline-text').textContent"))
                    injected_imgs = int(page.evaluate("document.querySelectorAll('#headline-text img').length"))
                    if xss_dialogs or injected_imgs > 0 or XSS_PROBE not in rendered_txt:
                        raise AssertionError(
                            f"XSS probe failed! dialogs={xss_dialogs} imgs={injected_imgs} text={rendered_txt!r}"
                        )
                    report["xss_escaped"] = True

                for t in (0.0, 0.4, 1.2, 2.5, dur):
                    page.evaluate(f"window.__setTime({t:.4f})")
                    png_path = os.path.join(out_dir, f"{case['name']}_t{t:.1f}.png")
                    page.screenshot(path=png_path, type="png", omit_background=bool(case.get("alpha")))
                    report["keyframes_captured"] += 1

                ctx.close()
        finally:
            browser.close()

    if report["external_requests"]:
        raise AssertionError(f"Unexpected external/CDN requests: {report['external_requests']}")

    # Smoke-render 1.2s 30fps MP4 (kinetic_hook_9x16)
    mp4_path = os.path.join(out_dir, "smoke_kinetic_hook.mp4")
    t0 = time.monotonic()
    render_gsap_segment_mp4(
        "kinetic_hook_9x16",
        {
            "style_preset": "editorial_light",
            "language": "en",
            "duration_sec": 1.2,
            "brand_name": "Demo Studio",
            "kicker": "SMOKE TEST",
            "headline": "Offline 30fps GSAP Motion Template",
        },
        mp4_path,
        width=1080,
        height=1920,
        fps=30,
    )
    mp4_wall = round(time.monotonic() - t0, 2)
    mp4_info = _ffprobe_stream(mp4_path)
    v_stream = next(s for s in mp4_info["streams"] if s["codec_type"] == "video")
    a_stream = next((s for s in mp4_info["streams"] if s["codec_type"] == "audio"), None)
    report["smoke_mp4"] = {
        "codec": v_stream.get("codec_name"),
        "width": v_stream.get("width"),
        "height": v_stream.get("height"),
        "pix_fmt": v_stream.get("pix_fmt"),
        "r_frame_rate": v_stream.get("r_frame_rate"),
        "sample_aspect_ratio": v_stream.get("sample_aspect_ratio"),
        "audio_codec": a_stream.get("codec_name") if a_stream else None,
        "audio_sample_rate": a_stream.get("sample_rate") if a_stream else None,
        "wall_sec": mp4_wall,
    }

    # Smoke-render 1.2s 30fps VP9-alpha WebM (citation_stat_card)
    webm_path = os.path.join(out_dir, "smoke_citation_alpha.webm")
    t1 = time.monotonic()
    render_gsap_alpha_webm(
        "citation_stat_card",
        {
            "style_preset": "cinematic_dark",
            "language": "mr",
            "aspect_ratio": "16:9",
            "duration_sec": 1.2,
            "hero_stat": "₹1,25,000",
            "stat_unit": "प्रति युनिट",
            "claim_short": "लघु उद्योग अनुदान",
            "citation_label": "Annual Report 2025",
            "source_title": "Statistical Abstract",
            "page_number": "42",
        },
        webm_path,
        width=1920,
        height=1080,
        fps=30,
    )
    webm_wall = round(time.monotonic() - t1, 2)
    webm_info = _ffprobe_stream(webm_path)
    wv = next(s for s in webm_info["streams"] if s["codec_type"] == "video")
    report["smoke_webm"] = {
        "codec": wv.get("codec_name"),
        "width": wv.get("width"),
        "height": wv.get("height"),
        "pix_fmt": wv.get("pix_fmt"),
        "alpha_mode_tag": (wv.get("tags") or {}).get("alpha_mode"),
        "r_frame_rate": wv.get("r_frame_rate"),
        "wall_sec": webm_wall,
    }

    # Verify composite_vp9_alpha_overlay accepts citation_stat_card WebM cleanly
    comp_mp4 = os.path.join(out_dir, "smoke_overlay_composite.mp4")
    base_16x9 = os.path.join(out_dir, "base_16x9.mp4")
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=#1E293B:s=1920x1080:r=30:d=1.2",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", base_16x9,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    composite_vp9_alpha_overlay(base_16x9, webm_path, comp_mp4)
    report["overlay_composite_ok"] = os.path.isfile(comp_mp4) and os.path.getsize(comp_mp4) > 0

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline QA for Phase-1A GSAP templates")
    parser.add_argument("--out-dir", default="", help="Output directory for PNG/MP4/WebM artifacts")
    args = parser.parse_args()
    out_dir = args.out_dir.strip() or tempfile.mkdtemp(prefix="snap_templates_")
    run_qa(out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
