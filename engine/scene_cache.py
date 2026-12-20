"""Deterministic per-scene hashing, parent segment reuse, and cache artifact upload."""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

import requests

from engine.pronunciation import normalize_pronunciation_rules
from engine.version import ENGINE_VERSION

_SCENE_HASH_KEYS = (
    "scene",
    "title",
    "narration",
    "marathi_narration",
    "bullets",
    "kicker",
    "hero_stat",
    "hero_label",
    "visual_type",
    "visual_icon_type",
    "scene_layout",
    "tags",
    "checklist",
    "checklist_items",
    "steps",
    "comparison",
    "chart_bars",
    "chart_data",
    "chart_value",
    "website_url",
    "citations",
    "citation_label",
    "chapter_title",
    "speaker",
    "character_id",
    "character_pose",
    "character_framing",
    "presenter_name",
    "custom_image_url",
    "wiki_image_search",
    "map_location",
    "highlight_stat",
    "graphic_type",
    "vector_graphic",
    "lottie_asset",
    "lottie_loop",
    "template_id",
    "template_version",
    "style_preset",
)


def _sanitize_seg(val: str | None, fallback: str = "default") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(val or "").strip()).strip("_")
    return cleaned or fallback


def compute_audio_hash(
    narration: str,
    voice_id: str,
    language: str,
    pronunciation_rules: list[Any] | dict[str, Any] | None = None,
    tts_provider: str = "edge-tts",
) -> str:
    """Compute sha256 hash for a scene's TTS narration inputs."""
    norm_rules = normalize_pronunciation_rules(pronunciation_rules)
    payload = {
        "narration": str(narration or "").strip(),
        "voice_id": str(voice_id or "").strip(),
        "language": str(language or "mr-IN").strip(),
        "pronunciation_rules": norm_rules,
        "tts_provider": str(tts_provider or "edge-tts").strip().lower(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_visual_hash(
    scene: dict[str, Any],
    theme: dict[str, Any] | str,
    brand_kit: dict[str, Any] | None,
    aspect_ratio: str,
    audio_hash: str,
    engine_version: str = ENGINE_VERSION,
) -> str:
    """Compute sha256 hash for a scene's visual + audio render inputs."""
    scene_subset = {k: scene[k] for k in _SCENE_HASH_KEYS if k in scene and scene[k] is not None}
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    bk_subset = {
        "brand_name": bk.get("brand_name"),
        "handle": bk.get("handle"),
        "primary_color": bk.get("primary_color"),
        "accent_color": bk.get("accent_color"),
        "logo_url": bk.get("logo_url"),
        "outro_tagline": bk.get("outro_tagline"),
        "version": bk.get("version") or bk.get("updated_at"),
    }
    from engine.gsap_template_renderer import get_template_cache_fields

    tpl_id, tpl_ver, tpl_preset = get_template_cache_fields(scene)
    raw_vseed = scene.get("visual_seed") if isinstance(scene, dict) else None
    payload = {
        "scene": scene_subset,
        "theme": theme,
        "brand_kit": bk_subset,
        "aspect_ratio": str(aspect_ratio or "16:9").strip(),
        "engine_version": str(engine_version or ENGINE_VERSION),
        "audio_hash": str(audio_hash or ""),
        "template_key": [tpl_id, tpl_ver, tpl_preset] if tpl_id else None,
        "visual_seed": int(raw_vseed) if isinstance(raw_vseed, int) else None,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fetch_parent_segments_index(
    parent_job_id: str | None,
    *,
    parent_segments_index_url: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch parent job's segments_index.json and index by visual_hash (never raises)."""
    if not parent_job_id and not parent_segments_index_url:
        return {}
    url = str(parent_segments_index_url or "").strip()
    if not url:
        app_url = (os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
        if app_url and parent_job_id:
            tok = (os.environ.get("JOB_TOKEN") or "").strip()
            sec = (os.environ.get("VIDEO_WEBHOOK_SECRET") or os.environ.get("WEBHOOK_SECRET") or "").strip()
            hdrs = {"Accept": "application/json"}
            if tok:
                hdrs["x-job-token"] = tok
            if sec:
                hdrs["x-webhook-secret"] = sec
            try:
                cfg_resp = requests.get(f"{app_url}/api/video/job-config?jobId={parent_job_id}", headers=hdrs, timeout=10)
                if cfg_resp.status_code == 200:
                    cfg = cfg_resp.json()
                    if isinstance(cfg, dict):
                        url = str(cfg.get("segments_index_url") or cfg.get("segmentsIndexUrl") or "").strip()
            except Exception:
                return {}
    if not url:
        return {}

    try:
        resp = requests.get(url, timeout=15)
        if resp.status_code != 200:
            return {}
        data = resp.json()
        segs = data.get("segments") if isinstance(data, dict) else None
        if not isinstance(segs, list):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for item in segs:
            if isinstance(item, dict) and item.get("visual_hash"):
                out[str(item["visual_hash"])] = item
        return out
    except Exception:
        return {}


def _download_cached_file(url: str, dst_path: str) -> bool:
    if not url or not str(url).strip():
        return False
    try:
        resp = requests.get(str(url).strip(), timeout=30, stream=True)
        if resp.status_code != 200:
            return False
        os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
        with open(dst_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    fh.write(chunk)
        return os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0
    except Exception:
        return False


def try_reuse_cached_segment(
    visual_hash: str,
    parent_index: dict[str, dict[str, Any]],
    out_dir: str,
    idx: int,
) -> dict[str, Any] | None:
    """Download segment.mp4, audio.wav, and words.json if present in parent_index; else None."""
    entry = parent_index.get(visual_hash)
    if not isinstance(entry, dict):
        return None
    seg_url = str(entry.get("segment_url") or "").strip()
    aud_url = str(entry.get("audio_url") or "").strip()
    wrd_url = str(entry.get("words_url") or "").strip()
    if not (seg_url and aud_url and wrd_url):
        return None

    seg_dir = os.path.join(out_dir, f"cached_{idx:02d}_{visual_hash[:12]}")
    seg_mp4 = os.path.join(seg_dir, "segment.mp4")
    aud_wav = os.path.join(seg_dir, "audio.wav")
    wrd_json = os.path.join(seg_dir, "words.json")

    if (
        _download_cached_file(seg_url, seg_mp4)
        and _download_cached_file(aud_url, aud_wav)
        and _download_cached_file(wrd_url, wrd_json)
    ):
        try:
            words = json.load(open(wrd_json, encoding="utf-8"))
            if not isinstance(words, list):
                words = []
        except Exception:
            words = []
        return {
            "visual_hash": visual_hash,
            "segment_mp4": seg_mp4,
            "audio_wav": aud_wav,
            "words_json": wrd_json,
            "words": words,
            "segment_url": seg_url,
            "audio_url": aud_url,
            "words_url": wrd_url,
            "reused": True,
        }
    return None


def upload_scene_segment_artifacts(
    *,
    tenant_id: str,
    job_id: str,
    visual_hash: str,
    segment_mp4: str,
    audio_wav: str,
    words_json: str,
) -> dict[str, Any]:
    """Upload newly rendered segment.mp4, audio.wav, and words.json to tenants/{tenantId}/cache/{visual_hash}/."""
    from upload_to_supabase import upload_single_file

    safe_t = _sanitize_seg(tenant_id, "default")
    prefix = f"tenants/{safe_t}/cache/{visual_hash}"
    seg_url = upload_single_file(segment_mp4, job_id, content_type="video/mp4", object_key=f"{prefix}/segment.mp4", tenant_id=safe_t)
    aud_url = upload_single_file(audio_wav, job_id, content_type="audio/wav", object_key=f"{prefix}/audio.wav", tenant_id=safe_t)
    wrd_url = upload_single_file(words_json, job_id, content_type="application/json", object_key=f"{prefix}/words.json", tenant_id=safe_t)
    return {
        "visual_hash": visual_hash,
        "segment_url": seg_url,
        "audio_url": aud_url,
        "words_url": wrd_url,
        "reused": False,
    }


def upload_segments_index(
    *,
    tenant_id: str,
    job_id: str,
    segments: list[dict[str, Any]],
    work_dir: str,
) -> str:
    """Write and upload segments_index.json for downstream single-scene edits."""
    from upload_to_supabase import upload_single_file

    os.makedirs(work_dir, exist_ok=True)
    idx_path = os.path.join(work_dir, "segments_index.json")
    with open(idx_path, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "job_id": job_id,
                "tenant_id": tenant_id,
                "engine_version": ENGINE_VERSION,
                "segments": segments,
            },
            fh,
            indent=2,
            ensure_ascii=False,
        )
    safe_t = _sanitize_seg(tenant_id, "default")
    safe_j = _sanitize_seg(job_id, "job")
    return upload_single_file(
        idx_path,
        job_id,
        content_type="application/json",
        object_key=f"tenants/{safe_t}/jobs/{safe_j}/segments_index.json",
        tenant_id=safe_t,
    )


def try_reuse_source_visual_asset(
    source_assets: list[Any] | None,
    scene_index: int,
    out_dir: str,
) -> str | None:
    """Download/reuse one scene's visual asset from source_visual_assets; return None on miss."""
    if not isinstance(source_assets, list) or scene_index < 0 or scene_index >= len(source_assets):
        return None
    entry = source_assets[scene_index]
    local_path = ""
    url = ""
    if isinstance(entry, str):
        url = entry.strip()
    elif isinstance(entry, dict):
        local_path = str(entry.get("local_path") or "").strip()
        url = str(
            entry.get("visual_url")
            or entry.get("url")
            or entry.get("broll_url")
            or entry.get("image_url")
            or entry.get("segment_url")
            or ""
        ).strip()

    if local_path and os.path.isfile(local_path) and os.path.getsize(local_path) > 0:
        return local_path
    if not url or not url.startswith(("http://", "https://")):
        print(f"[MultilangReuse] Scene {scene_index} has no valid cached visual URL; regenerating scene visual.", flush=True)
        return None

    clean_path = url.split("?", 1)[0]
    ext = os.path.splitext(clean_path)[1].lower()
    if ext not in (".mp4", ".mov", ".webm", ".png", ".jpg", ".jpeg", ".webp"):
        ext = ".mp4"
    dst_path = os.path.join(out_dir, f"reused_visual_{scene_index:02d}{ext}")
    if _download_cached_file(url, dst_path):
        return dst_path
    print(f"[MultilangReuse] Scene {scene_index} cached visual download failed; regenerating scene visual.", flush=True)
    return None
