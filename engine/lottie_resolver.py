"""Lottie (.json / .lottie) manifest & validated HTTPS asset resolver."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
MOTION_ENGINE_DIR = REPO_ROOT / "motion_engine"
LOTTIE_ASSETS_DIR = MOTION_ENGINE_DIR / "assets" / "lottie"
LOTTIE_MANIFEST_PATH = LOTTIE_ASSETS_DIR / "manifest.json"
REMOTE_CACHE_ROOT = LOTTIE_ASSETS_DIR / "remote_cache"
MAX_LOTTIE_BYTES = 2 * 1024 * 1024  # 2 MB cap

PROP_TO_LOTTIE_KEY: dict[str, str] = {
    "rupee": "rupee_growth",
    "document": "document_scan",
    "bank": "bank_building",
    "farm": "agri_sprout",
    "dairy": "agri_sprout",
    "poultry": "agri_sprout",
    "shield": "approval_stamp",
    "chart": "rupee_growth",
    "megaphone": "alert_pulse",
}


def load_lottie_manifest() -> dict[str, str]:
    """Load semantic key -> filename mapping from motion_engine/assets/lottie/manifest.json."""
    if not LOTTIE_MANIFEST_PATH.is_file():
        return {}
    try:
        data = json.loads(LOTTIE_MANIFEST_PATH.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _to_rel_path(target: Path, base_dir: Path | None) -> str:
    if base_dir is None:
        base_dir = MOTION_ENGINE_DIR / "compositions" / "2d"
    try:
        return os.path.relpath(target, base_dir).replace("\\", "/")
    except ValueError:
        return target.as_posix()


def _download_remote_lottie(url: str, job_id: str) -> Path | None:
    """Download an HTTPS .json or .lottie file once per job (<= 2 MB)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme.lower() != "https":
        return None
    ext = Path(parsed.path).suffix.lower()
    if ext not in (".json", ".lottie"):
        return None

    safe_job = "".join(c for c in (job_id or "default") if c.isalnum() or c in "-_") or "default"
    cache_dir = REMOTE_CACHE_ROOT / safe_job
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    out_file = cache_dir / f"remote_{digest}{ext}"
    if out_file.is_file() and 0 < out_file.stat().st_size <= MAX_LOTTIE_BYTES:
        return out_file

    try:
        resp = requests.get(url, timeout=10, stream=True)
        if resp.status_code != 200:
            print(f"Lottie remote skipped (HTTP {resp.status_code}): {url}")
            return None
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=32768):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_LOTTIE_BYTES:
                print(f"Lottie remote skipped (exceeds {MAX_LOTTIE_BYTES} bytes): {url}")
                return None
            chunks.append(chunk)
        if total == 0:
            return None
        raw = b"".join(chunks)
        if ext == ".json":
            json.loads(raw.decode("utf-8"))
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(raw)
        return out_file
    except Exception as exc:
        print(f"Lottie remote download failed ({exc}): {url}")
        return None


def resolve_lottie_asset(
    lottie_asset: str | None = None,
    prop: str | None = None,
    job_id: str = "default",
    composition_dir: Path | None = None,
) -> dict[str, Any]:
    """Resolve a manifest key, local filename, or HTTPS .json/.lottie URL to a relative path."""
    manifest = load_lottie_manifest()
    explicit_raw = str(lottie_asset or "").strip()

    if explicit_raw:
        # 1. Manifest key
        if explicit_raw in manifest:
            candidate = LOTTIE_ASSETS_DIR / manifest[explicit_raw]
            if candidate.is_file():
                return {
                    "lottie_key": explicit_raw,
                    "lottie_path": _to_rel_path(candidate, composition_dir),
                    "is_explicit": True,
                }

        # 2. Local filename inside motion_engine/assets/lottie/
        if not explicit_raw.startswith(("http://", "https://")):
            local_cand = (LOTTIE_ASSETS_DIR / explicit_raw).resolve()
            if (
                local_cand.is_file()
                and local_cand.parent == LOTTIE_ASSETS_DIR.resolve()
                and local_cand.suffix.lower() in (".json", ".lottie")
                and local_cand.stat().st_size <= MAX_LOTTIE_BYTES
            ):
                return {
                    "lottie_key": local_cand.stem,
                    "lottie_path": _to_rel_path(local_cand, composition_dir),
                    "is_explicit": True,
                }

        # 3. Validated HTTPS .json / .lottie URL
        if explicit_raw.startswith("https://"):
            downloaded = _download_remote_lottie(explicit_raw, job_id=job_id)
            if downloaded is not None:
                return {
                    "lottie_key": downloaded.stem,
                    "lottie_path": _to_rel_path(downloaded, composition_dir),
                    "is_explicit": True,
                }

    # Fallback: map scene.prop -> built-in manifest key
    prop_key = str(prop or "").strip().lower()
    mapped_key = PROP_TO_LOTTIE_KEY.get(prop_key, "document_scan")
    filename = manifest.get(mapped_key)
    if filename:
        candidate = LOTTIE_ASSETS_DIR / filename
        if candidate.is_file():
            return {
                "lottie_key": mapped_key,
                "lottie_path": _to_rel_path(candidate, composition_dir),
                "is_explicit": False,
            }

    return {"lottie_key": "", "lottie_path": "", "is_explicit": False}


def resolve_brand_lottie_urls(
    brand_kit: dict[str, Any] | None,
    job_id: str = "default",
    composition_dir: Path | None = None,
) -> dict[str, str]:
    """Resolve optional brand_kit.intro_lottie_url and cta_lottie_url into local paths."""
    if not isinstance(brand_kit, dict):
        return {}
    out: dict[str, str] = {}
    for field in ("intro_lottie_url", "cta_lottie_url"):
        val = str(brand_kit.get(field) or "").strip()
        if val:
            res = resolve_lottie_asset(val, prop=None, job_id=job_id, composition_dir=composition_dir)
            if res.get("lottie_path"):
                out[field.replace("_url", "_path")] = res["lottie_path"]
    return out
