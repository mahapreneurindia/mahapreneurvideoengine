"""Offline verification script for Course Lesson Intro Slate & Up Next Outro Bridge."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine.course_slates import (
    _load_devanagari_font,
    determine_outro_mode,
    parse_course_meta,
    render_lesson_slates,
    wrap_slate_text,
)
from engine.hyperframes_bridge import COMPOSITION_2D_REGISTRY
from engine.thumbnail_generator import build_cover_variables
from themes import THEMES


def main() -> None:
    # 1. parse_course_meta missing vs present
    assert parse_course_meta({}) is None
    assert parse_course_meta({"course_meta": {}}) is None

    mid_payload = {
        "metadata": {
            "course_meta": {
                "course_title": "सरकारी योजना व उद्योग मार्गदर्शन कोर्स",
                "lesson_number": 2,
                "total_lessons": 5,
                "lesson_title": "पायरी २: प्रकल्प अहवाल (DPR) आणि ३५% अनुदान गणना",
                "next_lesson_title": "पायरी ३: बँक कर्ज मंजुरी व कागदपत्रे",
                "include_intro_slate": True,
                "include_outro_bridge": True,
            }
        }
    }
    mid_meta = parse_course_meta(mid_payload)
    assert mid_meta is not None
    assert determine_outro_mode(mid_meta) == "outro_next"

    final_meta = {**mid_meta, "lesson_number": 5, "next_lesson_title": "Ignored"}
    assert determine_outro_mode(final_meta) == "outro_complete"

    # 2. Devanagari text wrapping
    font = _load_devanagari_font(46)
    lines = wrap_slate_text(mid_meta["lesson_title"], font, 800)
    assert 1 <= len(lines) <= 4

    # 3. Lesson badge in cover variables
    theme = THEMES["govt_scheme"]
    brand_kit = {"brand_name": "महाप्रेन्युअर", "primary_hex": "#0B1F3A", "accent_hex": "#F59E0B"}
    cov_vars = build_cover_variables(
        mid_meta["lesson_title"], "35% अनुदान", theme, brand_kit, "youtube_thumbnail", course_meta=mid_meta
    )
    assert cov_vars["lesson_badge"] == "LESSON 2/5"

    # 4. Registry check
    assert COMPOSITION_2D_REGISTRY["course_slate"].is_file()

    # 5. Offline 16:9 and 9:16 slate rendering
    with tempfile.TemporaryDirectory() as tmpdir:
        for label, (w, h) in [("16x9", (1920, 1080)), ("9x16", (1080, 1920))]:
            out_dir = os.path.join(tmpdir, label)
            res = render_lesson_slates(mid_meta, theme, brand_kit, w, h, out_dir)
            assert os.path.isfile(res["intro_mp4"]) and os.path.getsize(res["intro_mp4"]) > 1024
            assert os.path.isfile(res["outro_mp4"]) and os.path.getsize(res["outro_mp4"]) > 1024

    print("verify_course_slates PASSED: course_meta parsing, outro modes, Devanagari wrap, and 16:9 + 9:16 slate MP4s verified.")


if __name__ == "__main__":
    main()
