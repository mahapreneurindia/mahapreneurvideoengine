"""Locked, JSON-hydrated HTML/CSS/SVG + GSAP deterministic template renderer.

Uses Playwright Chromium with ``window.__setTime(t)`` stepping at native 30 fps
and pipes PNG frames directly into FFmpeg (``image2pipe``) for H.264 MP4 or
VP9 alpha WebM (``yuva420p``). Zero CDN dependencies and zero raw HTML injection.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

TEMPLATE_VERSION = "1.3.0"
COMPATIBLE_TEMPLATE_VERSIONS: tuple[str, ...] = ("1.0.0", "1.1.0", "1.2.0", "1.3.0")
DEFAULT_MP4_CRF = 22

EXPLAINER_TEMPLATES: tuple[str, ...] = (
    "visual_journalism",
    "white_catalog",
)

EXPLAINER_V2_TEMPLATES: tuple[str, ...] = (
    "cartoon_collage",
    "vintage_sketch",
)

ALLOWED_MOTIF_KEYS: tuple[str, ...] = (
    "auto",
    "spark",
    "chart",
    "alert",
    "guide",
    "money",
    "globe",
)

ALLOWED_TEMPLATES: tuple[str, ...] = (
    "kinetic_hook_9x16",
    "citation_stat_card",
    "brand_bumper_3s",
    "visual_journalism",
    "white_catalog",
    "cartoon_collage",
    "vintage_sketch",
)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TEMPLATES_DIR = _REPO_ROOT / "motion_engine" / "templates"
_FONTS_DIR = _REPO_ROOT / "assets" / "fonts"
_GSAP_JS_PATH = _REPO_ROOT / "motion_engine" / "lib" / "gsap.min.js"
_STYLE_PRESETS_PATH = _REPO_ROOT / "motion_engine" / "style_presets.json"


def _load_style_presets() -> list[dict[str, Any]]:
    raw = json.loads(_STYLE_PRESETS_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise RuntimeError(f"Invalid style_presets.json at {_STYLE_PRESETS_PATH}")
    return [item for item in raw if isinstance(item, dict) and item.get("id")]


STYLE_PRESETS: list[dict[str, Any]] = _load_style_presets()
STYLE_PRESETS_BY_ID: dict[str, dict[str, Any]] = {str(p["id"]): p for p in STYLE_PRESETS}
ALLOWED_STYLE_PRESETS: tuple[str, ...] = tuple(str(p["id"]) for p in STYLE_PRESETS)


def get_preset_crf_override(style_preset: str | None, default_crf: int = DEFAULT_MP4_CRF) -> int:
    """Return banding-resistant CRF override for a preset, or default CRF."""
    entry = STYLE_PRESETS_BY_ID.get(str(style_preset or "").strip())
    if entry and entry.get("crf_override") is not None:
        return int(entry["crf_override"])
    return int(default_crf)


def apply_render_budget_guard(style_preset: str, duration_sec: float) -> tuple[str, str | None]:
    """Automatically downgrade heavy/medium presets when segment duration exceeds budget."""
    req = str(style_preset or "").strip()
    entry = STYLE_PRESETS_BY_ID.get(req)
    if not entry:
        return (req, None)
    max_sec = entry.get("max_segment_sec")
    fallback = entry.get("long_segment_fallback_preset")
    if max_sec is None or not fallback:
        return (req, None)
    try:
        dur = float(duration_sec)
        cap = float(max_sec)
    except (TypeError, ValueError):
        return (req, None)
    if dur > cap:
        reason = f"duration_exceeds_{cap:g}s_budget"
        return (str(fallback), reason)
    return (req, None)

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PROPS_SCRIPT_RE = re.compile(
    r'(<script\s+id="template-props"\s+type="application/json">)(.*?)(</script>)',
    re.DOTALL,
)

_STRING_CAPS: dict[str, int] = {
    "brand_name": 64,
    "handle": 48,
    "outro_tagline": 140,
    "scene_label": 12,
    "kicker": 48,
    "headline": 280,
    "hero_stat": 48,
    "hero_label": 64,
    "stat_unit": 48,
    "claim_short": 180,
    "vector_motif": 32,
    "citation_label": 64,
    "source_title": 180,
    "page_number": 24,
    "date_label": 32,
    "highlight_quote": 220,
    "subtitle": 180,
    "language": 16,
    "aspect_ratio": 8,
}

_TRIVIAL_HEADLINE_RE = re.compile(r"^\s*(?:scene\s*)?#?\d{1,2}\s*$", re.IGNORECASE)


def compute_visual_seed(job_id: str = "", topic_or_headline: str = "") -> int:
    """Derive a deterministic 31-bit visual variety seed from job_id + topic/headline."""
    raw = f"{str(job_id or '').strip()}:{str(topic_or_headline or '').strip()}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    return int(digest[:8], 16) & 0x7FFFFFFF


def is_numeric_hero_stat(val: Any) -> bool:
    """Return True only when hero_stat contains at least one digit (blocks acronyms like TQM/KPI)."""
    return bool(re.search(r"\d", str(val or "")))


def sanitize_scene_headline(
    headline: str | None,
    fallback_narration: str = "",
    fallback_title: str = "",
) -> str:
    """Replace pure-digit/trivial headlines ('1', 'Scene 2') with a real 4-8 word phrase."""
    raw = str(headline or "").strip()
    if raw and not _TRIVIAL_HEADLINE_RE.match(raw):
        return raw

    ft = str(fallback_title or "").strip()
    if ft and not _TRIVIAL_HEADLINE_RE.match(ft):
        return ft

    fn = str(fallback_narration or "").strip()
    if fn:
        clause = re.split(r"[.!?\n।]+", fn, maxsplit=1)[0].strip()
        words = [w for w in clause.split() if w]
        if words:
            return " ".join(words[:8])
    return raw


def serialize_props_safe(props: dict[str, Any]) -> str:
    """Serialize props dict to JSON escaping ``</`` to prevent ``</script>`` breakouts."""
    raw = json.dumps(props, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("</", "<\\/")


def is_allowed_logo_uri(uri: Any) -> bool:
    """Allow only ``data:image/`` data URIs or ``https://`` URLs for logos."""
    if not isinstance(uri, str):
        return False
    s = uri.strip()
    if not s:
        return False
    return s.startswith("data:image/") or s.startswith("https://")


