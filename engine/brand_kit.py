"""Multi-tenant Brand Kit resolution with safe logo caching and theme color merging."""

from __future__ import annotations

import base64
import hashlib
import os
import re
from pathlib import Path
from typing import Any

import requests

from engine.lottie_resolver import resolve_brand_lottie_urls

REPO_ROOT = Path(__file__).resolve().parent.parent
BRAND_CACHE_DIR = REPO_ROOT / "motion_engine" / "assets" / "brand"
MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB cap (well under HyperFrames 16 MB limit)
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_ALLOWED_MIMES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}


def _rgb_to_hex(color: Any, fallback: str) -> str:
    if isinstance(color, str) and _HEX_RE.match(color.strip()):
        return color.strip().upper()
    if isinstance(color, (list, tuple)) and len(color) >= 3:
        return f"#{int(color[0]):02X}{int(color[1]):02X}{int(color[2]):02X}"
    return fallback


def _normalize_hex(val: Any, fallback: str) -> str:
    if isinstance(val, str):
        s = val.strip()
        if not s.startswith("#") and re.fullmatch(r"[0-9a-fA-F]{3}|[0-9a-fA-F]{6}", s):
            s = f"#{s}"
        if _HEX_RE.match(s):
            if len(s) == 4:
                s = "#" + "".join(c * 2 for c in s[1:])
            return s.upper()
    return fallback


def _download_logo_once(logo_url: str, cache_dir: Path) -> str:
    """Download logo_url once with MIME/size validation; return local path or ''."""
    url = (logo_url or "").strip()
    if not url.startswith(("http://", "https://")):
        return ""
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        for ext in (".png", ".jpg", ".webp", ".svg"):
            existing = cache_dir / f"logo_{digest}{ext}"
            if existing.is_file() and 0 < existing.stat().st_size <= MAX_LOGO_BYTES:
                return str(existing)

        resp = requests.get(url, timeout=5, stream=True)
        if resp.status_code != 200:
            print(f"brand_kit logo skipped (HTTP {resp.status_code}): {url}")
            return ""
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = _ALLOWED_MIMES.get(ctype)
        if not ext and not ctype.startswith("image/"):
            print(f"brand_kit logo skipped (unsupported MIME {ctype!r}): {url}")
            return ""
        ext = ext or ".png"

        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=32768):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_LOGO_BYTES:
                print(f"brand_kit logo skipped (exceeds {MAX_LOGO_BYTES} bytes): {url}")
                return ""
            chunks.append(chunk)

        if total == 0:
            return ""
        out_path = cache_dir / f"logo_{digest}{ext}"
        out_path.write_bytes(b"".join(chunks))
        return str(out_path)
    except Exception as exc:
        print(f"brand_kit logo download failed ({exc}): {url}")
        return ""


