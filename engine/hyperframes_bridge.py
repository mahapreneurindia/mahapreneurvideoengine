"""HyperFrames CLI bridge and --variables-file builder for 2D Explainer compositions."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSITIONS_2D_DIR = REPO_ROOT / "motion_engine" / "compositions" / "2d"
COMPOSITIONS_25D_DIR = REPO_ROOT / "motion_engine" / "compositions" / "25d"

COMPOSITION_2D_REGISTRY: dict[str, Path] = {
    "2d_character_presenter": COMPOSITIONS_2D_DIR / "2d_character_presenter.html",
    "2d_process_flowchart": COMPOSITIONS_2D_DIR / "2d_process_flowchart.html",
    "2d_whiteboard_sketch": COMPOSITIONS_2D_DIR / "2d_whiteboard_sketch.html",
    "2d_parallax_story": COMPOSITIONS_2D_DIR / "2d_parallax_story.html",
    "2d_data_chart": COMPOSITIONS_2D_DIR / "2d_data_chart.html",
    "2d_lottie_spotlight": COMPOSITIONS_2D_DIR / "2d_lottie_spotlight.html",
    "25d_xray_cutaway": COMPOSITIONS_25D_DIR / "25d_xray_cutaway.html",
    "25d_zoom_loupe": COMPOSITIONS_25D_DIR / "25d_zoom_loupe.html",
    "25d_rapid_breakdown": COMPOSITIONS_25D_DIR / "25d_rapid_breakdown.html",
    "3d_cutaway_stage": COMPOSITIONS_25D_DIR / "3d_cutaway_stage.html",
    "stat_counter_roll": REPO_ROOT / "motion_engine" / "compositions" / "stat_counter_roll.html",
    "cta_endcard": REPO_ROOT / "motion_engine" / "compositions" / "cta_endcard.html",
    "thumbnail_cover": REPO_ROOT / "motion_engine" / "compositions" / "thumbnail_cover.html",
    "ugc_hud_overlay": REPO_ROOT / "motion_engine" / "compositions" / "ugc_hud_overlay.html",
    "course_slate": REPO_ROOT / "motion_engine" / "compositions" / "course_slate.html",
}


def _rgb_to_hex(color: Any, fallback: str = "#0B1F3A") -> str:
    if isinstance(color, str) and color.startswith("#"):
        return color
    if isinstance(color, (list, tuple)) and len(color) >= 3:
        r, g, b = int(color[0]), int(color[1]), int(color[2])
        return f"#{r:02X}{g:02X}{b:02X}"
    return fallback


def build_scene_variables(
    shot: dict[str, Any],
    theme: dict[str, Any],
    duration: float,
    width: int,
    height: int,
    mouth_cues: list[int] | None = None,
    lip_sync_fps: int = 15,
    captions: list[dict[str, Any]] | None = None,
    caption_phrases: list[dict[str, Any]] | None = None,
    caption_style: str = "lower_third",
    brand_kit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the --variables-file JSON dictionary consumed by 2D HyperFrames compositions."""
    aspect_ratio = "16:9" if width > height else "9:16"
    narration = str(shot.get("narration") or shot.get("marathi_narration") or "").strip()
    title = str(shot.get("title") or shot.get("scene") or "").strip()
    if not title and narration:
        title = narration.split("।")[0].split(".")[0].strip()[:72]

    return {
        "scene_index": int(shot.get("scene_index", shot.get("index", 0))),
        "shot_type": str(shot.get("shot_type", "2d_character_presenter")),
        "title": title,
        "subtitle": str(shot.get("subtitle") or "").strip(),
        "narration": narration,
        "header_pill": str(theme.get("header_pill") or "माहिती अपडेट"),
        "character": str(shot.get("character") or "advisor"),
        "prop": str(shot.get("prop") or "document"),
        "lottie_path": str(shot.get("lottie_path") or ""),
        "lottie_key": str(shot.get("lottie_key") or ""),
        "lottie_loop": bool(shot.get("lottie_loop", True)),
        "cutaway_subject": str(shot.get("cutaway_subject") or "vault_finance"),
        "beats": list(shot.get("beats") or []),
        "model_3d_path": str(shot.get("model_3d_path") or ""),
        "model_3d_key": str(shot.get("model_3d_key") or ""),
        "ugc_layout": str(shot.get("ugc_layout") or ""),
        "speaker_slot": str(shot.get("speaker_slot") or "primary"),
        "caption_style": str(caption_style or "lower_third"),
        "steps": list(shot.get("steps") or []),
        "highlight_stat": str(shot.get("highlight_stat") or "").strip(),
        "cta_text": str(shot.get("cta_text") or "अधिक माहितीसाठी फॉलो करा").strip(),
        "duration": round(max(1.5, float(duration)), 3),
        "width": int(width),
        "height": int(height),
        "aspect_ratio": aspect_ratio,
        "mouth_cues": list(mouth_cues or [0]),
        "lip_sync_fps": int(lip_sync_fps),
        "captions": list(captions or ([{"start": 0.0, "end": round(duration, 2), "text": narration}] if narration else [])),
        "caption_phrases": list(caption_phrases or []),
        "chart_data": shot.get("chart_data"),
        "brand_kit": dict(brand_kit or {}),
        "theme_name": str(theme.get("name") or "govt_scheme"),
        "bg_top": _rgb_to_hex(theme.get("bg_top"), "#0B1F3A"),
        "bg_bottom": _rgb_to_hex(theme.get("bg_bottom"), "#071428"),
        "accent": _rgb_to_hex(theme.get("accent"), "#F59E0B"),
        "text_color": _rgb_to_hex(theme.get("text"), "#FFFFFF"),
        "card_bg": _rgb_to_hex(theme.get("card_bg"), "#0F2748"),
        "stat_bg": _rgb_to_hex(theme.get("stat_bg"), "#F59E0B"),
        "stat_fg": _rgb_to_hex(theme.get("stat_fg"), "#0B1F3A"),
    }


