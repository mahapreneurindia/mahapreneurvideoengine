"""Pull-based job config & BYOK credential hydration from /api/video/job-config."""

from __future__ import annotations

import os
import time
import urllib.parse
from typing import Any

import requests

_BYOK_ENV_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (("gammaApiKey", "gamma_api_key"), "GAMMA_API_KEY"),
    (("sarvamApiKey", "sarvam_api_key"), "SARVAM_API_KEY"),
    (("geminiApiKey", "gemini_api_key"), "GEMINI_API_KEY"),
    (("heygenApiKey", "heygen_api_key"), "HEYGEN_API_KEY"),
    (("falApiKey", "fal_api_key"), "FAL_API_KEY"),
    (("coverrApiKey", "coverr_api_key"), "COVERR_API_KEY"),
    (("unsplashAccessKey", "unsplash_access_key"), "UNSPLASH_ACCESS_KEY"),
    (("pexelsApiKey", "pexels_api_key"), "PEXELS_API_KEY"),
    (("pixabayApiKey", "pixabay_api_key"), "PIXABAY_API_KEY"),
)

_SECRET_KEYS = {k for keys, _ in _BYOK_ENV_MAP for k in keys} | {"job_token", "jobToken", "webhook_secret", "webhookSecret"}


def _mask_secret(val: str) -> None:
    if val and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{val}")


def _inject_byok_env(cfg: dict[str, Any]) -> None:
    sources: list[dict[str, Any]] = [cfg]
    if isinstance(cfg.get("credentials"), dict):
        sources.append(cfg["credentials"])
    if isinstance(cfg.get("api_keys"), dict):
        sources.append(cfg["api_keys"])
    for keys, env_name in _BYOK_ENV_MAP:
        for src in sources:
            for k in keys:
                val = str(src.get(k) or "").strip()
                if val:
                    _mask_secret(val)
                    if not os.environ.get(env_name):
                        os.environ[env_name] = val
                    break


def hydrate_payload_from_job_config(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Hydrate payload from /api/video/job-config when job_config_url/NEXTJS_APP_URL & JOB_TOKEN exist.

    Falls back gracefully to the inline payload when unconfigured or unreachable.
    Never prints fetched API keys or tokens to stdout.
    """
    if not isinstance(payload, dict):
        return {}

    has_client_payload = isinstance(payload.get("client_payload"), dict)
    data: dict[str, Any] = dict(payload["client_payload"]) if has_client_payload else dict(payload)

    job_id = str(
        os.environ.get("JOB_ID")
        or data.get("job_id")
        or data.get("jobId")
        or data.get("course_project_id")
        or payload.get("job_id")
        or payload.get("jobId")
        or ""
    ).strip()

    job_token = str(
        os.environ.get("JOB_TOKEN")
        or os.environ.get("VIDEO_JOB_TOKEN")
        or data.get("job_token")
        or data.get("jobToken")
        or payload.get("job_token")
        or payload.get("jobToken")
        or ""
    ).strip()
    if job_token:
        _mask_secret(job_token)
        if not os.environ.get("JOB_TOKEN"):
            os.environ["JOB_TOKEN"] = job_token

    webhook_secret = str(
        os.environ.get("VIDEO_WEBHOOK_SECRET")
        or os.environ.get("WEBHOOK_SECRET")
        or ""
    ).strip()

    job_config_url = str(
        os.environ.get("JOB_CONFIG_URL")
        or data.get("job_config_url")
        or data.get("jobConfigUrl")
        or payload.get("job_config_url")
        or payload.get("jobConfigUrl")
        or ""
    ).strip()

    if not job_config_url:
        nextjs_url = str(os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
        if nextjs_url and job_id and (job_token or webhook_secret):
            job_config_url = f"{nextjs_url}/api/video/job-config?jobId={urllib.parse.quote(job_id)}"

    if not job_config_url or not (job_token or webhook_secret):
        return payload

    headers: dict[str, str] = {"Accept": "application/json"}
    if job_token:
        headers["x-job-token"] = job_token
    if webhook_secret:
        headers["x-webhook-secret"] = webhook_secret

    cfg: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            resp = requests.get(job_config_url, headers=headers, timeout=15)
            if resp.status_code == 200:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    cfg = parsed
                    break
            elif resp.status_code < 500 and resp.status_code != 429:
                print(f"[JobConfig] /api/video/job-config returned HTTP {resp.status_code}; using inline payload.")
                return payload
        except Exception as exc:
            if attempt == 1:
                print(f"[JobConfig] Fetch failed ({type(exc).__name__}); falling back to inline payload.")
                return payload
        time.sleep(1.5)

    if not isinstance(cfg, dict):
        return payload

    _inject_byok_env(cfg)

    hydrated_fields: list[str] = []
    if isinstance(cfg.get("script_data"), dict):
        existing_sd = data.get("script_data") if isinstance(data.get("script_data"), dict) else {}
        data["script_data"] = {**cfg["script_data"], **existing_sd}
        hydrated_fields.append("script_data")

    if isinstance(cfg.get("brand_kit"), dict) and not data.get("brand_kit"):
        data["brand_kit"] = cfg["brand_kit"]
        hydrated_fields.append("brand_kit")
    elif isinstance(cfg.get("brandKit"), dict) and not (data.get("brand_kit") or data.get("brandKit")):
        data["brand_kit"] = cfg["brandKit"]
        hydrated_fields.append("brand_kit")

    if isinstance(cfg.get("batch"), dict):
        batch = cfg["batch"]
        for bk, bv in batch.items():
            if bk in _SECRET_KEYS or bv is None:
                continue
            if not data.get(bk):
                data[bk] = bv
        hydrated_fields.append("batch")

    for key, val in cfg.items():
        if key in _SECRET_KEYS or key in ("script_data", "brand_kit", "brandKit", "batch", "credentials", "api_keys"):
            continue
        if val is not None and not data.get(key):
            data[key] = val
            hydrated_fields.append(key)

    print(f"[JobConfig] Hydrated job config from /api/video/job-config ({len(hydrated_fields)} field(s)).")

    if has_client_payload:
        out = dict(payload)
        out["client_payload"] = data
        return out
    return data
