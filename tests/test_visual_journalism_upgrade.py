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

    def test_edge_tts_communicate_preserves_brand_name(self) -> None:
        import types
        from scripts.tts_sarvam import synthesize_marathi_tts

        captured: list[str] = []

        class _FakeCommunicate:
            def __init__(self, text: str, voice: str):
                captured.append(text)
                self.voice = voice

            async def stream(self):
                yield {"type": "audio", "data": b"\xff\xfb\x90\x00" * 8}

        fake_edge_tts = types.SimpleNamespace(Communicate=_FakeCommunicate)

        cases = [
            ("normal", "", None),
            ("empty_bpron", "", None),
            ("ws_bpron", "   ", None),
            ("empty_override_dict", "", {"AcmeFoods": ""}),
            ("ws_override_list", "", [{"match": "AcmeFoods", "say": "   "}]),
            ("null_bpron", "null", None),
        ]

        with tempfile.TemporaryDirectory(prefix="edge_brand_") as td:
            def _fake_subproc_run(cmd, **_kwargs):
                out_p = cmd[-1]
                Path(out_p).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
                return types.SimpleNamespace(returncode=0)

            with patch.dict(sys.modules, {"edge_tts": fake_edge_tts}), patch(
                "scripts.tts_sarvam.subprocess.run", side_effect=_fake_subproc_run
            ):
                for name, b_pron, overrides in cases:
                    captured.clear()
                    out_wav = os.path.join(td, f"{name}.wav")
                    synthesize_marathi_tts(
                        text="Follow AcmeFoods for more food science insights.",
                        output_path=out_wav,
                        lang_code="en-IN",
                        label="outro",
                        tts_provider="edge-tts",
                        pronunciation_overrides=overrides,
                        brand_name="AcmeFoods",
                        brand_pronunciation=b_pron,
                    )
                    self.assertEqual(len(captured), 1, msg=name)
                    spoken = captured[0].lower()
                    self.assertTrue(
                        "acmefoods" in spoken or "acme foods" in spoken,
                        msg=f"Brand dropped in case {name}: {captured[0]!r}",
                    )

    def test_english_edge_tts_skips_devanagari_override_while_marathi_applies_it(self) -> None:
        import re
        import types
        from scripts.tts_sarvam import synthesize_marathi_tts

        captured: list[tuple[str, str]] = []

        class _FakeCommunicate:
            def __init__(self, text: str, voice: str):
                captured.append((text, voice))

            async def stream(self):
                yield {"type": "audio", "data": b"\xff\xfb\x90\x00" * 8}

        fake_edge_tts = types.SimpleNamespace(Communicate=_FakeCommunicate)
        deva_pron = "अ‍ॅक्मे फूड्स"

        with tempfile.TemporaryDirectory(prefix="edge_script_") as td:
            def _fake_subproc_run(cmd, **_kwargs):
                Path(cmd[-1]).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
                return types.SimpleNamespace(returncode=0)

            with patch.dict(sys.modules, {"edge_tts": fake_edge_tts}), patch(
                "scripts.tts_sarvam.subprocess.run", side_effect=_fake_subproc_run
            ):
                # English voice MUST skip Devanagari brand_pronunciation & pronunciation_overrides
                captured.clear()
                synthesize_marathi_tts(
                    text="Follow AcmeFoods for more science-backed insights.",
                    output_path=os.path.join(td, "en.wav"),
                    lang_code="en-IN",
                    label="outro",
                    tts_provider="edge-tts",
                    pronunciation_overrides={"AcmeFoods": deva_pron},
                    brand_name="AcmeFoods",
                    brand_pronunciation=deva_pron,
                )
                self.assertEqual(len(captured), 1)
                en_text, en_voice = captured[0]
                self.assertEqual(en_voice, "en-IN-PrabhatNeural")
                self.assertIsNone(re.search(r"[\u0900-\u0D7F]", en_text), msg=f"Devanagari leaked to EN TTS: {en_text!r}")
                self.assertTrue("acmefoods" in en_text.lower() or "acme foods" in en_text.lower(), msg=en_text)

                # Marathi voice MUST keep applying Devanagari brand_pronunciation
                captured.clear()
                synthesize_marathi_tts(
                    text="अधिक माहितीसाठी AcmeFoods ला फॉलो करा.",
                    output_path=os.path.join(td, "mr.wav"),
                    lang_code="mr-IN",
                    label="outro",
                    tts_provider="edge-tts",
                    pronunciation_overrides={"AcmeFoods": deva_pron},
                    brand_name="AcmeFoods",
                    brand_pronunciation=deva_pron,
                )
                self.assertEqual(len(captured), 1)
                mr_text, mr_voice = captured[0]
                self.assertEqual(mr_voice, "mr-IN-AarohiNeural")
                self.assertIn(deva_pron, mr_text)

    def test_tts_endash_sau_retry_and_voice_fallback(self) -> None:
        import types
        from scripts.tts_sarvam import normalize_text_for_tts, sanitize_tts_text, synthesize_marathi_tts

        sanitized = sanitize_tts_text("ICAR–NAARM\u200b announced training for SAU.")
        self.assertNotIn("–", sanitized)
        self.assertNotIn("\u200b", sanitized)
        norm_en = normalize_text_for_tts(sanitized, language="en-IN")
        self.assertIn("S A U", norm_en)
        self.assertIn("I C A R", norm_en)
        self.assertIn("N A A R M", norm_en)

        # Retry succeeds on attempt 2 after attempt 1 returns empty audio bytes
        calls: list[str] = []

        class _RetryComm:
            def __init__(self, _text: str, voice: str):
                calls.append(voice)
                self.n = len(calls)

            async def stream(self):
                if self.n >= 2:
                    yield {"type": "audio", "data": b"\xff\xfb\x90\x00" * 16}

        def _fake_ff(cmd, **_kwargs):
            Path(cmd[-1]).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            return types.SimpleNamespace(returncode=0)

        with tempfile.TemporaryDirectory(prefix="tts_retry_") as td:
            with patch.dict(sys.modules, {"edge_tts": types.SimpleNamespace(Communicate=_RetryComm)}), patch(
                "scripts.tts_sarvam.subprocess.run", side_effect=_fake_ff
            ), patch("time.sleep", return_value=None):
                synthesize_marathi_tts(
                    text="ICAR–NAARM SAU update.",
                    output_path=os.path.join(td, "r.wav"),
                    lang_code="en-IN",
                    label="scene_0",
                    tts_provider="edge-tts",
                )
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0], "en-IN-PrabhatNeural")
            self.assertEqual(calls[1], "en-IN-PrabhatNeural")

        # Voice fallback: primary en-IN-PrabhatNeural fails 3x -> en-IN-NeerjaNeural succeeds
        fb_calls: list[str] = []

        class _FallbackComm:
            def __init__(self, _text: str, voice: str):
                self.voice = voice
                fb_calls.append(voice)

            async def stream(self):
                if self.voice == "en-IN-NeerjaNeural":
                    yield {"type": "audio", "data": b"\xff\xfb\x90\x00" * 16}

        with tempfile.TemporaryDirectory(prefix="tts_fb_") as td:
            with patch.dict(sys.modules, {"edge_tts": types.SimpleNamespace(Communicate=_FallbackComm)}), patch(
                "scripts.tts_sarvam.subprocess.run", side_effect=_fake_ff
            ), patch("time.sleep", return_value=None):
                synthesize_marathi_tts(
                    text="Participants will cover Android.",
                    output_path=os.path.join(td, "fb.wav"),
                    lang_code="en-IN",
                    label="scene_3",
                    tts_provider="edge-tts",
                )
            self.assertEqual(fb_calls.count("en-IN-PrabhatNeural"), 3)
            self.assertIn("en-IN-NeerjaNeural", fb_calls)

    def test_cycle_loop_bounds_nonpct_gauge_step_pathway_and_wide_table_fit(self) -> None:
        from playwright.sync_api import sync_playwright
        from engine.website_snapshot import compute_fit_table_scale

        self.assertEqual(compute_fit_table_scale(1440, 1440), 1.0)
        self.assertEqual(compute_fit_table_scale(1800, 1440), 0.8)
        self.assertEqual(compute_fit_table_scale(3000, 1440), 0.6)

        with tempfile.TemporaryDirectory(prefix="vj_dec22_") as td:
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    # 1. cycle_loop orbit stays strictly inside #vector-hero-stage across all timestamps + unique center label
                    p_cy = validate_template_props(
                        "visual_journalism",
                        {
                            "style_preset": "editorial_light",
                            "language": "en",
                            "aspect_ratio": "9:16",
                            "duration_sec": 6.0,
                            "scene_index": 4,
                            "scene_total": 4,
                            "visual_seed": 2026,
                            "vector_motif": "cycle_loop",
                            "kicker": "PROGRAM CONTENT",
                            "headline": "Android Application Development",
                            "bullets": ["Sensors", "Offline sync", "Field UI"],
                        },
                    )
                    f_cy = Path(td) / "cy.html"
                    f_cy.write_text(hydrate_template_html("visual_journalism", p_cy), encoding="utf-8")
                    pg = browser.new_page(viewport={"width": 1080, "height": 1920})
                    pg.goto(f_cy.as_uri(), wait_until="load", timeout=15000)
                    pg.wait_for_function("window.__READY === true", timeout=15000)
                    sr = pg.evaluate("() => { const r = document.getElementById('vector-hero-stage').getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom}; }")
                    for ts in (0.0, 0.5, 1.5, 3.5, 5.5):
                        pg.evaluate(f"window.__setTime({ts})")
                        cr = pg.evaluate("() => { const r = document.getElementById('cy-ring').getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom}; }")
                        self.assertGreaterEqual(cr["l"], sr["l"] - 2.0, msg=f"t={ts} left clipped: {cr} vs {sr}")
                        self.assertLessEqual(cr["r"], sr["r"] + 2.0, msg=f"t={ts} right clipped: {cr} vs {sr}")
                        self.assertGreaterEqual(cr["t"], sr["t"] - 2.0, msg=f"t={ts} top clipped: {cr} vs {sr}")
                        self.assertLessEqual(cr["b"], sr["b"] + 2.0, msg=f"t={ts} bottom clipped: {cr} vs {sr}")
                    lbl_center = str(pg.evaluate("document.getElementById('lbl-cy-c').textContent")).strip()
                    lbl_pill = str(pg.evaluate("document.getElementById('status-pill-text').textContent")).strip()
                    self.assertNotEqual(lbl_center.lower(), lbl_pill.lower(), msg=f"Duplicate label: {lbl_center!r}")
                    pg.close()

                    # 2. non-% radial_gauge (5900) fills ~76% arc clearly
                    p_rg = validate_template_props(
                        "visual_journalism",
                        {
                            "style_preset": "editorial_light",
                            "language": "en",
                            "aspect_ratio": "9:16",
                            "duration_sec": 5.0,
                            "scene_index": 3,
                            "scene_total": 4,
                            "hero_stat": "5900",
                            "stat_unit": "COURSE FEE",
                            "headline": "Registration Details",
                        },
                    )
                    f_rg = Path(td) / "rg.html"
                    f_rg.write_text(hydrate_template_html("visual_journalism", p_rg), encoding="utf-8")
                    pr = browser.new_page(viewport={"width": 1080, "height": 1920})
                    pr.goto(f_rg.as_uri(), wait_until="load", timeout=15000)
                    pr.wait_for_function("window.__READY === true", timeout=15000)
                    pr.evaluate("window.__setTime(4.8)")
                    off_end = float(pr.evaluate("parseFloat(getComputedStyle(document.getElementById('rg-arc')).strokeDashoffset)"))
                    self.assertLess(off_end, 160.0, msg=f"Non-% gauge arc too empty: strokeDashoffset={off_end}")
                    pr.close()

                    # 3. 10s step_pathway keeps moving through t=2.0 -> 5.0 -> 8.0s
                    p_sp = validate_template_props(
                        "visual_journalism",
                        {
                            "style_preset": "editorial_light",
                            "language": "en",
                            "aspect_ratio": "9:16",
                            "duration_sec": 10.0,
                            "scene_index": 2,
                            "scene_total": 4,
                            "vector_motif": "step_pathway",
                            "headline": "Application Roadmap",
                        },
                    )
                    f_sp = Path(td) / "sp.html"
                    f_sp.write_text(hydrate_template_html("visual_journalism", p_sp), encoding="utf-8")
                    ps = browser.new_page(viewport={"width": 1080, "height": 1920})
                    ps.goto(f_sp.as_uri(), wait_until="load", timeout=15000)
                    ps.wait_for_function("window.__READY === true", timeout=15000)
                    sp_vals = []
                    for ts in (2.0, 5.0, 8.0):
                        ps.evaluate(f"window.__setTime({ts})")
                        sp_vals.append(
                            (
                                float(ps.evaluate("parseFloat(getComputedStyle(document.getElementById('sp-seg1')).strokeDashoffset)")),
                                float(ps.evaluate("parseFloat(getComputedStyle(document.getElementById('sp-seg2')).strokeDashoffset)")),
                            )
                        )
                    self.assertNotEqual(sp_vals[0], sp_vals[1], msg=sp_vals)
                    self.assertNotEqual(sp_vals[1], sp_vals[2], msg=sp_vals)
                    ps.close()
                finally:
                    browser.close()

    def test_cross_video_visual_seed_variety_numeric_gauge_and_new_motifs(self) -> None:
        from playwright.sync_api import sync_playwright
        from engine.gsap_template_renderer import compute_visual_seed, is_numeric_hero_stat

        self.assertFalse(is_numeric_hero_stat("TQM"))
        self.assertFalse(is_numeric_hero_stat("ROI"))
        self.assertTrue(is_numeric_hero_stat("95%"))
        self.assertTrue(is_numeric_hero_stat("₹1.2L"))
        self.assertNotEqual(
            compute_visual_seed("job-a", "Supply Chain Update"),
            compute_visual_seed("job-b", "Supply Chain Update"),
        )

        with tempfile.TemporaryDirectory(prefix="vj_var_") as td:
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    def _run_video(seed: int) -> tuple[list[str], list[str]]:
                        ms, ls = [], []
                        for idx in range(1, 5):
                            p = validate_template_props(
                                "visual_journalism",
                                {
                                    "style_preset": "editorial_light",
                                    "language": "en",
                                    "aspect_ratio": "9:16",
                                    "duration_sec": 4.0,
                                    "scene_index": idx,
                                    "scene_total": 4,
                                    "visual_seed": seed,
                                    "brand_name": "Your Brand",
                                    "kicker": "BRIEFING",
                                    "headline": f"Operational Metric Update {idx}",
                                    "bullets": ["Alpha point", "Beta point", "Gamma point"],
                                    "tags": ["CUSTOM ONE", "CUSTOM TWO", "CUSTOM END"],
                                },
                            )
                            fp = Path(td) / f"v_{seed}_{idx}.html"
                            fp.write_text(hydrate_template_html("visual_journalism", p), encoding="utf-8")
                            pg = browser.new_page(viewport={"width": 1080, "height": 1920})
                            pg.goto(fp.as_uri(), wait_until="load", timeout=15000)
                            pg.wait_for_function("window.__READY === true", timeout=15000)
                            ms.append(str(pg.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')")))
                            ls.append(str(pg.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-layout')")))
                            pg.close()
                        return ms, ls

                    m1, l1 = _run_video(101)
                    m2, l2 = _run_video(90909)
                    self.assertEqual(len(set(m1)), 4, msg=m1)
                    self.assertEqual(len(set(l1)), 4, msg=l1)
                    self.assertEqual(len(set(m2)), 4, msg=m2)
                    self.assertEqual(len(set(l2)), 4, msg=l2)
                    self.assertNotEqual(m1, m2, msg=f"Motifs did not vary across seeds: {m1} vs {m2}")
                    self.assertNotEqual(l1, l2, msg=f"Layouts did not vary across seeds: {l1} vs {l2}")

                    # Numeric-only radial_gauge: "TQM" rejected, "95%" accepted & 32-char subtitle fits horizontally
                    p_tqm = validate_template_props("visual_journalism", {
                        "style_preset": "editorial_light", "language": "en", "aspect_ratio": "9:16",
                        "duration_sec": 3.0, "scene_index": 2, "scene_total": 4, "visual_seed": 42,
                        "kicker": "QUALITY", "headline": "Quality Management Framework", "hero_stat": "TQM",
                    })
                    f_tqm = Path(td) / "tqm.html"
                    f_tqm.write_text(hydrate_template_html("visual_journalism", p_tqm), encoding="utf-8")
                    pt = browser.new_page(viewport={"width": 1080, "height": 1920})
                    pt.goto(f_tqm.as_uri(), wait_until="load", timeout=15000)
                    pt.wait_for_function("window.__READY === true", timeout=15000)
                    self.assertNotEqual(pt.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')"), "radial_gauge")
                    pt.close()

                    p_num = validate_template_props("visual_journalism", {
                        "style_preset": "editorial_light", "language": "en", "aspect_ratio": "9:16",
                        "duration_sec": 3.0, "scene_index": 1, "scene_total": 4, "visual_seed": 42,
                        "kicker": "RESULTS", "headline": "Benchmark", "hero_stat": "95%", "stat_unit": "On-time",
                        "hero_label": "Pro Storage And TQM Practices!",
                    })
                    f_num = Path(td) / "num.html"
                    f_num.write_text(hydrate_template_html("visual_journalism", p_num), encoding="utf-8")
                    pn = browser.new_page(viewport={"width": 1080, "height": 1920})
                    pn.goto(f_num.as_uri(), wait_until="load", timeout=15000)
                    pn.wait_for_function("window.__READY === true", timeout=15000)
                    self.assertEqual(pn.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')"), "radial_gauge")
                    stage_r = float(pn.evaluate("document.getElementById('vector-hero-stage').getBoundingClientRect().right"))
                    sub_r = float(pn.evaluate("document.getElementById('rg-sub').getBoundingClientRect().right"))
                    self.assertLessEqual(sub_r, stage_r + 1.0, msg=f".rg-sub clipped horizontally: {sub_r} > {stage_r}")
                    pn.close()

                    # Verify continuous 3-beat motion (t=1.5s -> 3.5s -> 5.5s) on new motifs + live SVG labels
                    new_checks = [
                        ("myth_vs_fact", "getComputedStyle(document.getElementById('mf-right')).transform"),
                        ("balance_scale", "getComputedStyle(document.getElementById('bs-beam')).transform"),
                        ("donut_breakdown", "[getComputedStyle(document.getElementById('db-s1')).strokeDashoffset,getComputedStyle(document.getElementById('db-s2')).strokeDashoffset,getComputedStyle(document.getElementById('db-s3')).strokeDashoffset].join('|')"),
                        ("funnel_filter", "document.getElementById('ff-dot').getAttribute('cy')"),
                        ("cycle_loop", "document.getElementById('cy-ring').getAttribute('transform')"),
                        ("timeline_clock", "getComputedStyle(document.getElementById('tc-hand')).transform"),
                    ]
                    for m_id, expr in new_checks:
                        pm = validate_template_props("visual_journalism", {
                            "style_preset": "editorial_light", "language": "en", "aspect_ratio": "9:16",
                            "duration_sec": 6.0, "scene_index": 1, "scene_total": 4, "visual_seed": 777,
                            "vector_motif": m_id, "kicker": "ALPHA TAG", "headline": "New Motif Motion Check",
                            "tags": ["MY ALPHA", "MY BETA", "MY END"],
                        })
                        fm = Path(td) / f"nm_{m_id}.html"
                        fm.write_text(hydrate_template_html("visual_journalism", pm), encoding="utf-8")
                        p_new = browser.new_page(viewport={"width": 1080, "height": 1920})
                        p_new.goto(fm.as_uri(), wait_until="load", timeout=15000)
                        p_new.wait_for_function("window.__READY === true", timeout=15000)
                        self.assertEqual(p_new.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')"), m_id)
                        vals = []
                        for ts in (1.5, 3.5, 5.5):
                            p_new.evaluate(f"window.__setTime({ts})")
                            vals.append(str(p_new.evaluate(expr)))
                        self.assertNotEqual(vals[0], vals[1], msg=f"{m_id} froze 1.5s->3.5s: {vals}")
                        self.assertNotEqual(vals[1], vals[2], msg=f"{m_id} froze 3.5s->5.5s: {vals}")
                        p_new.close()
                finally:
                    browser.close()

    def test_visual_journalism_four_distinct_motifs_layouts_and_continuous_motion(self) -> None:
        from playwright.sync_api import sync_playwright

        dur = 6.0
        colliding_meta = [
            (1, "SAFETY ALERT", "Safety Protocol One"),
            (2, "SAFETY CHECK", "Safety Protocol Two"),
            (3, "CHECKLIST GUIDE", "Action Plan Checklist"),
            (4, "PLAN OVERVIEW", "Action Plan Roadmap"),
        ]
        with tempfile.TemporaryDirectory(prefix="vj_bm_") as td:
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    motifs: list[str] = []
                    layouts: list[str] = []
                    for s_idx, kicker, headline in colliding_meta:
                        props = validate_template_props(
                            "visual_journalism",
                            {
                                "style_preset": "editorial_light",
                                "language": "en",
                                "aspect_ratio": "9:16",
                                "duration_sec": dur,
                                "scene_index": s_idx,
                                "scene_total": 4,
                                "brand_name": "Your Brand",
                                "kicker": kicker,
                                "headline": headline,
                                "bullets": ["Point one", "Point two", "Point three"],
                            },
                        )
                        p = Path(td) / f"s{s_idx}.html"
                        p.write_text(hydrate_template_html("visual_journalism", props), encoding="utf-8")
                        pg = browser.new_page(viewport={"width": 1080, "height": 1920})
                        pg.goto(p.as_uri(), wait_until="load", timeout=15000)
                        pg.wait_for_function("window.__READY === true", timeout=15000)
                        motifs.append(str(pg.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-motif')")))
                        layouts.append(str(pg.evaluate("document.getElementById('vector-hero-stage').getAttribute('data-layout')")))

                        # Verify continuous 3-beat motion: t=1.5s -> t=3.5s -> t=5.5s (zero freeze after 1s)
                        def _snap_state(t_sec: float, page=pg, motif=motifs[-1]) -> tuple:
                            page.evaluate(f"window.__setTime({t_sec})")
                            if motif == "scanner_audit":
                                return (
                                    float(page.evaluate("parseFloat(document.getElementById('sc-beam').getAttribute('y'))")),
                                    str(page.evaluate("getComputedStyle(document.getElementById('sc-lens')).transform")),
                                )
                            if motif == "curve_lab":
                                return (
                                    float(page.evaluate("parseFloat(getComputedStyle(document.getElementById('cl-curve')).strokeDashoffset)")),
                                    float(page.evaluate("parseFloat(document.getElementById('cl-dot').getAttribute('cx'))")),
                                )
                            if motif == "bar_analytics":
                                return (
                                    float(page.evaluate("parseFloat(getComputedStyle(document.getElementById('ba-trend')).strokeDashoffset)")),
                                    str(page.evaluate("getComputedStyle(document.getElementById('ba-ring')).transform")),
                                )
                            if motif == "warning_radar":
                                return (
                                    float(page.evaluate("parseFloat(document.getElementById('wr-p1').getAttribute('r'))")),
                                    float(page.evaluate("parseFloat(document.getElementById('wr-p2').getAttribute('r'))")),
                                )
                            if motif == "donut_breakdown":
                                return (
                                    str(page.evaluate("getComputedStyle(document.getElementById('db-s1')).strokeDashoffset")),
                                    str(page.evaluate("getComputedStyle(document.getElementById('db-s2')).strokeDashoffset")),
                                    str(page.evaluate("getComputedStyle(document.getElementById('db-s3')).strokeDashoffset")),
                                )
                            if motif == "balance_scale":
                                return (str(page.evaluate("getComputedStyle(document.getElementById('bs-beam')).transform")),)
                            if motif == "myth_vs_fact":
                                return (str(page.evaluate("getComputedStyle(document.getElementById('mf-right')).transform")),)
                            if motif == "funnel_filter":
                                return (float(page.evaluate("parseFloat(document.getElementById('ff-dot').getAttribute('cy'))")),)
                            if motif == "cycle_loop":
                                return (str(page.evaluate("document.getElementById('cy-ring').getAttribute('transform')")),)
                            if motif == "checklist_board":
                                return (
                                    str(page.evaluate("getComputedStyle(document.getElementById('cb-c1')).strokeDashoffset")),
                                    str(page.evaluate("getComputedStyle(document.getElementById('cb-c2')).strokeDashoffset")),
                                    str(page.evaluate("getComputedStyle(document.getElementById('cb-c3')).strokeDashoffset")),
                                )
                            if motif == "timeline_clock":
                                return (str(page.evaluate("getComputedStyle(document.getElementById('tc-hand')).transform")),)
                            if motif == "verified_seal":
                                return (str(page.evaluate("getComputedStyle(document.getElementById('vs-orbit')).transform")),)
                            return (
                                float(page.evaluate("parseFloat(getComputedStyle(document.getElementById('sp-seg1')).strokeDashoffset)")),
                                float(page.evaluate("parseFloat(getComputedStyle(document.getElementById('sp-seg2')).strokeDashoffset)")),
                            )

                        st_15 = _snap_state(1.5)
                        st_35 = _snap_state(3.5)
                        st_55 = _snap_state(5.5)
                        self.assertNotEqual(st_15, st_35, msg=f"Scene {s_idx} ({motifs[-1]}) froze between 1.5s and 3.5s")
                        self.assertNotEqual(st_35, st_55, msg=f"Scene {s_idx} ({motifs[-1]}) froze between 3.5s and 5.5s")
                        pg.close()

                    self.assertEqual(len(set(motifs)), 4, msg=f"Expected 4 distinct motifs, got {motifs}")
                    self.assertEqual(layouts, ["1", "2", "3", "4"], msg=f"Expected layouts 1-4, got {layouts}")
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
                    "duration_sec": 3.0,
                    "scene_index": 2,
                    "scene_total": 4,
                    "visual_seed": 90909,
                    "vector_motif": "cycle_loop",
                    "brand_name": "Your Brand",
                    "kicker": "FIELD REPORT",
                    "headline": "Digital Intake Cuts Turnaround Time",
                    "bullets": ["Automated validation", "Real-time alerts", "Audit logs"],
                    "phrases": _cues(["Digital", "intake", "cuts", "review", "time", "sharply."], 3.0),
                },
                out_mp4,
                width=1080,
                height=1920,
                fps=30,
            )
            elapsed = time.perf_counter() - t0
            print(f"\n[SmokeRender] visual_journalism 3.0s 30fps 1080x1920: {elapsed:.2f}s", flush=True)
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
