"""Pixabay Videos & Photos API client with /tmp response caching and orientation matching."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import requests

PIXABAY_VIDEO_API = "https://pixabay.com/api/videos/"
PIXABAY_IMAGE_API = "https://pixabay.com/api/"
USER_AGENT = "MahapreneurVideoEngine/2.0"


def resolve_pixabay_api_key(payload: dict[str, Any] | None = None) -> str:
    """Resolve PIXABAY_API_KEY from optional payload.api_keys or environment."""
    key = ""
    if isinstance(payload, dict):
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        for src in (payload, data):
            api_keys = src.get("api_keys")
            if isinstance(api_keys, dict) and api_keys.get("pixabay_api_key"):
                key = str(api_keys["pixabay_api_key"]).strip()
                break
    if not key:
        key = (os.environ.get("PIXABAY_API_KEY") or "").strip()
    if key and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{key}")
    return key


def _cached_get(
    endpoint: str,
    params: dict[str, Any],
    cache_tag: str,
    cache_dir: str = "/tmp/pixabay_cache",
) -> dict[str, Any]:
    """Perform GET with local /tmp JSON caching to stay within Pixabay 100 req/60s limit."""
    os.makedirs(cache_dir, exist_ok=True)
    digest = hashlib.sha256(f"{cache_tag}|{params.get('q')}|{params.get('orientation')}|{params.get('per_page')}".encode("utf-8")).hexdigest()[:20]
    cache_file = Path(cache_dir) / f"{cache_tag}_{digest}.json"
    if cache_file.is_file():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    resp = requests.get(
        endpoint,
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Pixabay API HTTP {resp.status_code}: {resp.text[:160]}")
    data = resp.json()
    try:
        cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return data


def search_pixabay_videos(
    query: str,
    api_key: str,
    orientation: str = "horizontal",
    per_page: int = 8,
    cache_dir: str = "/tmp/pixabay_cache",
) -> list[dict[str, Any]]:
    """Search Pixabay Videos API with orientation ('vertical' | 'horizontal')."""
    if not api_key or not query:
        return []
    norm_orient = "vertical" if orientation in ("vertical", "portrait") else "horizontal"
    data = _cached_get(
        PIXABAY_VIDEO_API,
        {"key": api_key, "q": query, "orientation": norm_orient, "per_page": per_page},
        cache_tag="vid",
        cache_dir=cache_dir,
    )
    hits = data.get("hits")
    return list(hits) if isinstance(hits, list) else []


def search_pixabay_images(
    query: str,
    api_key: str,
    orientation: str = "horizontal",
    per_page: int = 8,
    cache_dir: str = "/tmp/pixabay_cache",
) -> list[dict[str, Any]]:
    """Search Pixabay Images API with image_type=photo and orientation matching."""
    if not api_key or not query:
        return []
    norm_orient = "vertical" if orientation in ("vertical", "portrait") else "horizontal"
    data = _cached_get(
        PIXABAY_IMAGE_API,
        {
            "key": api_key,
            "q": query,
            "image_type": "photo",
            "orientation": norm_orient,
            "per_page": per_page,
        },
        cache_tag="img",
        cache_dir=cache_dir,
    )
    hits = data.get("hits")
    return list(hits) if isinstance(hits, list) else []


def select_best_pixabay_video_url(hit: dict[str, Any], target_width: int, target_height: int) -> str:
    """Pick the best >=720p medium/large MP4 rendition matching target aspect ratio."""
    videos = hit.get("videos") if isinstance(hit, dict) else None
    if not isinstance(videos, dict):
        return ""

    candidates: list[tuple[int, int, str]] = []
    for tier in ("large", "medium", "small", "tiny"):
        info = videos.get(tier)
        if not isinstance(info, dict):
            continue
        url = str(info.get("url") or "").strip()
        w = int(info.get("width") or 0)
        h = int(info.get("height") or 0)
        if url:
            candidates.append((w, h, url))

    if not candidates:
        return ""

    hd_cands = [c for c in candidates if max(c[0], c[1]) >= 720]
    pool = hd_cands if hd_cands else candidates
    pool.sort(key=lambda c: abs(c[0] - target_width) + abs(c[1] - target_height))
    return pool[0][2]
