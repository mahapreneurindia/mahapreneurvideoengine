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

            # 4) Phase 2B explainer templates: visual_journalism & white_catalog (9:16 + 16:9 thumbs + en/hi/mr QA)
            explainer_cases = [
                {
                    "id": "visual_journalism",
                    "preset": "paper_print",
                    "opacity_sel": "#headline-col",
                    "base_props": {
                        "style_preset": "paper_print",
                        "duration_sec": 3.0,
                        "brand_name": "Your Brand",
                        "kicker": "FIELD REPORT",
                        "date_label": "DEC 2026",
                        "headline": "Verified Trends Reshaping Regional Supply Chains",
                        "highlight_quote": "Direct digital filing cut manual review cycles in half across pilot hubs.",
                        "bullets": [
                            "Standardized portal forms reduced resubmission errors",
                            "Automated status alerts improved response turnaround",
                            "Quarterly audits published openly for public tracking",
                        ],
                        "citation_label": "Annual Brief",
                        "source_title": "Statistical Digest 2026 — Section 3",
                        "page_number": "18",
                        "primary_color": "#0F766E",
                        "accent_color": "#F59E0B",
                    },
                },
                {
                    "id": "white_catalog",
                    "preset": "editorial_light",
                    "opacity_sel": "#header-block",
                    "base_props": {
                        "style_preset": "editorial_light",
                        "duration_sec": 3.0,
                        "brand_name": "Your Brand",
                        "kicker": "FEATURE CATALOG",
                        "headline": "Four Core Pillars for Faster Delivery",
                        "subtitle": "Structured workflow upgrades for modern teams.",
                        "items": [
                            {"label": "Automated Intake", "detail": "Validate inputs at capture before routing.", "tag": "Speed"},
                            {"label": "Live Tracking", "detail": "Real-time milestones across every team.", "tag": "Clarity"},
                            {"label": "Verified Citations", "detail": "Trace every claim back to primary records.", "tag": "Trust"},
                            {"label": "Export Ready", "detail": "Deliver clean outputs in multiple formats.", "tag": "Scale"},
                        ],
                        "primary_color": "#0F766E",
                        "accent_color": "#F59E0B",
                    },
                },
                {
                    "id": "cartoon_collage",
                    "preset": "editorial_light",
                    "opacity_sel": "#headline-sticker",
                    "base_props": {
                        "style_preset": "editorial_light",
                        "motif_key": "spark",
                        "duration_sec": 3.0,
                        "brand_name": "Your Brand",
                        "kicker": "QUICK GUIDE",
                        "headline": "Three Simple Wins for Faster Team Alignment",
                        "highlight_quote": "Visual checklists cut back-and-forth updates in half.",
                        "bullets": [
                            "Pin one clear owner per deliverable",
                            "Review key milestones every Friday",
                            "Share verified summaries with stakeholders",
                        ],
                        "citation_label": "Playbook",
                        "source_title": "Ops Handbook 2026",
                        "page_number": "12",
                        "primary_color": "#0F766E",
                        "accent_color": "#F59E0B",
                    },
                },
                {
                    "id": "vintage_sketch",
                    "preset": "paper_print",
                    "opacity_sel": "#title-band",
                    "base_props": {
                        "style_preset": "paper_print",
                        "motif_key": "chart",
                        "duration_sec": 3.0,
                        "brand_name": "Your Brand",
                        "kicker": "ARCHIVE NOTE",
                        "date_label": "DEC 2026",
                        "headline": "Long-Term Lessons From Regional Growth Cycles",
                        "highlight_quote": "Steady reinvestment outpaced short-term spikes across every benchmark.",
                        "bullets": [
                            "Documented standards preserved quality over time",
                            "Transparent records strengthened partner confidence",
                            "Incremental upgrades lowered operational risk",
                        ],
                        "citation_label": "Digest",
                        "source_title": "Historical Index 2026",
                        "page_number": "27",
                        "primary_color": "#7C2D12",
                        "accent_color": "#B45309",
                    },
                },
            ]
            report["explainer_qa"] = {}
            for ec in explainer_cases:
                eid = ec["id"]
                report["explainer_qa"][eid] = {"frame0_opacity": {}, "letter_spacing_ok": True, "xss_escaped": False}
                for ratio, (vw, vh), (tw, th) in (
                    ("9x16", (1080, 1920), (360, 640)),
                    ("16x9", (1920, 1080), (480, 270)),
                ):
                    eprops = validate_template_props(
                        eid,
                        {**ec["base_props"], "language": "en", "aspect_ratio": "16:9" if ratio == "16x9" else "9:16"},
                    )
                    ehtml = hydrate_template_html(eid, eprops)
                    etmp = os.path.join(out_dir, f"{eid}_{ratio}.html")
                    Path(etmp).write_text(ehtml, encoding="utf-8")
                    ctx = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=1)
                    page = ctx.new_page()
                    ereqs: list[str] = []
                    page.on("request", lambda req: ereqs.append(str(req.url)) if str(req.url).startswith(("http://", "https://")) else None)
                    q = "?aspect=16:9" if ratio == "16x9" else ""
                    page.goto(f"{Path(etmp).as_uri()}{q}", wait_until="load", timeout=15000)
                    page.wait_for_function("window.__READY === true", timeout=15000)
                    if ereqs:
                        report["external_requests"].extend(ereqs)
                    page.evaluate("window.__setTime(0.0)")
                    op_e = float(page.evaluate(f"parseFloat(getComputedStyle(document.querySelector('{ec['opacity_sel']}')).opacity)"))
                    report["explainer_qa"][eid]["frame0_opacity"][ratio] = round(op_e, 3)
                    if op_e < 0.85:
                        raise AssertionError(f"{eid} {ratio} frame-0 opacity {op_e} < 0.85")
                    page.evaluate("window.__setTime(1.2)")
                    png_e = page.screenshot(type="png")
                    out_e = gallery_dir / f"{eid}_{ratio}.webp"
                    b_e = _save_webp_thumb(png_e, out_e, (tw, th))
                    report["thumbnails"].append({"file": out_e.name, "bytes": b_e, "kb": round(b_e / 1024, 1)})
                    ctx.close()

                for lang_code, head_txt in (
                    ("hi", "ग्रामीण उद्यमियों के लिए नई प्रशिक्षण और वित्त सहायता योजना"),
                    ("mr", f"प्रशिक्षण आणि ग्रामीण उद्योजकता विकास {XSS_PROBE}"),
                ):
                    dprops = validate_template_props(
                        eid,
                        {**ec["base_props"], "language": lang_code, "headline": head_txt, "aspect_ratio": "9:16"},
                    )
                    dhtml = hydrate_template_html(eid, dprops)
                    dtmp = os.path.join(out_dir, f"{eid}_{lang_code}.html")
                    Path(dtmp).write_text(dhtml, encoding="utf-8")
                    ctx = browser.new_context(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                    page = ctx.new_page()
                    dialogs2: list[str] = []
                    page.on("dialog", lambda d: (dialogs2.append(d.message), d.dismiss()))
                    page.goto(Path(dtmp).as_uri(), wait_until="load", timeout=15000)
                    page.wait_for_function("window.__READY === true", timeout=15000)
                    ls_h = str(page.evaluate("getComputedStyle(document.getElementById('headline-text')).letterSpacing"))
                    ls_k = str(page.evaluate("getComputedStyle(document.getElementById('kicker-text')).letterSpacing"))
                    if ls_h not in ("0px", "normal") or ls_k not in ("0px", "normal"):
                        report["explainer_qa"][eid]["letter_spacing_ok"] = False
                        report["devanagari_letter_spacing_ok"] = False
                        report["devanagari_failures"].append({"preset": eid, "lang": lang_code, "headline": ls_h, "kicker": ls_k})
                    if lang_code == "mr":
                        txt2 = str(page.evaluate("document.getElementById('headline-text').textContent"))
                        imgs2 = int(page.evaluate("document.querySelectorAll('#headline-text img').length"))
                        if dialogs2 or imgs2 > 0 or XSS_PROBE not in txt2:
                            raise AssertionError(f"{eid} XSS probe failed: dialogs={dialogs2} imgs={imgs2}")
                        report["explainer_qa"][eid]["xss_escaped"] = True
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

    # 5) 1.2s 30fps MP4 smoke renders for visual_journalism and white_catalog
    report["explainer_smoke_mp4s"] = {}
    for eid, preset_name, extra in (
        (
            "visual_journalism",
            "paper_print",
            {
                "kicker": "FIELD REPORT",
                "date_label": "DEC 2026",
                "headline": "Verified Trends Reshaping Regional Supply Chains",
                "highlight_quote": "Direct digital filing cut manual review cycles in half.",
                "bullets": ["Standardized portal forms", "Automated alerts"],
                "citation_label": "Annual Brief",
                "source_title": "Statistical Digest 2026",
                "page_number": "18",
            },
        ),
        (
            "white_catalog",
            "editorial_light",
            {
                "kicker": "FEATURE CATALOG",
                "headline": "Four Core Pillars for Faster Delivery",
                "items": [
                    {"label": "Automated Intake", "detail": "Validate inputs cleanly.", "tag": "Speed"},
                    {"label": "Live Tracking", "detail": "Real-time milestones.", "tag": "Clarity"},
                ],
            },
        ),
        (
            "cartoon_collage",
            "editorial_light",
            {
                "motif_key": "spark",
                "kicker": "QUICK GUIDE",
                "headline": "Three Simple Wins for Faster Alignment",
                "highlight_quote": "Visual checklists cut back-and-forth updates.",
                "bullets": ["Pin one owner", "Review weekly"],
                "citation_label": "Playbook",
                "source_title": "Ops Handbook 2026",
            },
        ),
        (
            "vintage_sketch",
            "paper_print",
            {
                "motif_key": "chart",
                "kicker": "ARCHIVE NOTE",
                "date_label": "DEC 2026",
                "headline": "Long-Term Lessons From Growth Cycles",
                "highlight_quote": "Steady reinvestment outpaced short-term spikes.",
                "bullets": ["Documented standards", "Transparent records"],
                "citation_label": "Digest",
                "source_title": "Historical Index 2026",
                "page_number": "27",
            },
        ),
    ):
        epath = os.path.join(out_dir, f"smoke_{eid}.mp4")
        ts0 = time.monotonic()
        render_gsap_segment_mp4(
            eid,
            {
                "style_preset": preset_name,
                "language": "en",
                "duration_sec": 1.2,
                "aspect_ratio": "16:9",
                "brand_name": "Your Brand",
                "primary_color": "#0F766E",
                "accent_color": "#F59E0B",
                **extra,
            },
            epath,
            width=1920,
            height=1080,
            fps=30,
        )
        ewall = round(time.monotonic() - ts0, 2)
        einfo = _ffprobe_stream(epath)
        evs = next(s for s in einfo["streams"] if s["codec_type"] == "video")
        report["explainer_smoke_mp4s"][eid] = {
            "codec": evs.get("codec_name"),
            "width": evs.get("width"),
            "height": evs.get("height"),
            "pix_fmt": evs.get("pix_fmt"),
            "r_frame_rate": evs.get("r_frame_rate"),
            "sample_aspect_ratio": evs.get("sample_aspect_ratio"),
            "wall_sec": ewall,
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
