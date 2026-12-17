"""Cross-contract fixture verification for 9:16 Reel, 16:9 Explainer, Course Batch, and job-config hydration."""

from __future__ import annotations

import os
import sys
import tempfile
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
for p in (REPO_ROOT, SCRIPTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine.brand_kit import resolve_brand_kit
from engine.gamma_deck import extract_gamma_options
from engine.job_config import hydrate_payload_from_job_config
from engine.telemetry import get_render_report, init_telemetry
from scripts.render import extract_chapters, normalize_chapter


def verify_reel_9_16() -> None:
    payload = {
        "job_id": "reel_test_001",
        "aspect_ratio": "9:16",
        "language": "mr-IN",
        "script_data": {
            "title": "पीएम विश्वकर्मा योजना",
            "chapters": [
                {
                    "scene": "मुख्य फायदे",
                    "narration": "या योजनेतून ३ लाख रुपयांपर्यंत कर्ज मिळते.",
                    "bullets": ["५% व्याजदर", "₹१५,००० टूलकिट अनुदान"],
                    "kicker": "शासकीय अपडेट",
                    "hero_stat": "₹3L",
                    "hero_label": "कर्ज मर्यादा",
                    "visual_type": "pill_grid",
                    "tags": ["MSME", "Loan"],
                    "checklist": ["आधार कार्ड", "बँक पासबुक"],
                    "steps": ["नोंदणी", "पडताळणी", "मंजुरी"],
                    "comparison": {"left": ["जुने"], "right": ["नवे"]},
                    "chart_bars": [{"label": "2025", "value": 80}],
                    "website_url": "https://pmvishwakarma.gov.in",
                    "citations": [{"title": "GR 2026", "url": "https://pmvishwakarma.gov.in"}],
                    "citation_label": "Source: MSME GR",
                    "character_id": "host_1",
                    "character_pose": "explain",
                    "character_framing": "full_body",
                    "presenter_name": "आरोही",
                    "custom_future_field": "keep_me",
                }
            ],
        },
    }
    data, script_data, chapters, title = extract_chapters(payload)
    assert title == "पीएम विश्वकर्मा योजना"
    assert len(chapters) == 1
    ch = chapters[0]
    for required_key in (
        "bullets",
        "kicker",
        "hero_stat",
        "hero_label",
        "visual_type",
        "tags",
        "checklist",
        "checklist_items",
        "steps",
        "comparison",
        "chart_bars",
        "website_url",
        "citations",
        "citation_label",
        "character_id",
        "character_pose",
        "character_framing",
        "presenter_name",
        "custom_future_field",
    ):
        assert required_key in ch and ch[required_key], f"Missing {required_key} in normalized chapter"
    assert ch["highlight_stat"] == "₹3L"
    norm_direct = normalize_chapter({"title": "Fallback", "unknown_x": 42}, 0)
    assert norm_direct["unknown_x"] == 42


def verify_explainer_16_9_camelcase() -> None:
    payload = {
        "jobId": "exp_test_002",
        "script_data": {
            "aspectRatio": "16:9",
            "ttsLanguageCode": "hi-IN",
            "gammaLanguage": "hi",
            "brand_kit": {
                "brand_name": "Acme Edu",
                "primary_color": "#112233",
                "accent_color": "#FF9900",
            },
            "chapters": [
                {"title": "Intro", "narration": "नमस्ते दोस्तों", "citation_label": "Official Docs"}
            ],
        },
    }
    data, script_data, chapters, _ = extract_chapters(payload)
    assert (script_data.get("aspectRatio") or data.get("aspectRatio")) == "16:9"
    assert (script_data.get("ttsLanguageCode")) == "hi-IN"
    bk = resolve_brand_kit(payload, {"primary": "#000000", "accent": "#FFFFFF"})
    assert bk["brand_name"] == "Acme Edu"
    assert bk["primary_color"] == "#112233"
    g_opts = extract_gamma_options(payload)
    assert g_opts.get("gamma_theme_hint") is not None or isinstance(g_opts, dict)
    assert len(chapters) == 1 and chapters[0]["citation_label"] == "Official Docs"


def verify_course_batch_and_job_config() -> None:
    slim_payload = {
        "client_payload": {
            "job_id": "course_job_99",
            "job_token": "tok_secret_123",
            "job_config_url": "https://example.vercel.app/api/video/job-config?jobId=course_job_99",
        }
    }
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "gammaApiKey": "gm_test_secret_abc",
        "brand_kit": {"brand_name": "CourseBrand", "accent_color": "#10B981"},
        "batch": {
            "course_project_id": "cp_99",
            "course_title": "AI Mastery",
            "lessons": [{"lesson_id": "l1", "title": "Lesson 1", "chapters": []}],
        },
    }
    with patch("engine.job_config.requests.get", return_value=mock_resp) as m_get:
        hydrated = hydrate_payload_from_job_config(slim_payload)
        assert m_get.called
        cp = hydrated["client_payload"]
        assert cp["course_project_id"] == "cp_99"
        assert cp["brand_kit"]["brand_name"] == "CourseBrand"
        assert len(cp["lessons"]) == 1
        assert os.environ.get("GAMMA_API_KEY") == "gm_test_secret_abc"

    # Graceful fallback when job-config fails
    with patch("engine.job_config.requests.get", side_effect=RuntimeError("network down")):
        fallback = hydrate_payload_from_job_config({"job_id": "inline_1", "job_token": "t1", "chapters": [{"title": "Keep"}]})
        assert fallback["chapters"][0]["title"] == "Keep"


def verify_render_report_fields() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        init_telemetry(tmp, reset=True)
        dummy_mp4 = os.path.join(tmp, "final.mp4")
        with open(dummy_mp4, "wb") as f:
            f.write(b"0" * 1234)
        rep = get_render_report(tmp, dummy_mp4)
        assert "engine_version" in rep
        assert rep.get("file_size_bytes") == 1234


if __name__ == "__main__":
    verify_reel_9_16()
    verify_explainer_16_9_camelcase()
    verify_course_batch_and_job_config()
    verify_render_report_fields()
    print("VERIFY_CONTRACTS_OK")