def find_hyperframes_cli() -> list[str] | None:
    """Locate an installed HyperFrames CLI binary, or return None if unavailable."""
    env_bin = os.environ.get("HYPERFRAMES_CLI", "").strip()
    if env_bin and shutil.which(env_bin):
        return [env_bin]
    direct = shutil.which("hyperframes")
    if direct:
        return [direct]
    return None


def render_hyperframes_scene(
    shot: dict[str, Any],
    theme: dict[str, Any],
    duration: float,
    width: int,
    height: int,
    out_mp4: str,
    work_dir: str,
    mouth_cues: list[int] | None = None,
    lip_sync_fps: int = 15,
    captions: list[dict[str, Any]] | None = None,
    caption_phrases: list[dict[str, Any]] | None = None,
    caption_style: str = "lower_third",
    brand_kit: dict[str, Any] | None = None,
    chrome_swiftshader: bool = False,
) -> tuple[str | None, str]:
    """Write --variables-file JSON and attempt HyperFrames render; returns (mp4_or_None, vars_json_path)."""
    os.makedirs(work_dir, exist_ok=True)
    idx = int(shot.get("scene_index", shot.get("index", 0)))
    vars_path = Path(work_dir) / f"scene_{idx:02d}_variables.json"
    variables = build_scene_variables(
        shot=shot,
        theme=theme,
        duration=duration,
        width=width,
        height=height,
        mouth_cues=mouth_cues,
        lip_sync_fps=lip_sync_fps,
        captions=captions,
        caption_phrases=caption_phrases,
        caption_style=caption_style,
        brand_kit=brand_kit,
    )
    vars_path.write_text(json.dumps(variables, ensure_ascii=False, indent=2), encoding="utf-8")

    shot_type = str(shot.get("shot_type") or "")
    comp_html = COMPOSITION_2D_REGISTRY.get(shot_type)
    cli_cmd = find_hyperframes_cli()

    if not comp_html or not comp_html.exists() or not cli_cmd:
        return None, str(vars_path)

    cmd = [
        *cli_cmd,
        "render",
        str(comp_html),
        "--variables-file",
        str(vars_path),
        "--output",
        str(out_mp4),
        "--width",
        str(width),
        "--height",
        str(height),
        "--duration",
        f"{max(1.5, float(duration)):.3f}",
        "--fps",
        "30",
    ]
    if chrome_swiftshader or shot_type == "3d_cutaway_stage":
        extra_flags = os.environ.get(
            "HYPERFRAMES_BROWSER_ARGS",
            "--use-gl=angle --use-angle=swiftshader --enable-webgl",
        ).strip()
        if extra_flags and os.environ.get("HYPERFRAMES_PASS_BROWSER_ARGS", "").lower() in ("1", "true"):
            cmd.extend(["--browser-args", extra_flags])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        if proc.returncode == 0 and os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 1024:
            return str(out_mp4), str(vars_path)
        print(f"HyperFrames scene {idx} fallback (rc={proc.returncode}): {proc.stderr[:200]}")
    except Exception as exc:
        print(f"HyperFrames scene {idx} fallback ({exc})")

    return None, str(vars_path)
