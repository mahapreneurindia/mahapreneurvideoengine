"""Offline regression tests for Job 2e71fb35 fixes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.compositor import resolve_outro_text
from engine.playwright_2d_renderer import _hero_svg_markup, build_scene_html
from engine.thumbnail_generator import build_cover_variables


class TestJob2e71fb35Fixes(unittest.TestCase):
    def test_checklist_steps_normalize_strings_dicts_and_fallback(self) -> None:
        # 1) Plain strings
        html_str = _hero_svg_markup(
            "documents_checklist",
            accent="#10B981",
            stat_txt="",
            shot={"steps": ["Log in to portal", "Submit baseline survey"]},
            lang_short="en",
        )
        self.assertIn("Log in to portal", html_str)
        self.assertIn("Submit baseline survey", html_str)

        # 2) Object/dict entries across all supported shapes
        html_dict = _hero_svg_markup(
            "documents_checklist",
            accent="#10B981",
            stat_txt="",
            shot={
                "steps": [
                    {"title": "Sign In", "description": "Use registered ID"},
                    {"step": "Verify Data", "detail": "Check estate count"},
                    {"label": "Confirm", "text": "Download receipt"},
                ]
            },
            lang_short="en",
        )
        self.assertIn("Sign In: Use registered ID", html_dict)
        self.assertIn("Verify Data: Check estate count", html_dict)
        self.assertIn("Confirm: Download receipt", html_dict)

        # 3) Empty steps fall back cleanly to bullets[]
        html_fb = _hero_svg_markup(
            "documents_checklist",
            accent="#10B981",
            stat_txt="",
            shot={"steps": [{"title": ""}, "   "], "bullets": ["Open official site", "Complete form"]},
            lang_short="en",
        )
        self.assertIn("Open official site", html_fb)
        self.assertIn("Complete form", html_fb)

    def test_editorial_light_chk_txt_has_dark_contrast(self) -> None:
        doc = build_scene_html(
            shot={
                "visual_type": "documents_checklist",
                "title": "Action Steps",
                "steps": ["Log in to portal", "Submit form"],
            },
            theme={"bg_top": "#F8FAFC", "bg_bottom": "#E2E8F0", "accent": "#10B981"},
            width=1080,
            height=1920,
            duration=4.0,
            scene_start=0.0,
            total_video_duration=12.0,
            scene_index=2,
            total_scenes=3,
            visual_preset="editorial_light",
            language="en-IN",
        )
        self.assertIn(".chk-txt { color: #0F172A; }", doc)
        self.assertIn("Log in to portal", doc)
        self.assertIn("Submit form", doc)

    def test_outro_gsap_append_and_brand_hydration(self) -> None:
        comp_src = (_REPO_ROOT / "engine" / "compositor.py").read_text(encoding="utf-8")
        self.assertIn("if outro_rendered_gsap and os.path.isfile(outro_rendered_gsap):", comp_src)
        self.assertIn("scene_mp4s.append(outro_rendered_gsap)", comp_src)
        self.assertIn("durations.append(outro_dur)", comp_src)

        outro_txt, bname = resolve_outro_text(
            {"brand_name": "AcmeBrief", "outro_cta": "Follow for verified updates."},
            language="en-IN",
        )
        self.assertEqual(bname, "AcmeBrief")
        self.assertEqual(outro_txt, "Follow AcmeBrief for verified updates.")

    def test_thumbnail_has_zero_hardcoded_subsidy_strings_or_cdn(self) -> None:
        vars_dict = build_cover_variables(
            title="Digital Baseline Survey for Tea Estates",
            highlight_stat="",
            theme={"name": "editorial"},
            brand_kit={"brand_name": "DemoBrief", "handle": "@demobrief"},
            cover_mode="reel_cover",
        )
        self.assertEqual(vars_dict["highlight_stat"], "")
        self.assertNotIn("35%", vars_dict["highlight_stat"])
        self.assertNotIn("अनुदान", vars_dict["highlight_stat"])
        self.assertNotIn("अनुदान", vars_dict["title"])

        for rel in (
            "engine/thumbnail_generator.py",
            "motion_engine/compositions/thumbnail_cover.html",
            "motion_engine/compositions/stat_counter_roll.html",
        ):
            src = (_REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("35% अनुदान", src, f"Hardcoded badge found in {rel}")
            self.assertNotIn("उद्योग व अनुदान मार्गदर्शन", src, f"Hardcoded title found in {rel}")
        cov_html = (_REPO_ROOT / "motion_engine" / "compositions" / "thumbnail_cover.html").read_text(encoding="utf-8")
        self.assertNotIn("fonts.googleapis.com", cov_html)
        self.assertIn("letter-spacing: 0 !important", cov_html)


if __name__ == "__main__":
    unittest.main()
