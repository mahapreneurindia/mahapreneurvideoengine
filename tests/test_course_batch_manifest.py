"""Offline unit tests for course_engine/render_course.py manifest hydration & exit codes."""

from __future__ import annotations

import os
import sys
import tempfile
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

    def test_multi_lesson_signed_upload_uses_course_project_id_and_unique_filenames(self) -> None:
        import tempfile
        import types

        sign_calls: list[tuple[dict, dict]] = []
        hook_calls: list[tuple[dict, dict]] = []

        def _fake_sign_post(url: str, json: dict, headers: dict, timeout: int = 30):
            if "signed-upload-url" in url:
                sign_calls.append((dict(headers), dict(json)))
                fn = json["filename"]
                return types.SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "signedUploadUrl": f"https://storage.example.com/upload/{fn}",
                        "publicUrl": f"https://cdn.example.com/{fn}",
                        "provider": "r2",
                    },
                )
            hook_calls.append((dict(headers), dict(json)))
            return types.SimpleNamespace(status_code=200)

        def _fake_put(_url: str, data=None, headers=None, timeout: int = 300):
            return types.SimpleNamespace(status_code=200)

        def _fake_tts(text: str, output_path: str, **_kw):
            Path(output_path).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            return output_path, 1.0

        def _fake_audio(audio_files: list[str], total_duration: float, lesson_dir: str, bg_music_enabled: bool) -> str:
            p = os.path.join(lesson_dir, "master.wav")
            Path(p).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            return p

        def _fake_render(lesson_meta, timeline, audio_path, total_duration, output_path):
            Path(output_path).write_bytes(b"\x00\x00\x00\x18ftypmp42")

        fake_payload = {
            "course_project_id": "proj_batch_77",
            "tenant_id": "tenant_alpha",
            "jobToken": "jt_bound_to_batch_77",
            "callback_url": "https://app.example.com/api/course-studio/webhook",
            "lessons": [
                {"lesson_id": "les_a", "module_number": 1, "lesson_number": 1, "title": "One", "chapters": [{"narration": "one"}]},
                {"lesson_id": "les_b", "module_number": 1, "lesson_number": 2, "title": "Two", "chapters": [{"narration": "two"}]},
            ],
        }
        with tempfile.TemporaryDirectory(prefix="cb_work_") as td:
            with patch.dict(
                os.environ,
                {"NEXTJS_APP_URL": "https://app.example.com", "VIDEO_WEBHOOK_SECRET": "wh_sec_test"},
                clear=False,
            ):
                os.environ.pop("JOB_TOKEN", None)
                with patch("course_engine.render_course.WORK_DIR", td), patch(
                    "course_engine.render_course._load_payload", return_value=fake_payload
                ), patch(
                    "engine.job_config.hydrate_payload_from_job_config", side_effect=lambda p: p
                ), patch(
                    "course_engine.render_course.synthesize_chapter_audio", side_effect=_fake_tts
                ), patch(
                    "course_engine.render_course._build_lesson_audio", side_effect=_fake_audio
                ), patch(
                    "course_engine.render_course.render_lesson_video", side_effect=_fake_render
                ), patch(
                    "upload_to_supabase.requests.post", side_effect=_fake_sign_post
                ), patch(
                    "upload_to_supabase.requests.put", side_effect=_fake_put
                ), patch(
                    "course_engine.render_course.requests.post", side_effect=_fake_sign_post
                ), patch.object(sys, "argv", ["render_course.py"]):
                    render_course_main()

        self.assertEqual(len(sign_calls), 2)
        seen_filenames: set[str] = set()
        for hdrs, body in sign_calls:
            self.assertEqual(body["jobId"], "proj_batch_77")
            self.assertEqual(body["tenantId"], "tenant_alpha")
            self.assertEqual(hdrs.get("x-job-token"), "jt_bound_to_batch_77")
            self.assertEqual(hdrs.get("x-webhook-secret"), "wh_sec_test")
            fn = body["filename"]
            self.assertNotIn("..", fn)
            self.assertNotIn("/", fn)
            seen_filenames.add(fn)
        self.assertEqual(seen_filenames, {"lesson_1_1.mp4", "lesson_1_2.mp4"})

        completed = [b for _h, b in hook_calls if b.get("status") == "completed"]
        self.assertEqual([b["lesson_id"] for b in completed], ["les_a", "les_b"])
        self.assertEqual([b["video_url"] for b in completed], ["https://cdn.example.com/lesson_1_1.mp4", "https://cdn.example.com/lesson_1_2.mp4"])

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

    def test_gamma_deck_routing_and_skia_fallback_in_course_batch(self) -> None:
        fake_payload = {
            "course_project_id": "proj_gamma_1",
            "tenant_id": "tenant_beta",
            "render_style": "gamma_deck",
            "lessons": [
                {
                    "lesson_id": "les_g1",
                    "module_number": 1,
                    "lesson_number": 1,
                    "lesson_title": "Gamma Lesson",
                    "recommended_style": "gamma_deck",
                    "chapters": [{"heading": "Intro", "narration": "Keep verified records."}],
                }
            ],
        }
        hook_bodies: list[dict] = []

        def _fake_tts(text, output_path, **kwargs):
            with open(output_path, "wb") as f:
                f.write(b"RIFF")
            return output_path, 2.0

        def _fake_audio(audio_files, dur, lesson_dir, bgm):
            p = os.path.join(lesson_dir, "mix.wav")
            with open(p, "wb") as f:
                f.write(b"RIFF")
            return p

        def _fake_gamma_success(**kwargs):
            out_p = kwargs["out_mp4"]
            with open(out_p, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftyp")
            return (True, "1\n00:00:00,000 --> 00:00:02,000\nKeep verified records.\n", {"renderer": "gamma_deck", "cards": 1}, "")

        def _fake_skia(**kwargs):
            out_p = kwargs["output_path"]
            with open(out_p, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftyp")
            return out_p

        def _capture_hook(url, secret, body, **kwargs):
            hook_bodies.append(body)

        with tempfile.TemporaryDirectory() as td:
            # Case 1: GammaDeck succeeds -> webhook includes srt_content + render_qa(renderer=gamma_deck)
            with patch("course_engine.render_course.WORK_DIR", td), \
                 patch("course_engine.render_course._load_payload", return_value=fake_payload), \
                 patch("engine.job_config.hydrate_payload_from_job_config", side_effect=lambda p: p), \
                 patch("course_engine.render_course.synthesize_chapter_audio", side_effect=_fake_tts), \
                 patch("course_engine.render_course._build_lesson_audio", side_effect=_fake_audio), \
                 patch("course_engine.render_course._try_render_gamma_lesson", side_effect=_fake_gamma_success), \
                 patch("course_engine.render_course.render_lesson_video", side_effect=_fake_skia) as mock_skia, \
                 patch("course_engine.render_course._upload_to_supabase", return_value="https://cdn.example.com/g1.mp4"), \
                 patch("course_engine.render_course._post_webhook", side_effect=_capture_hook), \
                 patch.object(sys, "argv", ["render_course.py"]):
                render_course_main()
            mock_skia.assert_not_called()
            completed = [b for b in hook_bodies if b.get("status") == "completed"][-1]
            self.assertEqual(completed["render_qa"]["renderer"], "gamma_deck")
            self.assertIn("Keep verified records.", completed["srt_content"])

            # Case 2: GammaDeck fails -> automatically falls back to Skia render_lesson_video()
            hook_bodies.clear()
            with patch("course_engine.render_course.WORK_DIR", td), \
                 patch("course_engine.render_course._load_payload", return_value=fake_payload), \
                 patch("engine.job_config.hydrate_payload_from_job_config", side_effect=lambda p: p), \
                 patch("course_engine.render_course.synthesize_chapter_audio", side_effect=_fake_tts), \
                 patch("course_engine.render_course._build_lesson_audio", side_effect=_fake_audio), \
                 patch("course_engine.render_course._try_render_gamma_lesson", return_value=(False, "", {}, "missing_gamma_api_key")), \
                 patch("course_engine.render_course.render_lesson_video", side_effect=_fake_skia) as mock_skia, \
                 patch("course_engine.render_course._upload_to_supabase", return_value="https://cdn.example.com/s1.mp4"), \
                 patch("course_engine.render_course._post_webhook", side_effect=_capture_hook), \
                 patch.object(sys, "argv", ["render_course.py"]):
                render_course_main()
            mock_skia.assert_called_once()
            completed_fb = [b for b in hook_bodies if b.get("status") == "completed"][-1]
            self.assertEqual(completed_fb["render_qa"]["renderer"], "skia_slides")
            self.assertEqual(completed_fb["render_qa"]["fallback_reason"], "missing_gamma_api_key")

    def test_ast_all_local_imports_exist_in_render_course(self) -> None:
        import ast
        import importlib

        rc_path = _REPO_ROOT / "course_engine" / "render_course.py"
        tree = ast.parse(rc_path.read_text(encoding="utf-8"))
        local_prefixes = ("engine", "course_engine", "scripts", "tts_sarvam", "upload_to_supabase")
        scripts_dir = str(_REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)

        checked = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(local_prefixes):
                mod = importlib.import_module(node.module)
                for alias in node.names:
                    self.assertTrue(
                        hasattr(mod, alias.name),
                        f"Missing export {alias.name!r} in {node.module} (render_course.py:{node.lineno})",
                    )
                    checked += 1
        self.assertGreaterEqual(checked, 10)

    def test_try_render_gamma_lesson_real_imports_and_slate_splice_signature(self) -> None:
        from course_engine.render_course import _try_render_gamma_lesson

        with tempfile.TemporaryDirectory() as td:
            out_mp4 = os.path.join(td, "lesson_1_1.mp4")
            body_mp4 = os.path.join(td, "gamma_body.mp4")
            intro_mp4 = os.path.join(td, "intro.mp4")
            outro_mp4 = os.path.join(td, "outro.mp4")
            audio_wav = os.path.join(td, "audio.wav")
            for p in (audio_wav, intro_mp4, outro_mp4):
                with open(p, "wb") as f:
                    f.write(b"\x00\x00\x00\x18ftyp")

            def _fake_render_gamma(**kwargs):
                with open(kwargs["output_mp4"], "wb") as f:
                    f.write(b"\x00\x00\x00\x18ftyp")
                srt_p = os.path.join(kwargs["work_dir"], "captions.srt")
                with open(srt_p, "w", encoding="utf-8") as sf:
                    sf.write("1\n00:00:00,000 --> 00:00:02,000\nHello.\n")
                return {"srt_path": srt_p, "overlays_applied": 0}

            def _fake_splice(**kwargs):
                # Assert exact real signature kwargs from engine.compositor.splice_course_slates_onto_video
                self.assertEqual(kwargs["body_mp4"], body_mp4)
                self.assertEqual(kwargs["intro_mp4"], intro_mp4)
                self.assertEqual(kwargs["outro_mp4"], outro_mp4)
                self.assertEqual(kwargs["width"], 1920)
                self.assertEqual(kwargs["height"], 1080)
                with open(kwargs["out_mp4"], "wb") as f:
                    f.write(b"\x00\x00\x00\x18ftyp")
                return kwargs["out_mp4"]

            with patch.dict(os.environ, {"GAMMA_API_KEY": "fake-key-for-offline-test"}), \
                 patch("engine.gamma_deck.generate_gamma_deck_pngs", return_value=[os.path.join(td, "c0.png")]), \
                 patch("engine.gamma_deck.render_gamma_deck_video", side_effect=_fake_render_gamma), \
                 patch("engine.course_slates.render_lesson_slates", return_value={"intro_mp4": intro_mp4, "outro_mp4": outro_mp4}), \
                 patch("engine.compositor.splice_course_slates_onto_video", side_effect=_fake_splice), \
                 patch("course_engine.render_course.subprocess.check_output", return_value="2.50\n"):
                ok, srt, qa, reason = _try_render_gamma_lesson(
                    payload={"course_project_id": "cp1"},
                    lesson={"lesson_id": "l1"},
                    chapters=[{"heading": "H1", "narration": "Hello."}],
                    timeline=[{"index": 0, "narration": "Hello.", "start_sec": 0.0, "end_sec": 2.0, "duration": 2.0}],
                    lesson_audio=audio_wav,
                    lesson_dir=td,
                    out_mp4=out_mp4,
                    course_title="Course",
                    lesson_title="Lesson 1",
                    lesson_index=1,
                    total_lessons=3,
                    include_intro=True,
                    include_outro=True,
                    outro_cta="Next up.",
                    next_lesson_title="Lesson 2",
                    logo_backdrop="auto",
                    brand_kit={"brand_name": "Acme"},
                    language="en-IN",
                    voice_provider="edge-tts",
                    bgm_enabled=False,
                )
            self.assertTrue(ok, f"Expected ok=True, got reason={reason!r}")
            self.assertEqual(qa["renderer"], "gamma_deck")
            self.assertIn("Hello.", srt)
            self.assertTrue(os.path.isfile(out_mp4))


if __name__ == "__main__":
    unittest.main()
