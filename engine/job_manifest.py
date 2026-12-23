"""Job Manifest Loader (P0.2): fetches /api/video/job-manifest, masks secrets, and writes payload.json."""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.parse
from typing import Any

import requests

_SECRET_TO_ENV: dict[str, str] = {
    "gammaApiKey": "GAMMA_API_KEY",
    "gamma_api_key": "GAMMA_API_KEY",
    "gamma": "GAMMA_API_KEY",
    "sarvamApiKey": "SARVAM_API_KEY",
    "sarvam_api_key": "SARVAM_API_KEY",
    "sarvam": "SARVAM_API_KEY",
    "geminiApiKey": "GEMINI_API_KEY",
    "gemini_api_key": "GEMINI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "heygenApiKey": "HEYGEN_API_KEY",
    "heygen_api_key": "HEYGEN_API_KEY",
    "heygen": "HEYGEN_API_KEY",
    "falApiKey": "FAL_API_KEY",
    "fal_api_key": "FAL_API_KEY",
    "fal": "FAL_API_KEY",
    "coverrApiKey": "COVERR_API_KEY",
    "coverr_api_key": "COVERR_API_KEY",
    "coverr": "COVERR_API_KEY",
    "unsplashAccessKey": "UNSPLASH_ACCESS_KEY",
    "unsplash_access_key": "UNSPLASH_ACCESS_KEY",
    "unsplash": "UNSPLASH_ACCESS_KEY",
    "pexelsApiKey": "PEXELS_API_KEY",
    "pexels_api_key": "PEXELS_API_KEY",
    "pexels": "PEXELS_API_KEY",
    "pixabayApiKey": "PIXABAY_API_KEY",
    "pixabay_api_key": "PIXABAY_API_KEY",
    "pixabay": "PIXABAY_API_KEY",
    "stock": "COVERR_API_KEY",
}


def _emit_mask(value: str) -> None:
    val = str(value or "").strip()
    if val:
        for line in val.splitlines():
            if line:
                print(f"::add-mask::{line}", flush=True)


def _walk_and_mask_secrets(obj: Any, *, prefix: str = "") -> dict[str, str]:
    """Mask every non-empty string inside manifest.secrets and collect env exports."""
    env_exports: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and v.strip():
                _emit_mask(v)
                env_name = _SECRET_TO_ENV.get(k) or _SECRET_TO_ENV.get(f"{prefix}{k}")
                if env_name and not os.environ.get(env_name):
                    env_exports[env_name] = v.strip()
            elif isinstance(v, (dict, list)):
                nested = _walk_and_mask_secrets(v, prefix=f"{k}.")
                for ek, ev in nested.items():
                    env_exports.setdefault(ek, ev)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, str) and item.strip():
                _emit_mask(item)
            elif isinstance(item, (dict, list)):
                nested = _walk_and_mask_secrets(item, prefix=prefix)
                for ek, ev in nested.items():
                    env_exports.setdefault(ek, ev)
    return env_exports


def _export_env_vars(exports: dict[str, str]) -> None:
    if not exports:
        return
    for k, v in exports.items():
        os.environ[k] = v
    gh_env = (os.environ.get("GITHUB_ENV") or "").strip()
    if gh_env:
        try:
            with open(gh_env, "a", encoding="utf-8") as ef:
                for k, v in exports.items():
                    safe_v = v.replace("\r", "").replace("\n", "")
                    ef.write(f"{k}={safe_v}\n")
        except OSError:
            pass


