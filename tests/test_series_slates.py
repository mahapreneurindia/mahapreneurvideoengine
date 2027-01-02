"""Offline unit tests for Documentary Series EPISODE N OF M slates & backward-compatible LESSON slates."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.course_slates import (  # noqa: E402
    _render_slate_pillow_fallback,
    determine_outro_mode,
    parse_course_meta,
)


def _capture_drawn_texts(variables: dict, width: int = 1920, height: int = 1080) -> tuple[list[str], tuple[int, int]]:
    drawn: list[str] = []
    sizes: list[tuple[int, int]] = []
    orig_text = ImageDraw.ImageDraw.text
    orig_save = Image.Image.save

    def _spy_text(self, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return orig_text(self, xy, text, *args, **kwargs)

    def _spy_save(self, fp, *args, **kwargs):
        sizes.append(self.size)
        return orig_save(self, fp, *args, **kwargs)

    with tempfile.TemporaryDirectory() as td, \
         patch.object(ImageDraw.ImageDraw, "text", _spy_text), \
         patch.object(Image.Image, "save", _spy_save), \
         patch("engine.course_slates.subprocess.run", return_value=MagicMock(returncode=0)):
        _render_slate_pillow_fallback(
            variables,
            width,
            height,
            2.5,
            os.path.join(td, "slate.mp4"),
            td,
        )
    return drawn, (sizes[0] if sizes else (0, 0))


class TestSeriesSlates(unittest.TestCase):
    def test_course_meta_lesson_slates_unchanged(self) -> None:
        cm = parse_course_meta({
            "course_meta": {
                "course_title": "Systems Basics",
                "lesson_number": 1,
                "total_lessons": 5,
                "lesson_title": "Intro Overview",
                "next_lesson_title": "Core Metrics",
            }
        })
        self.assertIsNotNone(cm)
        self.assertEqual(cm["unit_label"], "LESSON")
        self.assertEqual(cm["slate_kind"], "lesson")
        self.assertEqual(determine_outro_mode(cm), "outro_next")

        intro_texts, intro_sz = _capture_drawn_texts({**cm, "slate_mode": "intro"})
        self.assertEqual(intro_sz, (1920, 1080))
        self.assertIn("LESSON 1 OF 5", intro_texts)

        outro_texts, outro_sz = _capture_drawn_texts({**cm, "slate_mode": "outro_next"})
        self.assertEqual(outro_sz, (1920, 1080))
        self.assertIn("UP NEXT · LESSON 2 OF 5", outro_texts)

    def test_series_meta_episode_intro_up_next_and_complete(self) -> None:
        sm = parse_course_meta({
            "series_meta": {
                "series_title": "Global Supply Shifts",
                "episode_number": 1,
                "total_episodes": 4,
                "episode_title": "Regional Corridors",
                "next_episode_title": "Cold Chain Economics",
            }
        })
        self.assertIsNotNone(sm)
        self.assertEqual(sm["unit_label"], "EPISODE")
        self.assertEqual(sm["slate_kind"], "episode")
        self.assertEqual(sm["course_title"], "Global Supply Shifts")
        self.assertEqual(sm["lesson_number"], 1)
        self.assertEqual(sm["total_lessons"], 4)
        self.assertEqual(determine_outro_mode(sm), "outro_next")

        intro_texts, intro_sz = _capture_drawn_texts({**sm, "slate_mode": "intro"})
        self.assertEqual(intro_sz, (1920, 1080))
        self.assertIn("EPISODE 1 OF 4", intro_texts)
        self.assertIn("Global Supply Shifts", intro_texts)

        outro_texts, outro_sz = _capture_drawn_texts({**sm, "slate_mode": "outro_next"})
        self.assertEqual(outro_sz, (1920, 1080))
        self.assertIn("UP NEXT · EPISODE 2 OF 4", outro_texts)
        self.assertIn("Cold Chain Economics", outro_texts)

        # Final episode (4 of 4) renders SERIES COMPLETE + All Episodes Complete
        sm_final = parse_course_meta({
            "series_title": "महत्त्वाची मालिका",
            "part_number": 4,
            "total_parts": 4,
            "title": "शेवटचा भाग",
            "enable_series_slates": True,
        })
        self.assertIsNotNone(sm_final)
        self.assertEqual(sm_final["unit_label"], "EPISODE")
        self.assertEqual(determine_outro_mode(sm_final), "outro_complete")

        fin_intro, fin_sz = _capture_drawn_texts({**sm_final, "slate_mode": "intro"})
        self.assertEqual(fin_sz, (1920, 1080))
        self.assertIn("EPISODE 4 OF 4", fin_intro)
        self.assertIn("महत्त्वाची मालिका", fin_intro)

        fin_outro, fin_osz = _capture_drawn_texts({**sm_final, "slate_mode": "outro_complete"})
        self.assertEqual(fin_osz, (1920, 1080))
        self.assertIn("SERIES COMPLETE", fin_outro)
        self.assertIn("All Episodes Complete", fin_outro)


if __name__ == "__main__":
    unittest.main()
