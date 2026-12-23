"""Offline unit tests for engine.gamma_deck fixes (language, score=0 skip, prompts, portrait fill, Ken Burns)."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from engine.gamma_deck import (
    _resize_pad_card,
    build_gamma_deck_input,
    build_ken_burns_vf,
    extract_gamma_options,
    extract_verified_numeric_stat,
    search_gamma_explore_template,
)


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
        self.assertIn("zoompan=", vf_even)
        self.assertIn("setsar=1", vf_even)
        self.assertIn("1.04", vf_even)
        self.assertNotEqual(vf_even, vf_odd)

        self.assertIsNone(extract_verified_numeric_stat({"highlight_stat": "TQM"}))
        self.assertIsNone(extract_verified_numeric_stat({"highlight_stat": "ROI"}))
        self.assertEqual(extract_verified_numeric_stat({"highlight_stat": "95%"}), "95%")
        self.assertEqual(extract_verified_numeric_stat({"hero_stat": "4.6 pH"}), "4.6 pH")


if __name__ == "__main__":
    unittest.main()
