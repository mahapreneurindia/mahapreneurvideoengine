"""Offline unit tests for Phase-2A locked HTML/GSAP motion templates and 10 style presets."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from engine.gsap_template_renderer import (
    ALLOWED_MOTIF_KEYS,
    ALLOWED_STYLE_PRESETS,
    ALLOWED_TEMPLATES,
    COMPATIBLE_TEMPLATE_VERSIONS,
    EXPLAINER_TEMPLATES,
    EXPLAINER_V2_TEMPLATES,
    STYLE_PRESETS,
    TEMPLATE_VERSION,
    apply_render_budget_guard,
    get_preset_crf_override,
    get_template_cache_fields,
    hydrate_template_html,
    is_allowed_photo_uri,
    render_gsap_template_with_fallback,
    resolve_scene_motion_template,
    serialize_props_safe,
    validate_template_props,
)
from engine.scene_cache import compute_visual_hash
from engine.version import CAPABILITIES

EXPECTED_PRESETS = (
    "editorial_light",
    "poster_color_block",
    "cinematic_dark",
    "paper_print",
    "retro_analog",
    "brutalist_mono",
    "pastel_playful",
    "luxury_dark",
    "flat_pop_photos",
    "grainy_gradient",
)

EXPECTED_CATEGORIES = {"editorial_print", "bold_reels", "dark_premium", "clean_saas"}


class TestGsapTemplates(unittest.TestCase):
    def test_capability_registered(self) -> None:
        self.assertIn("motion_graphics_v1", CAPABILITIES)
        self.assertIn("motion_explainers_v1", CAPABILITIES)
        self.assertIn("motion_explainers_v2", CAPABILITIES)
        for ver in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
            self.assertIn(ver, COMPATIBLE_TEMPLATE_VERSIONS)
        self.assertEqual(TEMPLATE_VERSION, "1.3.0")
        self.assertEqual(len(ALLOWED_TEMPLATES), 7)
        self.assertIn("visual_journalism", EXPLAINER_TEMPLATES)
        self.assertIn("white_catalog", EXPLAINER_TEMPLATES)
        self.assertIn("cartoon_collage", EXPLAINER_V2_TEMPLATES)
        self.assertIn("vintage_sketch", EXPLAINER_V2_TEMPLATES)

    def test_explainer_v2_motif_and_routing(self) -> None:
        for mk in ALLOWED_MOTIF_KEYS:
            v = validate_template_props("cartoon_collage", {"motif_key": mk})
            self.assertEqual(v["motif_key"], mk)
        bad_motif = validate_template_props("vintage_sketch", {"motif_key": "evil_svg"})
        self.assertEqual(bad_motif["motif_key"], "auto")

        mt = {"template_id": "cartoon_collage", "style_preset": "grainy_gradient", "duration_sec": 12.0}
        tid_s1_snap, _, reason_snap = resolve_scene_motion_template(
            shot_or_scene={"title": "Portal"},
            scene_index=0,
            has_website_snapshot=True,
            motion_template=mt,
            aspect_ratio="9:16",
        )
        self.assertIsNone(tid_s1_snap)
        self.assertEqual(reason_snap, "scene1_has_website_snapshot")

        tid_s2, meta_s2, reason_s2 = resolve_scene_motion_template(
            shot_or_scene={"title": "Explainer"},
            scene_index=1,
            has_website_snapshot=False,
            motion_template=mt,
            aspect_ratio="16:9",
        )
        self.assertEqual(tid_s2, "cartoon_collage")
        self.assertEqual(meta_s2["style_preset"], "cinematic_dark")
        self.assertEqual(reason_s2, "top_level_cartoon_collage")

        tid_off, _, reason_off = resolve_scene_motion_template(
            shot_or_scene={"template_id": "vintage_sketch"},
            scene_index=0,
            capabilities=["motion_graphics_v1", "motion_explainers_v1"],
        )
        self.assertIsNone(tid_off)
        self.assertEqual(reason_off, "explainer_v2_capability_disabled")

    def test_explainer_props_and_routing(self) -> None:
        vj = validate_template_props(
            "visual_journalism",
            {
                "style_preset": "paper_print",
                "date_label": "DEC 2026",
                "headline": "Policy Summary",
                "highlight_quote": "Key finding quote",
                "bullets": ["b1", "b2", "b3", "b4_dropped"],
                "snapshot_data_uri": "data:image/png;base64,iVBORw0KGgo=",
            },
        )
        self.assertEqual(len(vj["bullets"]), 3)
        self.assertTrue(vj["snapshot_data_uri"].startswith("data:image/png;base64,"))
        with self.assertRaises(ValueError):
            validate_template_props(
                "visual_journalism",
                {"snapshot_data_uri": "data:image/svg+xml;base64,PHN2Zz4="},
            )

        wc = validate_template_props(
            "white_catalog",
            {
                "style_preset": "editorial_light",
                "subtitle": "Clean overview",
                "items": [
                    {"label": f"Item {i}", "detail": "Detail", "tag": "Tag"}
                    for i in range(6)
                ],
            },
        )
        self.assertEqual(len(wc["items"]), 4)

        # Top-level explainer routing preserves Scene 1 live website snapshot
        mt = {"template_id": "visual_journalism", "style_preset": "grainy_gradient", "duration_sec": 12.0}
        tid_s1_snap, _, reason_snap = resolve_scene_motion_template(
            shot_or_scene={"title": "Portal"},
            scene_index=0,
            has_website_snapshot=True,
            motion_template=mt,
            aspect_ratio="16:9",
        )
        self.assertIsNone(tid_s1_snap)
        self.assertEqual(reason_snap, "scene1_has_website_snapshot")

        tid_s2, meta_s2, reason_s2 = resolve_scene_motion_template(
            shot_or_scene={"title": "Explainer"},
            scene_index=1,
            has_website_snapshot=False,
            motion_template=mt,
            aspect_ratio="16:9",
        )
        self.assertEqual(tid_s2, "visual_journalism")
        self.assertEqual(meta_s2["style_preset"], "cinematic_dark")  # budget guard downgraded 12s grainy_gradient
        self.assertEqual(reason_s2, "top_level_visual_journalism")

        # Capability gate blocks explainer when motion_explainers_v1 absent
        tid_off, _, reason_off = resolve_scene_motion_template(
            shot_or_scene={"template_id": "white_catalog"},
            scene_index=0,
            capabilities=["motion_graphics_v1"],
        )
        self.assertIsNone(tid_off)
        self.assertEqual(reason_off, "explainer_capability_disabled")

    def test_style_presets_json_registry(self) -> None:
        raw = json.loads((_REPO_ROOT / "motion_engine" / "style_presets.json").read_text(encoding="utf-8"))
        self.assertEqual(len(raw), 10)
        self.assertEqual(ALLOWED_STYLE_PRESETS, EXPECTED_PRESETS)
        self.assertEqual(len(STYLE_PRESETS), 10)
        for entry in STYLE_PRESETS:
            self.assertIn(entry["category"], EXPECTED_CATEGORIES)
            self.assertIn(entry["theme_mode"], {"light", "dark"})
            self.assertIs(entry["devanagari_safe_tracking"], True)
            for field in ("id", "label", "tagline", "recommended_for", "bg", "surface", "ink", "muted", "ease", "motion_profile"):
                self.assertTrue(str(entry.get(field) or "").strip(), f"Missing {field} in {entry.get('id')}")

    def test_crf_overrides(self) -> None:
        self.assertEqual(get_preset_crf_override("grainy_gradient"), 18)
        self.assertEqual(get_preset_crf_override("retro_analog"), 19)
        self.assertEqual(get_preset_crf_override("editorial_light"), 22)
        self.assertEqual(get_preset_crf_override("brutalist_mono"), 22)

    def test_render_budget_guard_rules(self) -> None:
        self.assertEqual(apply_render_budget_guard("grainy_gradient", 5.0), ("grainy_gradient", None))
        self.assertEqual(get_preset_crf_override("grainy_gradient"), 18)

        eff_g, reason_g = apply_render_budget_guard("grainy_gradient", 12.0)
        self.assertEqual((eff_g, reason_g), ("cinematic_dark", "duration_exceeds_8s_budget"))
        self.assertEqual(get_preset_crf_override(eff_g), 22)

        self.assertEqual(
            apply_render_budget_guard("retro_analog", 16.0),
            ("cinematic_dark", "duration_exceeds_15s_budget"),
        )
        self.assertEqual(
            apply_render_budget_guard("paper_print", 20.0),
            ("editorial_light", "duration_exceeds_15s_budget"),
        )
        for pid in (
            "editorial_light",
            "poster_color_block",
            "cinematic_dark",
            "brutalist_mono",
            "pastel_playful",
            "luxury_dark",
            "flat_pop_photos",
        ):
            self.assertEqual(apply_render_budget_guard(pid, 60.0), (pid, None))

        # Cache key reflects budget-guard downgraded preset when duration exceeds cap
        self.assertEqual(
            get_template_cache_fields(
                {"template_id": "kinetic_hook_9x16", "style_preset": "grainy_gradient", "duration_sec": 12.0}
            ),
            ("kinetic_hook_9x16", TEMPLATE_VERSION, "cinematic_dark"),
        )

    def test_templates_support_all_presets_zero_cdn_and_devanagari_rule(self) -> None:
        tpl_dir = _REPO_ROOT / "motion_engine" / "templates"
        for tid in ALLOWED_TEMPLATES:
            html = (tpl_dir / f"{tid}.html").read_text(encoding="utf-8")
            html_no_ns = html.replace("http://www.w3.org/2000/svg", "")
            self.assertIsNone(re.search(r"https?://[a-zA-Z0-9]", html_no_ns))
            self.assertNotIn("fonts.googleapis.com", html)
            self.assertNotIn("innerHTML", html)
            self.assertNotIn("Math.random", html)
            self.assertNotIn("Date.now", html)
            self.assertNotIn("transition:", html)
            self.assertIn("window.__setTime", html)
            self.assertIn("window.__READY", html)
            self.assertIn("document.fonts.ready", html)
            self.assertIn("gsap.timeline({ paused: true })", html)
            self.assertIn("letter-spacing: 0 !important", html)
            self.assertIn('[data-lang="hi"]', html)
            self.assertIn('[data-lang="mr"]', html)
            self.assertNotIn("<feTurbulence", html)
            self.assertIn("0x5F3759DF", html)
            for pid in EXPECTED_PRESETS:
                self.assertIn(pid, html)

    def test_photo_data_uri_sanitization(self) -> None:
        self.assertTrue(is_allowed_photo_uri("data:image/png;base64,iVBORw0KGgo="))
        self.assertTrue(is_allowed_photo_uri("data:image/jpeg;base64,/9j/4AAQ"))
        self.assertTrue(is_allowed_photo_uri("data:image/webp;base64,UklGR"))
        self.assertTrue(is_allowed_photo_uri("https://example.com/photo.jpg"))
        self.assertFalse(is_allowed_photo_uri("data:image/svg+xml;base64,PHN2Zz4="))
        self.assertFalse(is_allowed_photo_uri("javascript:alert(1)"))
        self.assertFalse(is_allowed_photo_uri("file:///etc/passwd"))

        with self.assertRaises(ValueError):
            validate_template_props(
                "kinetic_hook_9x16",
                {"style_preset": "flat_pop_photos", "photo_data_uri": "data:image/svg+xml;base64,PHN2Zz4="},
            )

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
