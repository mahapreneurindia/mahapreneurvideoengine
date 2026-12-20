"""Offline Playwright + ffprobe parity tests for cartoon_collage, white_catalog, vintage_sketch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.gsap_template_renderer import (
    hydrate_template_html,
    launch_chromium_browser,
    render_gsap_segment_mp4,
    validate_template_props,
)
from engine.playwright_2d_renderer import align_snapshot_visual_preset


def _cues(words: list[str], dur: float) -> list[dict]:
    step = dur / len(words)
    return [
        {
            "words": [
                {"text": w, "start": round(i * step, 3), "end": round((i + 1) * step, 3)}
                for i, w in enumerate(words)
            ]
        }
    ]


class TestExplainerTemplatesParity(unittest.TestCase):
    def test_display_text_karaoke_preserves_digits_over_tts_expansion(self) -> None:
        from engine.word_aligner import align_scene_words, select_display_caption_text

        item = {
            "narration": "Runs from 4th to 13th January 2027 with 95% accuracy.",
            "narration_script": "Runs from fourth to thirteenth January twenty twenty seven with ninety five percent accuracy.",
        }
        chosen = select_display_caption_text(item)
        self.assertEqual(chosen, item["narration"])

        with tempfile.TemporaryDirectory(prefix="karaoke_disp_") as td:
            wav_p = os.path.join(td, "s.wav")
            Path(wav_p).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            spoken_words = item["narration_script"].split()
            wb = [
                {"text": w, "start": round(i * 0.25, 3), "end": round((i + 1) * 0.25, 3)}
                for i, w in enumerate(spoken_words)
            ]
            Path(f"{wav_p}.words.json").write_text(json.dumps(wb), encoding="utf-8")
            phrases = align_scene_words(
                audio_path=wav_p,
                script_text=item["narration_script"],
                display_text=chosen,
                duration_hint=4.0,
                language="en",
            )
            all_tokens = [w["text"] for ph in phrases for w in (ph.get("words") or [])]
            for expected in ("4th", "13th", "2027", "95%"):
                self.assertIn(expected, all_tokens, msg=f"Missing {expected} in {all_tokens}")
            for leaked in ("thirteenth", "twenty"):
                self.assertNotIn(leaked, [t.lower() for t in all_tokens], msg=f"TTS word leaked: {all_tokens}")

    def test_16x9_poster_color_block_contrast_funnel_nonoverlap_and_rotating_kickers(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory(prefix="vj_16x9_pcb_") as td:
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    # 1. funnel_filter non-overlap + bright SVG stroke contrast on poster_color_block
                    props = validate_template_props(
                        "visual_journalism",
                        {
                            "style_preset": "poster_color_block",
                            "language": "en",
                            "aspect_ratio": "16:9",
                            "duration_sec": 3.0,
                            "scene_index": 4,
                            "scene_total": 5,
                            "visual_seed": 2026,
                            "vector_motif": "funnel_filter",
                            "brand_name": "Your Brand",
                            "headline": "Structured Screening Workflow",
                            "bullets": ["Filter inputs", "Review quality", "Confirm output"],
                            "primary_color": "#0F766E",
                            "accent_color": "#F59E0B",
                        },
                    )
                    fp = Path(td) / "ff_16x9.html"
                    fp.write_text(hydrate_template_html("visual_journalism", props), encoding="utf-8")
                    pg = browser.new_page(viewport={"width": 1920, "height": 1080})
                    pg.goto(fp.as_uri() + "?aspect=16:9", wait_until="load", timeout=15000)
                    pg.wait_for_function("window.__READY === true", timeout=15000)

                    # Bounding boxes: funnel polygons left of side leader pills
                    t1_r = float(pg.evaluate("document.getElementById('ff-t1').getBoundingClientRect().right"))
                    p1_l = float(pg.evaluate("document.getElementById('ff-pill-1').getBoundingClientRect().left"))
                    t2_r = float(pg.evaluate("document.getElementById('ff-t2').getBoundingClientRect().right"))
                    p2_l = float(pg.evaluate("document.getElementById('ff-pill-2').getBoundingClientRect().left"))
                    t3_r = float(pg.evaluate("document.getElementById('ff-t3').getBoundingClientRect().right"))
                    p3_l = float(pg.evaluate("document.getElementById('ff-pill-3').getBoundingClientRect().left"))
                    self.assertLess(t1_r, p1_l, msg=f"ff-t1 overlaps ff-pill-1: {t1_r} >= {p1_l}")
                    self.assertLess(t2_r, p2_l, msg=f"ff-t2 overlaps ff-pill-2: {t2_r} >= {p2_l}")
                    self.assertLess(t3_r, p3_l, msg=f"ff-t3 overlaps ff-pill-3: {t3_r} >= {p3_l}")

                    # High-contrast white stroke on poster_color_block dark preset
                    stroke_col = str(pg.evaluate("getComputedStyle(document.querySelector('#ff-pill-1 rect')).stroke"))
                    self.assertEqual(stroke_col, "rgb(255, 255, 255)", msg=f"Low contrast stroke: {stroke_col}")
                    pg.close()

                    # 2. Default omitted kickers rotate across scene_index=1..4 (never repeating BRIEFING)
                    kickers: list[str] = []
                    for s_i in range(1, 5):
                        pk = validate_template_props(
                            "visual_journalism",
                            {
                                "style_preset": "editorial_light",
                                "language": "en",
                                "aspect_ratio": "16:9",
                                "duration_sec": 2.0,
                                "scene_index": s_i,
                                "scene_total": 4,
                                "headline": f"Section {s_i}",
                            },
                        )
                        fk = Path(td) / f"k_{s_i}.html"
                        fk.write_text(hydrate_template_html("visual_journalism", pk), encoding="utf-8")
                        pk_pg = browser.new_page(viewport={"width": 1920, "height": 1080})
                        pk_pg.goto(fk.as_uri() + "?aspect=16:9", wait_until="load", timeout=15000)
                        pk_pg.wait_for_function("window.__READY === true", timeout=15000)
                        k_txt = str(pk_pg.evaluate("document.getElementById('kicker-text').textContent")).strip()
                        self.assertNotEqual(k_txt.upper(), "BRIEFING")
                        kickers.append(k_txt)
                        pk_pg.close()
                    self.assertEqual(len(set(kickers)), 4, msg=f"Kickers repeated: {kickers}")
                finally:
                    browser.close()

    def test_smoke_render_16x9_poster_color_block_funnel_mp4(self) -> None:
        fd, out_mp4 = tempfile.mkstemp(prefix="vj_16x9_pcb_", suffix=".mp4")
        os.close(fd)
        try:
            t0 = time.perf_counter()
            render_gsap_segment_mp4(
                "visual_journalism",
                {
                    "style_preset": "poster_color_block",
                    "language": "en",
                    "aspect_ratio": "16:9",
                    "duration_sec": 2.0,
                    "scene_index": 4,
                    "scene_total": 5,
                    "visual_seed": 2026,
                    "vector_motif": "funnel_filter",
                    "brand_name": "Your Brand",
                    "headline": "Structured Screening Workflow",
                    "bullets": ["Filter inputs", "Review quality", "Confirm output"],
                    "primary_color": "#0F766E",
                    "accent_color": "#F59E0B",
                },
                out_mp4,
                width=1920,
                height=1080,
                fps=30,
            )
            elapsed = time.perf_counter() - t0
            print(f"\n[SmokeRender] visual_journalism 16x9 poster_color_block 2.0s 30fps: {elapsed:.2f}s", flush=True)
            info = json.loads(
                subprocess.check_output(
                    ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", out_mp4],
                    text=True,
                    timeout=20,
                )
            )
            vs = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual(vs.get("codec_name"), "h264")
            self.assertEqual(vs.get("width"), 1920)
            self.assertEqual(vs.get("height"), 1080)
            self.assertEqual(vs.get("pix_fmt"), "yuv420p")
            self.assertEqual(vs.get("r_frame_rate"), "30/1")
            self.assertEqual(vs.get("sample_aspect_ratio"), "1:1")
        finally:
            if os.path.isfile(out_mp4):
                os.unlink(out_mp4)

    def test_word_boundary_dedup_badges_and_stage_overflow_hidden(self) -> None:
        from playwright.sync_api import sync_playwright

        cases = [
            ("visual_journalism", "timeline_clock", ["lbl-tc-1", "lbl-tc-2", "lbl-tc-3"]),
            ("cartoon_collage", "flip_compare", ["lbl-fc-1", "lbl-fc-2"]),
            ("white_catalog", "precision_dial", ["lbl-pd-1", "lbl-pd-2"]),
            ("vintage_sketch", "ink_compass", ["lbl-ic-1", "lbl-ic-2"]),
        ]
        bad_tags = [
            "Advanced Diagnostics Methods",
            "Analytical Techniques Overview",
            "Analytical Techniques Protocol",
        ]
        with tempfile.TemporaryDirectory(prefix="badge_qa_") as td:
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    for tpl_id, motif_id, ids in cases:
                        props = validate_template_props(
                            tpl_id,
                            {
                                "style_preset": "editorial_light",
                                "language": "en",
                                "aspect_ratio": "9:16",
                                "duration_sec": 4.0,
                                "scene_index": 3,
                                "scene_total": 4,
                                "visual_seed": 123,
                                "vector_motif": motif_id,
                                "kicker": "ADVANCED DIAGNOSTICS",
                                "headline": "Analytical Techniques Summary",
                                "tags": bad_tags,
                                "bullets": ["First item", "Second item", "Third item"],
                            },
                        )
                        fp = Path(td) / f"{tpl_id}.html"
                        fp.write_text(hydrate_template_html(tpl_id, props), encoding="utf-8")
                        pg = browser.new_page(viewport={"width": 1080, "height": 1920})
                        pg.goto(fp.as_uri(), wait_until="load", timeout=15000)
                        pg.wait_for_function("window.__READY === true", timeout=15000)
                        ov = str(pg.evaluate("getComputedStyle(document.getElementById('vector-hero-stage')).overflow"))
                        self.assertEqual(ov, "hidden", msg=f"{tpl_id} overflow={ov}")
                        texts = [str(pg.evaluate(f"document.getElementById('{eid}').textContent")).strip() for eid in ids]
                        for t in texts:
                            self.assertNotIn("DIAGNOS", t.replace("DIAGNOSTICS", ""), msg=f"{tpl_id} mid-word slice: {texts}")
                            self.assertNotIn("TECHN", t.replace("TECHNIQUES", ""), msg=f"{tpl_id} mid-word slice: {texts}")
                            self.assertLessEqual(len(t), 14, msg=f"{tpl_id} label >14 chars: {texts}")
                        self.assertEqual(len({t.lower() for t in texts}), len(texts), msg=f"{tpl_id} duplicate badges: {texts}")
                        pg.close()
                finally:
                    browser.close()

    def test_snapshot_scene1_light_theme_continuity(self) -> None:
        self.assertEqual(
            align_snapshot_visual_preset("obsidian_mesh", style_preset="editorial_light", has_website_snapshot=True),
            "editorial_light",
        )
        self.assertEqual(
            align_snapshot_visual_preset("obsidian_mesh", style_preset="paper_print", has_website_snapshot=True),
            "editorial_light",
        )
        self.assertEqual(
            align_snapshot_visual_preset("obsidian_mesh", style_preset="cinematic_dark", has_website_snapshot=True),
            "obsidian_mesh",
        )
        self.assertEqual(
            align_snapshot_visual_preset("obsidian_mesh", style_preset="editorial_light", has_website_snapshot=False),
            "obsidian_mesh",
        )

    def test_all_three_templates_continuous_motion_typography_karaoke_and_no_spurious_rupee(self) -> None:
        from playwright.sync_api import sync_playwright

        cases = [
            (
                "cartoon_collage",
                "comic_callout",
                "getComputedStyle(document.getElementById('cc-ring')).transform",
                "Submit Data Through Official Portal",
            ),
            (
                "white_catalog",
                "precision_dial",
                "getComputedStyle(document.getElementById('pd-hand')).transform",
                "Standard Operating Procedure Overview",
            ),
            (
                "vintage_sketch",
                "ink_compass",
                "getComputedStyle(document.getElementById('ic-needle')).transform",
                "Archival Verification Guidelines",
            ),
        ]
        dur = 6.0
        en_words = ["Submit", "verified", "records", "through", "the", "official", "portal", "before", "review", "starts."]
        xss = "</script><img src=x onerror=alert(1)>"

        with tempfile.TemporaryDirectory(prefix="exp_par_") as td:
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    for tpl_id, motif_id, motion_expr, headline in cases:
                        props = validate_template_props(
                            tpl_id,
                            {
                                "style_preset": "editorial_light",
                                "language": "en",
                                "aspect_ratio": "9:16",
                                "duration_sec": dur,
                                "scene_index": 2,
                                "scene_total": 4,
                                "visual_seed": 4242,
                                "vector_motif": motif_id,
                                "brand_name": "Your Brand",
                                "kicker": "PORTAL GUIDE",
                                "headline": headline,
                                "bullets": ["First point", "Second point", "Third point"],
                                "phrases": _cues(en_words, dur),
                                "tags": ["PORTAL", "CHECK"],
                            },
                        )
                        p = Path(td) / f"{tpl_id}.html"
                        p.write_text(hydrate_template_html(tpl_id, props), encoding="utf-8")
                        pg = browser.new_page(viewport={"width": 1080, "height": 1920})
                        ext: list[str] = []
                        pg.on("request", lambda r: ext.append(str(r.url)) if str(r.url).startswith(("http://", "https://")) else None)
                        pg.goto(p.as_uri(), wait_until="load", timeout=15000)
                        pg.wait_for_function("window.__READY === true", timeout=15000)
                        self.assertEqual(ext, [], msg=tpl_id)

                        pg.evaluate("window.__setTime(0.0)")
                        op0 = float(pg.evaluate("parseFloat(getComputedStyle(document.querySelector('#headline-col')).opacity)"))
                        self.assertGreaterEqual(op0, 0.85, msg=tpl_id)
                        self.assertEqual(pg.evaluate("document.getElementById('scene-counter').textContent"), "02 / 04", msg=tpl_id)

                        # No spurious rupee character on non-financial portal scene
                        body_txt = str(pg.evaluate("document.body.innerText"))
                        self.assertNotIn("₹", body_txt, msg=f"Spurious ₹ found in {tpl_id}")

                        # Mobile-first typography sizes
                        h_fs = float(pg.evaluate("parseFloat(getComputedStyle(document.getElementById('headline-text')).fontSize)"))
                        k_fs = float(pg.evaluate("parseFloat(getComputedStyle(document.querySelector('.karaoke-word')).fontSize)"))
                        b_sel = ".bullet-txt" if tpl_id == "cartoon_collage" else (".cat-txt" if tpl_id == "white_catalog" else ".sk-txt")
                        b_fs = float(pg.evaluate(f"parseFloat(getComputedStyle(document.querySelector('{b_sel}')).fontSize)"))
                        self.assertGreaterEqual(h_fs, 58.0, msg=tpl_id)
                        self.assertGreaterEqual(b_fs, 28.0, msg=tpl_id)
                        self.assertGreaterEqual(k_fs, 36.0, msg=tpl_id)

                        # Continuous 3-beat motion deltas: 1.5s -> 3.5s -> 5.5s
                        vals = []
                        for ts in (1.5, 3.5, 5.5):
                            pg.evaluate(f"window.__setTime({ts})")
                            vals.append(str(pg.evaluate(motion_expr)))
                        self.assertNotEqual(vals[0], vals[1], msg=f"{tpl_id} froze 1.5s->3.5s: {vals}")
                        self.assertNotEqual(vals[1], vals[2], msg=f"{tpl_id} froze 3.5s->5.5s: {vals}")

                        # Active karaoke word & spotlight shift across time
                        pg.evaluate("window.__setTime(0.4)")
                        w1 = str(pg.evaluate("document.querySelector('.karaoke-word.is-active').textContent"))
                        pg.evaluate("window.__setTime(4.8)")
                        w2 = str(pg.evaluate("document.querySelector('.karaoke-word.is-active').textContent"))
                        self.assertNotEqual(w1, w2, msg=tpl_id)
                        pg.close()

                        # Marathi Devanagari letter-spacing: 0 + XSS escaping + numeric-only gauge check
                        p_mr = validate_template_props(
                            tpl_id,
                            {
                                "style_preset": "editorial_light",
                                "language": "mr",
                                "aspect_ratio": "9:16",
                                "duration_sec": 3.0,
                                "scene_index": 1,
                                "scene_total": 3,
                                "visual_seed": 111,
                                "hero_stat": "TQM",
                                "kicker": "अपडेट",
                                "headline": f"प्रशिक्षण आणि विकास योजना {xss}",
                                "bullets": ["पहिला मुद्दा"],
                            },
                        )
                        fm = Path(td) / f"{tpl_id}_mr.html"
                        fm.write_text(hydrate_template_html(tpl_id, p_mr), encoding="utf-8")
                        pm = browser.new_page(viewport={"width": 1080, "height": 1920})
                        pm.goto(fm.as_uri(), wait_until="load", timeout=15000)
                        pm.wait_for_function("window.__READY === true", timeout=15000)
                        self.assertNotEqual(
                            pm.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')"),
                            "radial_gauge",
                            msg=f"{tpl_id} accepted non-numeric TQM",
                        )
                        ls = str(pm.evaluate("getComputedStyle(document.getElementById('headline-text')).letterSpacing"))
                        self.assertIn(ls, ("0px", "normal"), msg=tpl_id)
                        self.assertEqual(int(pm.evaluate("document.querySelectorAll('#headline-text img').length")), 0)
                        self.assertIn(xss, str(pm.evaluate("document.getElementById('headline-text').textContent")))
                        pm.close()
                finally:
                    browser.close()

    def test_smoke_render_cartoon_collage_9x16_mp4(self) -> None:
        fd, out_mp4 = tempfile.mkstemp(prefix="cc_9x16_smoke_", suffix=".mp4")
        os.close(fd)
        try:
            t0 = time.perf_counter()
            render_gsap_segment_mp4(
                "cartoon_collage",
                {
                    "style_preset": "editorial_light",
                    "language": "en",
                    "aspect_ratio": "9:16",
                    "duration_sec": 2.5,
                    "scene_index": 2,
                    "scene_total": 4,
                    "visual_seed": 4242,
                    "vector_motif": "comic_callout",
                    "brand_name": "Your Brand",
                    "kicker": "PORTAL GUIDE",
                    "headline": "Submit Data Through Official Portal",
                    "bullets": ["Verify fields", "Upload documents", "Track status"],
                    "phrases": _cues(["Submit", "data", "through", "the", "official", "portal", "today."], 2.5),
                },
                out_mp4,
                width=1080,
                height=1920,
                fps=30,
            )
            elapsed = time.perf_counter() - t0
            print(f"\n[SmokeRender] cartoon_collage 2.5s 30fps 1080x1920: {elapsed:.2f}s", flush=True)
            info = json.loads(
                subprocess.check_output(
                    ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", out_mp4],
                    text=True,
                    timeout=20,
                )
            )
            vs = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual(vs.get("codec_name"), "h264")
            self.assertEqual(vs.get("width"), 1080)
            self.assertEqual(vs.get("height"), 1920)
            self.assertEqual(vs.get("pix_fmt"), "yuv420p")
            self.assertEqual(vs.get("r_frame_rate"), "30/1")
            self.assertEqual(vs.get("sample_aspect_ratio"), "1:1")
        finally:
            if os.path.isfile(out_mp4):
                os.unlink(out_mp4)


if __name__ == "__main__":
    unittest.main()
