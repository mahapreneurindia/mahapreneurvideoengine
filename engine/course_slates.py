"""Course Lesson Intro Slate & Up Next / Course Complete Outro Bridge renderer."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from engine.hyperframes_bridge import COMPOSITION_2D_REGISTRY, find_hyperframes_cli

REPO_ROOT = Path(__file__).resolve().parent.parent
ASSETS_AUDIO_DIR = REPO_ROOT / "assets" / "audio"
ASSETS_SFX_DIR = REPO_ROOT / "assets" / "sfx"


def parse_course_meta(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Parse course_meta from nested dict OR top-level/script_data include_intro/include_outro flags."""
    if not isinstance(payload, dict):
        return None
    meta_obj = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    job_cfg = payload.get("job_config") if isinstance(payload.get("job_config"), dict) else {}
    cp_obj = payload.get("client_payload") if isinstance(payload.get("client_payload"), dict) else {}
    script_data = payload.get("script_data") if isinstance(payload.get("script_data"), dict) else {}
    raw = None
    raw_is_series = False
    for src in (payload, cp_obj, job_cfg, meta_obj, data_obj, script_data):
        if isinstance(src, dict) and isinstance(src.get("course_meta"), dict) and src["course_meta"]:
            raw = src["course_meta"]
            break
    if not raw:
        for src in (payload, cp_obj, job_cfg, meta_obj, data_obj, script_data):
            if isinstance(src, dict) and isinstance(src.get("series_meta"), dict) and src["series_meta"]:
                raw = src["series_meta"]
                raw_is_series = True
                break

    def _pick_any(*keys: str) -> Any:
        for src in (raw or {}, script_data, data_obj, job_cfg, meta_obj, cp_obj, payload):
            if isinstance(src, dict):
                for k in keys:
                    if k in src and src[k] is not None and src[k] != "":
                        return src[k]
        return None

    explicit_unit = str(_pick_any("unit_label", "item_label", "slate_kind") or "").strip().lower()
    series_title_any = _pick_any("series_title", "seriesTitle")
    enable_series = _pick_any("enable_series_slates", "enableSeriesSlates")
    mode_any = str(_pick_any("render_mode", "mode") or "").strip().lower()
    is_series = bool(
        raw_is_series
        or explicit_unit in ("episode", "series", "part")
        or (
            series_title_any
            and (_pick_any("episode_number", "episodeNumber", "part_number", "partNumber") is not None)
            and (_pick_any("total_episodes", "totalEpisodes", "total_parts", "totalParts") is not None)
            and (bool(enable_series) or mode_any == "documentary")
        )
    )

    if not raw and not is_series:
        has_real_course_fields = any(
            _pick_any(*grp) is not None
            for grp in (
                ("course_title", "courseTitle"),
                ("total_lessons", "totalLessons"),
                ("lesson_number", "lesson_index", "lessonIndex"),
                ("lesson_title", "lessonTitle"),
                ("next_lesson_title", "nextLessonTitle"),
            )
        )
        if not has_real_course_fields:
            return None
        has_inc_intro = _pick_any("include_intro", "includeIntro", "include_intro_slate")
        has_inc_outro = _pick_any("include_outro", "includeOutro", "include_outro_bridge")
        if has_inc_intro is not None and has_inc_outro is not None and not bool(has_inc_intro) and not bool(has_inc_outro):
            return None
        raw = {}

    if is_series:
        lesson_num = max(
            1,
            int(_pick_any("episode_number", "episodeNumber", "part_number", "partNumber", "lesson_number", "lesson_index", "lessonIndex") or 1),
        )
        total_lessons = max(
            lesson_num,
            int(_pick_any("total_episodes", "totalEpisodes", "total_parts", "totalParts", "total_lessons", "totalLessons") or lesson_num),
        )
        unit_label = "EPISODE"
        slate_kind = "episode"
        course_title = str(_pick_any("series_title", "seriesTitle", "course_title", "courseTitle") or "").strip()
        lesson_title = str(_pick_any("episode_title", "episodeTitle", "lesson_title", "lessonTitle", "title") or "").strip()
        next_lesson_title = str(_pick_any("next_episode_title", "nextEpisodeTitle", "next_lesson_title", "nextLessonTitle") or "").strip()
    else:
        lesson_num = max(1, int(_pick_any("lesson_number", "lesson_index", "lessonIndex") or 1))
        total_lessons = max(lesson_num, int(_pick_any("total_lessons", "totalLessons") or lesson_num))
        unit_label = "LESSON"
        slate_kind = "lesson"
        course_title = str(_pick_any("course_title", "courseTitle") or "").strip()
        lesson_title = str(_pick_any("lesson_title", "lessonTitle", "title") or "").strip()
        next_lesson_title = str(_pick_any("next_lesson_title", "nextLessonTitle") or "").strip()

    lang_raw = str(_pick_any("ttsLanguageCode", "gammaLanguage", "language", "language_code") or "en").strip().lower().split("-")[0]
    if lang_raw not in ("en", "hi", "mr"):
        lang_raw = "en"

    return {
        "course_title": course_title,
        "lesson_number": lesson_num,
        "total_lessons": total_lessons,
        "lesson_title": lesson_title,
        "next_lesson_title": next_lesson_title,
        "unit_label": unit_label,
        "slate_kind": slate_kind,
        "language": lang_raw,
        "include_intro_slate": bool(
            _pick_any("include_intro_slate", "include_intro", "includeIntro")
            if _pick_any("include_intro_slate", "include_intro", "includeIntro") is not None
            else True
        ),
        "include_outro_bridge": bool(
            _pick_any("include_outro_bridge", "include_outro", "includeOutro")
            if _pick_any("include_outro_bridge", "include_outro", "includeOutro") is not None
            else True
        ),
    }


