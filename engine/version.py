"""Canonical engine version and capability manifest."""

from __future__ import annotations

import os
from typing import Any

ENGINE_VERSION = "2026.12.4"

CAPABILITIES: list[str] = [
    "manifest_v1",
    "stage_progress_v1",
    "long_form_v1",
    "citation_badge_v1",
    "pronunciation_v1",
    "scene_cache_v1",
    "multilang_v1",
    "motion_graphics_v1",
    "motion_explainers_v1",
    "motion_explainers_v2",
]


def get_engine_manifest() -> dict[str, Any]:
    """Return engine version, active capabilities, and current commit SHA."""
    return {
        "version": ENGINE_VERSION,
        "capabilities": list(CAPABILITIES),
        "commit_sha": os.environ.get("GITHUB_SHA", ""),
    }
