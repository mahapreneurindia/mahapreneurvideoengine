"""Unified fal.ai UGC Digital Clone & 3D Cartoon Mascot client (LatentSync + Kling Avatar v2)."""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

FAL_QUEUE_BASE = "https://queue.fal.run"
LATENTSYNC_MODEL = "fal-ai/latentsync"
KLING_AVATAR_MODEL = "fal-ai/kling-video/ai-avatar/v2/standard"

DEFAULT_MAX_AVATAR_SECONDS = 20.0
HARD_MAX_AVATAR_SECONDS = 45.0


def resolve_fal_api_key(payload: dict[str, Any] | None = None, ugc_config: dict[str, Any] | None = None) -> str:
    """Resolve FAL_API_KEY from secure job config or env, masking it in CI logs."""
    key = ""
    if isinstance(ugc_config, dict):
        key = str(ugc_config.get("fal_api_key") or "").strip()
    if not key and isinstance(payload, dict):
        key = str(payload.get("fal_api_key") or "").strip()
    if not key:
        key = os.environ.get("FAL_API_KEY", "").strip()
    if key and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{key}")
    return key


def resolve_avatar_for_scene(scene: dict[str, Any], ugc_config: dict[str, Any]) -> dict[str, Any]:
    """Select primary or secondary avatar slot for a scene."""
    slot = str(scene.get("speaker_slot") or "primary").strip().lower()
    primary = ugc_config.get("primary_avatar") if isinstance(ugc_config.get("primary_avatar"), dict) else {}
    secondary = ugc_config.get("secondary_avatar") if isinstance(ugc_config.get("secondary_avatar"), dict) else {}
    if slot == "secondary" and secondary.get("media_url"):
        return secondary
    return primary


def build_kling_prompt(avatar: dict[str, Any]) -> str:
    """Build talking expression prompt tuned by avatar style_hint."""
    explicit = str(avatar.get("expression_prompt") or "").strip()
    if explicit:
        return explicit
    hint = str(avatar.get("style_hint") or "realistic").strip().lower()
    if hint == "3d_cartoon":
        return (
            "Lively 3D animated cartoon facial expressions, raised eyebrows, crisp lip sync, "
            "and energetic storytelling gestures."
        )
    return "Expressive natural talking gesture, warm eye contact, subtle head nods, and clean realistic lip sync."


def select_fal_model_for_avatar(avatar: dict[str, Any]) -> str:
    """Route video -> fal-ai/latentsync, image -> fal-ai/kling-video/ai-avatar/v2/standard."""
    media_type = str(avatar.get("media_type") or "image").strip().lower()
    return LATENTSYNC_MODEL if media_type == "video" else KLING_AVATAR_MODEL


def clamp_max_avatar_seconds(ugc_config: dict[str, Any] | None) -> float:
    raw = (ugc_config or {}).get("max_avatar_seconds", DEFAULT_MAX_AVATAR_SECONDS)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = DEFAULT_MAX_AVATAR_SECONDS
    return max(0.0, min(HARD_MAX_AVATAR_SECONDS, val))


def stage_audio_to_supabase(wav_path: str, job_id: str, scene_index: int) -> tuple[str | None, str | None]:
    """Upload temporary scene WAV to Supabase Storage for fal.ai access; returns (public_url, object_path)."""
    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    supabase_key = (os.environ.get("SUPABASE_SERVICE_KEY") or "").strip()
    bucket = (os.environ.get("SUPABASE_STORAGE_BUCKET") or "media").strip() or "media"
    if not supabase_url or not supabase_key or not os.path.isfile(wav_path):
        return None, None

    safe_job = "".join(c for c in (job_id or "default") if c.isalnum() or c in "-_") or "default"
    object_path = f"temp-ugc-audio/{safe_job}/scene_{scene_index:02d}.wav"
    endpoint = f"{supabase_url}/storage/v1/object/{bucket}/{object_path}"
    headers = {
        "Authorization": f"Bearer {supabase_key}",
        "apikey": supabase_key,
        "Content-Type": "audio/wav",
        "x-upsert": "true",
    }
    try:
        with open(wav_path, "rb") as fh:
            resp = requests.post(endpoint, headers=headers, data=fh, timeout=45)
        if resp.status_code not in (200, 201):
            resp = requests.put(endpoint, headers=headers, data=open(wav_path, "rb"), timeout=45)
        if resp.status_code in (200, 201):
            pub_url = f"{supabase_url}/storage/v1/object/public/{bucket}/{object_path}"
            return pub_url, object_path
        print(f"UGC temp audio stage failed ({resp.status_code})")
    except Exception as exc:
        print(f"UGC temp audio stage error: {exc}")
    return None, None


def cleanup_staged_audio(object_paths: list[str]) -> None:
    """Remove temporary staged audio files from Supabase Storage."""
    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    supabase_key = (os.environ.get("SUPABASE_SERVICE_KEY") or "").strip()
    bucket = (os.environ.get("SUPABASE_STORAGE_BUCKET") or "media").strip() or "media"
    if not supabase_url or not supabase_key or not object_paths:
        return
    headers = {"Authorization": f"Bearer {supabase_key}", "apikey": supabase_key}
    for obj_path in object_paths:
        if not obj_path:
            continue
        try:
            requests.delete(f"{supabase_url}/storage/v1/object/{bucket}/{obj_path}", headers=headers, timeout=15)
        except Exception:
            pass


