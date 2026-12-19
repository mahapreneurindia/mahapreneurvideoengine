"""Real-import offline unit tests for engine.compositor outro text resolution."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import engine.compositor as compositor


class TestCompositorOutro(unittest.TestCase):
    def test_module_binds_re(self) -> None:
        self.assertTrue(hasattr(compositor, "re"))

    def test_injects_brand_name_into_generic_follow_for_cta(self) -> None:
        text, bname = compositor.resolve_outro_text(
            {"brand_name": "Demo Studio", "outro_cta": "Follow for verified updates."},
            language="en-IN",
        )
        self.assertEqual(bname, "Demo Studio")
        self.assertEqual(text, "Follow Demo Studio for verified updates.")

    def test_handles_leading_whitespace_and_case(self) -> None:
        text, _ = compositor.resolve_outro_text(
            {"brand_name": "Acme News", "outro_cta": "  follow   for weekly briefings."},
            language="en",
        )
        self.assertEqual(text, "Follow Acme News for weekly briefings.")

    def test_keeps_already_branded_text_unchanged(self) -> None:
        text, bname = compositor.resolve_outro_text(
            {"brand_name": "Demo Studio", "outro_cta": "Follow Demo Studio for daily updates."},
            language="en",
        )
        self.assertEqual(bname, "Demo Studio")
        self.assertEqual(text, "Follow Demo Studio for daily updates.")

    def test_handles_unset_brand_name(self) -> None:
        text, bname = compositor.resolve_outro_text(
            {"outro_cta": "Follow for verified updates."},
            language="en",
        )
        self.assertEqual(bname, "")
        self.assertEqual(text, "Follow for verified updates.")

    def test_outro_only_mode_uses_narration_and_brand_injection(self) -> None:
        text, bname = compositor.resolve_outro_text(
            {"brand_name": "Demo Studio"},
            language="en-IN",
            outro_narration="Follow for verified updates.",
            prefer_cta=False,
        )
        self.assertEqual(bname, "Demo Studio")
        self.assertEqual(text, "Follow Demo Studio for verified updates.")


if __name__ == "__main__":
    unittest.main()
