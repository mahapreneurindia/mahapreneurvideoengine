"""Offline regression tests for post-sync Reel video_1.mp4 defects."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from engine.compositor import resolve_outro_text
from engine.gsap_template_renderer import sanitize_scene_headline
from engine.playwright_2d_renderer import _hero_svg_markup, build_scene_html
from tts_sarvam import normalize_text_for_tts


class TestPostSyncDefects(unittest.TestCase):
    def test_resolve_outro_text_handles_follow_to_and_follow_for(self) -> None:
        txt_to, b_to = resolve_outro_text(
            {"brand_name": "Acme Foods"},
            language="en-IN",
            outro_narration="Follow to learn the science behind your food.",
        )
        self.assertEqual(b_to, "Acme Foods")
        self.assertEqual(txt_to, "Follow Acme Foods to learn the science behind your food.")

        txt_us_to, _ = resolve_outro_text(
            {"brand_name": "Acme Foods"},
            language="en-IN",
            outro_narration="Follow us to explore weekly briefings.",
        )
        self.assertEqual(txt_us_to, "Follow Acme Foods to explore weekly briefings.")

        txt_for, _ = resolve_outro_text(
            {"brand_name": "Acme Foods"},
            language="en-IN",
            outro_narration="Follow for verified updates.",
        )
        self.assertEqual(txt_for, "Follow Acme Foods for verified updates.")

    def test_sanitize_scene_headline_replaces_numeric_only(self) -> None:
        res1 = sanitize_scene_headline(
            "1",
            fallback_narration="Stop guessing if your food is actually nutritious.",
            fallback_title="Mastering Vitamin Retention",
        )
        self.assertNotEqual(res1, "1")
        self.assertEqual(res1, "Mastering Vitamin Retention")

        res2 = sanitize_scene_headline(
            "Scene 2",
            fallback_narration="Check moisture levels before sealing storage containers. Keep records.",
            fallback_title="",
        )
        self.assertNotEqual(res2.lower(), "scene 2")
        self.assertTrue(res2.startswith("Check moisture levels"))

        # Valid headlines stay intact
        self.assertEqual(
            sanitize_scene_headline("Fresh Cold-Chain Rules", "Ignored narration", "Ignored title"),
            "Fresh Cold-Chain Rules",
        )

    def test_stepper_labels_are_large_and_high_contrast(self) -> None:
        svg_html = _hero_svg_markup(
            "timeline_steps",
            accent="#10B981",
            stat_txt="",
            shot={"steps": ["Wash Clean", "Steam Quick", "Seal Cold"]},
            lang_short="en",
        )
        self.assertIn('font-size="24"', svg_html)
        self.assertIn('class="tl-label"', svg_html)

        scene_html = build_scene_html(
            shot={"visual_type": "timeline_steps", "title": "Three Steps", "steps": ["Wash Clean", "Steam Quick", "Seal Cold"]},
            theme={"bg_top": "#F8FAFC", "bg_bottom": "#E2E8F0", "accent": "#10B981"},
            width=1080,
            height=1920,
            duration=4.0,
            scene_start=0.0,
            total_video_duration=12.0,
            scene_index=3,
            total_scenes=5,
            visual_preset="editorial_light",
            language="en-IN",
        )
        self.assertIn(".tl-label { fill: #1E293B; }", scene_html)

    def test_vitamin_a_pronunciation_leaves_articles_untouched(self) -> None:
        spoken = normalize_text_for_tts("Vitamins A through K are vital in a batch of a food sample.", language="en-IN")
        self.assertIn("Vitamins Ay through K", spoken)
        self.assertIn("a batch", spoken)
        self.assertIn("a food", spoken)
        self.assertIn("Vitamin Ay", normalize_text_for_tts("Vitamin A supports vision.", language="en-IN"))
        self.assertIn("Grade Ay", normalize_text_for_tts("Grade A quality only.", language="en-IN"))


if __name__ == "__main__":
    unittest.main()
