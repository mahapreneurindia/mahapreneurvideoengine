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
    apply_logo_watermark_pil,
    build_gamma_deck_input,
    build_ken_burns_vf,
    choose_effective_backdrop,
    condense_slide_brief,
    enforce_gamma_template_theme_exclusion,
    extract_gamma_options,
    extract_verified_numeric_stat,
    resolve_logo_backdrop,
    search_gamma_explore_template,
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
        self.assertEqual(n, 4)
        self.assertIn("strictly in English (en)", txt)
        self.assertIn("Do NOT invent intermediate chart points", txt)
        self.assertIn("widescreen 16:9 presentation layout", txt)
        self.assertIn("fishbone", txt)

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


if __name__ == "__main__":
    unittest.main()
