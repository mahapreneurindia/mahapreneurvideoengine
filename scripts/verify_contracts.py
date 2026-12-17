"""Cross-contract fixture verification aligned with contracts/video-job-contract.schema.json."""

from __future__ import annotations

import json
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
from engine.broll_providers import generate_gemini_scene_still
from engine.doc_stitcher import merge_chapter_srts
from engine.gamma_deck import extract_gamma_options
from engine.job_config import hydrate_payload_from_job_config
from engine.job_manifest import load_manifest
from engine.playwright_2d_renderer import build_scene_html, select_hero_svg_type
from engine.progress import report as report_progress, reset_progress_state
from engine.pronunciation import apply_pronunciation_rules
from engine.scene_cache import compute_audio_hash, compute_visual_hash, try_reuse_source_visual_asset
from engine.telemetry import get_render_report, init_telemetry, set_degraded_by_budget, set_scene_cache_metrics, set_tts_provider
from engine.version import CAPABILITIES, ENGINE_VERSION
from engine.web_scraper import post_ingest_callback
from scripts.render import (
    classify_failure,
    extract_chapters,
    merge_locked_terms_into_pronunciation,
    normalize_chapter,
    resolve_devanagari_font_path,
    resolve_job_language,
)
from scripts.tts_sarvam import normalize_text_for_tts
from scripts.upload_to_supabase import MAX_UPLOAD_BYTES, upload_single_file

SCHEMA_PATH = os.path.join(REPO_ROOT, "contracts", "video-job-contract.schema.json")
GOLDEN_PRON_PATH = os.path.join(REPO_ROOT, "skills", "pronunciation_golden.json")


def _load_contract_schema() -> dict:
    assert os.path.isfile(SCHEMA_PATH), f"Missing contract schema: {SCHEMA_PATH}"
    with open(SCHEMA_PATH, "r", encoding="utf-8") as fh:
        schema = json.load(fh)
    defs = schema.get("$defs") or {}
    for key in ("job_config_response", "signed_upload_response", "webhook_completion_payload", "render_report"):
        assert key in defs, f"Schema missing $defs.{key}"
    return schema


def _assert_matches_def(obj: dict, def_name: str, schema: dict) -> None:
    defn = schema["$defs"][def_name]
    for req in defn.get("required") or []:
        assert req in obj and obj[req] is not None, f"{def_name} missing required key '{req}'"
    props = defn.get("properties") or {}
    for k, spec in props.items():
        if k in obj and obj[k] is not None and "enum" in spec:
            assert obj[k] in spec["enum"], f"{def_name}.{k}={obj[k]!r} not in {spec['enum']}"


