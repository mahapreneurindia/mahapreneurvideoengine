"""Offline regression tests for video_1.mp4 defects."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.compositor import resolve_outro_text
from engine.gsap_template_renderer import (
    hydrate_template_html,
    launch_chromium_browser,
    validate_template_props,
)
from engine.playwright_2d_renderer import _is_date_like_stat, _is_grounded_stat


class TestVideo1Defects(unittest.TestCase):
    def test_outro_text_branding_all_variants(self) -> None:
        # Standard snake_case brand_name
        t1, b1 = resolve_outro_text(
            {"brand_name": "Acme Updates"},
            language="en-IN",
            outro_narration="Follow for verified updates.",
        )
        self.assertEqual(b1, "Acme Updates")
        self.assertEqual(t1, "Follow Acme Updates for verified updates.")

        # camelCase brandName fallback
        t2, b2 = resolve_outro_text(
            {"brandName": "Acme Updates"},
            language="en-IN",
            outro_narration="Follow us for verified updates.",
        )
        self.assertEqual(b2, "Acme Updates")
        self.assertEqual(t2, "Follow Acme Updates for verified updates.")

    def test_date_in_donut_guard_blocks_compact_and_allows_real_stats(self) -> None:
        for bad in ("20DEC", "5JAN", "20 Dec", "05-JAN", "Dec 20", "DEC20", "20/12/2026", "2026", "07-10"):
            self.assertTrue(_is_date_like_stat(bad), f"Expected date-like: {bad!r}")
            self.assertFalse(_is_grounded_stat(bad, {"title": f"Notice {bad}"}), f"Should reject: {bad!r}")

        for good in ("35%", "₹1.2L", "48 hrs", "₹1,25,000"):
            self.assertFalse(_is_date_like_stat(good), f"Should NOT be date-like: {good!r}")
            self.assertTrue(_is_grounded_stat(good, {"title": f"Target {good}"}), f"Should allow: {good!r}")

    def test_brand_bumper_progress_bar_advances_deterministically(self) -> None:
        from playwright.sync_api import sync_playwright

        props = validate_template_props(
            "brand_bumper_3s",
            {
                "style_preset": "cinematic_dark",
                "duration_sec": 3.5,
                "brand_name": "Acme Updates",
                "outro_tagline": "Follow Acme Updates for verified updates.",
            },
        )
        html = hydrate_template_html("brand_bumper_3s", props)
        fd, fp = tempfile.mkstemp(prefix="bumper_bar_", suffix=".html")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(html)
            with sync_playwright() as pw:
                browser = launch_chromium_browser(pw)
                try:
                    page = browser.new_page(viewport={"width": 1080, "height": 1920})
                    page.goto(Path(fp).as_uri(), wait_until="load", timeout=15000)
                    page.wait_for_function("window.__READY === true", timeout=15000)
                    scales: list[float] = []
                    for t in (0.2, 1.75, 3.5):
                        page.evaluate(f"window.__setTime({t})")
                        tr = str(page.evaluate("getComputedStyle(document.getElementById('geo-stripe')).transform"))
                        # matrix(scaleX, 0, 0, 1, 0, 0)
                        if tr.startswith("matrix("):
                            sx = float(tr[7:].split(",")[0].strip())
                        else:
                            sx = 0.0
                        scales.append(sx)
                    self.assertLess(scales[0], 0.15)
                    self.assertGreater(scales[1], 0.45)
                    self.assertLess(scales[1], 0.55)
                    self.assertAlmostEqual(scales[2], 1.0, places=2)
                finally:
                    browser.close()
        finally:
            if os.path.isfile(fp):
                os.unlink(fp)


if __name__ == "__main__":
    unittest.main()
