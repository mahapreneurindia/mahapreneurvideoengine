"""CPU-safe Three.js .glb 3D cutaway asset resolver with validated HTTPS download."""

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
ASSETS_3D_DIR = MOTION_ENGINE_DIR / "assets" / "3d"
MANIFEST_3D_PATH = ASSETS_3D_DIR / "manifest.json"
REMOTE_3D_CACHE_ROOT = ASSETS_3D_DIR / "remote_cache"
MAX_GLB_BYTES = 8 * 1024 * 1024  # 8 MB cap


def load_3d_manifest() -> dict[str, dict[str, str]]:
    """Load 3D cutaway subject manifest from motion_engine/assets/3d/manifest.json."""
    if not MANIFEST_3D_PATH.is_file():
        return {}
    try:
        data = json.loads(MANIFEST_3D_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _to_rel_path(target: Path, base_dir: Path | None) -> str:
    if base_dir is None:
        base_dir = MOTION_ENGINE_DIR / "compositions" / "25d"
    try:
        return os.path.relpath(target, base_dir).replace("\\", "/")
    except ValueError:
        return target.as_posix()


def _download_remote_glb(url: str, job_id: str) -> Path | None:
    """Download an HTTPS .glb file once per job (<= 8 MB)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme.lower() != "https":
        return None
    if Path(parsed.path).suffix.lower() != ".glb":
        return None

    safe_job = "".join(c for c in (job_id or "default") if c.isalnum() or c in "-_") or "default"
    cache_dir = REMOTE_3D_CACHE_ROOT / safe_job
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    out_file = cache_dir / f"model_{digest}.glb"
    if out_file.is_file() and 0 < out_file.stat().st_size <= MAX_GLB_BYTES:
        return out_file

    try:
        resp = requests.get(url, timeout=12, stream=True)
        if resp.status_code != 200:
            print(f"3D .glb remote skipped (HTTP {resp.status_code}): {url}")
            return None
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_GLB_BYTES:
                print(f"3D .glb remote skipped (exceeds {MAX_GLB_BYTES} bytes): {url}")
                return None
            chunks.append(chunk)
        if total < 12:
            return None
        raw = b"".join(chunks)
        if raw[:4] != b"glTF":
            print(f"3D .glb remote skipped (invalid glTF header): {url}")
            return None
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(raw)
        return out_file
    except Exception as exc:
        print(f"3D .glb remote download failed ({exc}): {url}")
        return None


def resolve_model_3d(
    model_3d: str | None = None,
    cutaway_subject: str | None = None,
    job_id: str = "default",
    composition_dir: Path | None = None,
) -> dict[str, Any]:
    """Resolve a 3D manifest key, local .glb, or HTTPS .glb URL."""
    manifest = load_3d_manifest()
    raw = str(model_3d or "").strip()
    subject = str(cutaway_subject or "vault_finance").strip()

    if raw:
        if raw in manifest:
            entry = manifest[raw]
            glb_name = entry.get("glb") or ""
            glb_path = ASSETS_3D_DIR / glb_name if glb_name else None
            has_glb = bool(glb_path and glb_path.is_file() and glb_path.stat().st_size <= MAX_GLB_BYTES)
            return {
                "model_3d_key": raw,
                "model_3d_path": _to_rel_path(glb_path, composition_dir) if (has_glb and glb_path) else "",
                "has_glb": has_glb,
            }

        if not raw.startswith(("http://", "https://")) and raw.lower().endswith(".glb"):
            local_cand = (ASSETS_3D_DIR / raw).resolve()
            if (
                local_cand.is_file()
                and local_cand.parent == ASSETS_3D_DIR.resolve()
                and local_cand.stat().st_size <= MAX_GLB_BYTES
            ):
                return {
                    "model_3d_key": local_cand.stem,
                    "model_3d_path": _to_rel_path(local_cand, composition_dir),
                    "has_glb": True,
                }

        if raw.startswith("https://"):
            dl = _download_remote_glb(raw, job_id=job_id)
            if dl is not None:
                return {
                    "model_3d_key": subject,
                    "model_3d_path": _to_rel_path(dl, composition_dir),
                    "has_glb": True,
                }

    # Built-in manifest key fallback (procedural3d.js renders immediately even without .glb)
    key = subject if subject in manifest else "vault_finance"
    entry = manifest.get(key) or {}
    glb_name = entry.get("glb") or ""
    glb_path = ASSETS_3D_DIR / glb_name if glb_name else None
    has_glb = bool(glb_path and glb_path.is_file() and glb_path.stat().st_size <= MAX_GLB_BYTES)
    return {
        "model_3d_key": key,
        "model_3d_path": _to_rel_path(glb_path, composition_dir) if (has_glb and glb_path) else "",
        "has_glb": has_glb,
    }