def is_allowed_photo_uri(uri: Any) -> bool:
    """Allow only PNG/JPEG/WEBP base64 data URIs or ``https://`` URLs for photos (blocks SVG/JS)."""
    if not isinstance(uri, str):
        return False
    s = uri.strip()
    if not s:
        return False
    lower = s.lower()
    if lower.startswith("data:image/svg") or lower.startswith("javascript:"):
        return False
    return (
        lower.startswith("data:image/png;base64,")
        or lower.startswith("data:image/jpeg;base64,")
        or lower.startswith("data:image/webp;base64,")
        or s.startswith("https://")
    )


def validate_template_props(template_id: str, props: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize template props against strict allowlists and caps."""
    tid = str(template_id or "").strip()
    if tid not in ALLOWED_TEMPLATES:
        raise ValueError(f"Unsupported template_id: {tid!r}")

    if not isinstance(props, dict):
        raise ValueError("Template props must be a dict.")

    out: dict[str, Any] = {}

    default_preset = "cinematic_dark" if tid == "brand_bumper_3s" else "editorial_light"
    raw_preset = str(props.get("style_preset") or default_preset).strip()
    if raw_preset not in ALLOWED_STYLE_PRESETS:
        raise ValueError(f"Unsupported style_preset: {raw_preset!r}")
    out["style_preset"] = raw_preset

    for key, max_len in _STRING_CAPS.items():
        if key in props and props[key] is not None:
            out[key] = str(props[key]).strip()[:max_len]

    for ckey in ("primary_color", "accent_color"):
        val = props.get(ckey)
        if val is not None and str(val).strip():
            sval = str(val).strip()
            if not _HEX_COLOR_RE.match(sval):
                raise ValueError(f"Invalid hex color for {ckey}: {sval!r}")
            out[ckey] = sval

    raw_logo = props.get("logo_data_uri") or props.get("logo_url")
    if raw_logo is not None and str(raw_logo).strip():
        slogo = str(raw_logo).strip()
        if not is_allowed_logo_uri(slogo):
            raise ValueError("logo_data_uri must start with 'data:image/' or 'https://'")
        if len(slogo) > 2_000_000:
            raise ValueError("logo_data_uri exceeds 2 MB cap")
        out["logo_data_uri"] = slogo

    raw_photo = props.get("photo_data_uri")
    if raw_photo is not None and str(raw_photo).strip():
        sphoto = str(raw_photo).strip()
        if not is_allowed_photo_uri(sphoto):
            raise ValueError(
                "photo_data_uri must be data:image/(png|jpeg|webp);base64,... or https:// (SVG/JS blocked)"
            )
        if len(sphoto) > 2_000_000:
            raise ValueError("photo_data_uri exceeds 2 MB cap")
        out["photo_data_uri"] = sphoto

    raw_snap = props.get("snapshot_data_uri")
    if raw_snap is not None and str(raw_snap).strip():
        ssnap = str(raw_snap).strip()
        if not is_allowed_photo_uri(ssnap):
            raise ValueError(
                "snapshot_data_uri must be data:image/(png|jpeg|webp);base64,... or https:// (SVG/JS blocked)"
            )
        if len(ssnap) > 2_000_000:
            raise ValueError("snapshot_data_uri exceeds 2 MB cap")
        out["snapshot_data_uri"] = ssnap

    raw_bullets = props.get("bullets")
    if isinstance(raw_bullets, list):
        clean_bullets = [str(b).strip()[:140] for b in raw_bullets[:3] if str(b or "").strip()]
        if clean_bullets:
            out["bullets"] = clean_bullets

    raw_items = props.get("items")
    if isinstance(raw_items, list):
        clean_items: list[dict[str, str]] = []
        for it in raw_items[:4]:
            if not isinstance(it, dict):
                continue
            lbl = str(it.get("label") or "").strip()[:80]
            det = str(it.get("detail") or "").strip()[:160]
            tag = str(it.get("tag") or "").strip()[:32]
            if lbl or det:
                clean_items.append({"label": lbl, "detail": det, "tag": tag})
        if clean_items:
            out["items"] = clean_items

    raw_motif = str(props.get("motif_key") or "auto").strip().lower()
    out["motif_key"] = raw_motif if raw_motif in ALLOWED_MOTIF_KEYS else "auto"

    default_dur = 3.0 if tid == "brand_bumper_3s" else 3.5
    max_dur = 15.0 if tid == "brand_bumper_3s" else 30.0
    try:
        dur = float(props.get("duration_sec", default_dur))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid duration_sec: {props.get('duration_sec')!r}") from exc
    out["duration_sec"] = round(max(0.5, min(max_dur, dur)), 3)

    if "alpha" in props:
        out["alpha"] = bool(props["alpha"])

    for dkey in ("width", "height"):
        if dkey in props and props[dkey] is not None:
            try:
                ival = int(props[dkey])
                out[dkey] = max(128, min(3840, ival))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid {dkey}: {props[dkey]!r}") from exc

    for ikey in ("scene_index", "scene_total"):
        if ikey in props and props[ikey] is not None:
            try:
                out[ikey] = max(1, min(999, int(props[ikey])))
            except (TypeError, ValueError):
                pass

    if "visual_seed" in props and props["visual_seed"] is not None:
        try:
            out["visual_seed"] = max(0, min(2_147_483_647, int(props["visual_seed"])))
        except (TypeError, ValueError):
            pass

    raw_tags = props.get("tags")
    if isinstance(raw_tags, list):
        clean_tags = [str(t).strip()[:24] for t in raw_tags[:4] if str(t or "").strip()]
        if clean_tags:
            out["tags"] = clean_tags

    raw_used = props.get("used_motifs")
    if isinstance(raw_used, list):
        clean_used = [str(m).strip()[:32] for m in raw_used[:16] if str(m or "").strip()]
        if clean_used:
            out["used_motifs"] = clean_used

    # Optional phrases[] karaoke cues (strictly sanitized strings + numeric times)
    raw_phrases = props.get("phrases")
    if isinstance(raw_phrases, list):
        clean_phrases: list[dict[str, Any]] = []
        for ph in raw_phrases[:24]:
            if not isinstance(ph, dict):
                continue
            words = ph.get("words")
            if isinstance(words, list):
                clean_words: list[dict[str, Any]] = []
                for w in words[:48]:
                    if not isinstance(w, dict):
                        continue
                    txt = str(w.get("text") or w.get("word") or "").strip()[:32]
                    if not txt:
                        continue
                    clean_words.append(
                        {
                            "text": txt,
                            "start": max(0.0, float(w.get("start") or 0.0)),
                            "end": max(0.0, float(w.get("end") or 0.0)),
                        }
                    )
                if clean_words:
                    clean_phrases.append({"words": clean_words})
            elif ph.get("text"):
                clean_phrases.append(
                    {
                        "text": str(ph["text"]).strip()[:48],
                        "start": max(0.0, float(ph.get("start") or 0.0)),
                        "end": max(0.0, float(ph.get("end") or out["duration_sec"])),
                    }
                )
        if clean_phrases:
            out["phrases"] = clean_phrases

    return out


def get_template_cache_fields(
    scene_or_shot: dict[str, Any] | None,
) -> tuple[str, str, str]:
    """Return ``(template_id, template_version, style_preset)`` for cache key hashing."""
    if not isinstance(scene_or_shot, dict):
        return ("", "", "")
    tid = str(scene_or_shot.get("template_id") or "").strip()
    if tid not in ALLOWED_TEMPLATES:
        return ("", "", "")
    preset = str(scene_or_shot.get("style_preset") or "").strip()
    if preset not in ALLOWED_STYLE_PRESETS:
        preset = "cinematic_dark" if tid == "brand_bumper_3s" else "editorial_light"
    raw_dur = scene_or_shot.get("duration_sec") or scene_or_shot.get("duration")
    if raw_dur is not None:
        preset, _guard_reason = apply_render_budget_guard(preset, float(raw_dur))
    return (tid, TEMPLATE_VERSION, preset)


def _has_verified_show_in_video_citation(scene_or_shot: dict[str, Any] | None) -> bool:
    """Return True if a scene includes a citation dict with ``show_in_video`` truthy."""
    if not isinstance(scene_or_shot, dict):
        return False
    cites = scene_or_shot.get("citations")
    if not isinstance(cites, list):
        return False
    return any(isinstance(c, dict) and bool(c.get("show_in_video")) for c in cites)


def resolve_scene_motion_template(
    *,
    shot_or_scene: dict[str, Any] | None,
    scene_index: int,
    is_outro: bool = False,
    has_website_snapshot: bool = False,
    motion_template: dict[str, Any] | None = None,
    aspect_ratio: str = "9:16",
    capabilities: list[str] | tuple[str, ...] | None = None,
) -> tuple[str | None, dict[str, Any], str]:
    """Resolve effective GSAP template_id, metadata, and reason for logging.

    Rules:
    - Honors explicit per-scene ``template_id`` when valid.
    - When top-level ``motion_template`` is present and valid:
      - Outro card uses ``brand_bumper_3s``.
      - Scenes with verified ``show_in_video`` citations (and no live website snapshot)
        use ``citation_stat_card``.
      - Scene 1 (``scene_index == 0``) on 9:16 Reels uses ``kinetic_hook_9x16`` when
        no verified ``website_url`` snapshot is present (otherwise keeps portal scroll).
    """
    if capabilities is None:
        from engine.version import CAPABILITIES as _CAPS

        capabilities = _CAPS
    if "motion_graphics_v1" not in capabilities:
        return (None, {}, "capability_disabled")

    src = shot_or_scene if isinstance(shot_or_scene, dict) else {}
    mt = motion_template if isinstance(motion_template, dict) else {}
    mt_id = str(mt.get("template_id") or "").strip()
    mt_preset = str(mt.get("style_preset") or "").strip()
    if mt_preset not in ALLOWED_STYLE_PRESETS:
        mt_preset = ""

    explicit_id = str(src.get("template_id") or "").strip()
    if explicit_id and explicit_id in ALLOWED_TEMPLATES and not is_outro:
        if explicit_id in EXPLAINER_TEMPLATES and "motion_explainers_v1" not in capabilities:
            return (None, {}, "explainer_capability_disabled")
        if explicit_id in EXPLAINER_V2_TEMPLATES and "motion_explainers_v2" not in capabilities:
            return (None, {}, "explainer_v2_capability_disabled")
        preset = str(src.get("style_preset") or mt_preset or ("cinematic_dark" if explicit_id == "brand_bumper_3s" else "editorial_light")).strip()
        if preset not in ALLOWED_STYLE_PRESETS:
            preset = "editorial_light"
        g_dur = src.get("duration_sec") or src.get("duration")
        if g_dur is not None:
            try:
                eff_p, g_reason = apply_render_budget_guard(preset, float(g_dur))
                if g_reason:
                    preset = eff_p
                    print(
                        f"[MotionGraphics] budget_guard requested={src.get('style_preset')} effective={eff_p} "
                        f"duration_sec={float(g_dur):.2f} reason={g_reason}",
                        flush=True,
                    )
            except (TypeError, ValueError):
                pass
        return (
            explicit_id,
            {"style_preset": preset, "template_version": TEMPLATE_VERSION},
            "explicit_scene_template",
        )

    if mt_id not in ALLOWED_TEMPLATES:
        return (None, {}, "no_valid_motion_template")

    base_meta: dict[str, Any] = {
        "style_preset": mt_preset or ("cinematic_dark" if is_outro else "editorial_light"),
        "template_version": str(mt.get("template_version") or TEMPLATE_VERSION),
    }
    if mt.get("duration_sec") is not None:
        try:
            base_meta["duration_sec"] = float(mt["duration_sec"])
        except (TypeError, ValueError):
            pass

    guard_dur = src.get("duration_sec") or src.get("duration") or base_meta.get("duration_sec")
    if guard_dur is not None:
        try:
            req_p = str(base_meta["style_preset"])
            eff_p, g_reason = apply_render_budget_guard(req_p, float(guard_dur))
            if g_reason:
                base_meta["style_preset"] = eff_p
                base_meta["budget_guard_reason"] = g_reason
                print(
                    f"[MotionGraphics] budget_guard requested={req_p} effective={eff_p} "
                    f"duration_sec={float(guard_dur):.2f} reason={g_reason}",
                    flush=True,
                )
        except (TypeError, ValueError):
            pass

    if is_outro:
        outro_p = mt_preset or "cinematic_dark"
        if guard_dur is not None:
            try:
                outro_p, _ = apply_render_budget_guard(outro_p, float(guard_dur))
            except (TypeError, ValueError):
                pass
        return ("brand_bumper_3s", {**base_meta, "style_preset": outro_p}, "top_level_outro_bumper")

    if _has_verified_show_in_video_citation(src) and not has_website_snapshot:
        return ("citation_stat_card", base_meta, "verified_citation_stat_card")

    if scene_index == 0 and mt_id == "kinetic_hook_9x16" and str(aspect_ratio or "9:16").strip() == "9:16":
        if has_website_snapshot:
            return (None, {}, "scene1_has_website_snapshot")
        return ("kinetic_hook_9x16", base_meta, "top_level_kinetic_hook")

    if mt_id in EXPLAINER_TEMPLATES:
        if "motion_explainers_v1" not in capabilities:
            return (None, {}, "explainer_capability_disabled")
        if scene_index == 0 and has_website_snapshot:
            return (None, {}, "scene1_has_website_snapshot")
        return (mt_id, base_meta, f"top_level_{mt_id}")

    if mt_id in EXPLAINER_V2_TEMPLATES:
        if "motion_explainers_v2" not in capabilities:
            return (None, {}, "explainer_v2_capability_disabled")
        if scene_index == 0 and has_website_snapshot:
            return (None, {}, "scene1_has_website_snapshot")
        return (mt_id, base_meta, f"top_level_{mt_id}")

    return (None, {}, "scene_uses_build_scene_html")


def hydrate_template_html(template_id: str, validated_props: dict[str, Any]) -> str:
    """Load locked template HTML, inline local file:// asset URIs, and inject safe JSON props."""
    if template_id not in ALLOWED_TEMPLATES:
        raise ValueError(f"Unsupported template_id: {template_id!r}")
    tpl_path = _TEMPLATES_DIR / f"{template_id}.html"
    if not tpl_path.is_file():
        raise FileNotFoundError(f"Template not found: {tpl_path}")

    html = tpl_path.read_text(encoding="utf-8")

    # Point relative font/GSAP paths to absolute file:// URIs so temp HTML works offline
    fonts_uri = _FONTS_DIR.as_uri().rstrip("/") + "/"
    gsap_uri = _GSAP_JS_PATH.as_uri()
    html = html.replace("../../assets/fonts/", fonts_uri)
    html = html.replace("../lib/gsap.min.js", gsap_uri)

    safe_json = serialize_props_safe(validated_props)
    if not _PROPS_SCRIPT_RE.search(html):
        raise RuntimeError(f"Template {template_id!r} missing #template-props script tag.")
    html = _PROPS_SCRIPT_RE.sub(
        lambda m: f"{m.group(1)}{safe_json}{m.group(3)}",
        html,
        count=1,
    )
    return html


def _resolve_dimensions(
    template_id: str,
    validated_props: dict[str, Any],
    width: int | None,
    height: int | None,
) -> tuple[int, int]:
    if width and height:
        return int(width), int(height)
    if validated_props.get("width") and validated_props.get("height"):
        return int(validated_props["width"]), int(validated_props["height"])
    aspect = str(validated_props.get("aspect_ratio") or "").strip()
    if aspect == "16:9":
        return 1920, 1080
    if template_id == "citation_stat_card" and validated_props.get("alpha") and aspect != "9:16":
        return 1920, 1080
    return 1080, 1920


def launch_chromium_browser(playwright_instance: Any) -> Any:
    """Launch bundled Playwright Chromium, falling back to system Chrome/Edge if missing."""
    args = [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--allow-file-access-from-files",
    ]
    try:
        return playwright_instance.chromium.launch(args=args)
    except Exception:
        for ch in ("chrome", "msedge"):
            try:
                return playwright_instance.chromium.launch(channel=ch, args=args)
            except Exception:
                continue
        raise


def _capture_frames_pipe(
    *,
    template_id: str,
    validated_props: dict[str, Any],
    width: int,
    height: int,
    fps: int,
    ffmpeg_cmd: list[str],
    alpha: bool = False,
    query: str = "",
) -> None:
    """Launch headless Chromium, step window.__setTime(t) at native fps, pipe PNGs to FFmpeg."""
    from playwright.sync_api import sync_playwright

    dur = float(validated_props["duration_sec"])
    total_frames = max(1, int(round(dur * fps)))

    html = hydrate_template_html(template_id, validated_props)
    tmp_html_fd, tmp_html_path = tempfile.mkstemp(prefix=f"gsap_{template_id}_", suffix=".html")
    tmp_log_fd, tmp_log_path = tempfile.mkstemp(prefix=f"gsap_ffmpeg_{template_id}_", suffix=".log")
    os.close(tmp_log_fd)

    try:
        with os.fdopen(tmp_html_fd, "w", encoding="utf-8") as hf:
            hf.write(html)

        file_url = Path(tmp_html_path).as_uri()
        if query:
            file_url = f"{file_url}?{query.lstrip('?')}"

        with open(tmp_log_path, "wb") as log_fh:
            proc = subprocess.Popen(
                ffmpeg_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=log_fh,
            )
            try:
                with sync_playwright() as p:
                    browser = launch_chromium_browser(p)
                    try:
                        context = browser.new_context(
                            viewport={"width": width, "height": height},
                            device_scale_factor=1,
                        )
                        page = context.new_page()
                        page.goto(file_url, wait_until="load", timeout=15000)
                        page.wait_for_function("window.__READY === true", timeout=15000)
                        for idx in range(total_frames):
                            t_sec = min(dur, idx / float(fps))
                            page.evaluate(f"window.__setTime({t_sec:.5f})")
                            png_bytes = page.screenshot(
                                type="png",
                                omit_background=alpha,
                            )
                            if proc.stdin is None:
                                raise RuntimeError("FFmpeg stdin pipe closed unexpectedly.")
                            try:
                                proc.stdin.write(png_bytes)
                            except BrokenPipeError:
                                break
                    finally:
                        browser.close()
            finally:
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
            rc = proc.wait(timeout=180)
            if rc != 0:
                log_tail = ""
                try:
                    log_tail = Path(tmp_log_path).read_text(encoding="utf-8", errors="ignore")[-800:]
                except Exception:
                    pass
                raise RuntimeError(f"FFmpeg exited with code {rc}: {log_tail}")
    finally:
        for pth in (tmp_html_path, tmp_log_path):
            try:
                if os.path.isfile(pth):
                    os.unlink(pth)
            except OSError:
                pass


def render_gsap_segment_mp4(
    template_id: str,
    props: dict[str, Any],
    out_mp4: str,
    *,
    audio_wav: str | None = None,
    width: int | None = None,
    height: int | None = None,
    fps: int = 30,
    render_report: dict[str, Any] | None = None,
) -> str:
    """Render a locked GSAP template to H.264 MP4 (yuv420p, SAR 1:1, 48kHz stereo AAC)."""
    validated = validate_template_props(template_id, props)
    w, h = _resolve_dimensions(template_id, validated, width, height)
    dur = float(validated["duration_sec"])
    req_preset = str(validated["style_preset"])
    eff_preset, guard_reason = apply_render_budget_guard(req_preset, dur)
    if guard_reason:
        validated["style_preset"] = eff_preset
        print(
            f"[MotionGraphics] budget_guard requested={req_preset} effective={eff_preset} "
            f"duration_sec={dur:.2f} reason={guard_reason}",
            flush=True,
        )
        if isinstance(render_report, dict):
            guards = render_report.setdefault("budget_guard_applied", [])
            if isinstance(guards, list):
                guards.append(
                    {
                        "template_id": template_id,
                        "requested": req_preset,
                        "effective": eff_preset,
                        "duration_sec": round(dur, 2),
                        "reason": guard_reason,
                    }
                )
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)

    has_wav = bool(audio_wav and os.path.isfile(audio_wav) and os.path.getsize(audio_wav) > 0)
    cmd = [
        "ffmpeg", "-y",
        "-f", "image2pipe",
        "-vcodec", "png",
        "-r", str(int(fps)),
        "-i", "-",
    ]
    if has_wav:
        cmd.extend(["-i", str(audio_wav)])
    else:
        cmd.extend(["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={dur:.3f}"])

    crf_val = get_preset_crf_override(validated.get("style_preset"), DEFAULT_MP4_CRF)
    cmd.extend(
        [
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1:1",
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", str(crf_val),
            "-pix_fmt", "yuv420p",
            "-r", str(int(fps)),
            "-ar", "48000",
            "-ac", "2",
            "-c:a", "aac",
            "-b:a", "128k",
            "-shortest",
            "-movflags", "+faststart",
            out_mp4,
        ]
    )

    t0 = time.monotonic()
    _capture_frames_pipe(
        template_id=template_id,
        validated_props=validated,
        width=w,
        height=h,
        fps=int(fps),
        ffmpeg_cmd=cmd,
        alpha=False,
        query=f"aspect={'16:9' if w > h else '9:16'}",
    )
    elapsed = time.monotonic() - t0
    print(
        f"[GSAP-Render] {template_id} {w}x{h} {dur:.2f}s @ {fps}fps -> {out_mp4} ({elapsed:.2f}s)",
        flush=True,
    )
    return out_mp4


