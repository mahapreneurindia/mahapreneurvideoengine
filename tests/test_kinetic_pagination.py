"""Offline Playwright + ffprobe regression tests for kinetic_hook_9x16 caption pagination."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.gsap_template_renderer import (
    hydrate_template_html,
    launch_chromium_browser,
    render_gsap_segment_mp4,
    validate_template_props,
)

TWENTY_WORDS_EN = [
    "The", "Department", "of", "Animal", "Husbandry",
    "has", "released", "critical", "new", "protocols",
    "for", "regional", "dairy", "production", "and",
    "modern", "artificial", "insemination", "field", "procedures.",
]

SEVENTEEN_WORDS_MR = [
    "पशुसंवर्धन", "विभागाने", "ग्रामीण", "शेतकऱ्यांसाठी", "नवीन",
    "प्रशिक्षण", "आणि", "तांत्रिक", "मार्गदर्शन", "सूचना",
    "अधिकृत", "संकेतस्थळावर", "प्रसिद्ध", "केल्या", "असून",
    "लवकर", "तपासा.",
]


def _build_word_cues(words: list[str], dur: float) -> list[dict]:
    step = dur / len(words)
    return [
        {
            "words": [
                {"text": w, "start": round(i * step, 3), "end": round((i + 1) * step, 3)}
                for i, w in enumerate(words)
            ]
        }
    ]


class TestKineticPagination(unittest.TestCase):
    def test_twenty_word_english_hook_paginates_without_truncation(self) -> None:
        from playwright.sync_api import sync_playwright

        dur = 4.0
        props = validate_template_props(
            "kinetic_hook_9x16",
            {
                "style_preset": "editorial_light",
                "language": "en",
                "duration_sec": dur,
                "brand_name": "Your Brand",
                "kicker": "FIELD UPDATE",
                "headline": " ".join(TWENTY_WORDS_EN),
                "phrases": _build_word_cues(TWENTY_WORDS_EN, dur),
            },
        )
        html = hydrate_template_html("kinetic_hook_9x16", props)
        fd, fp = tempfile.mkstemp(prefix="kinetic_20w_", suffix=".html")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(html)
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    page = browser.new_page(viewport={"width": 1080, "height": 1920})
                    ext_reqs: list[str] = []
                    page.on("request", lambda r: ext_reqs.append(str(r.url)) if str(r.url).startswith(("http://", "https://")) else None)
                    page.goto(Path(fp).as_uri(), wait_until="load", timeout=15000)
                    page.wait_for_function("window.__READY === true", timeout=15000)
                    self.assertEqual(ext_reqs, [])

                    # Frame 0: Page 1 visible with opacity >= 0.85
                    page.evaluate("window.__setTime(0.0)")
                    op0 = float(page.evaluate("parseFloat(getComputedStyle(document.querySelector('#headline-card')).opacity)"))
                    self.assertGreaterEqual(op0, 0.85)
                    p_count = int(page.evaluate("document.querySelectorAll('.karaoke-page').length"))
                    self.assertEqual(p_count, 2)
                    p0_active = page.evaluate("document.querySelector('.karaoke-page.is-current').getAttribute('data-page-index')")
                    self.assertEqual(p0_active, "0")

                    # Near end: Page 2 active and 20th word actively highlighted
                    page.evaluate(f"window.__setTime({dur - 0.15:.3f})")
                    p_end_active = page.evaluate("document.querySelector('.karaoke-page.is-current').getAttribute('data-page-index')")
                    self.assertEqual(p_end_active, "1")
                    active_word = str(page.evaluate("document.querySelector('.karaoke-word.is-active').textContent"))
                    self.assertEqual(active_word, TWENTY_WORDS_EN[-1])
                finally:
                    browser.close()
        finally:
            if os.path.isfile(fp):
                os.unlink(fp)

    def test_marathi_seventeen_word_hook_balanced_and_zero_tracking(self) -> None:
        from playwright.sync_api import sync_playwright

        dur = 5.0
        xss = "</script><img src=x onerror=alert(1)>"
        props = validate_template_props(
            "kinetic_hook_9x16",
            {
                "style_preset": "luxury_dark",
                "language": "mr",
                "duration_sec": dur,
                "brand_name": "आपला ब्रँड",
                "kicker": "मुख्य अपडेट",
                "headline": f"{' '.join(SEVENTEEN_WORDS_MR)} {xss}",
                "phrases": _build_word_cues(SEVENTEEN_WORDS_MR, dur),
            },
        )
        html = hydrate_template_html("kinetic_hook_9x16", props)
        fd, fp = tempfile.mkstemp(prefix="kinetic_mr_", suffix=".html")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(html)
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    page = browser.new_page(viewport={"width": 1080, "height": 1920})
                    dialogs: list[str] = []
                    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
                    page.goto(Path(fp).as_uri(), wait_until="load", timeout=15000)
                    page.wait_for_function("window.__READY === true", timeout=15000)

                    # 17 words split evenly as [9, 8] (no orphan)
                    sizes = page.evaluate(
                        "Array.from(document.querySelectorAll('.karaoke-page')).map(p => p.querySelectorAll('.karaoke-word').length)"
                    )
                    self.assertEqual(sizes, [9, 8])

                    ls_head = str(page.evaluate("getComputedStyle(document.getElementById('headline-text')).letterSpacing"))
                    ls_word = str(page.evaluate("getComputedStyle(document.querySelector('.karaoke-word')).letterSpacing"))
                    self.assertIn(ls_head, ("0px", "normal"))
                    self.assertIn(ls_word, ("0px", "normal"))

                    imgs = int(page.evaluate("document.querySelectorAll('#headline-text img').length"))
                    self.assertEqual(dialogs, [])
                    self.assertEqual(imgs, 0)
                    self.assertIn(xss, str(page.evaluate("document.getElementById('headline-text').textContent")))
                finally:
                    browser.close()
        finally:
            if os.path.isfile(fp):
                os.unlink(fp)

    def test_smoke_render_20_word_kinetic_hook_mp4(self) -> None:
        fd, out_mp4 = tempfile.mkstemp(prefix="kinetic_20w_smoke_", suffix=".mp4")
        os.close(fd)
        try:
            render_gsap_segment_mp4(
                "kinetic_hook_9x16",
                {
                    "style_preset": "editorial_light",
                    "language": "en",
                    "duration_sec": 4.0,
                    "brand_name": "Your Brand",
                    "kicker": "FIELD UPDATE",
                    "headline": " ".join(TWENTY_WORDS_EN),
                    "phrases": _build_word_cues(TWENTY_WORDS_EN, 4.0),
                },
                out_mp4,
                width=1080,
                height=1920,
                fps=30,
            )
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
