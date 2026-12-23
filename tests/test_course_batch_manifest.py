"""Offline unit tests for course_engine/render_course.py manifest hydration & exit codes."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from course_engine.render_course import (
    extract_and_export_job_token,
    main as render_course_main,
    normalize_course_payload,
)


class TestCourseBatchManifest(unittest.TestCase):
    def test_extract_and_export_job_token_before_job_config(self) -> None:
        seen_tokens: list[str] = []

        def _fake_hydrate(p: dict) -> dict:
            seen_tokens.append(os.environ.get("JOB_TOKEN", ""))
            return p

        fake_payload = {
            "client_payload": {
                "jobToken": "tok_test_12345",
                "course_project_id": "cp_1",
                "tenant_id": "t_1",
                "lessons": [],
            }
        }
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JOB_TOKEN", None)
            with patch("course_engine.render_course._load_payload", return_value=fake_payload), patch(
                "engine.job_config.hydrate_payload_from_job_config", side_effect=_fake_hydrate
            ), patch.object(sys, "argv", ["render_course.py"]):
                with self.assertRaises(SystemExit) as ctx:
                    render_course_main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(seen_tokens, ["tok_test_12345"])

    def test_batch_fallback_unwraps_missing_top_level_and_preserves_existing(self) -> None:
        payload = {
            "course_project_id": "top_proj",
            "lessons": [],
            "batch": {
                "course_project_id": "batch_proj",
                "tenant_id": "tenant_b",
                "course_title": "Course B",
                "voice_provider": "edge-tts",
                "voice_id": "en-IN-PrabhatNeural",
                "callback_url": "https://example.com/hook",
                "bg_music_enabled": True,
                "storage_path": "tenants/tenant_b",
                "lessons": [{"lesson_id": "l1", "title": "Intro", "chapters": []}],
            },
        }
        norm = normalize_course_payload(payload)
        self.assertEqual(norm["course_project_id"], "top_proj")
        self.assertEqual(norm["tenant_id"], "tenant_b")
        self.assertEqual(norm["course_title"], "Course B")
        self.assertEqual(norm["voice_provider"], "edge-tts")
        self.assertEqual(norm["voice_id"], "en-IN-PrabhatNeural")
        self.assertEqual(norm["callback_url"], "https://example.com/hook")
        self.assertTrue(norm["bg_music_enabled"])
        self.assertEqual(norm["storage_path"], "tenants/tenant_b")
        self.assertEqual(len(norm["lessons"]), 1)

    def test_extract_token_handles_top_level_camel_and_snake_case(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JOB_TOKEN", None)
            self.assertEqual(extract_and_export_job_token({"jobToken": "tok_camel"}), "tok_camel")
            self.assertEqual(os.environ.get("JOB_TOKEN"), "tok_camel")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JOB_TOKEN", None)
            self.assertEqual(extract_and_export_job_token({"job_token": "tok_snake"}), "tok_snake")
            self.assertEqual(os.environ.get("JOB_TOKEN"), "tok_snake")

    def test_job_config_sends_both_job_token_and_webhook_secret(self) -> None:
        import types
        from engine.job_config import hydrate_payload_from_job_config

        captured_headers: list[dict] = []

        def _fake_get(_url: str, headers: dict, timeout: int = 15):
            captured_headers.append(dict(headers))
            return types.SimpleNamespace(
                status_code=200,
                json=lambda: {"credentials": {"sarvam_api_key": "sk_test_dummy"}},
            )

        with patch.dict(
            os.environ,
            {
                "NEXTJS_APP_URL": "https://app.example.com",
                "VIDEO_WEBHOOK_SECRET": "wh_sec_dummy",
                "JOB_ID": "cp_123",
            },
            clear=False,
        ):
            os.environ.pop("JOB_TOKEN", None)
            os.environ.pop("SARVAM_API_KEY", None)
            with patch("engine.job_config.requests.get", side_effect=_fake_get):
                hydrate_payload_from_job_config({"jobToken": "jt_outer_camel"})
        self.assertEqual(len(captured_headers), 1)
        self.assertEqual(captured_headers[0].get("x-job-token"), "jt_outer_camel")
        self.assertEqual(captured_headers[0].get("x-webhook-secret"), "wh_sec_dummy")

    def test_completed_lesson_webhook_includes_job_token_header_and_body(self) -> None:
        import types
        from course_engine.render_course import _post_webhook

        calls: list[tuple[dict, dict]] = []

        def _fake_post(_url: str, json: dict, headers: dict, timeout: int = 15):
            calls.append((dict(headers), dict(json)))
            return types.SimpleNamespace(status_code=200)

        with patch("course_engine.render_course.requests.post", side_effect=_fake_post):
            _post_webhook(
                "https://app.example.com/api/course-studio/webhook",
                "wh_sec_dummy",
                {"course_project_id": "cp_1", "lesson_id": "l_1", "status": "completed"},
                job_token="jt_live_999",
            )
        self.assertEqual(len(calls), 1)
        hdrs, body = calls[0]
        self.assertEqual(hdrs.get("x-job-token"), "jt_live_999")
        self.assertEqual(hdrs.get("x-webhook-secret"), "wh_sec_dummy")
        self.assertEqual(body.get("job_token"), "jt_live_999")

    def test_all_lessons_failing_exits_nonzero(self) -> None:
        fake_payload = {
            "course_project_id": "cp_fail",
            "tenant_id": "t_fail",
            "lessons": [{"lesson_id": "l1", "title": "Broken", "chapters": [{"narration": "hi"}]}],
        }
        with patch("course_engine.render_course._load_payload", return_value=fake_payload), patch(
            "engine.job_config.hydrate_payload_from_job_config", side_effect=lambda p: p
        ), patch("course_engine.render_course._post_webhook"), patch(
            "course_engine.render_course.synthesize_chapter_audio", side_effect=RuntimeError("boom")
        ), patch.object(sys, "argv", ["render_course.py"]):
            with self.assertRaises(SystemExit) as ctx:
                render_course_main()
        self.assertEqual(ctx.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
