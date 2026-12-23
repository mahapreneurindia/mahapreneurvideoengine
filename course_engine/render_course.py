import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import wave

import numpy as np
import requests

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from course_engine.slide_renderer import render_lesson_video
from course_engine.tts_engine import synthesize_chapter_audio

WORK_DIR = "/tmp/course-batch"


def _load_payload(payload_file: str | None) -> dict:
    if payload_file and os.path.isfile(payload_file):
        with open(payload_file, "r", encoding="utf-8") as f:
            return json.load(f)

    payload_url = os.environ.get("COURSE_PAYLOAD_URL", "").strip()
    if payload_url:
        print(f"Fetching course payload from COURSE_PAYLOAD_URL...")
        resp = requests.get(payload_url, timeout=30)
        resp.raise_for_status()
        return resp.json()

    payload_json = os.environ.get("COURSE_PAYLOAD_JSON", "").strip()
    if payload_json and payload_json not in ("null", "{}"):
        parsed = json.loads(payload_json)
        if isinstance(parsed, dict) and parsed:
            return parsed

    if os.environ.get("JOB_CONFIG_URL") or (os.environ.get("NEXTJS_APP_URL") and os.environ.get("JOB_TOKEN")):
        from engine.job_config import hydrate_payload_from_job_config
        hydrated = hydrate_payload_from_job_config({})
        if hydrated:
            return hydrated

    raise RuntimeError("No payload provided via --payload-file, COURSE_PAYLOAD_URL, COURSE_PAYLOAD_JSON, or JOB_CONFIG_URL.")


def _post_webhook(
    callback_url: str | None,
    webhook_secret: str | None,
    body: dict,
    job_token: str = "",
    output_path: str | None = None,
) -> None:
    if not callback_url:
        return
    secret = (
        webhook_secret
        or os.getenv("WEBHOOK_SECRET")
        or os.getenv("VIDEO_WEBHOOK_SECRET")
        or ""
    ).strip()
    tok = (job_token or os.getenv("JOB_TOKEN") or "").strip()
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["x-webhook-secret"] = secret
    if tok:
        headers["x-job-token"] = tok
    send_body = {**body, "job_token": tok} if tok and "job_token" not in body else dict(body)
    if "render_report" not in send_body:
        try:
            from engine.telemetry import get_render_report
            send_body["render_report"] = get_render_report(WORK_DIR, output_path)
        except Exception:
            pass
    for attempt in range(3):
        try:
            resp = requests.post(callback_url, json=send_body, headers=headers, timeout=15)
            print(f"Webhook POST {send_body.get('status')} -> HTTP {resp.status_code} (attempt {attempt + 1}/3)")
            if resp.status_code < 500 and resp.status_code != 429:
                return
        except Exception as exc:
            print(f"WARNING: Webhook POST attempt {attempt + 1}/3 failed: {exc}")
        if attempt < 2:
            time.sleep(2 ** attempt)