def verify_reel_9_16() -> None:
    """Scenario 1: 9:16 Reel fixture preserves all modern pass-through fields and brand_kit."""
    payload = {
        "job_id": "reel_test_001",
        "aspect_ratio": "9:16",
        "language": "mr-IN",
        "brand_kit": {
            "brand_name": "Mahapreneur",
            "primary_color": "#0F172A",
            "accent_color": "#F59E0B",
        },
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
    bk = resolve_brand_kit(payload, {"primary": "#000000", "accent": "#FFFFFF"})
    assert bk["brand_name"] == "Mahapreneur"
    norm_direct = normalize_chapter({"title": "Fallback", "unknown_x": 42}, 0)
    assert norm_direct["unknown_x"] == 42


def verify_long_form_16_9_and_matrix_slicing() -> None:
    """Scenario 2: 16:9 long_form multi-chapter fixture, citation pills, camelCase parity, and chapter slicing."""
    payload = {
        "jobId": "lf_test_003",
        "mode": "long_form",
        "aspectRatio": "16:9",
        "script_data": {
            "title": "Deep Dive Documentary",
            "mode": "long_form",
            "aspectRatio": "16:9",
            "ttsLanguageCode": "hi-IN",
            "gammaLanguage": "hi",
            "brand_kit": {
                "brand_name": "DocStudio",
                "primary_color": "#112233",
                "accent_color": "#FF9900",
            },
            "chapters": [
                {
                    "title": "Chapter 1: Overview",
                    "chapter_index": 0,
                    "chapter_title": "Chapter 1: Overview",
                    "narration": "First chapter overview.",
                    "visual_type": "hook_alert",
                    "citations": [{"title": "RBI Bulletin", "page": "12"}],
                    "citation_label": "Source: RBI Bulletin · p. 12",
                },
                {
                    "title": "Chapter 2: Metrics",
                    "chapter_index": 1,
                    "chapter_title": "Chapter 2: Metrics",
                    "narration": "Second chapter metrics.",
                    "visual_type": "pill_grid",
                    "bullets": ["Metric A", "Metric B"],
                    "citation_label": "Source: Economic Survey · §4.2",
                },
                {
                    "title": "Chapter 3: Steps",
                    "chapter_index": 2,
                    "chapter_title": "Chapter 3: Steps",
                    "narration": "Third chapter timeline.",
                    "visual_type": "timeline_bar",
                    "steps": ["Step 1", "Step 2", "Step 3"],
                },
            ],
        },
    }
    data, script_data, chapters, _ = extract_chapters(payload)
    assert len(chapters) == 3
    assert (script_data.get("aspectRatio") or data.get("aspectRatio")) == "16:9"
    assert script_data.get("ttsLanguageCode") == "hi-IN"
    assert chapters[0]["chapter_index"] == 0 and chapters[0]["chapter_title"] == "Chapter 1: Overview"
    assert chapters[0]["citations"] and chapters[0]["citation_label"] == "Source: RBI Bulletin · p. 12"
    assert chapters[1]["chapter_index"] == 1 and chapters[1]["citation_label"] == "Source: Economic Survey · §4.2"
    assert select_hero_svg_type(chapters[0], 0, 3) == "hook_alert"
    assert select_hero_svg_type(chapters[1], 1, 3) == "pill_grid"
    assert select_hero_svg_type(chapters[2], 2, 3) == "timeline_steps"

    # Matrix --chapter-index slicing check
    sliced = [dict(chapters[1])]
    assert len(sliced) == 1 and sliced[0]["chapter_index"] == 1 and sliced[0]["chapter_title"] == "Chapter 2: Metrics"

    bk = resolve_brand_kit(payload, {"primary": "#000000", "accent": "#FFFFFF"})
    assert bk["brand_name"] == "DocStudio" and bk["primary_color"] == "#112233"
    assert isinstance(extract_gamma_options(payload), dict)

    html_out = build_scene_html(
        shot=chapters[0],
        theme={"primary": "#0F172A", "accent": "#F59E0B", "text": "#F8FAFC"},
        width=1920,
        height=1080,
        duration=12.0,
        scene_start=0.0,
        total_video_duration=36.0,
        scene_index=0,
        total_scenes=3,
        brand_kit=bk,
    )
    assert "citation-pill" in html_out and "RBI Bulletin" in html_out
    assert "width: 46%" in html_out and "width: 54%" in html_out


def verify_signed_uploads_r2_vs_supabase(schema: dict) -> None:
    """Scenario 3: Signed upload response parsing for R2 (clean headers, 500MB cap) vs Supabase (x-upsert, 45MB)."""
    with tempfile.TemporaryDirectory() as tmp:
        dummy_mp4 = os.path.join(tmp, "video.mp4")
        with open(dummy_mp4, "wb") as f:
            f.write(b"0" * 2048)

        # 3A: Cloudflare R2
        r2_payload = {
            "signedUploadUrl": "https://r2.example.com/bucket/final.mp4?X-Amz-Signature=abc",
            "publicUrl": "https://cdn.example.com/final.mp4",
            "provider": "r2",
            "maxUploadBytes": 500 * 1024 * 1024,
        }
        _assert_matches_def(r2_payload, "signed_upload_response", schema)
        r2_sign = MagicMock(status_code=200)
        r2_sign.json.return_value = r2_payload
        put_ok = MagicMock(status_code=200)

        with patch.dict(os.environ, {"NEXTJS_APP_URL": "https://app.example.com", "JOB_TOKEN": "tok1"}):
            with patch("scripts.upload_to_supabase.requests.post", return_value=r2_sign), \
                 patch("scripts.upload_to_supabase.requests.put", return_value=put_ok) as m_put:
                pub = upload_single_file(dummy_mp4, "lf_test_003")
                assert pub == "https://cdn.example.com/final.mp4"
                _, kwargs = m_put.call_args
                assert "x-upsert" not in kwargs["headers"]
                assert kwargs["headers"]["Content-Type"] == "video/mp4"
                assert kwargs["timeout"] == 300

        # 3B: Supabase Storage
        assert MAX_UPLOAD_BYTES == 45 * 1024 * 1024
        sb_payload = {
            "signedUploadUrl": "https://proj.supabase.co/storage/v1/object/upload/sign/media/final.mp4?token=xyz",
            "publicUrl": "https://proj.supabase.co/storage/v1/object/public/media/final.mp4",
            "provider": "supabase",
            "maxUploadBytes": MAX_UPLOAD_BYTES,
        }
        _assert_matches_def(sb_payload, "signed_upload_response", schema)
        sb_sign = MagicMock(status_code=200)
        sb_sign.json.return_value = sb_payload

        with patch.dict(os.environ, {"NEXTJS_APP_URL": "https://app.example.com", "JOB_TOKEN": "tok1"}):
            with patch("scripts.upload_to_supabase.requests.post", return_value=sb_sign), \
                 patch("scripts.upload_to_supabase.requests.put", return_value=put_ok) as m_put:
                pub = upload_single_file(dummy_mp4, "reel_test_001")
                assert pub == sb_payload["publicUrl"]
                _, kwargs = m_put.call_args
                assert kwargs["headers"].get("x-upsert") == "true"
                assert kwargs["headers"]["Content-Type"] == "video/mp4"
                assert kwargs["timeout"] == 180

        # SRT cumulative merge check
        s1 = os.path.join(tmp, "c1.srt")
        s2 = os.path.join(tmp, "c2.srt")
        s_out = os.path.join(tmp, "merged.srt")
        open(s1, "w", encoding="utf-8").write("1\n00:00:00,000 --> 00:00:02,000\nHello\n")
        open(s2, "w", encoding="utf-8").write("1\n00:00:00,500 --> 00:00:02,500\nWorld\n")
        merge_chapter_srts([s1, s2], [10.0, 10.0], s_out, crossfade_sec=0.25)
        assert "00:00:10,250 --> 00:00:12,250" in open(s_out, encoding="utf-8").read()


def verify_job_config_and_webhook_telemetry(schema: dict) -> None:
    """Scenario 4: job_config hydration + outbound webhook & render_report schema compliance."""
    job_cfg_resp = {
        "job_id": "course_job_99",
        "gammaApiKey": "gm_test_secret_abc",
        "brand_kit": {"brand_name": "CourseBrand", "accent_color": "#10B981"},
        "batch": {
            "course_project_id": "cp_99",
            "course_title": "AI Mastery",
            "lessons": [{"lesson_id": "l1", "title": "Lesson 1", "chapters": []}],
        },
    }
    _assert_matches_def(job_cfg_resp, "job_config_response", schema)

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = job_cfg_resp
    with patch("engine.job_config.requests.get", return_value=mock_resp) as m_get:
        hydrated = hydrate_payload_from_job_config({
            "client_payload": {
                "job_id": "course_job_99",
                "job_token": "tok_secret_123",
                "job_config_url": "https://example.vercel.app/api/video/job-config?jobId=course_job_99",
            }
        })
        assert m_get.called
        assert hydrated["client_payload"]["course_project_id"] == "cp_99"
        assert os.environ.get("GAMMA_API_KEY") == "gm_test_secret_abc"

    with patch("engine.job_config.requests.get", side_effect=RuntimeError("network down")):
        fallback = hydrate_payload_from_job_config({"job_id": "inline_1", "job_token": "t1", "chapters": [{"title": "Keep"}]})
        assert fallback["chapters"][0]["title"] == "Keep"

    with tempfile.TemporaryDirectory() as tmp:
        init_telemetry(tmp, reset=True)
        dummy_mp4 = os.path.join(tmp, "final.mp4")
        with open(dummy_mp4, "wb") as f:
            f.write(b"0" * 1234)
        with patch.dict(os.environ, {"GITHUB_SHA": "abcdef1234567890"}):
            set_degraded_by_budget(True, tmp)
            set_tts_provider("edge-tts", tmp)
            set_scene_cache_metrics(5, scene_index=2, work_dir=tmp)
            rep = get_render_report(tmp, dummy_mp4)
        assert rep["engine_version"] == "abcdef123456"
        assert rep["file_size_bytes"] == 1234
        assert rep["degraded_by_budget"] is True
        assert rep["reused_scene_count"] == 5
        assert rep["scene_index"] == 2
        assert rep["usage"]["tts_provider"] == "edge-tts"
        assert rep["engine"]["version"] == ENGINE_VERSION
        assert rep["engine"]["capabilities"] == CAPABILITIES
        assert "pronunciation_v1" in CAPABILITIES
        assert "scene_cache_v1" in CAPABILITIES
        assert rep["engine"]["commit_sha"] == "abcdef1234567890"
        _assert_matches_def(rep, "render_report", schema)

        with patch.dict(os.environ, {"BUDGET_DEGRADED": "1"}):
            assert generate_gemini_scene_still("farm", "fake_key", out_img=os.path.join(tmp, "x.png")) is None

        webhook_body = {
            "jobId": "lf_test_003",
            "tenantId": "tenant_1",
            "job_id": "lf_test_003",
            "tenant_id": "tenant_1",
            "job_token": "tok1",
            "status": "completed",
            "videoUrl": "https://cdn.example.com/final.mp4",
            "video_url": "https://cdn.example.com/final.mp4",
            "supabase_url": "https://cdn.example.com/final.mp4",
            "srt_content": "1\n00:00:00,000 --> 00:00:02,000\nHello\n",
            "render_report": rep,
        }
        _assert_matches_def(webhook_body, "webhook_completion_payload", schema)

        # Failure code classification & schema check
        assert classify_failure(RuntimeError("Sarvam HTTP 402 payment required"))[0] == "TTS_QUOTA"
        assert classify_failure(RuntimeError("TTS exhausted after fallbacks"))[0] == "TTS_FAILED"
        assert classify_failure(RuntimeError("Signed PUT failed (413) EntityTooLarge"))[0] == "FILE_TOO_LARGE"
        assert classify_failure(RuntimeError("Signed PUT exhausted retries"))[0] == "UPLOAD_FAILED"
        assert classify_failure(RuntimeError("Callback HTTP 401 unauthorized token"))[0] == "TOKEN_EXPIRED"
        assert classify_failure(RuntimeError("Unexpected boom"))[0] == "UNKNOWN"
        fail_webhook = {
            "jobId": "lf_test_003",
            "status": "failed",
            "failure_code": "UPLOAD_FAILED",
            "failure_detail": "Signed PUT exhausted retries",
            "render_report": rep,
        }
        _assert_matches_def(fail_webhook, "webhook_completion_payload", schema)

        # Non-blocking progress reporter + 10s same-stage throttle
        reset_progress_state()
        with patch.dict(
            os.environ,
            {
                "NEXTJS_APP_URL": "https://app.example.com",
                "JOB_ID": "lf_test_003",
                "JOB_TOKEN": "tok1",
                "GITHUB_RUN_ID": "999",
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_REPOSITORY": "org/repo",
            },
        ):
            with patch("engine.progress.requests.post", side_effect=RuntimeError("offline")) as m_prog:
                report_progress("started", 0, {"k": "v"})
                report_progress("rendering", 10)
                report_progress("rendering", 25)  # throttled within 10s
                assert m_prog.call_count == 2
                _, p_kwargs = m_prog.call_args
                assert p_kwargs["timeout"] == 5
                _assert_matches_def(p_kwargs["json"], "progress_update_payload", schema)


def verify_pronunciation_golden() -> None:
    """Scenario 5: Validate 100% exact match across all multilingual cases in skills/pronunciation_golden.json."""
    assert os.path.isfile(GOLDEN_PRON_PATH), f"Missing golden file: {GOLDEN_PRON_PATH}"
    with open(GOLDEN_PRON_PATH, "r", encoding="utf-8") as fh:
        cases = json.load(fh)
    assert isinstance(cases, list) and len(cases) >= 15, "Expected >= 15 golden pronunciation cases"
    for case in cases:
        actual = apply_pronunciation_rules(case["input"], case["rules"], language=case.get("language", "all"))
        assert actual == case["expected"], (
            f"Pronunciation golden mismatch ({case['name']}): expected={case['expected']!r}, got={actual!r}"
        )
    # Verify normalize_text_for_tts integrates canonical rule lists cleanly
    tts_out = normalize_text_for_tts(
        "Mahapreneur AI 10% वाढ",
        language="mr-IN",
        custom_overrides=[{"match": "Mahapreneur", "say": "महाप्रेन्युअर", "language": "mr", "whole_word": True, "case_sensitive": False}],
    )
    assert "महाप्रेन्युअर" in tts_out and "टक्के" in tts_out


def verify_scene_cache_hashes() -> None:
    """Scenario 6: Editing narration on 1 of 6 scenes changes only 1 visual_hash and reuses 5 hashes."""
    theme = {"primary": "#0F172A", "accent": "#F59E0B"}
    bk = {"brand_name": "Mahapreneur", "primary_color": "#0F172A", "accent_color": "#F59E0B"}
    scenes_v1 = [
        {"title": f"Scene {i}", "narration": f"Narration text for scene {i}.", "visual_type": "pill_grid"}
        for i in range(6)
    ]
    scenes_v2 = [dict(s) for s in scenes_v1]
    scenes_v2[3]["narration"] = "Updated narration text for scene 3 only."

    hashes_v1 = [
        compute_visual_hash(
            s, theme, bk, "16:9",
            compute_audio_hash(s["narration"], "mr-IN-AarohiNeural", "mr-IN", None, "edge-tts"),
        )
        for s in scenes_v1
    ]
    hashes_v2 = [
        compute_visual_hash(
            s, theme, bk, "16:9",
            compute_audio_hash(s["narration"], "mr-IN-AarohiNeural", "mr-IN", None, "edge-tts"),
        )
        for s in scenes_v2
    ]
    reused = sum(1 for a, b in zip(hashes_v1, hashes_v2) if a == b)
    changed = sum(1 for a, b in zip(hashes_v1, hashes_v2) if a != b)
    assert reused == 5 and changed == 1, f"Expected 5 reused and 1 changed, got reused={reused}, changed={changed}"
    assert hashes_v1[3] != hashes_v2[3]


def verify_job_manifest_and_web_ingest() -> None:
    """Scenario 7: Verify P0.2 load_manifest() retries, masks secrets, writes payload.json, rejects 401/410, and P0.1 web_ingest x-job-token."""
    import contextlib
    import io

    assert "manifest_v1" in CAPABILITIES

    with tempfile.TemporaryDirectory() as tmp:
        payload_out = os.path.join(tmp, "payload.json")
        gh_env = os.path.join(tmp, "github.env")

        transient = MagicMock(status_code=503)
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "jobId": "manifest_job_1",
            "jobToken": "tok_manifest_secret_999",
            "secrets": {
                "gammaApiKey": "gm_manifest_secret_111",
                "sarvamApiKey": "sv_manifest_secret_222",
                "heygen": "hg_manifest_secret_333",
                "stock": "cv_manifest_secret_444",
            },
            "script_data": {
                "title": "Manifest Video",
                "chapters": [{"title": "Ch 1", "narration": "Hello manifest"}],
            },
        }

        buf = io.StringIO()
        with patch.dict(
            os.environ,
            {
                "NEXTJS_APP_URL": "https://app.example.com",
                "VIDEO_WEBHOOK_SECRET": "wh_sec_000",
                "GITHUB_ENV": gh_env,
                "GAMMA_API_KEY": "",
                "SARVAM_API_KEY": "",
            },
        ):
            with patch("engine.job_manifest.requests.get", side_effect=[transient, ok_resp]) as m_get, \
                 patch("engine.job_manifest.time.sleep"):
                with contextlib.redirect_stdout(buf):
                    manifest = load_manifest("manifest_job_1", payload_out=payload_out)
                assert m_get.call_count == 2
                assert manifest["jobId"] == "manifest_job_1"

        stdout_txt = buf.getvalue()
        for sec_val in ("tok_manifest_secret_999", "gm_manifest_secret_111", "sv_manifest_secret_222", "hg_manifest_secret_333", "cv_manifest_secret_444"):
            assert f"::add-mask::{sec_val}" in stdout_txt, f"Missing ::add-mask:: for {sec_val}"

        written = json.load(open(payload_out, encoding="utf-8"))
        assert "client_payload" in written and "script_data" in written["client_payload"]
        assert "secrets" not in written["client_payload"] and "jobToken" not in written["client_payload"]
        _, _, chs, title = extract_chapters(written)
        assert title == "Manifest Video" and len(chs) == 1

        # Clean 401 & 410 errors without leaking secret values
        for code in (401, 410):
            err_resp = MagicMock(status_code=code, text="wh_sec_000")
            with patch.dict(os.environ, {"NEXTJS_APP_URL": "https://app.example.com", "VIDEO_WEBHOOK_SECRET": "wh_sec_000"}):
                with patch("engine.job_manifest.requests.get", return_value=err_resp):
                    try:
                        load_manifest("manifest_job_1")
                        raise AssertionError(f"Expected RuntimeError on HTTP {code}")
                    except RuntimeError as exc:
                        assert str(code) in str(exc) and "wh_sec_000" not in str(exc)

    # P0.1 web_ingest x-job-token
    post_ok = MagicMock(status_code=200)
    with patch("engine.web_scraper.requests.post", return_value=post_ok) as m_post:
        sc = post_ingest_callback(
            callback_url="https://app.example.com/api/webhooks/web-ingest",
            secret="",
            scraped={"url": "https://x.com", "title": "T", "markdown_content": "M", "plain_text": "P", "tables": [], "content_hash": "h"},
            job_token="scoped_ingest_tok_777",
        )
        assert sc == 200
        _, p_kwargs = m_post.call_args
        assert p_kwargs["headers"].get("x-job-token") == "scoped_ingest_tok_777"
        assert "x-webhook-secret" not in p_kwargs["headers"]


