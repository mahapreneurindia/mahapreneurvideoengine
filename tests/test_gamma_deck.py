"""Offline unit tests for engine.gamma_deck fixes (language, score=0 skip, prompts, portrait fill, Ken Burns)."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

import skia
from PIL import Image

from course_engine.slide_renderer import draw_brand_pill_skia
from engine.course_slates import parse_course_meta
from engine.gamma_deck import (
    _resize_pad_card,
    _strip_solid_side_bars,
    _trim_words_clean,
    align_gamma_card_count,
    apply_logo_watermark_pil,
    apply_static_watermark_post_xfade,
    build_burn_srt_ffmpeg_cmd,
    build_gamma_deck_input,
    build_gamma_image_options,
    build_ken_burns_vf,
    burn_srt_onto_video,
    choose_effective_backdrop,
    clean_slide_heading_label,
    compute_overlay_composite_offset,
    condense_slide_brief,
    detect_broken_image_placeholder,
    enforce_gamma_template_theme_exclusion,
    extract_gamma_options,
    extract_key_metrics_verbatim,
    extract_verified_numeric_stat,
    is_threshold_stat_value,
    pick_quietest_overlay_position,
    render_static_watermark_overlay_png,
    resolve_burn_captions,
    resolve_logo_backdrop,
    resolve_overlay_source_text,
    search_gamma_explore_template,
    should_skip_redundant_overlay,
    write_gamma_srt,
)

_SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import tts_sarvam  # noqa: E402


class TestGammaDeck(unittest.TestCase):
    def test_language_resolution_explicit_and_safe_defaults(self) -> None:
        o_en = extract_gamma_options({"language": "EN", "script_data": {"scenes": [{"narration": "Hello world"}]}})
        self.assertEqual((o_en["language"], o_en["language_code"]), ("English", "en"))

        o_enin = extract_gamma_options({"gammaLanguage": "en-IN"})
        self.assertEqual((o_enin["language"], o_enin["language_code"]), ("English", "en"))

        # Absent language + English text must default to 'en' (never silently 'mr')
        o_lat = extract_gamma_options({"title": "Quality Management", "script_data": {"scenes": [{"narration": "Standard operating procedure."}]}})
        self.assertEqual((o_lat["language"], o_lat["language_code"]), ("English", "en"))

        # Absent language + Devanagari text detects Marathi
        o_mr = extract_gamma_options({"title": "महत्त्वाची माहिती", "script_data": {"scenes": [{"narration": "ही नवीन योजना आहे."}]}})
        self.assertEqual((o_mr["language"], o_mr["language_code"]), ("Marathi", "mr"))

        # Substring 'mr' inside another word must NOT trigger Marathi
        o_sub = extract_gamma_options({"language": "summary", "script_data": {"scenes": [{"narration": "English lesson summary."}]}})
        self.assertEqual((o_sub["language"], o_sub["language_code"]), ("English", "en"))

        # Optional gamma_theme_id forwarded cleanly
        o_th = extract_gamma_options({"script_data": {"gamma_theme_id": "thm_123", "language": "en"}})
        self.assertEqual(o_th["gamma_theme_id"], "thm_123")

    def test_score_zero_skips_path_a(self) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "exploreTemplates": [
                {"id": "s4zu99afs6u76cx", "name": "Unrelated Template", "description": "Something else entirely"}
            ]
        }
        with patch("engine.gamma_deck.requests.get", return_value=mock_resp):
            tid = search_gamma_explore_template("fake-key", gamma_theme_hint="zzz_nonmatch", detected_subject="qqq_nonmatch")
        self.assertIsNone(tid)

    def test_prompt_builder_anti_fabrication_and_language_rules(self) -> None:
        txt, n = build_gamma_deck_input(
            "Operations Guide",
            [{"scene": "Ranges", "narration": "Maintain range 6-10 for stability."}],
            language="English",
            language_code="en",
        )
        self.assertEqual(n, 1)
        self.assertIn("Ranges", txt)
        self.assertIn("6-10", txt)
        for banned_meta in ("tuple", "verbatim", "never separate", "paired requirement", "do not", "delta/slope"):
            self.assertNotIn(banned_meta, txt.lower(), f"Meta rule leaked into inputText: {banned_meta}")

    def test_portrait_card_normalized_with_blurred_fill(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "portrait.png")
            dst = os.path.join(td, "out_16x9.png")
            # Bright vertical card with gradient edge so blurred backdrop is non-solid
            im = Image.new("RGB", (600, 1000), (220, 80, 40))
            im.save(src, "PNG")
            _resize_pad_card(src, dst, 1920, 1080, (11, 31, 58))
            with Image.open(dst) as out:
                self.assertEqual(out.size, (1920, 1080))
                left_px = out.getpixel((20, 540))
                # Backdrop must come from the blurred card (warm), not solid dark-navy (11, 31, 58)
                self.assertGreater(left_px[0], left_px[2], f"Expected warm blurred backdrop, got {left_px}")

    def test_ken_burns_vf_and_numeric_stat_guard(self) -> None:
        vf_even = build_ken_burns_vf(1920, 1080, 90, index=0)
        vf_odd = build_ken_burns_vf(1920, 1080, 90, index=1)
        self.assertIn("flags=lanczos", vf_even)
        self.assertIn("zoompan=", vf_even)
        self.assertIn("setsar=1", vf_even)
        self.assertIn("1.025", vf_even)
        self.assertNotEqual(vf_even, vf_odd)

        self.assertIsNone(extract_verified_numeric_stat({"highlight_stat": "TQM"}))
        self.assertIsNone(extract_verified_numeric_stat({"highlight_stat": "ROI"}))
        self.assertEqual(extract_verified_numeric_stat({"highlight_stat": "95%"}), "95%")
        self.assertEqual(extract_verified_numeric_stat({"hero_stat": "4.6 pH"}), "4.6 pH")

    def test_condense_slide_brief_preserves_decimals_and_caps_words(self) -> None:
        para = (
            "In this section, teams maintain a target threshold of 4.6 during stage one. "
            "It is important to note that variance stays below 3.3 across every run. "
            "Supervisors review weekly audit trends and assign corrective owners immediately. "
            "Finally, archive signed records inside the central compliance repository for future reviews. "
            "This extra fifth sentence should never bloat the card past four concise bullets."
        )
        bullets = condense_slide_brief("Control Standards", para, max_bullets=4, max_words_per_bullet=12, max_card_words=45)
        self.assertGreaterEqual(len(bullets), 2)
        self.assertLessEqual(len(bullets), 4)
        total_words = len("Control Standards".split()) + sum(len(b.split()) for b in bullets)
        self.assertLessEqual(total_words, 45)
        joined = " ".join(bullets)
        self.assertIn("4.6", joined)
        self.assertIn("3.3", joined)

    def test_template_theme_mutual_exclusion_guard(self) -> None:
        out = enforce_gamma_template_theme_exclusion({"templateId": "tpl_1", "themeId": "thm_2", "numCards": 5})
        self.assertEqual(out.get("templateId"), "tpl_1")
        self.assertNotIn("themeId", out)

    def test_logo_backdrop_auto_luminance_and_render(self) -> None:
        self.assertEqual(resolve_logo_backdrop({"logoBackdrop": "Light Pill"}), "light_pill")
        self.assertEqual(resolve_logo_backdrop({}, {"brand_logo_backdrop": "dark_pill"}), "dark_pill")
        self.assertEqual(choose_effective_backdrop("auto", mean_luma=40.0), "light_pill")
        self.assertEqual(choose_effective_backdrop("auto", mean_luma=220.0), "transparent")

        with tempfile.TemporaryDirectory() as td:
            logo = os.path.join(td, "logo.png")
            Image.new("RGBA", (120, 60), (20, 120, 110, 255)).save(logo, "PNG")
            dark_card = os.path.join(td, "dark.png")
            light_card = os.path.join(td, "light.png")
            Image.new("RGB", (1920, 1080), (15, 23, 42)).save(dark_card, "PNG")
            Image.new("RGB", (1920, 1080), (250, 250, 252)).save(light_card, "PNG")

            out_dark = apply_logo_watermark_pil(dark_card, logo, os.path.join(td, "out_dark.png"), backdrop_mode="auto")
            out_light = apply_logo_watermark_pil(light_card, logo, os.path.join(td, "out_light.png"), backdrop_mode="auto")
            with Image.open(out_dark) as im_d:
                self.assertEqual(im_d.size, (1920, 1080))
            with Image.open(out_light) as im_l:
                self.assertEqual(im_l.size, (1920, 1080))

        # Skia brand pill renders cleanly across modes
        surf = skia.Surface(1920, 1080)
        cv = surf.getCanvas()
        font = skia.Font(skia.Typeface.MakeFromName("Arial", skia.FontStyle.Bold()) or skia.Typeface.MakeDefault(), 22.0)
        for mode in ("light_pill", "dark_pill", "auto", "transparent"):
            draw_brand_pill_skia(
                cv,
                "Acme Co",
                mode,
                1680.0,
                64.0,
                lambda s, sz: float(font.measureText(s)),
                lambda c, s, x, y, sz, p: c.drawString(s, x, y, font, p),
            )

    def test_parse_course_meta_accepts_top_level_and_camel_case(self) -> None:
        cm = parse_course_meta({
            "script_data": {
                "includeIntro": True,
                "includeOutro": True,
                "lessonIndex": 2,
                "totalLessons": 5,
                "nextLessonTitle": "Deep Dive",
                "title": "Core Lesson",
            }
        })
        self.assertIsNotNone(cm)
        self.assertTrue(cm["include_intro_slate"])
        self.assertTrue(cm["include_outro_bridge"])
        self.assertEqual(cm["lesson_number"], 2)
        self.assertEqual(cm["total_lessons"], 5)

    def test_tts_sarvam_skips_indic_rules_on_english_with_log(self) -> None:
        tts_sarvam.LAST_RULES_SKIPPED = 0
        buf = io.StringIO()
        with redirect_stdout(buf):
            res_en = tts_sarvam._apply_word_map("Hello AcmeBrand!", {"AcmeBrand": "अ‍ॅक्मे"}, skip_indic=True)
        self.assertEqual(res_en, "Hello AcmeBrand!")
        self.assertEqual(tts_sarvam.LAST_RULES_SKIPPED, 1)
        self.assertIn("[TTS-RuleSkipped] lang=en skipped_non_latin=1", buf.getvalue())

        res_mr = tts_sarvam._apply_word_map("Hello AcmeBrand!", {"AcmeBrand": "अ‍ॅक्मे"}, skip_indic=False)
        self.assertIn("अ‍ॅक्मे", res_mr)

    def test_decimals_metrics_and_one_to_one_card_alignment(self) -> None:
        sample = (
            "Maintain pH value above 4.6, heat to 71.7°C for 2.5 min, chill to -18°C, "
            "airflow 1.3 m/s, shelf life 6–10 days, yield 12.5%."
        )
        metrics = extract_key_metrics_verbatim(sample, max_items=8)
        for expected in ("4.6", "71.7°C", "2.5 min", "-18°C", "1.3 m/s", "6–10 days", "12.5%"):
            self.assertTrue(any(expected in m for m in metrics), f"Missing {expected} in {metrics}")

        txt, num = build_gamma_deck_input(
            "Ops Lesson",
            [
                {"scene": "Beat One", "narration": sample},
                {"scene": "Beat Two", "narration": "Verify equipment and packaging."},
            ],
            language="English",
            language_code="en",
        )
        self.assertEqual(num, 2)
        self.assertIn("Beat One", txt)
        self.assertIn("Beat Two", txt)
        self.assertNotIn("do not prepend", txt.lower())
        self.assertNotIn("visual directive", txt.lower())

        # Unrequested leading cover slide (M == N + 1) gets dropped cleanly
        aligned = align_gamma_card_count(["cover.png", "s1.png", "s2.png"], expected_count=2)
        self.assertEqual(aligned, ["s1.png", "s2.png"])

    def test_strip_solid_sidebars_and_noisy_auto_logo_pill(self) -> None:
        import numpy as np

        self.assertEqual(choose_effective_backdrop("auto", mean_luma=200.0, luma_std=35.0), "light_pill")
        with tempfile.TemporaryDirectory() as td:
            # 16:9 image with thick solid brand-blue sidebars (150px each side) and warm center
            arr = np.zeros((1080, 1920, 3), dtype=np.uint8)
            arr[:, :, :] = (230, 160, 110)
            arr[:, :150, :] = (11, 31, 58)
            arr[:, 1770:, :] = (11, 31, 58)
            src = os.path.join(td, "bars.png")
            dst = os.path.join(td, "nobars.png")
            Image.fromarray(arr, "RGB").save(src, "PNG")
            _resize_pad_card(src, dst, 1920, 1080, (11, 31, 58))
            with Image.open(dst) as out:
                self.assertEqual(out.size, (1920, 1080))
                edge_px = out.getpixel((10, 540))
                self.assertGreater(edge_px[0], edge_px[2], f"Expected sidebar stripped, got {edge_px}")

            # 1.56-aspect card triggers blurred fill (not solid navy pad)
            src156 = os.path.join(td, "r156.png")
            dst156 = os.path.join(td, "r156_out.png")
            Image.new("RGB", (1560, 1000), (210, 140, 90)).save(src156, "PNG")
            _resize_pad_card(src156, dst156, 1920, 1080, (11, 31, 58))
            with Image.open(dst156) as out2:
                self.assertEqual(out2.size, (1920, 1080))
                self.assertGreater(out2.getpixel((10, 540))[0], out2.getpixel((10, 540))[2])

    def test_tts_clause_pauses_and_english_homographs(self) -> None:
        paused = tts_sarvam.normalize_text_for_tts("In one line: standardize at 10:30 daily.", language="en")
        self.assertIn("In one line, standardize", paused)
        self.assertIn("10:30", paused)

        m_adj = tts_sarvam.normalize_text_for_tts("Avoid minute crystals during cooling.", language="en")
        self.assertIn("my newt crystals", m_adj.lower())
        m_adj2 = tts_sarvam.normalize_text_for_tts("Prevent minute ice crystals from forming.", language="en")
        self.assertIn("my newt ice crystals", m_adj2.lower())
        m_time = tts_sarvam.normalize_text_for_tts("Set a 30 minute timer now.", language="en")
        self.assertNotIn("my newt", m_time.lower())

        l_verb = tts_sarvam.normalize_text_for_tts("This can lead to failures.", language="en")
        self.assertIn("can leed to", l_verb.lower())
        l_noun = tts_sarvam.normalize_text_for_tts("Inspect the lead pipe carefully.", language="en")
        self.assertNotIn("leed", l_noun.lower())

    def test_locked_facts_stat_extraction_and_false_positive_guards(self) -> None:
        # Rejects slide/beat/lesson labels and bare acronyms
        for bad in ("Beat 2", "Slide 3", "Lesson 1 of 5", "TQM", "ROI", "2026"):
            self.assertIsNone(extract_verified_numeric_stat({"highlight_stat": bad}))

        # Extracts from top-level locked_facts[] when card's own narration also contains the metric
        val, src = extract_verified_numeric_stat(
            {"scene": "Thermal Safety", "narration": "Check thermal target 71.7°C during pasteurization."},
            locked_facts=["Thermal target must reach 71.7°C for compliance."],
            return_source=True,
        )
        self.assertEqual(val, "71.7°C")
        self.assertEqual(src, "locked_fact")

        # Falls back to beat_metric when no hero_stat/locked_fact present
        for phrase, expected in (
            ("Keep pH above 4.6 daily.", "4.6"),
            ("Store frozen at -18°C.", "-18°C"),
            ("Retort at 121°C.", "121°C"),
            ("Shelf life 6–10 days.", "6–10 days"),
        ):
            v2, s2 = extract_verified_numeric_stat({"narration": phrase}, return_source=True)
            self.assertEqual(s2, "beat_metric")
            self.assertIn(expected, str(v2))

    def test_write_gamma_srt_monotonic_decimals_devanagari_and_intro_offset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "captions.srt")
            long_sent = (
                "Most learners, practitioners, and buyers miss this rule: "
                "standardize pH 4.6, heat to 71.7°C, cool to -18°C, and hold for 1 day "
                "while logging 6–10 days shelf life accurately."
            )
            items = [
                {"duration": 10.0, "narration": long_sent},
                {"duration": 3.0, "narration": "सुरुवात तपासणी पूर्ण झाली."},
            ]
            ok = write_gamma_srt(items, srt_p, intro_offset_sec=2.2)
            self.assertTrue(ok)
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("00:00:02,200 -->", content)
            self.assertIn(",", content)
            self.assertIn("rule:", content)
            self.assertIn("4.6", content)
            self.assertIn("71.7°C", content)
            self.assertIn("-18°C", content)
            self.assertIn("1 day", content)
            self.assertIn("सुरुवात तपासणी पूर्ण झाली.", content)
            # Every caption line must strictly fit <= 42 chars and every cue <= 2 text lines
            for block in [b.strip() for b in content.strip().split("\n\n") if b.strip()]:
                lines = block.splitlines()
                text_lines = lines[2:]
                self.assertLessEqual(len(text_lines), 2, f"Cue has >2 lines: {block}")
                for tl in text_lines:
                    self.assertLessEqual(len(tl), 42, f"Line exceeds 42 chars ({len(tl)}): {tl!r}")
                    self.assertFalse(tl.endswith(" 1"), f"Split number from unit at end of line: {tl!r}")

            # Dynamic 0.0 offset starts right at 00:00:00,000
            srt_zero = os.path.join(td, "zero.srt")
            self.assertTrue(write_gamma_srt(items, srt_zero, intro_offset_sec=0.0))
            with open(srt_zero, "r", encoding="utf-8") as fh:
                self.assertIn("00:00:00,000 -->", fh.read())

        self.assertEqual(clean_slide_heading_label("Beat 2 — Key Thermal Rules"), "Key Thermal Rules")
        self.assertEqual(clean_slide_heading_label("Slide 3: Verification"), "Verification")

    def test_backdrop_aliases_course_meta_and_rules_total(self) -> None:
        self.assertEqual(resolve_logo_backdrop({"logo_backdrop": "light_pill"}, {"job_config": {"logo_backdrop": "dark_pill"}}), "light_pill")
        self.assertEqual(resolve_logo_backdrop({}, {"job_config": {"logo_backdrop": "dark_pill"}}), "dark_pill")

        cm = parse_course_meta({
            "client_payload": {"include_intro": True, "include_outro": True},
            "job_config": {"next_lesson_title": "Module Wrap"},
        })
        self.assertIsNotNone(cm)
        self.assertTrue(cm["include_intro_slate"])
        self.assertTrue(cm["include_outro_bridge"])
        self.assertEqual(cm["next_lesson_title"], "Module Wrap")

        tts_sarvam.LAST_RULES_TOTAL = 0
        tts_sarvam.LAST_TENANT_RULES_TOTAL = 0
        tts_sarvam.LAST_RULES_SKIPPED = 0
        tts_sarvam._apply_word_map("Alpha Beta", {"Alpha": "अल्फा", "Beta": "Bayta"}, skip_indic=True, is_tenant=True)
        tts_sarvam._apply_word_map("Gamma", {"Gamma": "Gam-ma"}, skip_indic=True, is_tenant=False)
        self.assertEqual(tts_sarvam.LAST_TENANT_RULES_TOTAL, 2)
        self.assertEqual(tts_sarvam.LAST_RULES_TOTAL, 1)
        self.assertEqual(tts_sarvam.LAST_RULES_SKIPPED, 1)

    def test_bookend_stitch_preserves_full_intro_body_outro_durations(self) -> None:
        import subprocess
        from engine.compositor import splice_course_slates_onto_video
        from engine.doc_stitcher import _probe_duration

        with tempfile.TemporaryDirectory() as td:
            intro = os.path.join(td, "intro.mp4")
            body = os.path.join(td, "body.mp4")
            outro = os.path.join(td, "outro.mp4")
            out = os.path.join(td, "final.mp4")
            for p, dur, col, freq in ((intro, 2.5, "blue", 440), (body, 4.0, "green", 550), (outro, 2.5, "red", 660)):
                subprocess.run(
                    [
                        "ffmpeg", "-y",
                        "-f", "lavfi", "-i", f"color=c={col}:s=640x360:r=30:d={dur}",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={dur}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", p,
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            splice_course_slates_onto_video(body, intro, outro, 640, 360, out, td, fade_sec=0.25)
            probe = subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "csv=p=0", out],
                text=True,
            )
            durs = {line.split(",")[0]: float(line.split(",")[1]) for line in probe.strip().splitlines() if "," in line}
            expected = 2.5 + 4.0 + 2.5 - 2 * 0.25
            self.assertAlmostEqual(durs.get("video", 0.0), expected, delta=0.25)
            self.assertAlmostEqual(durs.get("audio", 0.0), expected, delta=0.25)
            self.assertAlmostEqual(_probe_duration(out), expected, delta=0.25)

    def test_srt_keeps_1_day_atomic_and_threshold_disables_count_up(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "atomic.srt")
            txt = "Consequently, fresh goods spoil in just 1 day at 22°C."
            self.assertTrue(write_gamma_srt([{"duration": 4.0, "narration": txt}], srt_p, intro_offset_sec=0.0))
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("Consequently,", content)
            self.assertIn("1 day", content)
            for block in [b.strip() for b in content.strip().split("\n\n") if b.strip()]:
                for line in block.splitlines()[2:]:
                    self.assertLessEqual(len(line), 42)
                    self.assertFalse(line.endswith(" 1"), f"Split '1' from 'day' in: {line!r}")

        self.assertTrue(is_threshold_stat_value("pH above 4.6"))
        self.assertTrue(is_threshold_stat_value("-18°C"))
        self.assertTrue(is_threshold_stat_value("71.7°C"))
        self.assertFalse(is_threshold_stat_value("42"))

        # Extracts from top-level locked_facts[] when card's own narration also contains the metric
        deck_txt, _ = build_gamma_deck_input(
            "Thermal Lesson",
            [{"scene": "Pasteurization", "narration": "Check 71.7°C for 15 seconds carefully."}],
            language="English",
            language_code="en",
            locked_facts=["Standard pasteurization target: 71.7°C for 15 seconds."],
        )
        self.assertIn("Key Parameters:", deck_txt)
        self.assertIn("Standard pasteurization target: 71.7°C for 15 seconds.", deck_txt)
        self.assertNotIn("verified fact clauses", deck_txt.lower())

    def test_client_payload_preserves_logo_backdrop_and_workspace_template(self) -> None:
        # Explicit 'light_pill' in client_payload/brand_kit must never be clobbered by 'auto' default
        bd = resolve_logo_backdrop(
            {"logo_backdrop": "auto"},
            {
                "client_payload": {
                    "logo_backdrop": "light_pill",
                    "brand_kit": {"logo_backdrop": "light_pill"},
                    "job_config": {"logo_backdrop": "auto"},
                }
            },
        )
        self.assertEqual(bd, "light_pill")

        # Workspace gamma_template_url inside client_payload resolves exact template ID with empty theme_id
        opts = extract_gamma_options({
            "client_payload": {
                "gamma_template_url": "https://gamma.app/docs/SampleTemplate-abc123",
                "gamma_theme_id": None,
                "language": "en",
                "detected_subject": "education_course",
            }
        })
        self.assertEqual(opts["gamma_template_id"], "abc123")
        self.assertEqual(opts["gamma_theme_id"], "")
        self.assertEqual(opts["language_code"], "en")

        # CamelCase gammaTemplateId inside client_payload also resolves
        opts2 = extract_gamma_options({
            "client_payload": {"script_data": {"gammaTemplateId": "tpl_ws_99", "gamma_theme_id": ""}}
        })
        self.assertEqual(opts2["gamma_template_id"], "tpl_ws_99")

    def test_mismatched_stream_bookend_stitch_never_drops_outro(self) -> None:
        import subprocess
        from engine.compositor import splice_course_slates_onto_video

        with tempfile.TemporaryDirectory() as td:
            intro = os.path.join(td, "intro.mp4")
            body = os.path.join(td, "body.mp4")
            outro = os.path.join(td, "outro.mp4")
            out = os.path.join(td, "final.mp4")
            # Realistic mismatch: body video 0.30s shorter than 24kHz mono audio (exact Run #74/#75 xfade trap!)
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=30:d=2.52",
                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.52",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-ar", "48000", "-ac", "2", intro],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=green:s=640x360:r=30:d=5.70",
                 "-f", "lavfi", "-i", "sine=frequency=550:sample_rate=24000:duration=6.00",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-ar", "24000", "-ac", "1", body],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=red:s=640x360:r=30:d=3.01",
                 "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=3.01",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-ar", "48000", "-ac", "2", outro],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            splice_course_slates_onto_video(body, intro, outro, 640, 360, out, td, fade_sec=0.25)
            probe = subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "csv=p=0", out],
                text=True,
            )
            durs = {line.split(",")[0]: float(line.split(",")[1]) for line in probe.strip().splitlines() if "," in line}
            expected = 2.52 + 6.00 + 3.01 - 2 * 0.25
            self.assertAlmostEqual(durs.get("video", 0.0), expected, delta=0.25)
            self.assertAlmostEqual(durs.get("audio", 0.0), expected, delta=0.25)

    def test_overlay_position_picker_avoids_text_dense_bottom_right(self) -> None:
        import numpy as np
        with tempfile.TemporaryDirectory() as td:
            card = os.path.join(td, "dense_right.png")
            arr = np.full((1080, 1920, 3), 245, dtype=np.uint8)
            # Simulate dense dark bullet lines covering bottom-right quadrant
            for y in range(780, 1060, 14):
                arr[y : y + 6, 1100:1890, :] = 15
            Image.fromarray(arr, "RGB").save(card, "PNG")
            pos = pick_quietest_overlay_position(card)
            self.assertIsNotNone(pos)
            self.assertNotEqual(pos, "bottom_right")

    def test_srt_never_squashes_final_cue_to_tenth_second(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "noclamp.srt")
            items = [
                {"duration": 4.0, "display_narration": "First rule: check values, then log 1 day hold."},
                {"duration": 3.0, "display_narration": "Final check confirms quality."},
            ]
            # Deliberately pass a short max_end_sec to verify it never squashes Cue N to 0.10s
            self.assertTrue(write_gamma_srt(items, srt_p, intro_offset_sec=0.0, max_end_sec=4.2))
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("First rule:", content)
            self.assertIn("values,", content)
            self.assertNotIn("00:00:04,200", content.split("\n\n")[-1].split(" --> ")[0])

    def test_vp9_alpha_overlay_never_truncates_slide_or_body(self) -> None:
        import subprocess
        import numpy as np
        from engine.compositor import composite_vp9_alpha_overlay
        from engine.doc_stitcher import _probe_stream_duration

        with tempfile.TemporaryDirectory() as td:
            s1 = os.path.join(td, "s1.mp4")
            s2 = os.path.join(td, "s2.mp4")
            s2_ov = os.path.join(td, "s2_ov.mp4")
            s3 = os.path.join(td, "s3.mp4")
            ov = os.path.join(td, "ov.webm")
            joined = os.path.join(td, "body.mp4")
            # 3 slides: 4.0s blue, 6.0s green, 5.0s yellow (total 15.0s)
            for p, d, col in ((s1, 4.0, "blue"), (s2, 6.0, "green"), (s3, 5.0, "yellow")):
                subprocess.run(
                    ["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={col}:s=640x360:r=30:d={d}",
                     "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", p],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            # 2.0s VP9 alpha overlay (opaque red square)
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=2.0",
                 "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-auto-alt-ref", "0", ov],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            composite_vp9_alpha_overlay(s2, ov, s2_ov, scale_factor=0.62, corner_margin=12, position="bottom_left")
            # Slide 2 MUST remain 6.0s (NOT truncated to 2.0s overlay length!)
            self.assertAlmostEqual(_probe_stream_duration(s2_ov, "v:0"), 6.0, delta=0.2)

            # Concat all 3 slides + 15.0s audio tone
            clist = os.path.join(td, "list.txt")
            with open(clist, "w", encoding="utf-8") as cf:
                for p in (s1, s2_ov, s3):
                    cf.write(f"file '{os.path.abspath(p)}'\n")
            subprocess.run(
                ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", clist,
                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=15.0",
                 "-c:v", "copy", "-c:a", "aac", "-shortest", joined],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            self.assertAlmostEqual(_probe_stream_duration(joined, "v:0"), 15.0, delta=0.25)
            self.assertAlmostEqual(_probe_stream_duration(joined, "a:0"), 15.0, delta=0.25)

            # Pixel check at t=8.5s (Slide 2 post-overlay -> green, NO red overlay)
            f_85 = os.path.join(td, "f85.png")
            f_12 = os.path.join(td, "f12.png")
            subprocess.run(["ffmpeg", "-y", "-ss", "8.5", "-i", joined, "-frames:v", "1", f_85], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["ffmpeg", "-y", "-ss", "12.0", "-i", joined, "-frames:v", "1", f_12], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with Image.open(f_85) as im85:
                arr85 = np.asarray(im85.convert("RGB"))
                px85 = arr85[300, 100]  # inside bottom_left overlay region
                self.assertGreater(int(px85[1]), int(px85[0]) + 40, f"Expected green post-overlay at t=8.5s, got {px85}")
            with Image.open(f_12) as im12:
                arr12 = np.asarray(im12.convert("RGB"))
                px12 = arr12[180, 320]
                self.assertGreater(int(px12[0]), 180, f"Expected yellow Slide 3 at t=12.0s, got {px12}")
                self.assertGreater(int(px12[1]), 180, f"Expected yellow Slide 3 at t=12.0s, got {px12}")

    def test_true_bbox_skip_dedupe_grounding_static_wm_outro_and_tts_pauses(self) -> None:
        import subprocess
        import numpy as np
        from engine.course_slates import _render_slate_pillow_fallback
        from engine.doc_stitcher import _probe_stream_duration

        # 1. True scaled bbox (1190x670) skips a Slide-2-style text-dense right/center bullet layout
        with tempfile.TemporaryDirectory() as td:
            dense = os.path.join(td, "slide2_dense.png")
            arr = np.full((1080, 1920, 3), 245, dtype=np.uint8)
            for y in range(180, 1020, 26):
                arr[y : y + 10, 420:1860, :] = 18
            Image.fromarray(arr, "RGB").save(dense, "PNG")
            pos, scores, bbox = pick_quietest_overlay_position(dense, ov_w=1190, ov_h=670, max_density=20.0, return_meta=True)
            self.assertIsNone(pos, f"Expected skip on dense Slide 2 layout, got pos={pos} scores={scores} bbox={bbox}")

        # 2. exclude_stats deduplicates identical numeric fact across cards
        item_dup = {"scene": "Threshold", "narration": "Maintain pH above 4.6.", "locked_facts": ["Maintain pH above 4.6 at all times."]}
        first = extract_verified_numeric_stat(item_dup, return_source=True)
        self.assertIsNotNone(first[0])
        second = extract_verified_numeric_stat(item_dup, return_source=True, exclude_stats={str(first[0])})
        self.assertIsNone(second[0])

        # 3. Negative grounding rule present in build_gamma_deck_input()
        txt, _ = build_gamma_deck_input("Ops Guide", [{"scene": "Specs", "narration": "Keep exact conditions."}], language="English", language_code="en")
        self.assertNotIn("do not broaden", txt.lower())
        self.assertIn("Specs", txt)

        # 4. Post-xfade static watermark keeps full v/a duration and fixed (x,y) across slides
        with tempfile.TemporaryDirectory() as td:
            logo = os.path.join(td, "logo.png")
            Image.new("RGBA", (120, 50), (15, 118, 110, 255)).save(logo, "PNG")
            wm = os.path.join(td, "wm.png")
            render_static_watermark_overlay_png(logo, wm, 640, 360, backdrop_mode="light_pill")
            base = os.path.join(td, "base.mp4")
            out = os.path.join(td, "out_wm.mp4")
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=navy:s=640x360:r=30:d=5.0",
                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5.0",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", base],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            apply_static_watermark_post_xfade(base, wm, out)
            self.assertAlmostEqual(_probe_stream_duration(out, "v:0"), 5.0, delta=0.25)
            self.assertAlmostEqual(_probe_stream_duration(out, "a:0"), 5.0, delta=0.25)
            p_start = os.path.join(td, "wm_05.png")
            p_end = os.path.join(td, "wm_45.png")
            subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", out, "-frames:v", "1", p_start], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["ffmpeg", "-y", "-ss", "4.5", "-i", out, "-frames:v", "1", p_end], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with Image.open(p_start) as i1, Image.open(p_end) as i2:
                a1, a2 = np.asarray(i1.convert("RGB")), np.asarray(i2.convert("RGB"))
                # Top-right watermark region identical at t=0.5s and t=4.5s (bright white pill border/pad present)
                self.assertGreater(float(a1[20:80, 490:615].max()), 220.0)
                self.assertLess(float(np.abs(a1[20:80, 490:615].astype(np.int16) - a2[20:80, 490:615].astype(np.int16)).mean()), 3.0)

        # 5. outro_complete renders distinct eyebrow vs headline (no duplicate course_title)
        with tempfile.TemporaryDirectory() as td:
            out_s = os.path.join(td, "outro.mp4")
            _render_slate_pillow_fallback(
                {
                    "slate_mode": "outro_complete",
                    "course_title": "Operations Basics",
                    "lesson_number": 3,
                    "total_lessons": 3,
                    "brand_kit": {"outro_tagline": "Follow Acme for updates."},
                },
                640, 360, 1.0, out_s, td,
            )
            self.assertTrue(os.path.isfile(os.path.join(td, "slate_outro_complete.png")))

        # 6. sanitize_tts_text preserves ',', ';', ':', '10:30', and '6–10' while converting prose ' — '
        cleaned = tts_sarvam.sanitize_tts_text("Rule 1: check a, b; c at 10:30 — range 6–10 ```json {\"k\":1}```")
        self.assertIn("Rule 1:", cleaned)
        self.assertIn("a, b;", cleaned)
        self.assertIn("10:30,", cleaned)
        self.assertIn("6–10", cleaned)
        self.assertNotIn("```", cleaned)

    def test_delta_row_pairing_painted_bbox_honest_path_b_and_micro_cues(self) -> None:
        import numpy as np
        import engine.gamma_deck as gd

        # 1. Domain-agnostic delta-phrase, cross-row pairing & anti-overstatement rules
        prompt, _ = build_gamma_deck_input(
            "System Rates",
            [{"scene": "Rate Rule", "narration": "Rate doubles for every 10 unit increase."}],
            language="English",
            language_code="en",
        )
        self.assertNotIn("never turn rate/delta/slope", prompt.lower())
        self.assertNotIn("never strengthen qualifiers", prompt.lower())
        self.assertIn("Rate doubles for every 10 unit increase.", prompt)

        # 2. Painted card bbox (500x300 < 1190x670), skips dense, passes open corner, plain float scores
        with tempfile.TemporaryDirectory() as td:
            open_card = os.path.join(td, "open.png")
            arr = np.full((1080, 1920, 3), 245, dtype=np.uint8)
            # Fill upper/center with text while leaving bottom_left clean open space
            for y in range(80, 680, 22):
                arr[y : y + 8, 120:1820, :] = 15
            Image.fromarray(arr, "RGB").save(open_card, "PNG")
            pos, scores, bbox = pick_quietest_overlay_position(open_card, return_meta=True)
            self.assertEqual(pos, "bottom_left")
            self.assertEqual(bbox[2], 500)
            self.assertEqual(bbox[3], 300)
            for v in scores.values():
                self.assertIs(type(v), float)

        # 3. Mocked Path A1 (400) + Path A2 (404) -> Path B (200) logs honest fallback_path_b
        r400 = MagicMock(status_code=400, text="bad request")
        r404 = MagicMock(status_code=404, text="template missing")
        r200 = MagicMock(status_code=200, text="{}")
        r200.json.return_value = {"generationId": "gen_b_1"}
        with tempfile.TemporaryDirectory() as td, \
             patch("engine.gamma_deck._gamma_request_with_backoff", side_effect=[r400, r404, r200]), \
             patch("engine.gamma_deck.match_gamma_theme_id", return_value=None), \
             patch("engine.gamma_deck._poll_generation", return_value="https://example.com/deck.png"), \
             patch("engine.gamma_deck.requests.get") as mock_get:
            png_bytes = b""
            img_p = os.path.join(td, "mock.png")
            Image.new("RGB", (1920, 1080), (240, 240, 240)).save(img_p, "PNG")
            with open(img_p, "rb") as bf:
                png_bytes = bf.read()
            mock_get.return_value.status_code = 200
            mock_get.return_value.iter_content = lambda chunk_size=65536: [png_bytes]
            mock_get.return_value.raise_for_status = lambda: None
            gd.generate_gamma_deck_pngs(
                video_title="Demo",
                chapters=[{"scene": "One", "narration": "Keep exact values."}],
                aspect_ratio="16:9",
                gamma_api_key="fake-key",
                work_dir=td,
                theme={},
                brand_kit={},
                gamma_template_id="tpl_ws_42",
                language="English",
                language_code="en",
            )
            self.assertEqual(gd.LAST_TEMPLATE_STATUS, "fallback_path_b(configured=tpl_ws_42,a1_http=400,a2_http=404)")

        # 4. 'Actually,' micro-opener merges forward into the next cue
        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "micro.srt")
            self.assertTrue(write_gamma_srt(
                [{"duration": 6.0, "display_narration": "First point ends here. Actually, check 1 day hold carefully."}],
                srt_p,
            ))
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("Actually, check 1 day", content)

    def test_preserve_mode_no_a2_additional_instructions_card_bind_tile_check_srt_and_asym_crop(self) -> None:
        import numpy as np
        import engine.gamma_deck as gd

        # 1. Path B sends textMode='preserve' even with gamma_text_mode='condense' when locked_facts non-empty;
        #    Path A2 omits 'additionalInstructions'; Path A1 logs sanitized error body.
        captured_bodies: list[dict] = []

        def _fake_req(method, url, headers=None, json_body=None, timeout=30):
            captured_bodies.append({"url": url, "body": dict(json_body or {})})
            if "/agent/generations" in url:
                return MagicMock(status_code=400, text="bad template arg")
            if "/generations/from-template" in url:
                return MagicMock(status_code=400, text="property additionalInstructions should not exist")
            ok = MagicMock(status_code=200, text="{}")
            ok.json.return_value = {"generationId": "gen_preserve_1"}
            return ok

        with tempfile.TemporaryDirectory() as td, \
             patch("engine.gamma_deck._gamma_request_with_backoff", side_effect=_fake_req), \
             patch("engine.gamma_deck.match_gamma_theme_id", return_value=None), \
             patch("engine.gamma_deck._poll_generation", return_value="https://example.com/deck.png"), \
             patch("engine.gamma_deck.requests.get") as mock_get:
            img_p = os.path.join(td, "mock.png")
            Image.new("RGB", (1920, 1080), (240, 240, 240)).save(img_p, "PNG")
            with open(img_p, "rb") as bf:
                raw_b = bf.read()
            mock_get.return_value.status_code = 200
            mock_get.return_value.iter_content = lambda chunk_size=65536: [raw_b]
            mock_get.return_value.raise_for_status = lambda: None
            gd.generate_gamma_deck_pngs(
                video_title="Demo",
                chapters=[{"scene": "One", "narration": "Keep exact values."}],
                aspect_ratio="16:9",
                gamma_api_key="fake-key",
                work_dir=td,
                theme={},
                brand_kit={},
                gamma_template_id="tpl_x1",
                language="English",
                language_code="en",
                locked_facts=["Exact condition: 71.7°C for 15 seconds."],
                gamma_text_mode="condense",
            )
            a2_body = [c["body"] for c in captured_bodies if "/from-template" in c["url"]][0]
            self.assertNotIn("additionalInstructions", a2_body)
            b_body = [c["body"] for c in captured_bodies if c["url"].endswith("/v1.0/generations")][0]
            self.assertEqual(b_body["textMode"], "preserve")
            self.assertNotIn("amount", b_body["textOptions"])
            self.assertEqual(gd.LAST_TEXT_MODE_USED, "preserve")
            self.assertEqual(gd.LAST_TEMPLATE_STATUS, "fallback_path_b(configured=tpl_x1,a1_http=400,a2_http=400)")

        # 2. Slide 5 narrating '-18°C' and 'pH above 4.6' must NEVER borrow '0°C' from global locked_facts
        global_facts = [
            "Keep cold storage temperature at 0°C for food control.",
            "Keep deep freeze temperature at -18°C for food control.",
        ]
        s5 = {"scene": "Key Takeaway", "narration": "Maintain -18°C and check pH above 4.6 for food control."}
        val_s5, src_s5 = extract_verified_numeric_stat(s5, locked_facts=global_facts, return_source=True)
        self.assertNotEqual(val_s5, "0°C")
        self.assertEqual(val_s5, "-18°C")
        self.assertEqual(src_s5, "locked_fact")
        s_zero = {"scene": "Chill Hold", "narration": "Keep temperature at 0°C during transit."}
        val_z, _ = extract_verified_numeric_stat(s_zero, locked_facts=global_facts, return_source=True)
        self.assertEqual(val_z, "0°C")

        # 3. Painted-card offset math matches #stage padding 64/84/120/84 at 0.62x + tile check rejects corner words
        ox, oy = compute_overlay_composite_offset("bottom_left", 36, 744, card_w=500, card_h=300, canvas_w=1920, canvas_h=1080, scale_factor=0.62)
        self.assertEqual(ox, (36 + 500) - (int(round(1920 * 0.62)) - int(round(84 * 0.62))))
        self.assertEqual(oy, (744 + 300) - (int(round(1080 * 0.62)) - int(round(120 * 0.62))))
        with tempfile.TemporaryDirectory() as td:
            corner_words = os.path.join(td, "corner_words.png")
            arr = np.full((1080, 1920, 3), 245, dtype=np.uint8)
            # Only a small corner cluster of dark bars in every candidate's top-left corner (90% blank!)
            for (cx, cy) in ((36, 744), (710, 744), (36, 36), (1384, 744)):
                for dy in range(6, 56, 10):
                    arr[cy + dy : cy + dy + 5, cx + 6 : cx + 115, :] = 15
            Image.fromarray(arr, "RGB").save(corner_words, "PNG")
            pos_cw, _, _ = pick_quietest_overlay_position(corner_words, return_meta=True)
            self.assertIsNone(pos_cw, f"Expected tiled/top-strip check to reject corner words, got {pos_cw}")

        # 4. Duration-aware >7.0s split keeps every cue <= 7.0s and balances trailing orphan
        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "dur_split.srt")
            long_single = "Always verify every critical parameter accurately before releasing the monitored production batch today"
            self.assertTrue(write_gamma_srt([{"duration": 10.0, "display_narration": long_single}], srt_p))
            with open(srt_p, "r", encoding="utf-8") as fh:
                blocks = [b.strip() for b in fh.read().strip().split("\n\n") if b.strip()]
            self.assertGreaterEqual(len(blocks), 2)

        # 5. Asymmetric pillarbox guard refuses left=132, right=484 while stripping symmetric left=132, right=130
        asym = np.full((1080, 1920, 3), 200, dtype=np.uint8)
        asym[:, :132, :] = (10, 20, 40)
        asym[:, 1920 - 484 :, :] = (10, 20, 40)
        asym_res = gd._strip_solid_side_bars(Image.fromarray(asym, "RGB"))
        self.assertEqual(asym_res.size, (1920, 1080))

        sym = np.full((1080, 1920, 3), 200, dtype=np.uint8)
        sym[:, :132, :] = (10, 20, 40)
        sym[:, 1920 - 130 :, :] = (10, 20, 40)
        sym_res = gd._strip_solid_side_bars(Image.fromarray(sym, "RGB"))
        self.assertEqual(sym_res.size, (1920 - 132 - 130, 1080))

    def test_a1_no_image_options_403_skips_a2_compound_srt_and_skip_best_bbox(self) -> None:
        import numpy as np
        import engine.gamma_deck as gd

        # 1. Path A1 omits imageOptions/additionalInstructions and 403 skips redundant A2 straight to Path B
        calls: list[dict] = []

        def _fake_403(method, url, headers=None, json_body=None, timeout=30):
            calls.append({"url": url, "body": dict(json_body or {})})
            if "/agent/generations" in url:
                return MagicMock(status_code=403, text='{"message":"No accessible template found with id tpl_403. ' + ("x" * 200) + '"}')
            ok = MagicMock(status_code=200, text="{}")
            ok.json.return_value = {"generationId": "gen_b_403"}
            return ok

        with tempfile.TemporaryDirectory() as td, \
             patch("engine.gamma_deck._gamma_request_with_backoff", side_effect=_fake_403), \
             patch("engine.gamma_deck.match_gamma_theme_id", return_value=None), \
             patch("engine.gamma_deck._poll_generation", return_value="https://example.com/deck.png"), \
             patch("engine.gamma_deck.requests.get") as mock_get:
            img_p = os.path.join(td, "mock.png")
            Image.new("RGB", (1920, 1080), (240, 240, 240)).save(img_p, "PNG")
            with open(img_p, "rb") as bf:
                raw_b = bf.read()
            mock_get.return_value.status_code = 200
            mock_get.return_value.iter_content = lambda chunk_size=65536: [raw_b]
            mock_get.return_value.raise_for_status = lambda: None
            gd.generate_gamma_deck_pngs(
                video_title="Demo",
                chapters=[{"scene": "One", "narration": "Keep values."}],
                aspect_ratio="16:9",
                gamma_api_key="fake-key",
                work_dir=td,
                theme={},
                brand_kit={},
                gamma_template_id="tpl_403",
                language="English",
                language_code="en",
            )
            a1_body = [c["body"] for c in calls if "/agent/generations" in c["url"]][0]
            self.assertNotIn("imageOptions", a1_body)
            self.assertNotIn("additionalInstructions", a1_body)
            self.assertEqual([c for c in calls if "/from-template" in c["url"]], [])
            self.assertEqual(gd.LAST_TEMPLATE_STATUS, "fallback_path_b(configured=tpl_403,a1_http=403,a2_http=skipped)")

        # 2. Compound metric phrases remain unbroken inside SRT cues
        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "compound.srt")
            items = [
                {"duration": 6.0, "display_narration": "Values with pH above 4.6 require 121°C for 2.5 minutes."},
                {"duration": 5.0, "display_narration": "Store at -18°C or below for 6 to 10 days cleanly."},
            ]
            self.assertTrue(write_gamma_srt(items, srt_p))
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            for phrase in ("pH above 4.6", "121°C for 2.5 minutes", "-18°C or below", "6 to 10 days"):
                self.assertIn(phrase, content, f"Compound metric split across lines/cues: {phrase!r}")

        # 3. Skip bbox matches the lowest-scoring candidate (NOT default bottom_left)
        arr = np.random.default_rng(7).integers(0, 255, (1080, 1920), dtype=np.uint8)
        # Make top_left slightly calmer than bottom_left, yet still above threshold=20.0
        arr[36:336, 36:536] = np.random.default_rng(9).integers(80, 180, (300, 500), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as td:
            noisy = os.path.join(td, "noisy.png")
            Image.fromarray(arr, "L").convert("RGB").save(noisy, "PNG")
            pos, scores, bbox = pick_quietest_overlay_position(noisy, return_meta=True)
            self.assertIsNone(pos)
            self.assertEqual(bbox[:2], (36, 36))

    def test_key_parameters_path_a1_and_captions_4_srt_edges(self) -> None:
        txt, n = build_gamma_deck_input(
            "Thermal Spec",
            [
                {"scene": "Core Spec", "narration": "Keep pH above 4.6 with 121°C for 2.5 minutes and 71.7°C for 15 seconds."},
                {"scene": "Storage", "narration": "Store at -18°C or below. Maintain pH of 4.6 or below during hold."},
            ],
            language="English",
            language_code="en",
            locked_facts=["Verify -18°C or below during long storage."],
        )
        self.assertEqual(n, 2)
        self.assertIn("Key Parameters:", txt)
        self.assertIn("Verify -18°C or below during long storage.", txt)
        for banned in ("tuple", "verbatim", "never separate", "paired requirement", "delta phrase", "do not"):
            self.assertNotIn(banned, txt.lower())

        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "captions_4.srt")
            items = [
                {"duration": 6.0, "display_narration": "Conversely, check pH above 4.6 and run 121°C for 2.5 minutes or 71.7°C for 15 seconds."},
                {"duration": 5.5, "display_narration": "Keep product at -18°C or below and verify pH of 4.6 or below daily."},
            ]
            self.assertTrue(write_gamma_srt(items, srt_p))
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            for phrase in ("-18°C or below", "pH of 4.6 or below", "pH above 4.6", "121°C for 2.5 minutes", "71.7°C for 15 seconds"):
                self.assertIn(phrase, content, f"Compound phrase split: {phrase!r}")
            self.assertIn("Conversely, check", content)

    def test_sarvam_480_chunking_redundant_overlay_skip_and_short_opener_merge(self) -> None:
        # 1. 946-char chapter splits into >= 2 chunks, every chunk <= 480 chars, decimals intact
        long_text = (
            "Maintain target temperature at 71.7°C for 2.5 minutes during every scheduled verification run. "
            "Operators must confirm calibration logs, verify sensor drift margins, and record exact timestamps before advancing the batch. "
        ) * 5
        self.assertGreater(len(long_text), 900)
        self.assertEqual(tts_sarvam.MAX_SARVAM_CHUNK_CHARS, 480)
        chunks = tts_sarvam._split_tts_chunks(long_text, tts_sarvam.MAX_SARVAM_CHUNK_CHARS)
        self.assertGreaterEqual(len(chunks), 2)
        for ch in chunks:
            self.assertLessEqual(len(ch), 480)
        joined = " ".join(chunks)
        self.assertIn("71.7°C", joined)
        self.assertIn("2.5 minutes", joined)

        # 2. Skip redundant overlay on multi-metric card or Key Parameters duplicate; allow single-metric slide
        multi_item = {
            "scene": "Core Spec",
            "narration": "Keep at 0°C, heat to 121°C for 2.5 min, or hold at 71.7°C.",
        }
        self.assertEqual(should_skip_redundant_overlay(multi_item, "121°C"), "multi_metric_card")
        dup_item = {
            "scene": "Heat Step",
            "narration": "Run 121°C process cycle.",
            "locked_facts": ["Heat step at 121°C.", "Chill step at 0°C."],
        }
        self.assertEqual(should_skip_redundant_overlay(dup_item, "121°C"), "already_displayed_in_key_parameters")
        single_item = {"scene": "Summary", "narration": "Keep cold storage at 0°C."}
        self.assertIsNone(should_skip_redundant_overlay(single_item, "0°C"))

        # 3. 2-word non-terminal opener < 1.5s merges forward into the next cue
        with tempfile.TemporaryDirectory() as td:
            srt_p = os.path.join(td, "opener.srt")
            items = [{"duration": 5.5, "display_narration": "Proper storage; keeps quality stable longer."}]
            self.assertTrue(write_gamma_srt(items, srt_p))
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("Proper storage; keeps", content)

    def test_sticky_edge_voice_lock_and_resynthesis_contract(self) -> None:
        tts_sarvam.reset_edge_voice_lock()
        seen_voices: list[tuple[str, str]] = []

        class _FakeComm:
            def __init__(self, text: str, voice: str) -> None:
                self.text = text
                self.voice = voice
                seen_voices.append((text, voice))

            async def stream(self):
                if self.voice == "en-IN-PrabhatNeural":
                    raise RuntimeError("ConnectionClosedBeforeAudio 1006")
                # Emit tiny non-silent payload-like chunk via mocked ffmpeg/rms
                yield {"type": "audio", "data": b"ID3fakeaudio"}

        def _fake_run(cmd, *args, **kwargs):
            # Write dummy output file when ffmpeg converts mp3 -> wav
            out_p = cmd[-1]
            if isinstance(out_p, str) and out_p.endswith(".wav"):
                with open(out_p, "wb") as f:
                    f.write(b"RIFFfakewav")
            return MagicMock(returncode=0)

        fake_edge = MagicMock(Communicate=_FakeComm)
        with tempfile.TemporaryDirectory() as td, \
             patch.dict(sys.modules, {"edge_tts": fake_edge}), \
             patch("tts_sarvam.subprocess.run", side_effect=_fake_run), \
             patch("tts_sarvam._wav_rms_amplitude", return_value=200.0), \
             patch("time.sleep") as mock_sleep:
            # Chapter 0 fails 3x on PrabhatNeural -> falls back to NeerjaNeural & pins
            self.assertTrue(tts_sarvam._synthesize_edge_tts("Hello world chapter zero.", os.path.join(td, "c0.wav"), "en-IN-PrabhatNeural", label="ch0"))
            self.assertEqual(tts_sarvam.get_pinned_edge_voice(), "en-IN-NeerjaNeural")
            self.assertTrue(any(c.args == (0.8,) for c in mock_sleep.call_args_list))
            self.assertTrue(any(c.args == (1.6,) for c in mock_sleep.call_args_list))

            # Chapters 1..2 must go straight to pinned NeerjaNeural (never retry PrabhatNeural)
            seen_voices.clear()
            self.assertTrue(tts_sarvam._synthesize_edge_tts("Chapter one text.", os.path.join(td, "c1.wav"), "en-IN-PrabhatNeural", label="ch1"))
            self.assertTrue(tts_sarvam._synthesize_edge_tts("Chapter two text.", os.path.join(td, "c2.wav"), "en-IN-PrabhatNeural", label="ch2"))
            self.assertEqual([v for _, v in seen_voices], ["en-IN-NeerjaNeural", "en-IN-NeerjaNeural"])
        tts_sarvam.reset_edge_voice_lock()

    def test_edge_tts_chunking_480_and_course_tts_engine_parity(self) -> None:
        from course_engine import tts_engine as course_tts
        tts_sarvam.reset_edge_voice_lock()
        captured_texts: list[str] = []

        class _CaptureComm:
            def __init__(self, text: str, voice: str) -> None:
                captured_texts.append(text)

            async def stream(self):
                yield {"type": "audio", "data": b"ID3chunk"}

        def _fake_run(cmd, *args, **kwargs):
            out_p = cmd[-1]
            if isinstance(out_p, str) and out_p.endswith(".wav"):
                with open(out_p, "wb") as f:
                    f.write(b"RIFFchunk")
            return MagicMock(returncode=0)

        long_text = (
            "Maintain target temperature at 71.7°C for 2.5 minutes and verify threshold 4.6 before advancing. "
            "Operators must confirm calibration logs, verify drift margins, and record exact timestamps in the batch ledger. "
        ) * 5
        self.assertGreater(len(long_text), 900)
        fake_edge = MagicMock(Communicate=_CaptureComm)
        with tempfile.TemporaryDirectory() as td, \
             patch.dict(sys.modules, {"edge_tts": fake_edge}), \
             patch("tts_sarvam.subprocess.run", side_effect=_fake_run), \
             patch("tts_sarvam._wav_rms_amplitude", return_value=200.0), \
             patch("tts_sarvam._probe_wav_duration", return_value=1.0), \
             patch("tts_sarvam._concat_wav_parts") as mock_concat:
            # tts_sarvam.py edge-tts chunks >500 chars into <=480-char parts
            self.assertTrue(tts_sarvam._synthesize_edge_tts(long_text, os.path.join(td, "long_s.wav"), "en-IN-PrabhatNeural"))
            self.assertGreaterEqual(len(captured_texts), 2)
            self.assertTrue(all(len(t) <= 480 for t in captured_texts))
            self.assertIn("71.7°C", " ".join(captured_texts))
            self.assertIn("4.6", " ".join(captured_texts))
            mock_concat.assert_called_once()

            # <=500 chars stays single-shot
            captured_texts.clear()
            self.assertTrue(tts_sarvam._synthesize_edge_tts("Short sentence at 4.6 value.", os.path.join(td, "short_s.wav"), "en-IN-PrabhatNeural"))
            self.assertEqual(len(captured_texts), 1)

            # course_engine/tts_engine.py shares edge-tts chunking parity
            captured_texts.clear()
            self.assertTrue(course_tts._synthesize_edge_tts(long_text, os.path.join(td, "long_c.wav"), "en-IN", "en-IN-PrabhatNeural"))
            self.assertGreaterEqual(len(captured_texts), 2)
            self.assertTrue(all(len(t) <= 480 for t in captured_texts))

        # course_engine/tts_engine.py uses MAX_SARVAM_CHUNK_CHARS (480) for Sarvam too
        with patch.object(course_tts, "_split_tts_chunks", return_value=["ok"]) as mock_split, \
             patch.object(course_tts.requests, "post") as mock_post:
            mock_resp = MagicMock(status_code=200)
            mock_resp.json.return_value = {"audios": ["UklGRg=="]}
            mock_post.return_value = mock_resp
            with tempfile.TemporaryDirectory() as td:
                ok, _ = course_tts._synthesize_sarvam("Check 4.6 spec.", os.path.join(td, "sv.wav"), "en-IN", "shubh", "fake-key")
                self.assertTrue(ok)
            self.assertEqual(mock_split.call_args.kwargs.get("max_chars"), 480)
        tts_sarvam.reset_edge_voice_lock()

    def test_prose_to_ranges_decimal_trim_and_brief_budget(self) -> None:
        metrics = extract_key_metrics_verbatim("Store 6 to 10 days; heat 116°C to 121°C; hold 2.5 to 4.0 min.", max_items=6)
        self.assertIn("6 to 10 days", metrics)
        self.assertIn("116°C to 121°C", metrics)
        self.assertIn("2.5 to 4.0 min", metrics)
        self.assertNotIn("10 days", metrics)

        trimmed = _trim_words_clean("Verify items with a value above 4.6 before moving ahead to sealing", 7)
        self.assertNotRegex(trimmed, r"\babove\s+4$")
        self.assertIn("4.6", trimmed)

        two_clause = (
            "Primary controls focus on keeping baseline metrics stable across every production shift while avoiding premature overrides. "
            "Secondary checks protect sugar balance, fat dispersion, and cold chain continuity during extended regional distribution windows."
        )
        bullets = condense_slide_brief("Control Summary", two_clause)
        joined = " ".join(bullets).lower()
        self.assertIn("cold chain continuity", joined)

    def test_uniform_white_card_solid_pad_vs_noisy_blur_and_1_7s_opener(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Uniform white 2122x1350 card with dark inner box -> solid white pad (no dark scrim)
            white_src = os.path.join(td, "white_card.png")
            white_dst = os.path.join(td, "white_16x9.png")
            im_w = Image.new("RGB", (2122, 1350), (255, 255, 255))
            for x in range(400, 1720):
                for y in range(250, 1100):
                    im_w.putpixel((x, y), (20, 40, 80))
            im_w.save(white_src, "PNG")
            _resize_pad_card(white_src, white_dst, 1920, 1080, (15, 23, 42))
            with Image.open(white_dst) as out_w:
                self.assertEqual(out_w.size, (1920, 1080))
                l_px = out_w.getpixel((10, 540))
                r_px = out_w.getpixel((1910, 540))
                self.assertGreater(min(l_px), 240)
                self.assertGreater(min(r_px), 240)

            # 2. Noisy multi-color photo card -> blurred dark fill (not solid white)
            noisy_src = os.path.join(td, "noisy_card.png")
            noisy_dst = os.path.join(td, "noisy_16x9.png")
            import numpy as np
            rng_arr = np.zeros((1350, 1000, 3), dtype=np.uint8)
            rng_arr[::2, :, 0] = 240
            rng_arr[1::2, :, 1] = 220
            rng_arr[:, ::2, 2] = 200
            Image.fromarray(rng_arr, mode="RGB").save(noisy_src, "PNG")
            _resize_pad_card(noisy_src, noisy_dst, 1920, 1080, (15, 23, 42))
            with Image.open(noisy_dst) as out_n:
                self.assertEqual(out_n.size, (1920, 1080))
                # Scrim darkens blurred edge significantly below 240
                self.assertLess(max(out_n.getpixel((10, 540))), 200)

            # 3. Comma opener "Specifically," (~1.58s) merges forward into 52-char clause
            srt_p = os.path.join(td, "spec.srt")
            items = [{"duration": 6.4, "display_narration": "Specifically, a temperature of 121°C for 2.5 minutes."}]
            self.assertTrue(write_gamma_srt(items, srt_p))
            with open(srt_p, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("Specifically, a temperature of", content)
            self.assertIn("121°C for 2.5 minutes.", content)
            self.assertNotIn("\n2\n", content)

    def test_native_16x9_margins_preserved_and_contrasting_pillarbox_stripped(self) -> None:
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            # 1. Native 2400x1350 full-bleed blue card with 150px left / 106px right uniform blue margins
            #    matching top/bottom blue canvas -> MUST NOT crop!
            arr_full = np.full((1350, 2400, 3), (18, 52, 98), dtype=np.uint8)
            arr_full[160:1190, 150:2294, :] = (240, 245, 250)  # inner content card
            im_full = Image.fromarray(arr_full, mode="RGB")
            stripped_full = _strip_solid_side_bars(im_full, target_ratio=16.0 / 9.0)
            self.assertEqual(stripped_full.size, (2400, 1350))

            src_full = os.path.join(td, "full_2400.png")
            dst_full = os.path.join(td, "full_1920.png")
            im_full.save(src_full, "PNG")
            _resize_pad_card(src_full, dst_full, 1920, 1080, (15, 23, 42))
            with Image.open(dst_full) as out_f:
                self.assertEqual(out_f.size, (1920, 1080))
                # Edge pixels keep exact native blue (no dark blur seam)
                px = out_f.getpixel((10, 540))
                self.assertLess(abs(px[0] - 18), 5)
                self.assertLess(abs(px[1] - 52), 5)
                self.assertLess(abs(px[2] - 98), 5)

            # 2. Contrasting dark-navy pillarboxes (450px each side) framing a white interior card -> MUST strip & matte white
            arr_pill = np.full((1350, 2400, 3), (255, 255, 255), dtype=np.uint8)
            arr_pill[:, :450, :] = (10, 20, 42)
            arr_pill[:, 1950:, :] = (10, 20, 42)
            arr_pill[200:1150, 600:1800, :] = (40, 120, 110)
            src_pill = os.path.join(td, "pill_2400.png")
            dst_pill = os.path.join(td, "pill_1920.png")
            Image.fromarray(arr_pill, mode="RGB").save(src_pill, "PNG")
            _resize_pad_card(src_pill, dst_pill, 1920, 1080, (15, 23, 42))
            with Image.open(dst_pill) as out_p:
                self.assertEqual(out_p.size, (1920, 1080))
                self.assertGreater(min(out_p.getpixel((10, 540))), 240)

            # 3. Non-uniform photographic 1200x1350 portrait card still uses blurred fill
            arr_photo = np.zeros((1350, 1200, 3), dtype=np.uint8)
            arr_photo[::2, :, 0] = 240
            arr_photo[1::2, :, 1] = 220
            arr_photo[:, ::2, 2] = 200
            src_ph = os.path.join(td, "photo_1200.png")
            dst_ph = os.path.join(td, "photo_1920.png")
            Image.fromarray(arr_photo, mode="RGB").save(src_ph, "PNG")
            _resize_pad_card(src_ph, dst_ph, 1920, 1080, (15, 23, 42))
            with Image.open(dst_ph) as out_ph:
                self.assertEqual(out_ph.size, (1920, 1080))
                self.assertLess(max(out_ph.getpixel((10, 540))), 200)

    def test_burn_captions_resolver_cmd_and_fail_soft(self) -> None:
        self.assertFalse(resolve_burn_captions({}))
        self.assertFalse(resolve_burn_captions(None))
        self.assertTrue(resolve_burn_captions({"burn_captions": True}))
        self.assertTrue(resolve_burn_captions({"script_data": {"burnCaptions": "true"}}))
        self.assertTrue(resolve_burn_captions({"course_meta": {"captions_mode": "burned"}}))
        self.assertTrue(resolve_burn_captions({"data": {"captions_mode": "both"}}))
        self.assertFalse(resolve_burn_captions({"captions_mode": "srt_only"}))
        self.assertFalse(resolve_burn_captions({"burn_captions": False, "script_data": {"captions_mode": "burned"}}))

        cmd_en = build_burn_srt_ffmpeg_cmd("in.mp4", "/tmp/a:b/captions.srt", "out.mp4", lang="en")
        self.assertIn("Noto Sans", " ".join(cmd_en))
        self.assertIn("-c:a", cmd_en)
        self.assertIn("copy", cmd_en)
        cmd_mr = build_burn_srt_ffmpeg_cmd("in.mp4", "C:\\tmp\\captions.srt", "out.mp4", lang="mr")
        self.assertIn("Noto Sans Devanagari", " ".join(cmd_mr))
        self.assertIn("C\\:/tmp/captions.srt", " ".join(cmd_mr))

        with tempfile.TemporaryDirectory() as td:
            in_mp4 = os.path.join(td, "in.mp4")
            srt_p = os.path.join(td, "captions.srt")
            with open(in_mp4, "wb") as f:
                f.write(b"origmp4")
            with open(srt_p, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
            mock_fail = MagicMock(returncode=1, stderr="No such filter: 'subtitles'")
            with patch("engine.gamma_deck.subprocess.run", return_value=mock_fail):
                ok, reason = burn_srt_onto_video(in_mp4, srt_p, in_mp4, lang="en")
            self.assertFalse(ok)
            self.assertEqual(reason, "no_subtitles_filter")
            with open(in_mp4, "rb") as f:
                self.assertEqual(f.read(), b"origmp4")

    def test_gamma_slide_budgets_95_words_and_sparse_enrichment(self) -> None:
        # 1. Rich 4-bullet slide (~75 words total, with decimals & 'to' range) passes intact
        rich_bullets = [
            "Evaluate every incoming batch against documented threshold limits including pH above 4.6 before releasing downstream steps.",
            "Confirm cold-chain holding windows remain steady from 6 to 10 days across calibrated distribution units.",
            "Record sensor calibration offsets, operator sign-offs, and exact inspection timestamps inside the central quality ledger.",
            "Flag any recurring variance immediately so supervisors can initiate corrective verification during the active shift.",
        ]
        rich_txt, n1 = build_gamma_deck_input(
            "Operations Guide",
            [{"scene": "Core Controls", "bullets": rich_bullets, "narration": "Summary narration."}],
            language="English",
            language_code="en",
        )
        self.assertEqual(n1, 1)
        for rb in rich_bullets:
            self.assertIn(rb, rich_txt)
        self.assertIn("pH above 4.6", rich_txt)
        self.assertIn("6 to 10 days", rich_txt)

        # 2. Sparse slide (3 tiny bullets, 13 words) + rich 55-word narration enriches to >= 35 and <= 95 words
        sparse_bullets = [
            "Check sensor drift.",
            "Log daily readings.",
            "Verify batch hold.",
        ]
        rich_narration = (
            "Teams frequently overlook minor calibration drift until an entire regional delivery batch fails downstream acceptance checks. "
            "Standardizing pre-shift verification helps operators catch deviations early, document objective evidence, and maintain traceable compliance records. "
            "When anomalies appear, isolate the affected lot promptly and escalate for supervisor review before shipment resumes."
        )
        enriched_txt, n2 = build_gamma_deck_input(
            "Operations Guide",
            [{"scene": "Field Checks", "bullets": sparse_bullets, "narration": rich_narration}],
            language="English",
            language_code="en",
        )
        self.assertEqual(n2, 1)
        bullet_lines = [ln[2:].strip() for ln in enriched_txt.splitlines() if ln.startswith("- ")]
        self.assertGreaterEqual(len(bullet_lines), 4)
        self.assertLessEqual(len(bullet_lines), 5)
        body_word_count = sum(len(b.split()) for b in bullet_lines)
        self.assertGreaterEqual(body_word_count, 35)
        self.assertLessEqual(body_word_count, 95)
        for banned in ("tuple", "verbatim", "never separate", "paired requirement", "do not"):
            self.assertNotIn(banned, enriched_txt.lower())

    def test_overlay_source_never_headline_dup_skip_native_source_and_thumb_html(self) -> None:
        # 1. Duplicate stat already displayed in card text/bullets skips overlay
        dup_card = {
            "scene": "Freezer Hold at -18°C",
            "bullets": ["Keep core temperature stable."],
            "narration": "Keep storage at -18°C.",
        }
        self.assertEqual(should_skip_redundant_overlay(dup_card, "-18°C"), "already_in_card_text")

        # 2. Overlay source text uses citation_label / citations[0].source_title, NEVER slide headline
        self.assertEqual(
            resolve_overlay_source_text({"scene": "Cold Presses Pause", "headline": "Cold Presses Pause"}),
            "",
        )
        self.assertEqual(
            resolve_overlay_source_text({
                "scene": "Cold Presses Pause",
                "citation_label": "WHO Manual 2026",
            }),
            "WHO Manual 2026",
        )
        self.assertEqual(
            resolve_overlay_source_text({
                "scene": "Cold Presses Pause",
                "citations": [{"source_title": "ISO 22000 Clause 8"}],
            }),
            "ISO 22000 Clause 8",
        )

        # 3. Card markdown includes native Source: footer and Visual Hint: when provided
        md, _ = build_gamma_deck_input(
            "Ops Guide",
            [{
                "scene": "Storage Check",
                "bullets": ["Verify unit reading each shift."],
                "narration": "Verify unit reading each shift.",
                "visual_cue": "Clean digital thermometer inside cold room",
                "citation_label": "Codex Standard Section 4",
            }],
            language="English",
            language_code="en",
        )
        self.assertIn("Source: Codex Standard Section 4", md)
        self.assertIn("Visual Hint: Clean digital thermometer inside cold room", md)

        # 4. imageOptions defaults to aiGenerated (avoiding off-topic brand-name stock photos)
        self.assertEqual(build_gamma_image_options(None)["source"], "aiGenerated")
        self.assertEqual(build_gamma_image_options("pexels")["source"], "pexels")

        # 5. Broken mid-grey placeholder detection
        import numpy as np
        with tempfile.TemporaryDirectory() as td:
            grey_p = os.path.join(td, "broken.png")
            Image.fromarray(np.full((1080, 1920, 3), (180, 180, 180), dtype=np.uint8), "RGB").save(grey_p, "PNG")
            self.assertTrue(detect_broken_image_placeholder(grey_p))
            color_p = os.path.join(td, "ok.png")
            Image.fromarray(np.full((1080, 1920, 3), (20, 60, 110), dtype=np.uint8), "RGB").save(color_p, "PNG")
            self.assertFalse(detect_broken_image_placeholder(color_p))

        # 6. thumbnail_cover.html 16:9 has no hardcoded Hindi strings and single brand badge
        thumb_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "motion_engine", "compositions", "thumbnail_cover.html")
        with open(thumb_path, "r", encoding="utf-8") as tf:
            th_html = tf.read()
        self.assertNotIn("अनुदान", th_html)
        self.assertIn("70px", th_html)
        self.assertEqual(th_html.count('id="brand-header"'), 1)


if __name__ == "__main__":
    unittest.main()
