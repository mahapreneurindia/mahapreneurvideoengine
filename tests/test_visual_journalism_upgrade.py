"""Offline Playwright + ffprobe tests for mid-sentence outro branding & upgraded visual_journalism."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.compositor import resolve_outro_text
from engine.gsap_template_renderer import (
    hydrate_template_html,
    launch_chromium_browser,
    render_gsap_segment_mp4,
    validate_template_props,
)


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


class TestVisualJournalismUpgrade(unittest.TestCase):
    def test_mid_sentence_follow_injection_and_idempotency(self) -> None:
        txt, bname = resolve_outro_text(
            {"brand_name": "Acme Foods"},
            language="en-IN",
            outro_narration="Master your processing quality. Follow for more food science breakthroughs.",
        )
        self.assertEqual(bname, "Acme Foods")
        self.assertEqual(
            txt,
            "Master your processing quality. Follow Acme Foods for more food science breakthroughs.",
        )

        # Lowercase preserved
        txt_low, _ = resolve_outro_text(
            {"brand_name": "Acme Foods"},
            language="en-IN",
            outro_narration="Stay sharp and follow to learn weekly.",
        )
        self.assertEqual(txt_low, "Stay sharp and follow Acme Foods to learn weekly.")

        # Idempotent when brand_name already appears anywhere
        already = "Acme Foods brings daily briefs. Follow for more updates."
        txt_dup, _ = resolve_outro_text(
            {"brand_name": "Acme Foods"},
            language="en-IN",
            outro_narration=already,
        )
        self.assertEqual(txt_dup, already)

    def test_outro_tts_and_visual_handoff_mock(self) -> None:
        raw_outro = "Follow for more industry-backed safety insights and daily updates."
        bk = {"brand_name": "Acme Foods"}
        captured_tts: list[str] = []

        def _fake_tts(text: str, output_path: str, **_kwargs):
            captured_tts.append(text)
            Path(output_path).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            return output_path

        outro_text, bname = resolve_outro_text(bk, language="en-IN", outro_narration=raw_outro)
        self.assertEqual(bname, "Acme Foods")
        self.assertIn("Acme Foods", outro_text)
        with tempfile.TemporaryDirectory(prefix="outro_handoff_") as td:
            with patch("scripts.tts_sarvam.synthesize_marathi_tts", side_effect=_fake_tts):
                from scripts.tts_sarvam import synthesize_marathi_tts
                synthesize_marathi_tts(text=outro_text, output_path=os.path.join(td, "o.wav"), lang_code="en-IN", brand_name=bname)
        self.assertEqual(len(captured_tts), 1)
        self.assertEqual(captured_tts[0], outro_text)
        self.assertIn("Acme Foods", captured_tts[0])

    def test_visual_journalism_karaoke_spotlight_metric_and_mr_qa(self) -> None:
        from playwright.sync_api import sync_playwright

        dur = 3.6
        en_words = ["Standardized", "intake", "forms", "cut", "review", "cycles", "across", "every", "regional", "hub", "this", "quarter."]
        xss = "</script><img src=x onerror=alert(1)>"
        props_en = validate_template_props(
            "visual_journalism",
            {
                "style_preset": "editorial_light",
                "language": "en",
                "aspect_ratio": "9:16",
                "duration_sec": dur,
                "scene_index": 1,
                "scene_total": 6,
                "brand_name": "Your Brand",
                "kicker": "FIELD REPORT",
                "date_label": "DEC 2026",
                "headline": "Digital Intake Cuts Turnaround Time",
                "hero_stat": "100%",
                "stat_unit": "verified",
                "highlight_quote": "Verified submissions dropped rework sharply.",
                "bullets": [
                    "Automated validation caught missing fields early",
                    "Real-time alerts notified review teams immediately",
                    "Open audit logs simplified quarterly compliance",
                ],
                "phrases": _cues(en_words, dur),
                "citation_label": "Annual Digest",
                "source_title": "Operations Report 2026",
                "page_number": "14",
            },
        )
        html_en = hydrate_template_html("visual_journalism", props_en)

        props_mr = validate_template_props(
            "visual_journalism",
            {
                "style_preset": "paper_print",
                "language": "mr",
                "aspect_ratio": "9:16",
                "duration_sec": 3.0,
                "scene_index": 2,
                "scene_total": 5,
                "brand_name": "आपला ब्रँड",
                "kicker": "मुख्य अपडेट",
                "headline": f"प्रशिक्षण आणि ग्रामीण उद्योजकता विकास {xss}",
                "bullets": ["पहिला मुद्दा", "दुसरा मुद्दा"],
                "phrases": _cues(["प्रशिक्षण", "आणि", "विकास", "योजना"], 3.0),
            },
        )
        html_mr = hydrate_template_html("visual_journalism", props_mr)

        with tempfile.TemporaryDirectory(prefix="vj_qa_") as td:
            p_en = Path(td) / "en.html"
            p_mr = Path(td) / "mr.html"
            p_en.write_text(html_en, encoding="utf-8")
            p_mr.write_text(html_mr, encoding="utf-8")

            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    pg = browser.new_page(viewport={"width": 1080, "height": 1920})
                    ext: list[str] = []
                    pg.on("request", lambda r: ext.append(str(r.url)) if str(r.url).startswith(("http://", "https://")) else None)
                    pg.goto(p_en.as_uri(), wait_until="load", timeout=15000)
                    pg.wait_for_function("window.__READY === true", timeout=15000)
                    self.assertEqual(ext, [])

                    pg.evaluate("window.__setTime(0.0)")
                    op0 = float(pg.evaluate("parseFloat(getComputedStyle(document.querySelector('#headline-col')).opacity)"))
                    self.assertGreaterEqual(op0, 0.85)
                    self.assertEqual(pg.evaluate("document.getElementById('scene-counter').textContent"), "01 / 06")

                    # Mobile-first typography sizes + natural flex karaoke spacing
                    h_fs = float(pg.evaluate("parseFloat(getComputedStyle(document.getElementById('headline-text')).fontSize)"))
                    b_fs = float(pg.evaluate("parseFloat(getComputedStyle(document.querySelector('.bullet-txt')).fontSize)"))
                    k_fs = float(pg.evaluate("parseFloat(getComputedStyle(document.querySelector('.karaoke-word')).fontSize)"))
                    k_disp = str(pg.evaluate("getComputedStyle(document.querySelector('.karaoke-page.is-current')).display"))
                    k_jc = str(pg.evaluate("getComputedStyle(document.querySelector('.karaoke-page.is-current')).justifyContent"))
                    self.assertGreaterEqual(h_fs, 60.0)
                    self.assertGreaterEqual(b_fs, 30.0)
                    self.assertGreaterEqual(k_fs, 36.0)
                    self.assertEqual(k_disp, "flex")
                    self.assertEqual(k_jc, "center")

                    # Vector Hero Stage: radial_gauge + animated stroke-dashoffset delta
                    vh_h = float(pg.evaluate("document.getElementById('vector-hero-stage').getBoundingClientRect().height"))
                    motif = str(pg.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')"))
                    self.assertGreaterEqual(vh_h, 220.0)
                    self.assertEqual(motif, "radial_gauge")

                    pg.evaluate("window.__setTime(0.1)")
                    arc_early = float(pg.evaluate("parseFloat(getComputedStyle(document.getElementById('rg-arc')).strokeDashoffset)"))
                    pg.evaluate("window.__setTime(2.0)")
                    arc_late = float(pg.evaluate("parseFloat(getComputedStyle(document.getElementById('rg-arc')).strokeDashoffset)"))
                    self.assertNotAlmostEqual(arc_early, arc_late, delta=5.0)

                    pg.evaluate("window.__setTime(0.3)")
                    w_early = str(pg.evaluate("document.querySelector('.karaoke-word.is-active').textContent"))
                    b_early = int(pg.evaluate("Array.from(document.querySelectorAll('.bullet-row')).findIndex(e => e.classList.contains('is-spotlight'))"))

                    pg.evaluate("window.__setTime(2.8)")
                    w_late = str(pg.evaluate("document.querySelector('.karaoke-word.is-active').textContent"))
                    b_late = int(pg.evaluate("Array.from(document.querySelectorAll('.bullet-row')).findIndex(e => e.classList.contains('is-spotlight'))"))

                    self.assertNotEqual(w_early, w_late)
                    self.assertNotEqual(b_early, b_late)
                    pg.close()

                    # Verify non-stat scenes cycle through distinct motifs across scene_index=1..5
                    seen_motifs: set[str] = set()
                    for idx in range(1, 6):
                        p_cyc = validate_template_props(
                            "visual_journalism",
                            {
                                "style_preset": "editorial_light",
                                "language": "en",
                                "aspect_ratio": "9:16",
                                "duration_sec": 2.0,
                                "scene_index": idx,
                                "scene_total": 5,
                                "brand_name": "Your Brand",
                                "kicker": "UPDATE",
                                "headline": "General Field Briefing Headline",
                                "bullets": ["Point one"],
                            },
                        )
                        c_path = Path(td) / f"cyc_{idx}.html"
                        c_path.write_text(hydrate_template_html("visual_journalism", p_cyc), encoding="utf-8")
                        pc = browser.new_page(viewport={"width": 1080, "height": 1920})
                        pc.goto(c_path.as_uri(), wait_until="load", timeout=15000)
                        pc.wait_for_function("window.__READY === true", timeout=15000)
                        seen_motifs.add(str(pc.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')")))
                        pc.close()
                    self.assertEqual(len(seen_motifs), 5)

                    pm = browser.new_page(viewport={"width": 1080, "height": 1920})
                    dialogs: list[str] = []
                    pm.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
                    pm.goto(p_mr.as_uri(), wait_until="load", timeout=15000)
                    pm.wait_for_function("window.__READY === true", timeout=15000)
                    ls_h = str(pm.evaluate("getComputedStyle(document.getElementById('headline-text')).letterSpacing"))
                    ls_w = str(pm.evaluate("getComputedStyle(document.querySelector('.karaoke-word')).letterSpacing"))
                    self.assertIn(ls_h, ("0px", "normal"))
                    self.assertIn(ls_w, ("0px", "normal"))
                    self.assertEqual(dialogs, [])
                    self.assertEqual(int(pm.evaluate("document.querySelectorAll('#headline-text img').length")), 0)
                    self.assertIn(xss, str(pm.evaluate("document.getElementById('headline-text').textContent")))
                    pm.close()
                finally:
                    browser.close()

    def test_smoke_render_visual_journalism_9x16_mp4(self) -> None:
        fd, out_mp4 = tempfile.mkstemp(prefix="vj_9x16_smoke_", suffix=".mp4")
        os.close(fd)
        try:
            t0 = time.perf_counter()
            render_gsap_segment_mp4(
                "visual_journalism",
                {
                    "style_preset": "editorial_light",
                    "language": "en",
                    "aspect_ratio": "9:16",
                    "duration_sec": 2.0,
                    "scene_index": 2,
                    "scene_total": 6,
                    "brand_name": "Your Brand",
                    "kicker": "FIELD REPORT",
                    "headline": "Digital Intake Cuts Turnaround Time",
                    "hero_stat": "100%",
                    "stat_unit": "verified",
                    "bullets": ["Automated validation", "Real-time alerts", "Audit logs"],
                    "phrases": _cues(["Digital", "intake", "cuts", "review", "time", "sharply."], 2.0),
                },
                out_mp4,
                width=1080,
                height=1920,
                fps=30,
            )
            elapsed = time.perf_counter() - t0
            print(f"\n[SmokeRender] visual_journalism 2.0s 30fps 1080x1920: {elapsed:.2f}s", flush=True)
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