def determine_outro_mode(course_meta: dict[str, Any]) -> str:
    """Return 'outro_next' for mid-course lessons, else 'outro_complete'."""
    next_title = str(course_meta.get("next_lesson_title") or "").strip()
    num = int(course_meta.get("lesson_number") or 1)
    total = int(course_meta.get("total_lessons") or 1)
    if next_title and num < total:
        return "outro_next"
    return "outro_complete"


def _load_devanagari_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/tmp/video-job/Mukta-Bold.ttf",
        str(REPO_ROOT / "assets" / "fonts" / "NotoSansDevanagari-Bold.ttf"),
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
        "C:/Windows/Fonts/Nirmala.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for fp in candidates:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def wrap_slate_text(text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    """Wrap Marathi/Hindi/English text cleanly within max_width pixels without clipping."""
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    dummy = Image.new("RGB", (10, 10))
    draw = ImageDraw.Draw(dummy)
    for w in words[1:]:
        cand = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), cand, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines[:4]


def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def _attach_slate_audio(silent_mp4: str, out_mp4: str, duration: float, work_dir: str) -> str:
    """Attach clean 48000 Hz stereo audio (with subtle -20 dB chime/click if present)."""
    chime = ""
    for cand in (
        ASSETS_AUDIO_DIR / "click.wav",
        ASSETS_SFX_DIR / "chime.wav",
        ASSETS_SFX_DIR / "whoosh.wav",
    ):
        if cand.is_file():
            chime = str(cand)
            break

    if chime:
        cmd = [
            "ffmpeg", "-y",
            "-i", silent_mp4,
            "-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
            "-i", chime,
            "-filter_complex",
            "[2:a]aresample=48000,aformat=channel_layouts=stereo,adelay=200|200,volume=-20dB[sfx];"
            "[1:a][sfx]amix=inputs=2:duration=first:normalize=0[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart", out_mp4,
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-i", silent_mp4,
            "-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
            "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart", out_mp4,
        ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out_mp4


def _render_slate_pillow_fallback(
    variables: dict[str, Any],
    width: int,
    height: int,
    duration: float,
    out_silent_mp4: str,
    work_dir: str,
) -> str:
    """Deterministic Pillow + FFmpeg fallback for course intro/outro slates."""
    primary = _hex_to_rgb(variables.get("bg_top", "#0B1F3A"), (11, 31, 58))
    accent = _hex_to_rgb(variables.get("accent", "#F59E0B"), (245, 158, 11))
    mode = variables.get("slate_mode", "intro")
    num = int(variables.get("lesson_number") or 1)
    total = max(num, int(variables.get("total_lessons") or 1))

    img = Image.new("RGBA", (width, height), (*primary, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    pad_x = int(width * 0.08)
    pad_y = int(height * 0.12)
    draw.rounded_rectangle(
        [pad_x, pad_y, width - pad_x, height - pad_y],
        radius=32,
        fill=(15, 39, 72, 230),
        outline=(*accent, 210),
        width=4,
    )

    eyebrow_font = _load_devanagari_font(26 if width > height else 24)
    pill_font = _load_devanagari_font(24 if width > height else 22)
    title_font = _load_devanagari_font(54 if width > height else 46)

    unit_label = str(variables.get("unit_label") or "LESSON").strip().upper() or "LESSON"
    is_episode = unit_label == "EPISODE"
    lang_code = str(variables.get("language") or "en").strip().lower().split("-")[0]
    if is_episode:
        default_eyebrow = {"mr": "मालिका", "hi": "सीरीज़"}.get(lang_code, "SERIES")
    else:
        default_eyebrow = {"mr": "ऑनलाइन कोर्स", "hi": "ऑनलाइन कोर्स"}.get(lang_code, "ONLINE COURSE")
    eyebrow = str(variables.get("course_title") or default_eyebrow)
    bk_ctx = variables.get("brand_kit") or {}
    sub_cta = str(bk_ctx.get("outro_tagline") or bk_ctx.get("handle") or "").strip()
    if mode == "outro_next":
        pill_txt = f"UP NEXT · {unit_label} {num + 1} OF {total}"
        main_txt = str(variables.get("next_lesson_title") or "")
        pct = min(1.0, (num + 1) / float(total))
    elif mode == "outro_complete":
        pill_txt = "SERIES COMPLETE" if is_episode else "COURSE COMPLETE"
        main_txt = "All Episodes Complete" if is_episode else "All Lessons Complete"
        pct = 1.0
    else:
        pill_txt = f"{unit_label} {num} OF {total}"
        main_txt = str(variables.get("lesson_title") or "")
        pct = min(1.0, num / float(total))

    inner_x = pad_x + 48
    inner_w = width - 2 * inner_x
    draw.text((inner_x, pad_y + 44), eyebrow, fill=(226, 232, 240, 230), font=eyebrow_font)
    tb = draw.textbbox((0, 0), pill_txt, font=pill_font)
    text_w = max(0, tb[2] - tb[0])
    pill_w = min(inner_w, max(320, text_w + 56))
    draw.rounded_rectangle([inner_x, pad_y + 100, inner_x + pill_w, pad_y + 154], radius=24, fill=(*accent, 255))
    draw.text((inner_x + 28, pad_y + 112), pill_txt, fill=(11, 31, 58, 255), font=pill_font)

    y_cursor = pad_y + 200
    for line in wrap_slate_text(main_txt, title_font, inner_w):
        draw.text((inner_x, y_cursor), line, fill=(255, 255, 255, 255), font=title_font)
        y_cursor += 68 if width > height else 58
    if mode == "outro_complete" and sub_cta:
        draw.text((inner_x, y_cursor + 12), sub_cta, fill=(203, 213, 225, 235), font=eyebrow_font)

    # Progress bar
    bar_y = height - pad_y - 90
    draw.rounded_rectangle([inner_x, bar_y, width - inner_x, bar_y + 16], radius=8, fill=(255, 255, 255, 45))
    fill_w = max(24, int(inner_w * pct))
    draw.rounded_rectangle([inner_x, bar_y, inner_x + fill_w, bar_y + 16], radius=8, fill=(*accent, 255))

    # Optional brand logo pill matched pixel-for-pixel to gamma_deck.py top-right watermark coords
    logo_path = (variables.get("brand_kit") or {}).get("logo_path") or ""
    if logo_path and os.path.isfile(logo_path):
        try:
            bk = variables.get("brand_kit") or {}
            bd_mode = str(bk.get("logo_backdrop") or bk.get("logoBackdrop") or "auto").strip().lower().replace(" ", "_")
            if bd_mode in ("auto", "", "none"):
                bd_mode = "light_pill"
            logo = Image.open(logo_path).convert("RGBA")
            target_h = max(32, int(height * 0.048))
            ratio = target_h / max(1.0, float(logo.height))
            target_w = min(int(width * 0.16), max(24, int(round(logo.width * ratio))))
            if logo.width > target_w:
                logo = ImageOps.contain(logo, (target_w, target_h), Image.Resampling.LANCZOS)
            else:
                logo = logo.resize((target_w, target_h), Image.Resampling.LANCZOS)
            lg_pad_x, lg_pad_y = 18, 10
            pw = logo.width + lg_pad_x * 2
            ph = logo.height + lg_pad_y * 2
            px2 = width - max(32, int(width * 0.02))
            px1 = max(12, px2 - pw)
            py1 = max(24, int(height * 0.024))
            py2 = py1 + ph
            if bd_mode == "light_pill":
                draw.rounded_rectangle([px1, py1, px2, py2], radius=ph // 2, fill=(255, 255, 255, 240), outline=(15, 23, 42, 46), width=2)
            elif bd_mode == "dark_pill":
                draw.rounded_rectangle([px1, py1, px2, py2], radius=ph // 2, fill=(15, 23, 42, 230), outline=(255, 255, 255, 58), width=2)
            img.alpha_composite(logo, (px1 + lg_pad_x, py1 + lg_pad_y))
        except Exception:
            pass

    png_path = os.path.join(work_dir, f"slate_{mode}.png")
    img.convert("RGB").save(png_path, "PNG")

    total_frames = max(30, int(round(duration * 30)))
    vf = (
        f"scale={width * 2}:{height * 2},"
        f"zoompan=z='min(zoom+0.0006,1.04)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={total_frames}:s={width}x{height}:fps=30,format=yuv420p"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-loop", "1", "-i", png_path, "-t", f"{duration:.3f}",
            "-vf", vf, "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-an", out_silent_mp4,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return out_silent_mp4


def render_course_slate_mp4(
    course_meta: dict[str, Any],
    slate_mode: str,
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
    width: int,
    height: int,
    out_mp4: str,
    work_dir: str,
    duration: float = 2.5,
) -> str:
    """Render intro or outro course slate MP4 (HyperFrames primary + Pillow/FFmpeg fallback)."""
    os.makedirs(work_dir, exist_ok=True)
    variables = {
        "slate_mode": slate_mode,
        "course_title": course_meta.get("course_title", ""),
        "lesson_number": course_meta.get("lesson_number", 1),
        "total_lessons": course_meta.get("total_lessons", 1),
        "lesson_title": course_meta.get("lesson_title", ""),
        "next_lesson_title": course_meta.get("next_lesson_title", ""),
        "unit_label": course_meta.get("unit_label", "LESSON"),
        "slate_kind": course_meta.get("slate_kind", "lesson"),
        "language": course_meta.get("language", "en"),
        "duration": duration,
        "width": width,
        "height": height,
        "brand_kit": brand_kit,
        "bg_top": brand_kit.get("primary_hex") or "#0B1F3A",
        "accent": brand_kit.get("accent_hex") or "#F59E0B",
        "header_pill": brand_kit.get("brand_name") or theme.get("header_pill") or "",
    }
    vars_path = Path(work_dir) / f"vars_slate_{slate_mode}.json"
    vars_path.write_text(json.dumps(variables, ensure_ascii=False, indent=2), encoding="utf-8")

    silent_mp4 = os.path.join(work_dir, f"slate_{slate_mode}_silent.mp4")
    comp_html = COMPOSITION_2D_REGISTRY.get("course_slate")
    cli_cmd = find_hyperframes_cli()
    rendered = False

    if comp_html and comp_html.exists() and cli_cmd:
        cmd = [
            *cli_cmd, "render", str(comp_html),
            "--variables-file", str(vars_path),
            "--output", silent_mp4,
            "--width", str(width), "--height", str(height),
            "--duration", f"{duration:.3f}", "--fps", "30",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            rendered = proc.returncode == 0 and os.path.isfile(silent_mp4) and os.path.getsize(silent_mp4) > 1024
        except Exception:
            rendered = False

    if not rendered:
        _render_slate_pillow_fallback(variables, width, height, duration, silent_mp4, work_dir)

    return _attach_slate_audio(silent_mp4, out_mp4, duration, work_dir)


def render_lesson_slates(
    course_meta: dict[str, Any] | None,
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
    width: int,
    height: int,
    work_dir: str,
) -> dict[str, str]:
    """Render enabled intro_slate.mp4 and outro_bridge.mp4 for a course lesson."""
    if not course_meta:
        return {}
    out: dict[str, str] = {}
    if course_meta.get("include_intro_slate") and course_meta.get("lesson_title"):
        intro_mp4 = os.path.join(work_dir, "intro_slate.mp4")
        out["intro_mp4"] = render_course_slate_mp4(
            course_meta, "intro", theme, brand_kit, width, height, intro_mp4, work_dir, duration=2.5
        )
    if course_meta.get("include_outro_bridge"):
        outro_mode = determine_outro_mode(course_meta)
        outro_mp4 = os.path.join(work_dir, "outro_bridge.mp4")
        out["outro_mp4"] = render_course_slate_mp4(
            course_meta, outro_mode, theme, brand_kit, width, height, outro_mp4, work_dir, duration=3.0
        )
    return out
