"""Auto-generate YouTube Thumbnails (1280x720) and Instagram Reel Covers (1080x1920)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from engine.hyperframes_bridge import COMPOSITION_2D_REGISTRY, find_hyperframes_cli

REPO_ROOT = Path(__file__).resolve().parent.parent


def build_cover_variables(
    title: str,
    highlight_stat: str,
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
    cover_mode: str,
    character: str = "advisor",
    course_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build --variables-file JSON for motion_engine/compositions/thumbnail_cover.html."""
    is_reel = cover_mode == "reel_cover"
    w, h = (1080, 1920) if is_reel else (1280, 720)
    lesson_badge = ""
    if isinstance(course_meta, dict) and course_meta.get("lesson_number"):
        lesson_badge = f"LESSON {course_meta['lesson_number']}/{course_meta.get('total_lessons') or course_meta['lesson_number']}"
    return {
        "cover_mode": cover_mode,
        "width": w,
        "height": h,
        "duration": 1.0,
        "title": (title or brand_kit.get("brand_name") or "Key Update").strip()[:80],
        "highlight_stat": (highlight_stat or "").strip()[:32],
        "lesson_badge": lesson_badge,
        "character": character,
        "header_pill": brand_kit.get("brand_name") or theme.get("header_pill") or "Key Insights",
        "brand_kit": brand_kit,
        "theme_name": str(theme.get("name") or "editorial"),
        "bg_top": brand_kit.get("primary_color") or brand_kit.get("primary_hex") or "#0B1F3A",
        "accent": brand_kit.get("accent_color") or brand_kit.get("accent_hex") or "#F59E0B",
    }