def resolve_brand_kit(
    payload: dict[str, Any],
    resolved_theme: dict[str, Any],
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Resolve and normalize multi-tenant brand_kit over theme defaults."""
    raw_kit: dict[str, Any] = {}
    p_dict = payload if isinstance(payload, dict) else {}
    cp_dict = p_dict.get("client_payload") if isinstance(p_dict.get("client_payload"), dict) else {}
    cp_manifest = cp_dict.get("manifest") if isinstance(cp_dict.get("manifest"), dict) else {}
    cp_sd = cp_dict.get("script_data") if isinstance(cp_dict.get("script_data"), dict) else {}
    sd_dict = p_dict.get("script_data") if isinstance(p_dict.get("script_data"), dict) else cp_sd
    d_dict = p_dict.get("data") if isinstance(p_dict.get("data"), dict) else {}
    if p_dict:
        for src in (
            p_dict.get("brand_kit"),
            p_dict.get("brandKit"),
            cp_dict.get("brand_kit"),
            cp_dict.get("brandKit"),
            cp_manifest.get("brand_kit"),
            cp_manifest.get("brandKit"),
            sd_dict.get("brand_kit") if isinstance(sd_dict, dict) else None,
            sd_dict.get("brandKit") if isinstance(sd_dict, dict) else None,
            cp_sd.get("brand_kit") if isinstance(cp_sd, dict) else None,
            cp_sd.get("brandKit") if isinstance(cp_sd, dict) else None,
            (p_dict.get("script") or {}).get("brand_kit") if isinstance(p_dict.get("script"), dict) else None,
            d_dict.get("brand_kit") if isinstance(d_dict, dict) else None,
            p_dict.get("branding"),
            cp_dict.get("branding"),
        ):
            if isinstance(src, dict) and src:
                raw_kit = src
                break

    theme_primary = _rgb_to_hex(resolved_theme.get("bg_top"), "#0F172A")
    theme_accent = _rgb_to_hex(resolved_theme.get("accent"), "#F59E0B")

    logo_url = str(
        raw_kit.get("logo_url")
        or raw_kit.get("logoUrl")
        or raw_kit.get("brand_logo_url")
        or raw_kit.get("brandLogoUrl")
        or sd_dict.get("brand_logo_url")
        or sd_dict.get("brandLogoUrl")
        or cp_sd.get("brand_logo_url")
        or cp_sd.get("brandLogoUrl")
        or cp_dict.get("brand_logo_url")
        or cp_dict.get("brandLogoUrl")
        or d_dict.get("brand_logo_url")
        or p_dict.get("brand_logo_url")
        or ""
    ).strip()
    logo_path = _download_logo_once(logo_url, cache_dir or BRAND_CACHE_DIR) if logo_url else ""
    logo_data_uri = ""
    if logo_path and os.path.isfile(logo_path):
        try:
            raw_b = Path(logo_path).read_bytes()
            if raw_b:
                ext_l = Path(logo_path).suffix.lower()
                mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}
                mime_t = mime_map.get(ext_l, "image/png")
                logo_data_uri = f"data:{mime_t};base64,{base64.b64encode(raw_b).decode('ascii')}"
        except Exception:
            logo_data_uri = ""

    primary_hex = _normalize_hex(
        raw_kit.get("primary_color") or raw_kit.get("primary_hex") or raw_kit.get("primaryColor"),
        theme_primary,
    )
    accent_hex = _normalize_hex(
        raw_kit.get("accent_color") or raw_kit.get("accent_hex") or raw_kit.get("accentColor"),
        theme_accent,
    )
    outro_tagline = str(
        raw_kit.get("outro_tagline")
        or raw_kit.get("outroTagline")
        or raw_kit.get("outro_cta")
        or raw_kit.get("cta_text")
        or ""
    ).strip()

    raw_overrides = raw_kit.get("pronunciation_overrides") or raw_kit.get("pronunciationOverrides") or {}
    if isinstance(raw_overrides, list):
        pronunciation_overrides: dict[str, str] | list[Any] = [r for r in raw_overrides if isinstance(r, dict)]
    elif isinstance(raw_overrides, dict):
        pronunciation_overrides = {
            str(k).strip(): str(v).strip()
            for k, v in raw_overrides.items()
            if str(k).strip() and str(v).strip()
        }
    else:
        pronunciation_overrides = {}

    resolved_brand_name = str(
        raw_kit.get("brand_name")
        or raw_kit.get("brandName")
        or raw_kit.get("enterprise_name")
        or sd_dict.get("brand_name")
        or sd_dict.get("brandName")
        or sd_dict.get("tenant_name")
        or sd_dict.get("channel_name")
        or cp_sd.get("brand_name")
        or cp_sd.get("brandName")
        or cp_sd.get("tenant_name")
        or cp_sd.get("channel_name")
        or cp_dict.get("brand_name")
        or cp_dict.get("brandName")
        or cp_dict.get("tenant_name")
        or cp_dict.get("channel_name")
        or cp_manifest.get("brand_name")
        or cp_manifest.get("tenant_name")
        or cp_manifest.get("channel_name")
        or d_dict.get("brand_name")
        or d_dict.get("brandName")
        or d_dict.get("tenant_name")
        or d_dict.get("channel_name")
        or p_dict.get("brand_name")
        or p_dict.get("brandName")
        or p_dict.get("tenant_name")
        or p_dict.get("channel_name")
        or ""
    ).strip()

    kit = {
        "brand_name": resolved_brand_name,
        "logo_url": logo_url,
        "logo_path": logo_path,
        "logo_data_uri": logo_data_uri,
        "primary_hex": primary_hex,
        "primary_color": primary_hex,
        "accent_hex": accent_hex,
        "accent_color": accent_hex,
        "social_handle": str(raw_kit.get("social_handle") or raw_kit.get("handle") or "").strip(),
        "handle": str(raw_kit.get("handle") or raw_kit.get("social_handle") or "").strip(),
        "outro_tagline": outro_tagline,
        "cta_text": outro_tagline,
        "disclaimer": str(raw_kit.get("disclaimer") or "").strip(),
        "intro_lottie_url": str(raw_kit.get("intro_lottie_url") or "").strip(),
        "cta_lottie_url": str(raw_kit.get("cta_lottie_url") or "").strip(),
        "pronunciation_overrides": pronunciation_overrides,
    }
    job_id = str((payload.get("job_id") or payload.get("jobId") or "default") if isinstance(payload, dict) else "default")
    kit.update(resolve_brand_lottie_urls(kit, job_id=job_id))
    return kit
