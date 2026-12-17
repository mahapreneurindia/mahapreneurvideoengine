"""Non-blocking live stage progress reporter for Next.js control plane."""

from __future__ import annotations

import os
import threading
import time
from typing import Any

import requests

_LOCK = threading.Lock()
_LAST_STAGE: str | None = None
_LAST_SENT_TS: float = 0.0
_THROTTLE_SEC = 10.0


def reset_progress_state() -> None:
    """Reset in-process stage/throttle state (primarily for tests)."""
    global _LAST_STAGE, _LAST_SENT_TS
    with _LOCK:
        _LAST_STAGE = None
        _LAST_SENT_TS = 0.0


def _build_github_run_info() -> tuple[str, str]:
    run_id = (os.environ.get("GITHUB_RUN_ID") or "").strip()
    server = (os.environ.get("GITHUB_SERVER_URL") or "https://github.com").strip().rstrip("/")
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip().strip("/")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if (run_id and repo) else ""
    return run_id, run_url


def report(
    stage: str,
    pct: int | None = None,
    detail: dict[str, Any] | None = None,
    *,
    job_id: str | None = None,
    attempt: int | None = None,
) -> None:
    """Post non-blocking stage progress to /api/video/jobs/{jobId}/progress.

    - Stage transitions send immediately.
    - Same-stage pct updates are throttled to at most once every 10s.
    - Strict 5s HTTP timeout; all exceptions are swallowed.
    """
    global _LAST_STAGE, _LAST_SENT_TS
    try:
        clean_stage = str(stage or "").strip()
        if not clean_stage:
            return

        now = time.monotonic()
        with _LOCK:
            is_transition = clean_stage != _LAST_STAGE
            if not is_transition and (now - _LAST_SENT_TS) < _THROTTLE_SEC:
                return
            _LAST_STAGE = clean_stage
            _LAST_SENT_TS = now

        app_url = (os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
        resolved_job_id = (job_id or os.environ.get("JOB_ID") or "").strip()
        if not app_url or not resolved_job_id:
            return

        tok = (os.environ.get("JOB_TOKEN") or "").strip()
        sec = (os.environ.get("VIDEO_WEBHOOK_SECRET") or os.environ.get("WEBHOOK_SECRET") or "").strip()
        if os.environ.get("GITHUB_ACTIONS") == "true":
            if tok:
                print(f"::add-mask::{tok}")
            if sec:
                print(f"::add-mask::{sec}")

        run_id, run_url = _build_github_run_info()
        try:
            att = int(attempt if attempt is not None else (os.environ.get("GITHUB_RUN_ATTEMPT") or 1))
        except (TypeError, ValueError):
            att = 1

        headers = {"Content-Type": "application/json"}
        if tok:
            headers["x-job-token"] = tok
        if sec:
            headers["x-webhook-secret"] = sec

        body: dict[str, Any] = {
            "attempt": att,
            "stage": clean_stage,
            "progressPct": max(0, min(100, int(pct))) if pct is not None else None,
            "detail": detail,
            "githubRunId": run_id or None,
            "githubRunUrl": run_url or None,
        }
        url = f"{app_url}/api/video/jobs/{resolved_job_id}/progress"
        requests.post(url, json=body, headers=headers, timeout=5)
    except Exception:
        pass