def _build_lesson_audio(
    audio_files: list[str],
    total_duration: float,
    lesson_dir: str,
    bg_music_enabled: bool,
) -> str:
    """Concatenate chapter WAVs and optionally mix a -24dB ambient educational pad."""
    master_wav = os.path.join(lesson_dir, "master_narration.wav")
    list_file = os.path.join(lesson_dir, "audio_list.txt")
    with open(list_file, "w", encoding="utf-8") as lf:
        for af in audio_files:
            lf.write(f"file '{os.path.abspath(af)}'\n")

    subprocess.run(
        [
            "ffmpeg",
            "-f", "concat",
            "-safe", "0",
            "-i", list_file,
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-ar", "22050",
            "-ac", "1",
            "-c:a", "pcm_s16le",
            "-y",
            master_wav,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if not bg_music_enabled:
        return master_wav

    # Synthesize a soft warm ambient pad and mix at -24dB under narration
    sr = 22050
    n = max(1, int(round(total_duration * sr)))
    t = np.linspace(0.0, total_duration, n, endpoint=False)
    pad = (
        0.45 * np.sin(2.0 * np.pi * 130.81 * t)
        + 0.30 * np.sin(2.0 * np.pi * 196.00 * t)
        + 0.25 * np.sin(2.0 * np.pi * 261.63 * t)
    )
    fade_samples = min(n // 4, int(1.5 * sr))
    if fade_samples > 0:
        pad[:fade_samples] *= np.linspace(0.0, 1.0, fade_samples)
        pad[-fade_samples:] *= np.linspace(1.0, 0.0, fade_samples)

    pad_wav = os.path.join(lesson_dir, "ambient_pad.wav")
    pcm = (np.clip(pad, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(pad_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    mixed_wav = os.path.join(lesson_dir, "master_mixed.wav")
    subprocess.run(
        [
            "ffmpeg",
            "-i", master_wav,
            "-i", pad_wav,
            "-filter_complex", "[1:a]volume=-24dB[bg];[0:a][bg]amix=inputs=2:duration=first:normalize=0[outa]",
            "-map", "[outa]",
            "-ar", "22050",
            "-ac", "1",
            "-c:a", "pcm_s16le",
            "-y",
            mixed_wav,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return mixed_wav


def _upload_to_supabase(
    local_mp4: str,
    object_path: str,
    tenant_id: str = "default",
    job_id: str = "course",
    job_token: str = "",
) -> str:
    scripts_dir = os.path.join(REPO_ROOT, "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from upload_to_supabase import upload_single_file

    supabase_url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
    service_key = (
        os.getenv("SUPABASE_SERVICE_KEY")
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or ""
    ).strip()
    bucket = (os.getenv("SUPABASE_STORAGE_BUCKET") or "videos").strip() or "videos"
    return upload_single_file(
        file_path=local_mp4,
        job_id=job_id,
        supabase_url=supabase_url,
        supabase_key=service_key,
        bucket=bucket,
        content_type="video/mp4",
        object_key=object_path,
        tenant_id=tenant_id,
        job_token=job_token,
    )


_BATCH_FALLBACK_KEYS: tuple[str, ...] = (
    "course_project_id",
    "tenant_id",
    "course_title",
    "language",
    "lessons",
    "voice_provider",
    "voice_id",
    "callback_url",
    "bg_music_enabled",
    "storage_path",
    "storage_prefix",
)


def extract_and_export_job_token(payload: dict | None) -> str:
    """Extract jobToken/job_token from env or payload (incl. client_payload) and export JOB_TOKEN."""
    cp = payload.get("client_payload") if isinstance(payload, dict) and isinstance(payload.get("client_payload"), dict) else {}
    src = payload if isinstance(payload, dict) else {}
    tok = str(
        os.getenv("JOB_TOKEN")
        or cp.get("jobToken")
        or cp.get("job_token")
        or src.get("jobToken")
        or src.get("job_token")
        or ""
    ).strip()
    if tok and not os.getenv("JOB_TOKEN"):
        os.environ["JOB_TOKEN"] = tok
    return tok


def normalize_course_payload(payload: dict | None) -> dict:
    """Unwrap client_payload/script_data and fall back to payload['batch'] for missing top-level keys."""
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    if isinstance(out.get("client_payload"), dict):
        out = dict(out["client_payload"])
    if isinstance(out.get("script_data"), dict):
        out = {**out, **out["script_data"]}
    batch = out.get("batch")
    if isinstance(batch, dict):
        for key in _BATCH_FALLBACK_KEYS:
            cur = out.get(key)
            is_missing = cur is None or cur == "" or (key == "lessons" and not cur)
            if is_missing and key in batch and batch[key] is not None:
                out[key] = batch[key]
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Batch Course Video Renderer")
    parser.add_argument("--payload-file", default=None)
    args = parser.parse_args()

    payload = _load_payload(args.payload_file)
    # Export JOB_TOKEN before calling /api/video/job-config (requires both x-webhook-secret + x-job-token)
    extract_and_export_job_token(payload)
    from engine.job_config import hydrate_payload_from_job_config
    payload = hydrate_payload_from_job_config(payload)
    payload = normalize_course_payload(payload)
    extract_and_export_job_token(payload)

    course_project_id = str(payload.get("course_project_id") or "")
    tenant_id = str(payload.get("tenant_id") or "")
    active_job_token = extract_and_export_job_token(payload)
    course_title = str(payload.get("course_title") or "Course")
    language = str(payload.get("language") or "en-IN")
    voice_provider = str(payload.get("voice_provider") or "sarvam")
    voice_id = payload.get("voice_id")
    bg_music_enabled = bool(payload.get("bg_music_enabled", False))
    nextjs_app_url = (os.getenv("NEXTJS_APP_URL") or "").strip()
    callback_url = payload.get("callback_url") or (
        f"{nextjs_app_url.rstrip('/')}/api/course-studio/webhook"
        if nextjs_app_url
        else None
    )
    webhook_secret = (
        payload.get("webhook_secret")
        or os.getenv("WEBHOOK_SECRET")
        or os.getenv("VIDEO_WEBHOOK_SECRET")
    )
    lessons = payload.get("lessons") or []

    print(
        f"Starting course batch: project={course_project_id}, tenant={tenant_id}, "
        f"lang={language}, provider={voice_provider}, lessons={len(lessons)}"
    )
    if not lessons:
        print(
            "ERROR: Course batch has 0 lessons after manifest/job-config hydration; exiting non-zero.",
            flush=True,
        )
        sys.exit(1)

    completed_count = 0
    failed_count = 0

    for idx, lesson in enumerate(lessons):
        lesson_id = str(lesson.get("lesson_id") or f"lesson_{idx + 1}")
        mod_num = lesson.get("module_number", 1)
        les_num = lesson.get("lesson_number", idx + 1)
        lesson_title = str(lesson.get("lesson_title") or lesson.get("title") or f"Lesson {les_num}")
        chapters = lesson.get("chapters") or []

        _post_webhook(
            callback_url,
            webhook_secret,
            {
                "course_project_id": course_project_id,
                "lesson_id": lesson_id,
                "tenant_id": tenant_id,
                "status": "rendering",
            },
            job_token=active_job_token,
        )

        try:
            lesson_dir = os.path.join(WORK_DIR, f"{course_project_id}_{lesson_id}")
            os.makedirs(lesson_dir, exist_ok=True)

            if not chapters:
                chapters = [
                    {
                        "graphic_type": "title_intro",
                        "title": lesson_title,
                        "narration": lesson_title,
                    }
                ]

            audio_files: list[str] = []
            timeline: list[dict] = []
            cursor = 0.0

            for c_idx, ch in enumerate(chapters):
                narration = str(ch.get("narration") or ch.get("text") or "")
                wav_path = os.path.join(lesson_dir, f"ch_{c_idx}.wav")
                _, dur = synthesize_chapter_audio(
                    text=narration,
                    output_path=wav_path,
                    language=language,
                    voice_provider=voice_provider,
                    voice_id=voice_id,
                )
                audio_files.append(wav_path)
                timeline.append(
                    {
                        **ch,
                        "index": c_idx,
                        "narration": narration,
                        "start_sec": cursor,
                        "end_sec": cursor + dur,
                    }
                )
                cursor += dur

            lesson_audio = _build_lesson_audio(audio_files, cursor, lesson_dir, bg_music_enabled)
            out_mp4 = os.path.join(lesson_dir, f"lesson_{mod_num}_{les_num}.mp4")

            _bk = payload.get("brand_kit") if isinstance(payload.get("brand_kit"), dict) else {}
            _include_intro = bool(
                lesson["include_intro"]
                if "include_intro" in lesson
                else payload.get("include_intro", False)
            )
            _include_outro = bool(
                lesson["include_outro"]
                if "include_outro" in lesson
                else payload.get("include_outro", False)
            )
            _next_lesson_title = str(lesson.get("next_lesson_title") or "").strip()
            if not _next_lesson_title and idx + 1 < len(lessons):
                nxt = lessons[idx + 1]
                if isinstance(nxt, dict):
                    _next_lesson_title = str(nxt.get("lesson_title") or nxt.get("title") or "").strip()
            _logo_backdrop = str(
                _bk.get("logo_backdrop")
                or _bk.get("logoBackdrop")
                or payload.get("logo_backdrop")
                or payload.get("logoBackdrop")
                or payload.get("brand_logo_backdrop")
                or "auto"
            ).strip()
            render_lesson_video(
                lesson_meta={
                    "course_title": course_title,
                    "lesson_title": lesson_title,
                    "module_number": mod_num,
                    "lesson_number": les_num,
                    "lesson_index": int(lesson.get("lesson_index") or (idx + 1)),
                    "total_lessons": int(lesson.get("total_lessons") or payload.get("total_lessons") or len(lessons)),
                    "include_intro": _include_intro,
                    "include_outro": _include_outro,
                    "outro_cta": str(lesson.get("outro_cta") or payload.get("outro_cta") or "").strip(),
                    "next_lesson_title": _next_lesson_title,
                    "brand_name": str(_bk.get("brand_name") or payload.get("brand_name") or ""),
                    "logo_backdrop": _logo_backdrop,
                    "primary_color": str(_bk.get("primary_color") or payload.get("primary_color") or ""),
                    "accent_color": str(_bk.get("accent_color") or payload.get("accent_color") or ""),
                    "visual_seed": int(
                        hashlib.sha256(f"{course_project_id}:{lesson_id}".encode("utf-8")).hexdigest()[:8],
                        16,
                    )
                    & 0x7FFFFFFF,
                },
                timeline=timeline,
                audio_path=lesson_audio,
                total_duration=cursor,
                output_path=out_mp4,
            )
            print(
                f"[RenderQA] path=course_engine lang={language} tts_provider={voice_provider} "
                f"sarvam_reason=logged_per_chapter rules_skipped=0 logo_backdrop={_logo_backdrop} "
                f"watermark={bool(_bk.get('brand_name') or payload.get('brand_name'))} "
                f"gamma_condensed=False overlays=0 intro={_include_intro} outro={_include_outro}",
                flush=True,
            )

            # Use traversal-free per-lesson basename & batch course_project_id (bound to jobToken)
            safe_mod = str(mod_num).replace("..", "").replace("/", "").replace("\\", "").strip() or "1"
            safe_les = str(les_num).replace("..", "").replace("/", "").replace("\\", "").strip() or str(idx + 1)
            asset_filename = f"lesson_{safe_mod}_{safe_les}.mp4"
            upload_job_id = course_project_id or str(os.getenv("JOB_ID") or "course")
            video_url = _upload_to_supabase(
                out_mp4,
                asset_filename,
                tenant_id=tenant_id or "default",
                job_id=upload_job_id,
                job_token=active_job_token,
            )

            _post_webhook(
                callback_url,
                webhook_secret,
                {
                    "course_project_id": course_project_id,
                    "lesson_id": lesson_id,
                    "tenant_id": tenant_id,
                    "status": "completed",
                    "video_url": video_url,
                },
                job_token=active_job_token,
                output_path=out_mp4,
            )
            completed_count += 1
        except Exception as exc:
            failed_count += 1
            print(f"ERROR rendering lesson {lesson_id}: {exc}")
            _post_webhook(
                callback_url,
                webhook_secret,
                {
                    "course_project_id": course_project_id,
                    "lesson_id": lesson_id,
                    "tenant_id": tenant_id,
                    "status": "failed",
                    "error_message": str(exc),
                },
                job_token=active_job_token,
            )

    if completed_count == 0:
        print(
            f"ERROR: All {failed_count} course lesson(s) failed to render; exiting non-zero.",
            flush=True,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
