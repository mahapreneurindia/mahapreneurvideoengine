"""Offline unit tests for post-195313b reel fixes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.compositor import resolve_outro_text
from engine.gsap_template_renderer import resolve_scene_motion_template
from engine.playwright_2d_renderer import _hero_svg_markup, build_scene_html


class TestReelFixes(unittest.TestCase):
    def test_pill_grid_preserves_full_phrases_without_clipping(self) -> None:
        phrases = [
            "Direct communication with Tea Board officers",
            "Unified portal for profile management",
        ]
        markup = _hero_svg_markup(
            "pill_grid",
            accent="#F59E0B",
            stat_txt="",
            shot={"tags": phrases, "title": "Manage Your Estate Data Digitally"},
            lang_short="en",
        )
        for phrase in phrases:
            self.assertIn(phrase, markup)

    def test_pill_grid_dedup_balances_portrait_stage(self) -> None:
        bullets = [
            "Direct communication with Tea Board officers",
            "Unified portal for profile management",
        ]
        html_doc = build_scene_html(
            shot={
                "visual_type": "pill_grid",
                "title": "Manage Your Estate Data Digitally",
                "bullets": bullets,
                "tags": bullets,
            },
            theme={"bg_top": "#0F172A", "bg_bottom": "#020617", "accent": "#F59E0B"},
            width=1080,
            height=1920,
            duration=4.0,
            scene_start=0.0,
            total_video_duration=12.0,
            scene_index=1,
            total_scenes=3,
            language="en-IN",
        )
        self.assertIn("stage-balanced", html_doc)
        self.assertIn("word-break: normal", html_doc)
        self.assertIn("Direct communication with Tea Board officers", html_doc)
        self.assertIn("Unified portal for profile management", html_doc)

    def test_resolve_outro_text_hydrates_brand_before_tts(self) -> None:
        text, bname = resolve_outro_text(
            {"brand_name": "AcmeNews"},
            language="en-IN",
            outro_narration="Follow for verified updates.",
            prefer_cta=False,
        )
        self.assertEqual(bname, "AcmeNews")
        self.assertEqual(text, "Follow AcmeNews for verified updates.")

        # Confirm scripts/render.py routes outro TTS through resolve_outro_text (no stale inline regex)
        render_src = (_REPO_ROOT / "scripts" / "render.py").read_text(encoding="utf-8")
        self.assertIn("resolve_outro_text(", render_src)
        self.assertNotIn('re.match(r"^\\s*follow\\s+for\\b"', render_src)

    def test_motion_template_routing_rules(self) -> None:
        mt = {
            "template_id": "kinetic_hook_9x16",
            "template_version": "1.0.0",
            "style_preset": "editorial_light",
            "duration_sec": 3.5,
        }
        # 1) Scene 1 WITH website snapshot preserves portal scroll
        tid, _meta, reason = resolve_scene_motion_template(
            shot_or_scene={"title": "Live Portal"},
            scene_index=0,
            has_website_snapshot=True,
            motion_template=mt,
            aspect_ratio="9:16",
        )
        self.assertIsNone(tid)
        self.assertEqual(reason, "scene1_has_website_snapshot")

        # 2) Scene 1 WITHOUT website snapshot triggers kinetic_hook_9x16
        tid, meta, reason = resolve_scene_motion_template(
            shot_or_scene={"title": "Hook"},
            scene_index=0,
            has_website_snapshot=False,
            motion_template=mt,
            aspect_ratio="9:16",
        )
        self.assertEqual(tid, "kinetic_hook_9x16")
        self.assertEqual(meta["style_preset"], "editorial_light")
        self.assertEqual(reason, "top_level_kinetic_hook")

        # 3) Verified show_in_video citation scene triggers citation_stat_card
        tid, _meta, reason = resolve_scene_motion_template(
            shot_or_scene={"citations": [{"source": "Report", "show_in_video": True}]},
            scene_index=1,
            has_website_snapshot=False,
            motion_template=mt,
            aspect_ratio="9:16",
        )
        self.assertEqual(tid, "citation_stat_card")
        self.assertEqual(reason, "verified_citation_stat_card")

        # 4) Outro triggers brand_bumper_3s
        tid, _meta, reason = resolve_scene_motion_template(
            shot_or_scene={},
            scene_index=3,
            is_outro=True,
            motion_template=mt,
            aspect_ratio="9:16",
        )
        self.assertEqual(tid, "brand_bumper_3s")
        self.assertEqual(reason, "top_level_outro_bumper")

        # 5) Explicit per-scene template_id wins
        tid, _meta, reason = resolve_scene_motion_template(
            shot_or_scene={"template_id": "citation_stat_card", "style_preset": "paper_print"},
            scene_index=2,
            motion_template=mt,
            aspect_ratio="9:16",
        )
        self.assertEqual(tid, "citation_stat_card")
        self.assertEqual(reason, "explicit_scene_template")

        # 6) Capability gate disables template selection cleanly
        tid, _meta, reason = resolve_scene_motion_template(
            shot_or_scene={"template_id": "kinetic_hook_9x16"},
            scene_index=0,
            motion_template=mt,
            capabilities=["manifest_v1"],
        )
        self.assertIsNone(tid)
        self.assertEqual(reason, "capability_disabled")


if __name__ == "__main__":
    unittest.main()
