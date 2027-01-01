"""Offline unit & smoke tests for course_engine slide/diagram rendering and TTS hygiene."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import skia

from course_engine.diagram_renderer import (
    DIAGRAM_MOTIFS,
    draw_diagram_stage,
    extract_numeric_bar_points,
    is_numeric_kpi,
    select_diagram_motif,
    trim_clean_phrase,
    wrap_label_lines,
)
from course_engine.slide_renderer import (
    HEIGHT,
    WIDTH,
    clean_student_slide_heading,
    paginate_beat_bullets,
    render_lesson_video,
    split_sentences_safe,
)
from course_engine.tts_engine import (
    _synthesize_sarvam,
    create_silence_wav,
    normalize_pause_punctuation,
)


class TestCourseSlideRenderer(unittest.TestCase):
    def test_split_sentences_safe_protects_decimals_and_abbrevs(self) -> None:
        text = "Keep adjusting pH to 4.6 or less. Store cool, e.g. below 4.0 C. Check with Dr. Rao."
        parts = split_sentences_safe(text)
        self.assertEqual(len(parts), 3)
        self.assertIn("4.6", parts[0])
        self.assertNotIn("6 or less", parts)
        self.assertTrue(parts[1].startswith("Store cool"))
        self.assertIn("Dr. Rao", parts[2])

    def test_paginate_beat_bullets_preserves_all_items(self) -> None:
        items = [f"Point {i}" for i in range(1, 7)]
        pages = paginate_beat_bullets(items, max_per_page=4)
        self.assertGreaterEqual(len(pages), 2)
        flat = [item for page in pages for item in page]
        self.assertEqual(flat, items)
        for page in pages:
            self.assertLessEqual(len(page), 4)

    def test_clean_student_slide_heading_strips_internal_labels(self) -> None:
        self.assertEqual(
            clean_student_slide_heading("Beat 1 — Why It Matters: Cold Chain Control"),
            "Cold Chain Control",
        )
        self.assertEqual(
            clean_student_slide_heading("Beat 3 — Practical Case Example: Audit Findings"),
            "Audit Findings",
        )
        self.assertEqual(
            clean_student_slide_heading("Beat 5 — 1-Sentence Key Takeaway: Verify Every Batch"),
            "Verify Every Batch",
        )

    def test_select_diagram_motif_deterministic_and_numeric_guard(self) -> None:
        self.assertFalse(is_numeric_kpi("TQM"))
        self.assertFalse(is_numeric_kpi("ROI"))
        self.assertTrue(is_numeric_kpi("4.6"))
        self.assertTrue(is_numeric_kpi("95%"))

        m1 = select_diagram_motif("Process Improvement Overview", ["Adopt TQM standards"], visual_seed=42)
        m2 = select_diagram_motif("Process Improvement Overview", ["Adopt TQM standards"], visual_seed=42)
        self.assertEqual(m1, m2)
        self.assertIn(m1, DIAGRAM_MOTIFS)
        self.assertNotEqual(m1, "radial_gauge")

        m_next = select_diagram_motif("Process Improvement Overview", ["Adopt TQM standards"], visual_seed=42, prev_motif=m1)
        self.assertNotEqual(m_next, m1)

        m_pct = select_diagram_motif("Compliance Target 95%", ["Achieve 95% pass rate"], visual_seed=7)
        self.assertEqual(m_pct, "radial_gauge")

        m_time = select_diagram_motif("Batch Hold 30 min", ["Wait 30 min before inspection"], visual_seed=7)
        self.assertEqual(m_time, "timeline_clock")

    def test_diagram_stage_animates_across_progress_t(self) -> None:
        font = skia.Font(skia.Typeface.MakeDefault(), 24)

        def measure_text(s: str, size: float) -> float:
            font.setSize(size)
            return float(font.measureText(s))

        def draw_text(canvas: skia.Canvas, s: str, x: float, y: float, size: float, paint: skia.Paint) -> None:
            font.setSize(size)
            canvas.drawString(s, x, y, font, paint)

        def fit_lines(s: str, max_fs: float, min_fs: float, max_w: float, max_lines: int) -> tuple[float, list[str]]:
            return (min_fs, [s][:max_lines])

        stage_rect = skia.Rect.MakeLTRB(1168, 220, 1828, 920)
        for motif in ("radial_gauge", "cycle_loop"):
            frames = []
            for t_sec in (0.5, 2.5, 5.0):
                surf = skia.Surface(WIDTH, HEIGHT)
                canvas = surf.getCanvas()
                canvas.clear(skia.ColorSetRGB(10, 16, 28))
                draw_diagram_stage(
                    canvas,
                    stage_rect,
                    motif,
                    "95% Efficiency Target" if motif == "radial_gauge" else "Continuous Review Cycle",
                    ["Plan", "Execute", "Verify", "Improve"],
                    progress_t=t_sec / 6.0,
                    measure_text=measure_text,
                    draw_text=draw_text,
                    fit_lines=fit_lines,
                )
                arr = surf.makeImageSnapshot().toarray()
                crop = arr[220:920, 1168:1828, :]
                frames.append(crop.copy())

            diff_1 = int(np.count_nonzero(np.abs(frames[1].astype(np.int16) - frames[0].astype(np.int16))))
            diff_2 = int(np.count_nonzero(np.abs(frames[2].astype(np.int16) - frames[1].astype(np.int16))))
            self.assertGreater(diff_1, 0, f"{motif}: expected pixel delta between t=0.5s and t=2.5s")
            self.assertGreater(diff_2, 0, f"{motif}: expected pixel delta between t=2.5s and t=5.0s")

    def test_normalize_pause_punctuation_and_sarvam_sanitized_reasons(self) -> None:
        self.assertEqual(normalize_pause_punctuation("A — B -- C"), "A, B, C")

        with tempfile.TemporaryDirectory() as td:
            out_wav = os.path.join(td, "test.wav")
            ok, reason = _synthesize_sarvam("Hello world.", out_wav, "en-IN", None, api_key="")
            self.assertFalse(ok)
            self.assertEqual(reason, "missing_key")

            secret_key = "sk-super-secret-do-not-leak"
            for code, expected in ((401, "http_401"), (402, "http_402")):
                mock_resp = MagicMock()
                mock_resp.status_code = code
                mock_resp.text = f"error body with {secret_key}"
                with patch("course_engine.tts_engine.is_sarvam_quota_exhausted", return_value=False), \
                     patch("course_engine.tts_engine.mark_sarvam_quota_exhausted"), \
                     patch("course_engine.tts_engine.requests.post", return_value=mock_resp):
                    ok, reason = _synthesize_sarvam("Hello world.", out_wav, "en-IN", None, api_key=secret_key)
                self.assertFalse(ok)
                self.assertEqual(reason, expected)
                self.assertNotIn(secret_key, reason)

    def test_smoke_render_3s_1080p_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_path = create_silence_wav(os.path.join(td, "silent.wav"), seconds=3.0)
            out_mp4 = os.path.join(td, "smoke.mp4")
            timeline = [
                {
                    "index": 0,
                    "graphic_type": "checklist",
                    "title": "Beat 1 — Why It Matters: Quality Targets",
                    "narration": "Keep adjusting pH to 4.6 or less. Track 95% compliance every cycle.",
                    "start_sec": 0.0,
                    "end_sec": 3.0,
                }
            ]
            t0 = time.perf_counter()
            render_lesson_video(
                lesson_meta={
                    "course_title": "Operations Basics",
                    "lesson_title": "Quality Targets",
                    "module_number": 1,
                    "lesson_number": 1,
                    "brand_name": "Acme Learning",
                    "primary_color": "#0F766E",
                    "accent_color": "#F59E0B",
                    "visual_seed": 12345,
                },
                timeline=timeline,
                audio_path=wav_path,
                total_duration=3.0,
                output_path=out_mp4,
            )
            elapsed = time.perf_counter() - t0
            print(f"[SmokeRender] 3.0s 1080p rendered in {elapsed:.2f}s -> {os.path.getsize(out_mp4)} bytes")

            self.assertTrue(os.path.isfile(out_mp4))
            probe = subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_name,pix_fmt,sample_aspect_ratio,width,height",
                    "-of",
                    "default=noprint_wrappers=1",
                    out_mp4,
                ],
                text=True,
            )
            info = dict(line.split("=", 1) for line in probe.strip().splitlines() if "=" in line)
            self.assertEqual(info.get("codec_name"), "h264")
            self.assertEqual(info.get("pix_fmt"), "yuv420p")
            self.assertEqual(info.get("sample_aspect_ratio"), "1:1")
            self.assertEqual(info.get("width"), "1920")
            self.assertEqual(info.get("height"), "1080")

    def test_intro_and_outro_bookend_slates_1080p(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_path = create_silence_wav(os.path.join(td, "body.wav"), seconds=1.0)
            out_mp4 = os.path.join(td, "bookends.mp4")
            timeline = [
                {
                    "index": 0,
                    "graphic_type": "checklist",
                    "title": "Core Concept",
                    "narration": "Keep metrics verifiable.",
                    "start_sec": 0.0,
                    "end_sec": 1.0,
                }
            ]
            render_lesson_video(
                lesson_meta={
                    "course_title": "Systems 101",
                    "lesson_title": "Core Metrics",
                    "module_number": 1,
                    "lesson_number": 1,
                    "lesson_index": 1,
                    "total_lessons": 4,
                    "include_intro": True,
                    "include_outro": True,
                    "next_lesson_title": "Applied Review",
                    "outro_cta": "Continue to the next lesson.",
                    "brand_name": "Acme Learning",
                    "primary_color": "#0F766E",
                    "accent_color": "#F59E0B",
                },
                timeline=timeline,
                audio_path=wav_path,
                total_duration=1.0,
                output_path=out_mp4,
            )
            probe = subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration:stream=codec_name,sample_aspect_ratio,sample_rate",
                    "-of",
                    "default=noprint_wrappers=1",
                    out_mp4,
                ],
                text=True,
            )
            self.assertIn("sample_aspect_ratio=1:1", probe)
            self.assertIn("sample_rate=48000", probe)
            dur_line = [ln for ln in probe.splitlines() if ln.startswith("duration=")][0]
            self.assertGreaterEqual(float(dur_line.split("=", 1)[1]), 5.8)

    def test_qualitative_motif_gating_no_fake_p4_and_clean_label_wrapping(self) -> None:
        qual_bullets = [
            "Looks fine is not verified",
            "Texture felt slightly unusual",
            "Trap: sanitary and clear appearance",
        ]
        for seed in range(50):
            m = select_diagram_motif("Three Hidden Factors", qual_bullets, visual_seed=seed)
            self.assertNotIn(m, ("bar_analytics", "radial_gauge", "timeline_clock"))
            self.assertIn(m, ("step_pathway", "comparison_split", "cycle_loop", "checklist_board"))

        # Numbered qualitative bullets ('1.', '2.') must NOT trigger fake bar charts
        num_qual = ["1. Visual appearance", "2. Surface texture", "3. Odor check"]
        self.assertEqual(extract_numeric_bar_points(num_qual), [])
        self.assertNotEqual(select_diagram_motif("Inspection Steps", num_qual, visual_seed=9), "bar_analytics")

        # 3-point real numeric beat extracts exactly 3 bars (zero P4 padding)
        real_3 = ["Batch A: 42%", "Batch B: 68%", "Batch C: 85%"]
        pts = extract_numeric_bar_points(real_3)
        self.assertEqual(len(pts), 3)
        self.assertEqual([d for _, d, _ in pts], ["42%", "68%", "85%"])

        # Render both 3-bar numeric and qualitative beats without exceptions or 'P4'
        font = skia.Font(skia.Typeface.MakeDefault(), 20)
        drawn_strings: list[str] = []

        def measure_text(s: str, size: float) -> float:
            font.setSize(size)
            return float(font.measureText(s))

        def draw_text(canvas: skia.Canvas, s: str, x: float, y: float, size: float, paint: skia.Paint) -> None:
            drawn_strings.append(s)
            font.setSize(size)
            canvas.drawString(s, x, y, font, paint)

        def fit_lines(s: str, max_fs: float, min_fs: float, max_w: float, max_lines: int) -> tuple[float, list[str]]:
            words = s.split()
            if not words:
                return (min_fs, [])
            font.setSize(min_fs)
            if font.measureText(s) <= max_w or max_lines == 1:
                return (min_fs, [s])
            mid = max(1, len(words) // 2)
            return (min_fs, [" ".join(words[:mid]), " ".join(words[mid:])])

        surf = skia.Surface(WIDTH, HEIGHT)
        rect = skia.Rect.MakeLTRB(1168, 220, 1828, 920)
        draw_diagram_stage(
            surf.getCanvas(),
            rect,
            "bar_analytics",
            "Score Comparison",
            real_3,
            0.8,
            measure_text=measure_text,
            draw_text=draw_text,
            fit_lines=fit_lines,
        )
        self.assertNotIn("P4", drawn_strings)
        self.assertIn("42%", drawn_strings)
        self.assertIn("68%", drawn_strings)
        self.assertIn("85%", drawn_strings)

        # Clean phrase trimming & wrapping never ends on dangling connectors
        trimmed = trim_clean_phrase("One Batch, Two Different Verdicts and More", max_words=6)
        self.assertFalse(trimmed.lower().endswith((" and", " two", " not", " of", " is")))
        _, lines = wrap_label_lines("Add test, limit and frequency across batches", fit_lines, 22.0, 16.0, 320.0, max_lines=2, max_words=7)
        self.assertTrue(lines)
        self.assertFalse(lines[-1].lower().endswith((" and", " or", " of", " the", " to", " for", " is", " not")))

    def test_course_slate_pill_width_fits_double_digit_up_next(self) -> None:
        from PIL import Image, ImageDraw
        from engine.course_slates import _load_devanagari_font, _render_slate_pillow_fallback

        pill_txt = "UP NEXT · LESSON 13 OF 20"
        with tempfile.TemporaryDirectory() as td:
            out_mp4 = os.path.join(td, "slate.mp4")
            captured_png: dict[str, tuple[int, int, int, int]] = {}
            orig_save = Image.Image.save

            def _spy_save(self_im, fp, *args, **kwargs):
                if isinstance(fp, str) and fp.endswith(".png"):
                    # Verify pill width using exact Pillow font measurement
                    probe_draw = ImageDraw.Draw(self_im)
                    pf = _load_devanagari_font(24)
                    tb = probe_draw.textbbox((0, 0), pill_txt, font=pf)
                    captured_png["text_w"] = (tb[2] - tb[0], 0, 0, 0)
                    # Measure accent-colored pixels across pill row (pad_y + 127)
                    w, h = self_im.size
                    row_y = 60 + 127
                    xs = [x for x in range(w) if self_im.getpixel((x, row_y))[0] > 200 and self_im.getpixel((x, row_y))[2] < 80]
                    if xs:
                        captured_png["pill_span"] = (min(xs), max(xs), max(xs) - min(xs) + 1, 0)
                return orig_save(self_im, fp, *args, **kwargs)

            with patch.object(Image.Image, "save", _spy_save), \
                 patch("engine.course_slates.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0)
                _render_slate_pillow_fallback(
                    {
                        "mode": "outro_next",
                        "course_title": "Systems Foundations",
                        "lesson_number": 12,
                        "total_lessons": 20,
                        "next_lesson_title": "Verification Controls",
                        "accent_color": "#F59E0B",
                        "primary_color": "#0F766E",
                    },
                    1920,
                    1080,
                    2.5,
                    out_mp4,
                    td,
                )
            self.assertIn("text_w", captured_png)
            self.assertIn("pill_span", captured_png)
            text_w = captured_png["text_w"][0]
            pill_w = captured_png["pill_span"][2]
            self.assertGreaterEqual(pill_w, text_w + 48)


if __name__ == "__main__":
    unittest.main()
