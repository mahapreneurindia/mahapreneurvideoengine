"""Offline unit tests for Phase-1A locked HTML/GSAP motion templates."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.gsap_template_renderer import (
    ALLOWED_STYLE_PRESETS,
    ALLOWED_TEMPLATES,
    TEMPLATE_VERSION,
    get_template_cache_fields,
    hydrate_template_html,
    render_gsap_template_with_fallback,
    serialize_props_safe,
    validate_template_props,
)
from engine.scene_cache import compute_visual_hash
from engine.version import CAPABILITIES


class TestGsapTemplates(unittest.TestCase):
    def test_capability_registered(self) -> None:
        self.assertIn("motion_graphics_v1", CAPABILITIES)

    def test_templates_have_zero_cdn_or_banned_apis(self) -> None:
        tpl_dir = _REPO_ROOT / "motion_engine" / "templates"
        for tid in ALLOWED_TEMPLATES:
            html = (tpl_dir / f"{tid}.html").read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"https?://[a-zA-Z0-9]", html))
            self.assertNotIn("fonts.googleapis.com", html)
            self.assertNotIn("innerHTML", html)
            self.assertNotIn("Math.random", html)
            self.assertNotIn("Date.now", html)
            self.assertNotIn("transition:", html)
            self.assertIn("window.__setTime", html)
            self.assertIn("window.__READY", html)
            self.assertIn("document.fonts.ready", html)
            self.assertIn("gsap.timeline({ paused: true })", html)

    def test_validation_rejects_bad_inputs(self) -> None:
        with self.assertRaises(ValueError):
            validate_template_props("evil_template", {})
        with self.assertRaises(ValueError):
            validate_template_props("kinetic_hook_9x16", {"style_preset": "unknown"})
        with self.assertRaises(ValueError):
            validate_template_props("kinetic_hook_9x16", {"primary_color": "red"})
        with self.assertRaises(ValueError):
            validate_template_props("kinetic_hook_9x16", {"logo_data_uri": "javascript:alert(1)"})
        with self.assertRaises(ValueError):
            validate_template_props("kinetic_hook_9x16", {"logo_data_uri": "file:///etc/passwd"})

    def test_validation_clamps_and_escapes_xss(self) -> None:
        xss = "</script><img src=x onerror=alert(1)>"
        validated = validate_template_props(
            "kinetic_hook_9x16",
            {
                "style_preset": ALLOWED_STYLE_PRESETS[0],
                "headline": xss,
                "duration_sec": 999.0,
                "primary_color": "#0F766E",
                "logo_data_uri": "data:image/png;base64,iVBORw0KGgo=",
            },
        )
        self.assertEqual(validated["duration_sec"], 30.0)
        serialized = serialize_props_safe(validated)
        self.assertNotIn("</script>", serialized)
        self.assertIn("<\\/script>", serialized)

        html = hydrate_template_html("kinetic_hook_9x16", validated)
        self.assertNotIn("</script><img", html)
        self.assertIn("gsap.min.js", html)

    def test_cache_key_includes_template_fields(self) -> None:
        base_scene = {"title": "Hello", "narration": "World", "template_id": "kinetic_hook_9x16", "style_preset": "editorial_light"}
        alt_scene = {"title": "Hello", "narration": "World", "template_id": "kinetic_hook_9x16", "style_preset": "cinematic_dark"}
        ver_scene = {"title": "Hello", "narration": "World", "template_id": "citation_stat_card", "style_preset": "editorial_light"}

        self.assertEqual(
            get_template_cache_fields(base_scene),
            ("kinetic_hook_9x16", TEMPLATE_VERSION, "editorial_light"),
        )
        h1 = compute_visual_hash(base_scene, "editorial", {}, "9:16", "aud123")
        h2 = compute_visual_hash(alt_scene, "editorial", {}, "9:16", "aud123")
        h3 = compute_visual_hash(ver_scene, "editorial", {}, "9:16", "aud123")
        self.assertNotEqual(h1, h2)
        self.assertNotEqual(h1, h3)

    def test_fallback_logs_reason_and_returns_none(self) -> None:
        report: dict = {}
        res = render_gsap_template_with_fallback("nonexistent_tpl", {}, "out.mp4", render_report=report)
        self.assertIsNone(res)
        self.assertTrue(report.get("fallbacks_fired"))


if __name__ == "__main__":
    unittest.main()