def render_gsap_alpha_webm(
    template_id: str,
    props: dict[str, Any],
    out_webm: str,
    *,
    width: int | None = None,
    height: int | None = None,
    fps: int = 30,
    render_report: dict[str, Any] | None = None,
) -> str:
    """Render a transparent GSAP overlay to VP9 WebM (yuva420p, auto-alt-ref 0)."""
    alpha_props = dict(props or {})
    alpha_props["alpha"] = True
    validated = validate_template_props(template_id, alpha_props)
    w, h = _resolve_dimensions(template_id, validated, width, height)
    dur = float(validated["duration_sec"])
    req_preset = str(validated["style_preset"])
    eff_preset, guard_reason = apply_render_budget_guard(req_preset, dur)
    if guard_reason:
        validated["style_preset"] = eff_preset
        print(
            f"[MotionGraphics] budget_guard requested={req_preset} effective={eff_preset} "
            f"duration_sec={dur:.2f} reason={guard_reason}",
            flush=True,
        )
        if isinstance(render_report, dict):
            guards = render_report.setdefault("budget_guard_applied", [])
            if isinstance(guards, list):
                guards.append(
                    {
                        "template_id": template_id,
                        "requested": req_preset,
                        "effective": eff_preset,
                        "duration_sec": round(dur, 2),
                        "reason": guard_reason,
                    }
                )
    os.makedirs(os.path.dirname(os.path.abspath(out_webm)), exist_ok=True)

    cmd = [
        "ffmpeg", "-y",
        "-f", "image2pipe",
        "-vcodec", "png",
        "-r", str(int(fps)),
        "-i", "-",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1:1",
        "-c:v", "libvpx-vp9",
        "-pix_fmt", "yuva420p",
        "-auto-alt-ref", "0",
        "-crf", "28",
        "-b:v", "0",
        "-r", str(int(fps)),
        "-an",
        out_webm,
    ]

    t0 = time.monotonic()
    _capture_frames_pipe(
        template_id=template_id,
        validated_props=validated,
        width=w,
        height=h,
        fps=int(fps),
        ffmpeg_cmd=cmd,
        alpha=True,
        query=f"alpha=1&aspect={'16:9' if w > h else '9:16'}",
    )
    elapsed = time.monotonic() - t0
    print(
        f"[GSAP-Alpha] {template_id} {w}x{h} {dur:.2f}s @ {fps}fps -> {out_webm} ({elapsed:.2f}s)",
        flush=True,
    )
    return out_webm


def render_gsap_template_with_fallback(
    template_id: str,
    props: dict[str, Any],
    out_mp4: str,
    *,
    audio_wav: str | None = None,
    width: int | None = None,
    height: int | None = None,
    fps: int = 30,
    render_report: dict[str, Any] | None = None,
) -> str | None:
    """Attempt GSAP template render; return None on error after logging fallback reason."""
    try:
        return render_gsap_segment_mp4(
            template_id=template_id,
            props=props,
            out_mp4=out_mp4,
            audio_wav=audio_wav,
            width=width,
            height=height,
            fps=fps,
            render_report=render_report,
        )
    except Exception as exc:
        reason = f"gsap_template_fallback:{template_id}:{type(exc).__name__}:{exc}"
        print(f"[GSAP-Fallback] {reason}", flush=True)
        if isinstance(render_report, dict):
            fbs = render_report.setdefault("fallbacks_fired", [])
            if isinstance(fbs, list):
                fbs.append(reason[:240])
        return None