def load_manifest(
    job_id: str,
    callback_url: str | None = None,
    *,
    payload_out: str | None = None,
) -> dict[str, Any]:
    """Fetch /api/video/job-manifest?jobId=..., mask secrets, export env, and write payload.json."""
    clean_job_id = str(job_id or "").strip()
    if not clean_job_id:
        raise RuntimeError("job_id is required to load job manifest.")

    base = str(callback_url or os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
    if not base:
        raise RuntimeError("NEXTJS_APP_URL or callback_url is required to load job manifest.")

    if "/api/video/job-manifest" in base:
        sep = "&" if "?" in base else "?"
        url = base if "jobId=" in base else f"{base}{sep}jobId={urllib.parse.quote(clean_job_id)}"
    else:
        url = f"{base}/api/video/job-manifest?jobId={urllib.parse.quote(clean_job_id)}"

    secret = (os.environ.get("VIDEO_WEBHOOK_SECRET") or os.environ.get("WEBHOOK_SECRET") or "").strip()
    headers = {"Accept": "application/json"}
    if secret:
        _emit_mask(secret)
        headers["x-webhook-secret"] = secret

    manifest: dict[str, Any] | None = None
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code in (401, 410):
                raise RuntimeError(f"Job manifest access denied (HTTP {resp.status_code}) for jobId={clean_job_id}.")
            if resp.status_code == 200:
                parsed = resp.json()
                if not isinstance(parsed, dict):
                    raise RuntimeError("Job manifest response is not a JSON object.")
                manifest = parsed
                break
            if resp.status_code >= 500 or resp.status_code == 429:
                last_exc = RuntimeError(f"Job manifest HTTP {resp.status_code}")
            else:
                raise RuntimeError(f"Job manifest failed with HTTP {resp.status_code} for jobId={clean_job_id}.")
        except RuntimeError:
            raise
        except Exception as exc:
            last_exc = exc
        if attempt < 2:
            time.sleep(2 ** attempt)

    if manifest is None:
        raise RuntimeError(f"Failed to fetch job manifest after 3 attempts for jobId={clean_job_id}: {last_exc}")

    env_exports: dict[str, str] = {}
    job_token = str(manifest.get("jobToken") or manifest.get("job_token") or "").strip()
    if job_token:
        _emit_mask(job_token)
        env_exports["JOB_TOKEN"] = job_token

    secrets_obj = manifest.get("secrets")
    if secrets_obj is not None:
        env_exports.update(_walk_and_mask_secrets(secrets_obj))

    _export_env_vars(env_exports)

    if payload_out:
        script_section = manifest.get("script_data") if isinstance(manifest.get("script_data"), dict) else None
        sanitized_manifest = {
            k: v for k, v in manifest.items()
            if k not in ("secrets", "jobToken", "job_token")
        }
        if script_section is None:
            script_section = sanitized_manifest
        else:
            script_section = dict(script_section)
            for opt_key in (
                "source_language",
                "target_language",
                "tts_language_code",
                "reuse_visuals",
                "source_visual_assets",
                "locked_terms",
                "locked_facts",
                "parent_job_id",
                "motion_template",
                "logo_backdrop",
                "logoBackdrop",
                "brand_logo_backdrop",
                "gamma_template_id",
                "gamma_template_url",
                "gamma_theme_id",
                "detected_subject",
                "include_intro",
                "include_outro",
                "includeIntro",
                "includeOutro",
            ):
                if opt_key in sanitized_manifest and opt_key not in script_section:
                    script_section[opt_key] = sanitized_manifest[opt_key]
        out_payload = {
            "client_payload": {
                **sanitized_manifest,
                "job_id": str(manifest.get("job_id") or manifest.get("jobId") or clean_job_id),
                "script_data": script_section,
            }
        }
        os.makedirs(os.path.dirname(os.path.abspath(payload_out)), exist_ok=True)
        with open(payload_out, "w", encoding="utf-8") as pf:
            json.dump(out_payload, pf, indent=2, ensure_ascii=False)

    print(f"[JobManifest] Loaded manifest for jobId={clean_job_id} (keys={len(manifest)})", flush=True)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Load Job Manifest from Control Plane")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--callback-url", default=None)
    parser.add_argument("--payload-out", default="/tmp/video-job/payload.json")
    args = parser.parse_args()
    load_manifest(args.job_id, callback_url=args.callback_url, payload_out=args.payload_out)


if __name__ == "__main__":
    main()