def verify_multilang_v1(schema: dict) -> None:
    """Scenario 8: Verify multilang_v1 capability, schema, tts_language_code precedence, locked_terms, and visual reuse fallback."""
    for cap in ("manifest_v1", "scene_cache_v1", "multilang_v1"):
        assert cap in CAPABILITIES, f"Missing capability {cap}"

    ml_payload = {
        "job_id": "ml_job_mr_01",
        "parent_job_id": "src_job_en_01",
        "source_language": "en",
        "target_language": "mr",
        "tts_language_code": "mr-IN",
        "reuse_visuals": True,
        "source_visual_assets": [
            {"visual_url": "https://cdn.example.com/scene_0.mp4"},
            {"visual_url": "https://cdn.example.com/missing_404.mp4"},
        ],
        "locked_terms": [
            {
                "source": "Mahapreneur",
                "target": "Mahapreneur",
                "do_not_translate": True,
                "pronunciation_hint": "महाप्रेन्युअर",
            }
        ],
        "script_data": {
            "title": "Mahapreneur अपडेट",
            "chapters": [{"title": "प्रकरण १", "narration": "Mahapreneur प्लॅटफॉर्मवर स्वागत."}],
        },
    }
    _assert_matches_def(ml_payload, "job_config_response", schema)

    # Explicit tts_language_code takes precedence over target_language/language
    assert resolve_job_language({"language": "en-IN", "tts_language_code": "mr-IN"}, {}, {}) == "mr-IN"
    assert resolve_job_language({"target_language": "hi"}, {}, {}) == "hi-IN"

    # locked_terms pronunciation hint applies to TTS-only without changing visible captions
    merged_rules = merge_locked_terms_into_pronunciation(None, ml_payload["locked_terms"], "mr-IN")
    tts_text = apply_pronunciation_rules("Mahapreneur प्लॅटफॉर्मवर स्वागत.", merged_rules, language="mr-IN")
    assert "महाप्रेन्युअर" in tts_text

    # Per-scene visual reuse + graceful None fallback on failed download
    with tempfile.TemporaryDirectory() as tmp:
        local_img = os.path.join(tmp, "s0.png")
        with open(local_img, "wb") as f:
            f.write(b"PNGDATA")
        assets = [{"local_path": local_img}, {"visual_url": "https://cdn.example.com/missing.mp4"}]
        assert try_reuse_source_visual_asset(assets, 0, tmp) == local_img
        miss_resp = MagicMock(status_code=404)
        with patch("engine.scene_cache.requests.get", return_value=miss_resp):
            assert try_reuse_source_visual_asset(assets, 1, tmp) is None

    # Devanagari font check never raises
    resolve_devanagari_font_path("mr")


if __name__ == "__main__":
    contract_schema = _load_contract_schema()
    verify_reel_9_16()
    verify_long_form_16_9_and_matrix_slicing()
    verify_signed_uploads_r2_vs_supabase(contract_schema)
    verify_job_config_and_webhook_telemetry(contract_schema)
    verify_pronunciation_golden()
    verify_scene_cache_hashes()
    verify_job_manifest_and_web_ingest()
    verify_multilang_v1(contract_schema)
    print("VERIFY_CONTRACTS_OK")