def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def _render_cover_pillow_fallback(
    variables: dict[str, Any],
    out_png: str,
) -> str:
    """Render crisp fallback cover PNG when HyperFrames/Chrome is unavailable."""
    w = int(variables.get("width") or 1280)
    h = int(variables.get("height") or 720)
    primary = _hex_to_rgb(variables.get("bg_top", "#0B1F3A"), (11, 31, 58))
    accent = _hex_to_rgb(variables.get("accent", "#F59E0B"), (245, 158, 11))

    img = Image.new("RGBA", (w, h), (*primary, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    # Subtle radial glow
    draw.ellipse(
        [int(w * 0.45), int(h * 0.05), int(w * 1.05), int(h * 0.75)],
        fill=(*accent, 38),
    )

    if variables.get("cover_mode") == "reel_cover":
        # Balanced vertical 9:16 cover frame (no dead bottom half)
        pad_x = 56
        top = 180
        bot = h - 180
        draw.rounded_rectangle(
            [pad_x, top, w - pad_x, bot],
            radius=40,
            fill=(15, 39, 72, 224),
            outline=(*accent, 210),
            width=5,
        )
        badge_box = [pad_x + 72, top + 96, pad_x + 440, top + 172]
    else:
        draw.rounded_rectangle(
            [48, 48, w - 48, h - 48],
            radius=32,
            fill=(15, 39, 72, 180),
            outline=(*accent, 190),
            width=4,
        )
        badge_box = [88, 96, 440, 166]

    draw.rounded_rectangle(badge_box, radius=24, fill=(*accent, 255))

    # Render crisp text inside the cover card so fallback covers are never blank
    from engine.compositor import _load_2d_font, _resolve_2d_font_paths, _wrap_2d_text

    bold_path, reg_path = _resolve_2d_font_paths()
    is_reel_cover = variables.get("cover_mode") == "reel_cover"
    pill_font = _load_2d_font(bold_path, 30 if is_reel_cover else 28)
    title_font = _load_2d_font(bold_path, 66 if is_reel_cover else 58)
    stat_font = _load_2d_font(bold_path, 36 if is_reel_cover else 32)
    sub_font = _load_2d_font(reg_path, 28 if is_reel_cover else 26)

    header_pill_txt = str(variables.get("header_pill") or "Key Insights").strip()[:28]
    title_txt = str(variables.get("title") or "").strip()
    stat_txt = str(variables.get("highlight_stat") or "").strip()[:28]
    bk_dict = variables.get("brand_kit") if isinstance(variables.get("brand_kit"), dict) else {}
    handle_txt = str(bk_dict.get("handle") or bk_dict.get("social_handle") or "").strip()

    # Fit badge width around header_pill_txt
    hb = draw.textbbox((0, 0), header_pill_txt, font=pill_font)
    pill_w = max(220, min(w - 200, (hb[2] - hb[0]) + 56))
    badge_box = [badge_box[0], badge_box[1], badge_box[0] + pill_w, badge_box[3]]
    draw.rounded_rectangle(badge_box, radius=24, fill=(*accent, 255))
    draw.text((badge_box[0] + 28, badge_box[1] + 18), header_pill_txt, fill=(11, 31, 58, 255), font=pill_font)

    text_x = badge_box[0]
    text_y = badge_box[3] + 44
    max_text_w = (w - text_x * 2) if is_reel_cover else (w - 220)
    for ln in _wrap_2d_text(title_txt, title_font, max_text_w, max_lines=3):
        draw.text((text_x, text_y), ln, fill=(255, 255, 255, 255), font=title_font)
        text_y += 80 if is_reel_cover else 70

    if stat_txt:
        text_y += 26
        sb = draw.textbbox((0, 0), stat_txt, font=stat_font)
        sw = min(max_text_w, (sb[2] - sb[0]) + 48)
        draw.rounded_rectangle([text_x, text_y, text_x + sw, text_y + 62], radius=18, fill=(11, 31, 58, 235), outline=(*accent, 235), width=3)
        draw.text((text_x + 24, text_y + 12), stat_txt, fill=(*accent, 255), font=stat_font)
        text_y += 82

    if handle_txt:
        draw.text((text_x, text_y + 10), handle_txt, fill=(203, 213, 225, 240), font=sub_font)

    lesson_badge = str(variables.get("lesson_badge") or "").strip()
    if lesson_badge:
        lb_box = [w - 280, h - 96, w - 64, h - 44]
        draw.rounded_rectangle(lb_box, radius=16, fill=(11, 31, 58, 235), outline=(*accent, 230), width=3)
        draw.text((lb_box[0] + 22, lb_box[1] + 14), lesson_badge, fill=(255, 255, 255, 255), font=sub_font)

    # Only composite logo in top-right if header_pill does not already show the brand (avoid duplicate tiny branding)
    logo_path = (variables.get("brand_kit") or {}).get("logo_path") or ""
    if logo_path and os.path.isfile(logo_path) and not is_reel_cover:
        try:
            logo = Image.open(logo_path).convert("RGBA")
            logo.thumbnail((140, 80), Image.Resampling.LANCZOS)
            lx = w - logo.width - 80
            ly = 80
            img.alpha_composite(logo, (lx, ly))
        except Exception as exc:
            print(f"Cover logo composite warning: {exc}")

    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    img.convert("RGB").save(out_png, "PNG")
    return out_png


def generate_cover_png(
    title: str,
    highlight_stat: str,
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
    cover_mode: str,
    out_png: str,
    work_dir: str,
    character: str = "advisor",
    course_meta: dict[str, Any] | None = None,
) -> str:
    """Render a 1-frame cover PNG via HyperFrames or Pillow fallback."""
    os.makedirs(work_dir, exist_ok=True)
    variables = build_cover_variables(
        title, highlight_stat, theme, brand_kit, cover_mode, character=character, course_meta=course_meta
    )
    vars_path = Path(work_dir) / f"vars_{cover_mode}.json"
    vars_path.write_text(json.dumps(variables, ensure_ascii=False, indent=2), encoding="utf-8")

    comp_html = COMPOSITION_2D_REGISTRY.get("thumbnail_cover")
    cli_cmd = find_hyperframes_cli()
    w, h = variables["width"], variables["height"]

    if comp_html and comp_html.exists() and cli_cmd:
        temp_mp4 = os.path.join(work_dir, f"{cover_mode}_still.mp4")
        cmd = [
            *cli_cmd,
            "render",
            str(comp_html),
            "--variables-file",
            str(vars_path),
            "--output",
            temp_mp4,
            "--width",
            str(w),
            "--height",
            str(h),
            "--duration",
            "0.2",
            "--fps",
            "5",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            if proc.returncode == 0 and os.path.isfile(temp_mp4) and os.path.getsize(temp_mp4) > 512:
                subprocess.run(
                    ["ffmpeg", "-y", "-i", temp_mp4, "-frames:v", "1", out_png],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if os.path.isfile(out_png) and os.path.getsize(out_png) > 512:
                    return out_png
        except Exception as exc:
            print(f"Cover HyperFrames fallback ({cover_mode}): {exc}")

    return _render_cover_pillow_fallback(variables, out_png)


def generate_job_covers(
    payload: dict[str, Any],
    video_title: str,
    chapters: list[dict[str, Any]],
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
    aspect_ratio: str,
    work_dir: str,
    course_meta: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Generate cover_9x16.png and/or thumbnail_16x9.png based on aspect_ratio or generate_covers."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    script = payload.get("script") if isinstance(payload.get("script"), dict) else {}
    gen_both = bool(
        payload.get("generate_covers")
        or data.get("generate_covers")
        or script.get("generate_covers")
    )

    first_stat = ""
    for ch in chapters:
        if ch.get("highlight_stat"):
            first_stat = str(ch["highlight_stat"])
            break

    result: dict[str, str] = {}
    if gen_both or aspect_ratio == "9:16":
        reel_png = os.path.join(work_dir, "cover_9x16.png")
        generate_cover_png(
            title=video_title,
            highlight_stat=first_stat,
            theme=theme,
            brand_kit=brand_kit,
            cover_mode="reel_cover",
            out_png=reel_png,
            work_dir=work_dir,
            course_meta=course_meta,
        )
        result["reel_cover_path"] = reel_png

    if gen_both or aspect_ratio == "16:9":
        yt_png = os.path.join(work_dir, "thumbnail_16x9.png")
        generate_cover_png(
            title=video_title,
            highlight_stat=first_stat,
            theme=theme,
            brand_kit=brand_kit,
            cover_mode="youtube_thumbnail",
            out_png=yt_png,
            work_dir=work_dir,
            course_meta=course_meta,
        )
        result["thumbnail_path"] = yt_png

    return result
