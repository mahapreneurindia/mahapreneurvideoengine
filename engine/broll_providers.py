"""Multi-tier B-roll provider chain: Coverr -> Wikimedia Commons -> Openverse -> Unsplash -> Gemini."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import requests

USER_AGENT = "MahapreneurVideoEngine/1.0 (contact@mahapreneur.in)"
COMMONS_API_URL = "https://commons.wikimedia.org/w/api.php"
OPENVERSE_API_URL = "https://api.openverse.org/v1/images/"
COVERR_API_URL = "https://api.coverr.co/videos"
UNSPLASH_API_URL = "https://api.unsplash.com/search/photos"
GEMINI_IMAGE_MODELS = ("gemini-3.1-flash-image-preview", "gemini-3.1-flash-image")
GEMINI_IMAGE_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_IMAGE_MODELS[0]}:generateContent"
GEMINI_TEXT_FALLBACK_MODELS = ["gemini-3.8-flash", "gemini-3.1-flash-lite-preview", "gemini-2.5-flash"]

_BAD_COMMONS_TERMS = (
    "svg", "icon", "logo", "diagram", "chart", "flag_of", "coat_of_arms", "locator", "map_of",
    "ceremony", "president", "minister", "inauguration", "parade", "military", "army",
    "embassy", "parliament", "speech", "conference", "summit", "treaty", "signing", "monument", "statue",
)


def _cached_json_get(
    url: str,
    params: dict[str, Any],
    headers: dict[str, str],
    cache_tag: str,
    cache_dir: str = "/tmp/broll_cache",
) -> dict[str, Any]:
    os.makedirs(cache_dir, exist_ok=True)
    key_raw = f"{cache_tag}|{url}|{sorted(params.items())}"
    digest = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:20]
    cache_path = Path(cache_dir) / f"{cache_tag}_{digest}.json"
    if cache_path.is_file():
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    req_headers = {"User-Agent": USER_AGENT, **headers}
    resp = requests.get(url, params=params, headers=req_headers, timeout=15)
    if resp.status_code != 200:
        raise RuntimeError(f"{cache_tag} HTTP {resp.status_code}: {resp.text[:160]}")
    data = resp.json()
    try:
        cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return data


def search_coverr_videos(
    query: str,
    api_key: str,
    orientation: str = "landscape",
    cache_dir: str = "/tmp/broll_cache",
) -> list[dict[str, Any]]:
    """Tier 1: Query Coverr Video API (requires COVERR_API_KEY)."""
    if not api_key or not query:
        return []
    data = _cached_json_get(
        COVERR_API_URL,
        {"query": query, "page_size": 8},
        headers={"Authorization": f"Bearer {api_key}"},
        cache_tag="coverr",
        cache_dir=cache_dir,
    )
    hits = data.get("hits") or data.get("videos") or []
    out: list[dict[str, Any]] = []
    want_portrait = orientation in ("portrait", "vertical")
    for h in hits:
        if not isinstance(h, dict):
            continue
        urls = h.get("urls") if isinstance(h.get("urls"), dict) else {}
        mp4 = str(urls.get("mp4") or urls.get("mp4_download") or urls.get("mp4_preview") or "").strip()
        if not mp4:
            continue
        w = int(h.get("width") or 0)
        ht = int(h.get("height") or 0)
        if w and ht and want_portrait and w > ht * 1.3:
            continue
        out.append({"id": f"cv_{h.get('id', len(out))}", "kind": "video", "url": mp4, "width": w, "height": ht})
    return out


def search_wikimedia_media(
    query: str,
    min_width: int = 800,
    cache_dir: str = "/tmp/broll_cache",
) -> list[dict[str, Any]]:
    """Tier 2 (Zero-Key): Search Wikimedia Commons for free MP4/WebM videos, then high-res photos."""
    if not query:
        return []
    results: list[dict[str, Any]] = []
    for search_prefix, min_w, kind in (
        ("filetype:video", 640, "video"),
        ("filetype:bitmap", min_width, "image"),
    ):
        try:
            data = _cached_json_get(
                COMMONS_API_URL,
                {
                    "action": "query",
                    "format": "json",
                    "generator": "search",
                    "gsrnamespace": "6",
                    "gsrsearch": f"{search_prefix} {query}",
                    "gsrlimit": "8",
                    "prop": "imageinfo",
                    "iiprop": "url|size|mime|extmetadata",
                },
                headers={},
                cache_tag=f"wiki_{kind}",
                cache_dir=cache_dir,
            )
            pages = (data.get("query") or {}).get("pages") or {}
            for page_id, page in pages.items():
                title_low = str(page.get("title") or "").lower()
                if any(bad in title_low for bad in _BAD_COMMONS_TERMS):
                    continue
                infos = page.get("imageinfo") or []
                if not infos:
                    continue
                ii = infos[0]
                mime = str(ii.get("mime") or "").lower()
                url = str(ii.get("url") or "").strip()
                w = int(ii.get("width") or 0)
                if not url or w < min_w:
                    continue
                if kind == "video" and mime in ("video/mp4", "video/webm"):
                    results.append({"id": f"wm_v_{page_id}", "kind": "video", "url": url, "mime": mime, "width": w})
                elif kind == "image" and mime in ("image/jpeg", "image/png", "image/webp"):
                    results.append({"id": f"wm_p_{page_id}", "kind": "image", "url": url, "mime": mime, "width": w})
        except Exception as exc:
            print(f"Wikimedia {kind} search warning for '{query}': {exc}")
    return results


def search_openverse_images(
    query: str,
    min_width: int = 800,
    cache_dir: str = "/tmp/broll_cache",
) -> list[dict[str, Any]]:
    """Tier 3 (Zero-Key): Query Openverse public image API anonymously."""
    if not query:
        return []
    data = _cached_json_get(
        OPENVERSE_API_URL,
        {"q": query, "page_size": 8},
        headers={},
        cache_tag="openverse",
        cache_dir=cache_dir,
    )
    out: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        w = int(item.get("width") or 0)
        if not url or (w and w < min_width):
            continue
        low = url.lower().split("?")[0]
        if low.endswith((".svg", ".gif")):
            continue
        out.append({"id": f"ov_{item.get('id', len(out))}", "kind": "image", "url": url, "width": w})
    return out


def search_unsplash_photos(
    query: str,
    api_key: str,
    orientation: str = "landscape",
    cache_dir: str = "/tmp/broll_cache",
) -> list[dict[str, Any]]:
    """Tier 4: Query Unsplash Search API (requires UNSPLASH_ACCESS_KEY)."""
    if not api_key or not query:
        return []
    norm_orient = "portrait" if orientation in ("portrait", "vertical") else "landscape"
    data = _cached_json_get(
        UNSPLASH_API_URL,
        {"query": query, "orientation": norm_orient, "per_page": 8},
        headers={"Authorization": f"Client-ID {api_key}"},
        cache_tag="unsplash",
        cache_dir=cache_dir,
    )
    out: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        urls = item.get("urls") if isinstance(item.get("urls"), dict) else {}
        url = str(urls.get("regular") or urls.get("full") or "").strip()
        if url:
            out.append({"id": f"us_{item.get('id', len(out))}", "kind": "image", "url": url})
    return out


def generate_gemini_scene_still(
    visual_cue: str,
    api_key: str,
    aspect_ratio: str = "16:9",
    out_img: str = "",
) -> str | None:
    """Tier 5: Generate a text-free photorealistic scene still via Gemini 3.1 Flash Image (with fallback)."""
    if not api_key or not visual_cue or not out_img:
        return None
    ar = "9:16" if aspect_ratio == "9:16" else "16:9"
    prompt = (
        f"Photorealistic editorial photograph of {visual_cue}. "
        f"Aspect ratio {ar}. Clean natural lighting, Indian context, no text, no watermarks, no logos."
    )
    for model_id in GEMINI_IMAGE_MODELS:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        try:
            resp = requests.post(
                f"{endpoint}?key={api_key}",
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseModalities": ["IMAGE"]},
                },
                timeout=45,
            )
            if resp.status_code != 200:
                print(f"Gemini still ({model_id}) skipped (HTTP {resp.status_code}): {resp.text[:160]}")
                continue
            cands = resp.json().get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            b64 = ""
            for p in parts:
                inline = p.get("inlineData") or p.get("inline_data") or {}
                if inline.get("data"):
                    b64 = inline["data"]
                    break
            if not b64:
                continue
            os.makedirs(os.path.dirname(os.path.abspath(out_img)), exist_ok=True)
            Path(out_img).write_bytes(base64.b64decode(b64))
            if os.path.getsize(out_img) > 512:
                return out_img
        except Exception as exc:
            print(f"Gemini still ({model_id}) skipped ({exc})")
    return None