def download_product_media(url: str, work_dir: str, scene_index: int) -> str | None:
    """Download validated HTTPS product_media_url (MP4/PNG/JPG) once into workspace."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme.lower() != "https":
        return None
    ext = Path(parsed.path).suffix.lower()
    if ext not in (".mp4", ".png", ".jpg", ".jpeg", ".webp"):
        return None

    cache_dir = Path(work_dir) / "product_media"
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    out_path = cache_dir / f"prod_{scene_index:02d}_{digest}{ext}"
    if out_path.is_file() and out_path.stat().st_size > 256:
        return str(out_path)
    try:
        resp = requests.get(url, timeout=20, stream=True)
        if resp.status_code != 200:
            return None
        with open(out_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    fh.write(chunk)
        return str(out_path) if out_path.stat().st_size > 256 else None
    except Exception as exc:
        print(f"Product media download skipped ({exc})")
        return None


def generate_ugc_avatar_clip(
    avatar: dict[str, Any],
    wav_path: str,
    audio_url: str,
    out_mp4: str,
    work_dir: str,
    fal_api_key: str,
) -> str | None:
    """Call fal.ai Queue REST API for LatentSync or Kling Avatar v2 with disk caching."""
    media_url = str(avatar.get("media_url") or "").strip()
    if not fal_api_key or not media_url or not audio_url or not os.path.isfile(wav_path):
        return None

    model_id = select_fal_model_for_avatar(avatar)
    audio_bytes = Path(wav_path).read_bytes()
    cache_key = hashlib.sha256(f"{model_id}|{media_url}".encode("utf-8") + audio_bytes).hexdigest()[:24]
    cache_dir = Path(work_dir) / "ugc_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_mp4 = cache_dir / f"{cache_key}.mp4"
    if cached_mp4.is_file() and cached_mp4.stat().st_size > 1024:
        shutil.copyfile(cached_mp4, out_mp4)
        return out_mp4

    headers = {"Authorization": f"Key {fal_api_key}", "Content-Type": "application/json"}
    if model_id == LATENTSYNC_MODEL:
        req_body: dict[str, Any] = {"video_url": media_url, "audio_url": audio_url}
        max_wait_sec = 240.0
    else:
        req_body = {
            "image_url": media_url,
            "audio_url": audio_url,
            "prompt": build_kling_prompt(avatar),
        }
        max_wait_sec = 360.0

    try:
        submit = requests.post(f"{FAL_QUEUE_BASE}/{model_id}", json=req_body, headers=headers, timeout=30)
        if submit.status_code not in (200, 201, 202):
            print(f"fal.ai submit failed ({model_id}, HTTP {submit.status_code}): {submit.text[:180]}")
            return None
        qdata = submit.json()
        status_url = qdata.get("status_url")
        response_url = qdata.get("response_url")
        if not status_url or not response_url:
            return None

        deadline = time.monotonic() + max_wait_sec
        delay = 4.0
        while time.monotonic() < deadline:
            time.sleep(delay)
            st_resp = requests.get(status_url, headers={"Authorization": f"Key {fal_api_key}"}, timeout=20)
            if st_resp.status_code not in (200, 202):
                delay = min(6.0, delay + 0.5)
                continue
            st_json = st_resp.json()
            state = str(st_json.get("status") or "").upper()
            if state == "COMPLETED":
                res_resp = requests.get(response_url, headers={"Authorization": f"Key {fal_api_key}"}, timeout=30)
                if res_resp.status_code != 200:
                    return None
                res_json = res_resp.json()
                video_obj = res_json.get("video") if isinstance(res_json.get("video"), dict) else {}
                out_url = video_obj.get("url") or (res_json.get("output") or {}).get("url") or res_json.get("url")
                if not out_url:
                    return None
                dl = requests.get(out_url, timeout=60, stream=True)
                if dl.status_code != 200:
                    return None
                with open(cached_mp4, "wb") as fh:
                    for chunk in dl.iter_content(chunk_size=65536):
                        if chunk:
                            fh.write(chunk)
                shutil.copyfile(cached_mp4, out_mp4)
                try:
                    import wave
                    from engine.telemetry import inc_usage
                    dur_s = 0.0
                    try:
                        with wave.open(wav_path, "rb") as wf:
                            dur_s = wf.getnframes() / float(wf.getframerate() or 22050)
                    except Exception:
                        dur_s = 0.0
                    inc_usage("fal_seconds", dur_s if dur_s > 0 else 5.0)
                except Exception:
                    pass
                return out_mp4
            if state in ("FAILED", "CANCELLED", "ERROR"):
                print(f"fal.ai job failed ({model_id}): {st_json}")
                return None
            delay = min(6.0, delay + 0.5)

        print(f"fal.ai job timed out after {max_wait_sec}s ({model_id})")
    except Exception as exc:
        print(f"fal.ai request error ({model_id}): {exc}")
    return None
