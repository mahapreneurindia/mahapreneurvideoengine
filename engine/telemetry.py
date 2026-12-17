"""Fail-safe render telemetry collector for stage timings, fallbacks, and billable usage."""

from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

_STAGE_KEYS = ("tts_ms", "broll_ms", "slides_ms", "render_ms", "upload_ms")
_USAGE_KEYS = ("sarvam_chars", "gemini_image_calls", "fal_seconds", "gamma_decks")

_LOCK = threading.Lock()
_ACTIVE: "RenderTelemetry | None" = None


def _default_work_dir() -> str:
    return (os.environ.get("VIDEO_WORK_DIR") or "/tmp/video-job").strip() or "/tmp/video-job"


def _empty_state(started_epoch_ms: int | None = None) -> dict[str, Any]:
    return {
        "started_epoch_ms": int(started_epoch_ms or (time.time() * 1000)),
        "stages_ms": {k: 0 for k in _STAGE_KEYS},
        "usage": {**{k: 0 for k in _USAGE_KEYS}, "tts_provider": "edge-tts"},
        "fallbacks_fired": [],
        "degraded_by_budget": False,
        "reused_scene_count": 0,
        "scene_index": None,
    }


class RenderTelemetry:
    """Thread-safe, file-backed telemetry collector that never raises on metric errors."""

    def __init__(self, work_dir: str | None = None, reset: bool = False) -> None:
        self.work_dir = work_dir or _default_work_dir()
        self.path = os.path.join(self.work_dir, "render_telemetry.json")
        self._state = _empty_state()
        if not reset:
            self._load_locked()
        else:
            self._save_locked()

    def _load_locked(self) -> None:
        try:
            if os.path.isfile(self.path):
                with open(self.path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    state = _empty_state(raw.get("started_epoch_ms"))
                    for k in _STAGE_KEYS:
                        state["stages_ms"][k] = int((raw.get("stages_ms") or {}).get(k) or 0)
                    for k in _USAGE_KEYS:
                        val = (raw.get("usage") or {}).get(k) or 0
                        state["usage"][k] = round(float(val), 2) if k == "fal_seconds" else int(val)
                    if (raw.get("usage") or {}).get("tts_provider"):
                        state["usage"]["tts_provider"] = str((raw.get("usage") or {}).get("tts_provider"))
                    state["degraded_by_budget"] = bool(raw.get("degraded_by_budget", False))
                    state["reused_scene_count"] = int(raw.get("reused_scene_count") or 0)
                    state["scene_index"] = raw.get("scene_index")
                    fb = raw.get("fallbacks_fired")
                    if isinstance(fb, list):
                        state["fallbacks_fired"] = [str(x) for x in fb if str(x).strip()]
                    self._state = state
        except Exception:
            pass

    def _save_locked(self) -> None:
        try:
            os.makedirs(self.work_dir, exist_ok=True)
            tmp_path = self.path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(self._state, fh)
            os.replace(tmp_path, self.path)
        except Exception:
            pass

    def record_stage_ms(self, stage_name: str, duration_ms: int) -> None:
        if stage_name not in _STAGE_KEYS:
            return
        with _LOCK:
            try:
                self._load_locked()
                self._state["stages_ms"][stage_name] = int(self._state["stages_ms"].get(stage_name, 0)) + max(0, int(duration_ms))
                self._save_locked()
            except Exception:
                pass

    @contextmanager
    def stage(self, stage_name: str) -> Iterator[None]:
        t0 = time.monotonic()
        try:
            yield
        finally:
            try:
                elapsed_ms = int(round((time.monotonic() - t0) * 1000.0))
                self.record_stage_ms(stage_name, elapsed_ms)
            except Exception:
                pass

    def inc_usage(self, counter: str, amount: int | float = 1) -> None:
        if counter not in _USAGE_KEYS:
            return
        with _LOCK:
            try:
                self._load_locked()
                cur = self._state["usage"].get(counter, 0)
                if counter == "fal_seconds":
                    self._state["usage"][counter] = round(float(cur) + max(0.0, float(amount)), 2)
                else:
                    self._state["usage"][counter] = int(cur) + max(0, int(amount))
                self._save_locked()
            except Exception:
                pass

    def add_fallback(self, flag: str) -> None:
        clean = str(flag or "").strip()
        if not clean:
            return
        with _LOCK:
            try:
                self._load_locked()
                fb = self._state["fallbacks_fired"]
                if clean not in fb:
                    fb.append(clean)
                    self._save_locked()
            except Exception:
                pass

    def to_report(self) -> dict[str, Any]:
        with _LOCK:
            try:
                self._load_locked()
                stages = {k: int(self._state["stages_ms"].get(k, 0)) for k in _STAGE_KEYS}
                usage = {}
                for k in _USAGE_KEYS:
                    v = self._state["usage"].get(k, 0)
                    usage[k] = round(float(v), 2) if k == "fal_seconds" else int(v)
                usage["tts_provider"] = str(self._state["usage"].get("tts_provider") or "edge-tts")
                wall_ms = max(0, int(time.time() * 1000) - int(self._state.get("started_epoch_ms") or int(time.time() * 1000)))
                total_ms = max(wall_ms, sum(stages.values()))
                from engine.version import get_engine_manifest
                return {
                    "total_ms": total_ms,
                    "stages_ms": stages,
                    "usage": usage,
                    "fallbacks_fired": list(self._state.get("fallbacks_fired") or []),
                    "degraded_by_budget": bool(self._state.get("degraded_by_budget", False)),
                    "reused_scene_count": int(self._state.get("reused_scene_count") or 0),
                    "scene_index": self._state.get("scene_index"),
                    "engine_version": (os.getenv("GITHUB_SHA") or "")[:12],
                    "engine": get_engine_manifest(),
                }
            except Exception:
                from engine.version import get_engine_manifest
                return {
                    "total_ms": 0,
                    "stages_ms": {k: 0 for k in _STAGE_KEYS},
                    "usage": {k: 0 for k in _USAGE_KEYS},
                    "fallbacks_fired": [],
                    "engine_version": (os.getenv("GITHUB_SHA") or "")[:12],
                    "engine": get_engine_manifest(),
                }


def init_telemetry(work_dir: str | None = None, reset: bool = True) -> RenderTelemetry | None:
    global _ACTIVE
    try:
        _ACTIVE = RenderTelemetry(work_dir=work_dir, reset=reset)
        return _ACTIVE
    except Exception:
        return None


def get_telemetry(work_dir: str | None = None) -> RenderTelemetry | None:
    global _ACTIVE
    try:
        if _ACTIVE is None or (work_dir and _ACTIVE.work_dir != work_dir):
            _ACTIVE = RenderTelemetry(work_dir=work_dir, reset=False)
        return _ACTIVE
    except Exception:
        return None


@contextmanager
def telemetry_stage(stage_name: str, work_dir: str | None = None) -> Iterator[None]:
    t0 = time.monotonic()
    try:
        yield
    finally:
        try:
            tel = get_telemetry(work_dir)
            if tel is not None:
                tel.record_stage_ms(stage_name, int(round((time.monotonic() - t0) * 1000.0)))
        except Exception:
            pass


def record_stage_ms(stage_name: str, duration_ms: int, work_dir: str | None = None) -> None:
    try:
        tel = get_telemetry(work_dir)
        if tel is not None:
            tel.record_stage_ms(stage_name, duration_ms)
    except Exception:
        pass


def inc_usage(counter: str, amount: int | float = 1, work_dir: str | None = None) -> None:
    try:
        tel = get_telemetry(work_dir)
        if tel is not None:
            tel.inc_usage(counter, amount)
    except Exception:
        pass


def add_fallback(flag: str, work_dir: str | None = None) -> None:
    try:
        tel = get_telemetry(work_dir)
        if tel is not None:
            tel.add_fallback(flag)
    except Exception:
        pass


def set_tts_provider(provider: str, work_dir: str | None = None) -> None:
    try:
        tel = get_telemetry(work_dir)
        if tel is not None:
            with _LOCK:
                tel._load_locked()
                tel._state["usage"]["tts_provider"] = str(provider or "edge-tts").strip().lower()
                tel._save_locked()
    except Exception:
        pass


def set_degraded_by_budget(val: bool = True, work_dir: str | None = None) -> None:
    try:
        tel = get_telemetry(work_dir)
        if tel is not None:
            with _LOCK:
                tel._load_locked()
                tel._state["degraded_by_budget"] = bool(val)
                tel._save_locked()
    except Exception:
        pass


def set_scene_cache_metrics(
    reused_scene_count: int = 0,
    scene_index: int | None = None,
    work_dir: str | None = None,
) -> None:
    try:
        tel = get_telemetry(work_dir)
        if tel is not None:
            with _LOCK:
                tel._load_locked()
                tel._state["reused_scene_count"] = max(0, int(reused_scene_count))
                tel._state["scene_index"] = scene_index
                tel._save_locked()
    except Exception:
        pass


def get_render_report(work_dir: str | None = None, output_path: str | None = None) -> dict[str, Any]:
    from engine.version import get_engine_manifest
    report: dict[str, Any]
    try:
        tel = get_telemetry(work_dir)
        report = tel.to_report() if tel is not None else {
            "total_ms": 0,
            "stages_ms": {k: 0 for k in _STAGE_KEYS},
            "usage": {k: 0 for k in _USAGE_KEYS},
            "fallbacks_fired": [],
            "engine_version": (os.getenv("GITHUB_SHA") or "")[:12],
            "engine": get_engine_manifest(),
        }
    except Exception:
        report = {
            "total_ms": 0,
            "stages_ms": {k: 0 for k in _STAGE_KEYS},
            "usage": {k: 0 for k in _USAGE_KEYS},
            "fallbacks_fired": [],
            "engine_version": (os.getenv("GITHUB_SHA") or "")[:12],
            "engine": get_engine_manifest(),
        }
    report.setdefault("engine", get_engine_manifest())
    if output_path and os.path.isfile(output_path):
        try:
            report["file_size_bytes"] = os.path.getsize(output_path)
        except Exception:
            pass
    return report
