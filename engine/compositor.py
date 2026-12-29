"""2D Explainer Animation compositor orchestrating HyperFrames, lip-sync, micro-SFX, and FFmpeg xfade."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from overlay_renderer import stitch_scenes_with_xfade  # noqa: E402

from engine.audio_master import master_audio_ebu_r128
from engine.audio_mixer import mix_2d_audio_with_micro_sfx
from engine.character_rig import resolve_character_dna
from engine.hyperframes_bridge import render_hyperframes_scene
from engine.lip_sync import extract_mouth_cues
from engine.playwright_2d_renderer import (
    Playwright2DSession,
    build_outro_html,
    align_snapshot_visual_preset,
    build_scene_html,
    resolve_platform_target,
    resolve_visual_preset,
)
from engine.shot_planner import plan_25d_cutaway_shots, plan_2d_shots, plan_ugc_clone_shots
from engine.website_snapshot import capture_website_snapshot, pick_preferred_snapshot_url
from engine.ugc_clone import (
    cleanup_staged_audio,
    download_product_media,
    generate_ugc_avatar_clip,
    resolve_avatar_for_scene,
    stage_audio_to_supabase,
)
from engine.tts_sarvam import synthesize_marathi_tts
from engine.word_aligner import align_scene_words, extract_keyterms, export_words_to_srt, select_display_caption_text


def _draw_theme_gradient(width: int, height: int, bg_top: tuple, bg_bottom: tuple) -> Image.Image:
    base = Image.new("RGBA", (width, height), (*bg_top[:3], 255))
    draw = ImageDraw.Draw(base)
    r1, g1, b1 = bg_top[:3]
    r2, g2, b2 = bg_bottom[:3]
    for y in range(0, height, 4):
        t = y / max(1, height - 1)
        r = int(r1 + (r2 - r1) * t)
        g = int(g1 + (g2 - g1) * t)
        b = int(b1 + (b2 - b1) * t)
        draw.rectangle([0, y, width, min(height, y + 4)], fill=(r, g, b, 255))
    return base


def _draw_2d_backdrop_layer(
    img: Image.Image,
    shot: dict[str, Any],
    theme: dict[str, Any],
) -> None:
    """Draw structured, labeled 2D vector graphics behind/above the text card (never blank shapes or generic silhouettes)."""
    w, h = img.size
    draw = ImageDraw.Draw(img, "RGBA")
    accent = tuple(theme.get("accent", (245, 158, 11))[:3])
    card_bg = tuple(theme.get("card_bg", (15, 39, 72))[:3])
    bg_top = tuple(theme.get("bg_top", (11, 31, 58))[:3])
    shot_type = str(shot.get("shot_type") or "2d_character_presenter")
    visual_type = str(shot.get("visual_type") or "").strip().lower()
    is_portrait = h > w

    bold_path, reg_path = _resolve_2d_font_paths()
    step_num_font = _load_2d_font(bold_path, 26 if is_portrait else 24)
    step_txt_font = _load_2d_font(bold_path, 28 if is_portrait else 24)
    pill_txt_font = _load_2d_font(bold_path, 26 if is_portrait else 22)
    stat_big_font = _load_2d_font(bold_path, 62 if is_portrait else 54)
    stat_sub_font = _load_2d_font(reg_path, 24 if is_portrait else 22)

    # Subtle dot/grid texture
    step = max(48, w // 18)
    for gx in range(step, w, step):
        for gy in range(step, h, step):
            draw.ellipse([gx - 2, gy - 2, gx + 2, gy + 2], fill=(*accent, 28))

    checklist_items = [
        str(s).strip()
        for s in (shot.get("checklist") or shot.get("checklist_items") or [])
        if str(s).strip()
    ]
    step_items = [
        str(s).strip()
        for s in (shot.get("steps") or shot.get("timeline_steps") or [])
        if str(s).strip()
    ]
    tag_items = [
        str(s).strip()
        for s in (shot.get("tags") or [])
        if str(s).strip()
    ]
    bullet_items = [
        str(s).strip()
        for s in (shot.get("bullets") or shot.get("points") or [])
        if str(s).strip()
    ]
    title_fallback = str(shot.get("title") or shot.get("scene_title") or shot.get("headline") or "").strip()
    stat_val = str(shot.get("hero_stat") or shot.get("highlight_stat") or shot.get("stat") or "").strip()

    # 1. Checklist / Flowchart / Timeline -> numbered rounded bars with REAL text inside
    if visual_type in ("doc_checklist", "documents_checklist", "timeline_bar", "timeline_steps") or shot_type == "2d_process_flowchart":
        labels = checklist_items or step_items or bullet_items or ([title_fallback] if title_fallback else ["Compliance Step"])
        labels = labels[:3]
        box_w = int(w * 0.84) if is_portrait else int(w * 0.30)
        box_x = (w - box_w) // 2 if is_portrait else int(w * 0.05)
        start_y = int(h * 0.14) if is_portrait else int(h * 0.18)
        row_h = 104 if is_portrait else 112
        row_gap = 24
        for i, lbl in enumerate(labels):
            by = start_y + i * (row_h + row_gap)
            draw.rounded_rectangle(
                [box_x, by, box_x + box_w, by + row_h],
                radius=22,
                fill=(*card_bg, 232),
                outline=(*accent, 220),
                width=3,
            )
            bx = box_x + 22
            bcy = by + row_h // 2
            draw.ellipse([bx, bcy - 22, bx + 44, bcy + 22], fill=(*accent, 255))
            num_lbl = f"{i + 1}"
            nb = draw.textbbox((0, 0), num_lbl, font=step_num_font)
            nw, nh = nb[2] - nb[0], nb[3] - nb[1]
            draw.text((bx + 22 - nw // 2, bcy - nh // 2 - nb[1]), num_lbl, fill=(11, 31, 58, 255), font=step_num_font)
            txt_x = bx + 62
            txt_max_w = box_w - 92
            wrapped = _wrap_2d_text(lbl, step_txt_font, txt_max_w, max_lines=2)
            line_h = 34 if is_portrait else 30
            start_ty = bcy - (len(wrapped) * line_h) // 2
            for li, ln in enumerate(wrapped):
                draw.text((txt_x, start_ty + li * line_h), ln, fill=(255, 255, 255, 255), font=step_txt_font)
        return

    # 2. Pill grid / Parallax -> labeled key-point pills (never a blank circle)
    if visual_type == "pill_grid" or shot_type == "2d_parallax_story":
        pills = tag_items or step_items or bullet_items or ([title_fallback] if title_fallback else ["Key Insight"])
        pills = pills[:3]
        box_w = int(w * 0.84) if is_portrait else int(w * 0.30)
        box_x = (w - box_w) // 2 if is_portrait else int(w * 0.05)
        start_y = int(h * 0.14) if is_portrait else int(h * 0.18)
        row_h = 92 if is_portrait else 96
        row_gap = 20
        for i, pt in enumerate(pills):
            by = start_y + i * (row_h + row_gap)
            draw.rounded_rectangle(
                [box_x, by, box_x + box_w, by + row_h],
                radius=24,
                fill=(*card_bg, 225),
                outline=(*accent, 210),
                width=3,
            )
            draw.ellipse([box_x + 24, by + row_h // 2 - 9, box_x + 42, by + row_h // 2 + 9], fill=(*accent, 255))
            wrapped = _wrap_2d_text(pt, pill_txt_font, box_w - 86, max_lines=2)
            line_h = 32 if is_portrait else 28
            start_ty = by + row_h // 2 - (len(wrapped) * line_h) // 2
            for li, ln in enumerate(wrapped):
                draw.text((box_x + 60, start_ty + li * line_h), ln, fill=(248, 250, 252, 255), font=pill_txt_font)
        return

    # 3. Stat spotlight / Data chart -> labeled ring with stat text inside
    if visual_type == "stat_spotlight" or shot_type == "2d_data_chart":
        cx = int(w * 0.50) if is_portrait else int(w * 0.20)
        cy = int(h * 0.30) if is_portrait else int(h * 0.48)
        r = int(min(w, h) * 0.16)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*card_bg, 235), outline=(*accent, 240), width=16)
        inner_r = int(r * 0.76)
        draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=(*bg_top, 245))
        ring_txt = (stat_val or f"#{int(shot.get('scene_index', shot.get('index', 0))) + 1:02d}")[:8]
        rb = draw.textbbox((0, 0), ring_txt, font=stat_big_font)
        rw, rh = rb[2] - rb[0], rb[3] - rb[1]
        draw.text((cx - rw // 2, cy - rh // 2 - rb[1]), ring_txt, fill=(255, 255, 255, 255), font=stat_big_font)
        sub_lbl = str(shot.get("hero_label") or shot.get("kicker") or title_fallback)[:36]
        if sub_lbl:
            sb = draw.textbbox((0, 0), sub_lbl, font=stat_sub_font)
            sw = sb[2] - sb[0]
            draw.text((cx - sw // 2, cy + r + 20), sub_lbl, fill=(226, 232, 240, 245), font=stat_sub_font)
        return

    # 4. Default: clean compliance shield + checkmark emblem (NEVER a generic person-avatar silhouette)
    cx = int(w * 0.50) if is_portrait else int(w * 0.20)
    cy = int(h * 0.29) if is_portrait else int(h * 0.48)
    r = int(min(w, h) * 0.15)
    draw.ellipse([cx - r - 18, cy - r - 18, cx + r + 18, cy + r + 18], fill=(*accent, 34))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*card_bg, 235), outline=(*accent, 225), width=4)
    sh_w = int(r * 0.56)
    sh_h = int(r * 0.66)
    shield_pts = [
        (cx, cy - sh_h),
        (cx + sh_w, cy - int(sh_h * 0.55)),
        (cx + sh_w, cy + int(sh_h * 0.15)),
        (cx, cy + sh_h),
        (cx - sh_w, cy + int(sh_h * 0.15)),
        (cx - sh_w, cy - int(sh_h * 0.55)),
    ]
    draw.polygon(shield_pts, fill=(*accent, 48), outline=(*accent, 255))
    draw.line(
        [(cx - int(sh_w * 0.42), cy + int(sh_h * 0.02)), (cx - int(sh_w * 0.08), cy + int(sh_h * 0.34)), (cx + int(sh_w * 0.46), cy - int(sh_h * 0.26))],
        fill=(255, 255, 255, 255),
        width=8,
    )
    kicker_lbl = str(shot.get("kicker") or ("KEY UPDATE" if visual_type == "hook_alert" else "OFFICIAL BRIEF")).strip().upper()[:24]
    kb = draw.textbbox((0, 0), kicker_lbl, font=stat_sub_font)
    kw = (kb[2] - kb[0]) + 40
    ky = cy + r + 24
    draw.rounded_rectangle([cx - kw // 2, ky, cx + kw // 2, ky + 44], radius=22, fill=(*card_bg, 235), outline=(*accent, 210), width=2)
    draw.text((cx - (kb[2] - kb[0]) // 2, ky + 9), kicker_lbl, fill=(*accent, 255), font=stat_sub_font)


def _resolve_2d_font_paths() -> tuple[str | None, str | None]:
    """Resolve Noto Sans Devanagari Bold & Regular font paths with explicit logging."""
    bold_candidates = (
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/tmp/video-job/Mukta-Bold.ttf",
        "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
        "C:/Windows/Fonts/NirmalaB.ttf",
        "C:/Windows/Fonts/Nirmala.ttf",
    )
    reg_candidates = (
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/tmp/video-job/Mukta-Bold.ttf",
        "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
        "C:/Windows/Fonts/Nirmala.ttf",
    )
    bold_path = next((p for p in bold_candidates if os.path.isfile(p)), None)
    reg_path = next((p for p in reg_candidates if os.path.isfile(p)), None)
    if not bold_path or not reg_path:
        try:
            fc = subprocess.check_output(
                ["fc-match", "Noto Sans Devanagari", "-f", "%{file}"], text=True, timeout=5
            ).strip()
            if fc and os.path.isfile(fc):
                bold_path = bold_path or fc
                reg_path = reg_path or fc
        except Exception as exc:
            print(f"[2D Font] fc-match lookup skipped: {exc}")
    print(f"[2D Font] Resolved bold={bold_path or 'default'} regular={reg_path or 'default'}")
    return bold_path, reg_path


def _load_2d_font(path: str | None, size: int) -> ImageFont.ImageFont:
    if path and os.path.isfile(path):
        try:
            return ImageFont.truetype(path, size)
        except Exception as exc:
            print(f"[2D Font] Failed loading {path}: {exc}")
    return ImageFont.load_default()


def _wrap_2d_text(text: str, font: ImageFont.ImageFont, max_width: int, max_lines: int = 3) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    dummy = Image.new("RGB", (10, 10))
    draw = ImageDraw.Draw(dummy)
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), cand, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                return lines
    lines.append(cur)
    return lines[:max_lines]


def _render_fallback_2d_scene_mp4(
    shot: dict[str, Any],
    theme: dict[str, Any],
    duration: float,
    width: int,
    height: int,
    out_mp4: str,
    work_dir: str,
    skia_img_path: str | None = None,
    caption_phrases: list[dict[str, Any]] | None = None,
    brand_kit: dict[str, Any] | None = None,
    sample_png_out: str | None = None,
    total_scenes: int = 1,
) -> str:
    """Render animated 2D scene MP4 with Devanagari cards, stat badges, subtitles, and motion."""
    idx = int(shot.get("scene_index", shot.get("index", 0)))
    bg_top = tuple(theme.get("bg_top", (11, 31, 58)))
    bg_bottom = tuple(theme.get("bg_bottom", (7, 20, 40)))
    accent = tuple(theme.get("accent", (245, 158, 11))[:3])
    card_bg = tuple(theme.get("card_bg", (15, 39, 72))[:3])
    stat_bg = tuple(theme.get("stat_bg", accent)[:3])
    stat_fg = tuple(theme.get("stat_fg", (11, 31, 58))[:3])
    is_portrait = height > width

    bold_path, reg_path = _resolve_2d_font_paths()
    pill_font = _load_2d_font(bold_path, 24 if is_portrait else 26)
    title_font = _load_2d_font(bold_path, 44 if is_portrait else 48)
    body_font = _load_2d_font(reg_path, 30 if is_portrait else 32)
    cap_font = _load_2d_font(bold_path, 32 if is_portrait else 34)

    title_txt = str(shot.get("title") or shot.get("scene_title") or shot.get("scene") or f"प्रकरण {idx + 1}").strip()
    stat_txt = str(shot.get("highlight_stat") or shot.get("stat") or "").strip()
    header_txt = str((brand_kit or {}).get("brand_name") or theme.get("header_pill") or "माहिती अपडेट").strip()
    raw_bullets = shot.get("bullets") or shot.get("points") or shot.get("steps") or []
    if not raw_bullets and shot.get("narration"):
        import re as _re
        raw_bullets = [s.strip() for s in _re.split(r"(?<=[।.!?])\s+|\s*[।]\s*", str(shot["narration"])) if s.strip()][:3]
    bullets = [str(b).strip() for b in raw_bullets if str(b).strip()][:3]

    base_bg = _draw_theme_gradient(width, height, bg_top, bg_bottom)
    _draw_2d_backdrop_layer(base_bg, shot, theme)

    if skia_img_path and os.path.exists(skia_img_path):
        try:
            fg = Image.open(skia_img_path).convert("RGBA")
            if fg.size != (width, height):
                fg = fg.resize((width, height), Image.Resampling.LANCZOS)
            base_bg = Image.alpha_composite(base_bg, fg)
        except Exception as exc:
            print(f"Skia composite warning on 2D scene {idx}: {exc}")

    # Dynamically size card region to eliminate dead whitespace
    if is_portrait:
        card_x, card_y, card_w = int(width * 0.07), int(height * 0.49), int(width * 0.86)
        inner_w_est = card_w - 64
        est_h = 56
        if stat_txt:
            est_h += 56
        est_h += len(_wrap_2d_text(title_txt, title_font, inner_w_est, max_lines=2)) * 54 + 18
        for b_txt in bullets:
            est_h += len(_wrap_2d_text(f"• {b_txt}", body_font, inner_w_est, max_lines=2)) * 40 + 8
        card_h = max(240, min(int(height * 0.30), est_h + 24))
    else:
        card_x, card_y, card_w, card_h = int(width * 0.38), int(height * 0.16), int(width * 0.56), int(height * 0.58)

    fps = 30
    total_frames = max(45, int(round(max(1.5, duration) * fps)))
    err_log = f"{out_mp4}.ffmpeg.log"
    err_fh = open(err_log, "wb")
    proc = subprocess.Popen(
        [
            "ffmpeg", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", out_mp4,
        ],
        stdin=subprocess.PIPE,
        stderr=err_fh,
    )
    assert proc.stdin is not None

    try:
        for f_idx in range(total_frames):
            t_sec = f_idx / float(fps)
            enter_t = min(1.0, t_sec / 0.45)
            y_slide = int((1.0 - (1.0 - enter_t) ** 3) * 0 + (1.0 - enter_t) * 28)

            frame = base_bg.copy()
            draw = ImageDraw.Draw(frame, "RGBA")

            # Top progress bar
            prog_w = int(width * min(1.0, (f_idx + 1) / float(total_frames)))
            draw.rectangle([0, 0, width, 6], fill=(255, 255, 255, 45))
            draw.rectangle([0, 0, prog_w, 6], fill=(*accent, 255))

            # Top-left header pill
            hx, hy = int(width * 0.06), 34
            hb = draw.textbbox((0, 0), header_txt, font=pill_font)
            hw = (hb[2] - hb[0]) + 44
            draw.rounded_rectangle([hx, hy, hx + hw, hy + 48], radius=24, fill=(15, 23, 42, 220), outline=(*accent, 230), width=2)
            draw.text((hx + 22, hy + 10), header_txt, fill=(255, 255, 255, 255), font=pill_font)

            # Top-right scene counter badge (e.g. 01 / 05)
            safe_total_fb = max(1, int(total_scenes))
            safe_idx_fb = max(0, min(safe_total_fb - 1, idx))
            ctr_txt = f"{safe_idx_fb + 1:02d} / {safe_total_fb:02d}"
            cb = draw.textbbox((0, 0), ctr_txt, font=pill_font)
            cw = (cb[2] - cb[0]) + 36
            cx_r = width - int(width * 0.06) - cw
            draw.rounded_rectangle([cx_r, hy, cx_r + cw, hy + 48], radius=24, fill=(15, 23, 42, 225), outline=(255, 255, 255, 110), width=2)
            draw.text((cx_r + 18, hy + 10), ctr_txt, fill=(255, 255, 255, 255), font=pill_font)

            # Main info card
            cy = card_y + y_slide
            draw.rounded_rectangle([card_x, cy, card_x + card_w, cy + card_h], radius=24, fill=(*card_bg, 235), outline=(*accent, 220), width=3)
            tx = card_x + 32
            ty = cy + 28
            inner_w = card_w - 64

            if stat_txt:
                sb = draw.textbbox((0, 0), stat_txt, font=pill_font)
                sw = (sb[2] - sb[0]) + 36
                draw.rounded_rectangle([tx, ty, tx + sw, ty + 42], radius=21, fill=(*stat_bg, 255))
                draw.text((tx + 18, ty + 8), stat_txt, fill=(*stat_fg, 255), font=pill_font)
                ty += 56

            for ln in _wrap_2d_text(title_txt, title_font, inner_w, max_lines=2):
                draw.text((tx, ty), ln, fill=(255, 255, 255, 255), font=title_font)
                ty += 54 if is_portrait else 58

            ty += 12
            for b_idx, b_txt in enumerate(bullets):
                if t_sec < b_idx * 0.35:
                    continue
                for ln in _wrap_2d_text(f"• {b_txt}", body_font, inner_w, max_lines=2):
                    if ty + 38 < cy + card_h - 16:
                        draw.text((tx, ty), ln, fill=(226, 232, 240, 245), font=body_font)
                        ty += 38 if is_portrait else 42

            # Bottom synchronized subtitle bar
            active_cap = ""
            if caption_phrases:
                for p in caption_phrases:
                    if float(p.get("start", 0)) <= t_sec <= float(p.get("end", 9999)):
                        active_cap = str(p.get("text") or "").strip()
                        break
                if not active_cap:
                    active_cap = str(caption_phrases[-1].get("text") or "").strip()
            elif shot.get("narration"):
                active_cap = str(shot["narration"]).strip()

            if active_cap:
                cap_lines = _wrap_2d_text(active_cap, cap_font, int(width * 0.82), max_lines=2)
                if cap_lines:
                    max_lw = max((draw.textbbox((0, 0), ln, font=cap_font)[2] - draw.textbbox((0, 0), ln, font=cap_font)[0]) for ln in cap_lines)
                    box_w = min(int(width * 0.88), max_lw + 56)
                    box_h = len(cap_lines) * 44 + 28
                    bx = (width - box_w) // 2
                    by = int(height * 0.84) if is_portrait else (height - box_h - 44)
                    draw.rounded_rectangle([bx, by, bx + box_w, by + box_h], radius=18, fill=(10, 15, 28, 225), outline=(*accent, 160), width=2)
                    for li, ln in enumerate(cap_lines):
                        lw = draw.textbbox((0, 0), ln, font=cap_font)[2] - draw.textbbox((0, 0), ln, font=cap_font)[0]
                        draw.text(((width - lw) // 2, by + 12 + li * 44), ln, fill=(255, 255, 255, 255), font=cap_font)

            if sample_png_out and f_idx == min(total_frames - 1, 20):
                frame.convert("RGB").save(sample_png_out, "PNG")

            try:
                proc.stdin.write(frame.tobytes())
            except BrokenPipeError:
                break

        try:
            proc.stdin.flush()
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        rc = proc.wait()
        err_fh.close()
        if rc != 0:
            err_txt = Path(err_log).read_text(encoding="utf-8", errors="replace")[-500:] if os.path.isfile(err_log) else ""
            raise RuntimeError(f"2D fallback FFmpeg failed (rc={rc}): {err_txt}")
        if os.path.isfile(err_log):
            try:
                os.remove(err_log)
            except OSError:
                pass
    finally:
        try:
            err_fh.close()
        except Exception:
            pass
    return out_mp4


def _render_fallback_outro_mp4(
    theme: dict[str, Any],
    duration: float,
    width: int,
    height: int,
    out_mp4: str,
    brand_kit: dict[str, Any] | None = None,
    language: str = "en-IN",
    sample_png_out: str | None = None,
) -> str:
    """Render a crisp Pillow Branded Outro Card MP4 whenever Playwright outro fails."""
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    lang_short = (language or "en").split("-")[0].strip().lower() or "en"
    bg_top = tuple(theme.get("bg_top", (11, 31, 58))[:3])
    bg_bottom = tuple(theme.get("bg_bottom", (7, 20, 40))[:3])
    accent = tuple(theme.get("accent", (245, 158, 11))[:3])
    card_bg = tuple(theme.get("card_bg", (15, 39, 72))[:3])

    bold_path, reg_path = _resolve_2d_font_paths()
    brand_font = _load_2d_font(bold_path, 54 if height > width else 58)
    handle_font = _load_2d_font(bold_path, 30)
    cta_font = _load_2d_font(reg_path, 34 if height > width else 32)
    mono_font = _load_2d_font(bold_path, 60)

    brand_name = str(bk.get("brand_name") or theme.get("header_pill") or "Updates").strip()
    handle = str(bk.get("handle") or bk.get("social_handle") or "").strip()
    default_cta = (
        f"Follow {brand_name} for daily updates."
        if lang_short == "en"
        else (f"दैनिक अपडेट्स के लिए {brand_name} को फॉलो करें।" if lang_short == "hi" else f"दररोजच्या अपडेट्ससाठी {brand_name} ला फॉलो करा.")
    )
    tagline = str(bk.get("outro_tagline") or bk.get("outro_cta") or bk.get("cta_text") or default_cta).strip()

    frame = _draw_theme_gradient(width, height, bg_top, bg_bottom)
    draw = ImageDraw.Draw(frame, "RGBA")
    cw = int(width * 0.84)
    ch = int(height * 0.42) if height > width else int(height * 0.62)
    cx = (width - cw) // 2
    cy = (height - ch) // 2
    draw.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=32, fill=(*card_bg, 235), outline=(*accent, 235), width=4)

    cur_y = cy + 48
    logo_path = str(bk.get("logo_path") or "").strip()
    logo_drawn = False
    if logo_path and os.path.isfile(logo_path):
        try:
            logo_im = Image.open(logo_path).convert("RGBA")
            logo_im.thumbnail((200, 110), Image.Resampling.LANCZOS)
            lx = (width - logo_im.width) // 2
            draw.rounded_rectangle([lx - 14, cur_y - 10, lx + logo_im.width + 14, cur_y + logo_im.height + 10], radius=16, fill=(255, 255, 255, 240))
            frame.alpha_composite(logo_im, (lx, cur_y))
            cur_y += logo_im.height + 34
            logo_drawn = True
        except Exception:
            logo_drawn = False
    if not logo_drawn:
        mono = (brand_name or "U")[0].upper()
        mr = 54
        draw.rounded_rectangle([width // 2 - mr, cur_y, width // 2 + mr, cur_y + mr * 2], radius=28, fill=(*accent, 255))
        mb = draw.textbbox((0, 0), mono, font=mono_font)
        draw.text((width // 2 - (mb[2] - mb[0]) // 2, cur_y + mr - (mb[3] - mb[1]) // 2 - mb[1]), mono, fill=(11, 31, 58, 255), font=mono_font)
        cur_y += mr * 2 + 28

    bb = draw.textbbox((0, 0), brand_name, font=brand_font)
    draw.text(((width - (bb[2] - bb[0])) // 2, cur_y), brand_name, fill=(255, 255, 255, 255), font=brand_font)
    cur_y += (bb[3] - bb[1]) + 28

    if handle:
        hb = draw.textbbox((0, 0), handle, font=handle_font)
        hw = (hb[2] - hb[0]) + 48
        draw.rounded_rectangle([(width - hw) // 2, cur_y, (width + hw) // 2, cur_y + 52], radius=26, fill=(*accent, 255))
        draw.text(((width - (hb[2] - hb[0])) // 2, cur_y + 10), handle, fill=(11, 31, 58, 255), font=handle_font)
        cur_y += 74

    for ln in _wrap_2d_text(tagline, cta_font, cw - 80, max_lines=3):
        lb = draw.textbbox((0, 0), ln, font=cta_font)
        draw.text(((width - (lb[2] - lb[0])) // 2, cur_y), ln, fill=(226, 232, 240, 255), font=cta_font)
        cur_y += 44

    draw.rectangle([0, height - 10, width, height], fill=(*accent, 255))

    still_png = f"{out_mp4}.outro.png"
    frame.convert("RGB").save(still_png, "PNG")
    if sample_png_out:
        frame.convert("RGB").save(sample_png_out, "PNG")

    dur = max(2.2, float(duration))
    subprocess.run(
        [
            "ffmpeg", "-y", "-loop", "1", "-i", still_png,
            "-t", f"{dur:.3f}", "-r", "30",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", out_mp4,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        os.remove(still_png)
    except OSError:
        pass
    return out_mp4


def _render_ugc_fullscreen_mp4(
    avatar_mp4: str,
    duration: float,
    width: int,
    height: int,
    out_mp4: str,
) -> str:
    """Scale/center-crop fal.ai avatar MP4 to target canvas, mute raw audio, pad/trim to duration."""
    dur = max(1.5, float(duration))
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},fps=30,"
        f"tpad=stop_mode=clone:stop_duration={dur:.3f},"
        f"trim=duration={dur:.3f},setpts=PTS-STARTPTS,format=yuv420p"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", avatar_mp4,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an",
            out_mp4,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return out_mp4


def _prepare_proof_visual_mp4(
    shot: dict[str, Any],
    theme: dict[str, Any],
    duration: float,
    proof_w: int,
    proof_h: int,
    out_mp4: str,
    work_dir: str,
    product_media_path: str | None = None,
    skia_img_path: str | None = None,
) -> str:
    """Prepare proof-half visual from product_media_url (MP4/image) or 2D/2.5D fallback."""
    dur = max(1.5, float(duration))
    if product_media_path and os.path.isfile(product_media_path):
        ext = os.path.splitext(product_media_path)[1].lower()
        if ext == ".mp4":
            vf = (
                f"scale={proof_w}:{proof_h}:force_original_aspect_ratio=increase,"
                f"crop={proof_w}:{proof_h},fps=30,"
                f"tpad=stop_mode=clone:stop_duration={dur:.3f},"
                f"trim=duration={dur:.3f},setpts=PTS-STARTPTS,format=yuv420p"
            )
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", product_media_path, "-vf", vf,
                    "-c:v", "libx264", "-preset", "fast", "-crf", "22",
                    "-pix_fmt", "yuv420p", "-an", out_mp4,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return out_mp4
        total_frames = max(45, int(round(dur * 30)))
        vf = (
            f"scale={proof_w * 2}:{proof_h * 2}:force_original_aspect_ratio=increase,"
            f"crop={proof_w * 2}:{proof_h * 2},"
            f"zoompan=z='min(zoom+0.0008,1.08)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={total_frames}:s={proof_w}x{proof_h}:fps=30,format=yuv420p"
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-loop", "1", "-i", product_media_path, "-t", f"{dur:.3f}",
                "-vf", vf, "-c:v", "libx264", "-preset", "fast", "-crf", "22",
                "-pix_fmt", "yuv420p", "-an", out_mp4,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return out_mp4

    return _render_fallback_2d_scene_mp4(
        shot=shot,
        theme=theme,
        duration=dur,
        width=proof_w,
        height=proof_h,
        out_mp4=out_mp4,
        work_dir=work_dir,
        skia_img_path=skia_img_path,
    )


def _render_ugc_split_screen_mp4(
    avatar_mp4: str,
    proof_mp4: str,
    duration: float,
    width: int,
    height: int,
    accent_hex: str,
    split_ratio: float,
    out_mp4: str,
) -> str:
    """Composite avatar + 4px accent divider + proof visual in 9:16 vstack or 16:9 hstack."""
    dur = max(1.5, float(duration))
    div_px = 4
    color_hex = "0x" + (accent_hex or "#F59E0B").lstrip("#")
    is_portrait = height > width

    if is_portrait:
        ratio = max(0.35, min(0.55, float(split_ratio or 0.45)))
        top_h = int(round((height - div_px) * ratio))
        top_h -= top_h % 2
        bot_h = height - div_px - top_h
        bot_h -= bot_h % 2
        div_h = height - top_h - bot_h
        fc = (
            f"[0:v]scale={width}:{top_h}:force_original_aspect_ratio=increase,"
            f"crop={width}:{top_h},fps=30,tpad=stop_mode=clone:stop_duration={dur:.3f},trim=duration={dur:.3f},setpts=PTS-STARTPTS[top];"
            f"[1:v]scale={width}:{bot_h}:force_original_aspect_ratio=increase,"
            f"crop={width}:{bot_h},fps=30,tpad=stop_mode=clone:stop_duration={dur:.3f},trim=duration={dur:.3f},setpts=PTS-STARTPTS[bot];"
            f"color=c={color_hex}:s={width}x{div_h}:d={dur:.3f}[div];"
            f"[top][div][bot]vstack=inputs=3,format=yuv420p[vout]"
        )
    else:
        ratio = max(0.35, min(0.50, float(split_ratio or 0.42)))
        left_w = int(round((width - div_px) * ratio))
        left_w -= left_w % 2
        right_w = width - div_px - left_w
        right_w -= right_w % 2
        div_w = width - left_w - right_w
        fc = (
            f"[0:v]scale={left_w}:{height}:force_original_aspect_ratio=increase,"
            f"crop={left_w}:{height},fps=30,tpad=stop_mode=clone:stop_duration={dur:.3f},trim=duration={dur:.3f},setpts=PTS-STARTPTS[lft];"
            f"[1:v]scale={right_w}:{height}:force_original_aspect_ratio=increase,"
            f"crop={right_w}:{height},fps=30,tpad=stop_mode=clone:stop_duration={dur:.3f},trim=duration={dur:.3f},setpts=PTS-STARTPTS[rgt];"
            f"color=c={color_hex}:s={div_w}x{height}:d={dur:.3f}[div];"
            f"[lft][div][rgt]hstack=inputs=3,format=yuv420p[vout]"
        )

    subprocess.run(
        [
            "ffmpeg", "-y", "-i", avatar_mp4, "-i", proof_mp4,
            "-filter_complex", fc, "-map", "[vout]",
            "-c:v", "libx264", "-preset", "fast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an",
            out_mp4,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return out_mp4


def render_ugc_clone_video(
    timeline_items: list[dict[str, Any]],
    audio_files: list[str],
    theme_name: str,
    theme: dict[str, Any],
    canvas_w: int,
    canvas_h: int,
    work_dir: str,
    master_audio_path: str,
    output_mp4: str,
    ugc_config: dict[str, Any],
    fal_api_key: str,
    job_id: str = "default",
    bgm_enabled: bool = True,
    brand_kit: dict[str, Any] | None = None,
    pacing_preset: str = "standard",
    language: str = "mr-IN",
) -> dict[str, Any]:
    """Orchestrate ugc_clone mode (LatentSync / Kling Avatar v2 + split-screen + fallback)."""
    os.makedirs(work_dir, exist_ok=True)
    chapters = []
    for item in timeline_items:
        scene_raw = item.get("scene")
        scene_dict = scene_raw if isinstance(scene_raw, dict) else (item.get("scene_data") or {})
        scene_title = scene_raw if isinstance(scene_raw, str) else scene_dict.get("title", "")
        chapters.append(
            {
                **scene_dict,
                "narration": item.get("narration", ""),
                "title": item.get("title") or scene_title or "",
                "highlight_stat": item.get("highlight_stat") or "",
                "duration": float(item.get("duration") or 4.0),
            }
        )

    planned_shots = plan_ugc_clone_shots(chapters, theme_name, ugc_config=ugc_config, job_id=job_id)
    caption_style = "center_pop" if pacing_preset == "zack_explainer" else "lower_third"
    accent_hex = (brand_kit or {}).get("accent_hex") or "#F59E0B"
    split_ratio = float(ugc_config.get("split_ratio") or (0.45 if canvas_h > canvas_w else 0.42))

    scene_mp4s: list[str] = []
    durations: list[float] = []
    staged_objects: list[str] = []
    avatar_scenes = 0
    fallback_scenes = 0
    total_duration = 0.0
    global_srt_words: list[dict[str, Any]] = []

    try:
        for idx, item in enumerate(timeline_items):
            shot = planned_shots[idx] if idx < len(planned_shots) else planned_shots[-1]
            dur = max(1.5, float(item.get("duration") or 4.0))
            shot["duration"] = dur
            shot["start_sec"] = round(total_duration, 3)
            shot["end_sec"] = round(total_duration + dur, 3)
            scene_start_sec = total_duration
            total_duration += dur
            durations.append(dur)

            audio_path = audio_files[idx] if idx < len(audio_files) else ""
            narration_txt = str(
                item.get("narration_script") or item.get("narration") or item.get("text") or ""
            )
            mouth_cues = extract_mouth_cues(audio_path, fps=15) if audio_path and os.path.exists(audio_path) else [0]
            captions = [{"start": 0.0, "end": round(dur, 2), "text": narration_txt}]
            extra_terms = [brand_kit.get("brand_name", "")] if isinstance(brand_kit, dict) and brand_kit.get("brand_name") else []
            caption_phrases = align_scene_words(
                audio_path=audio_path,
                script_text=narration_txt,
                keyterms=extract_keyterms(narration_txt, extra_terms=extra_terms),
                duration_hint=dur,
                caption_style=caption_style,
                language=language or "mr-IN",
            )
            offset_ms = int(round(scene_start_sec * 1000.0))
            for ph in caption_phrases:
                for w in (ph.get("words") or []):
                    st_w = int(w["start_ms"]) if w.get("start_ms") is not None else int(round(float(w.get("start") or 0.0) * 1000.0))
                    en_w = int(w["end_ms"]) if w.get("end_ms") is not None else int(round(float(w.get("end") or 0.0) * 1000.0))
                    global_srt_words.append(
                        {
                            "word": str(w.get("word") or w.get("text") or "").strip(),
                            "text": str(w.get("text") or w.get("word") or "").strip(),
                            "start_ms": offset_ms + st_w,
                            "end_ms": offset_ms + max(st_w + 40, en_w),
                        }
                    )

            layout = shot.get("ugc_layout", "proof_only")
            avatar_mp4: str | None = None
            if layout in ("fullscreen", "split_screen") and fal_api_key:
                avatar = resolve_avatar_for_scene(shot, ugc_config)
                if avatar.get("media_url") and audio_path and os.path.isfile(audio_path):
                    pub_audio_url, obj_path = stage_audio_to_supabase(audio_path, job_id=job_id, scene_index=idx)
                    if obj_path:
                        staged_objects.append(obj_path)
                    if pub_audio_url:
                        raw_av_mp4 = os.path.join(work_dir, f"ugc_avatar_{idx:02d}.mp4")
                        avatar_mp4 = generate_ugc_avatar_clip(
                            avatar=avatar,
                            wav_path=audio_path,
                            audio_url=pub_audio_url,
                            out_mp4=raw_av_mp4,
                            work_dir=work_dir,
                            fal_api_key=fal_api_key,
                        )

            scene_mp4 = os.path.join(work_dir, f"scene_{idx:02d}_ugc.mp4")
            if avatar_mp4 and layout == "fullscreen":
                avatar_scenes += 1
                _render_ugc_fullscreen_mp4(avatar_mp4, dur, canvas_w, canvas_h, scene_mp4)
                scene_mp4s.append(scene_mp4)
            elif avatar_mp4 and layout == "split_screen":
                avatar_scenes += 1
                prod_local = (
                    download_product_media(shot.get("product_media_url", ""), work_dir, idx)
                    if shot.get("product_media_url")
                    else None
                )
                proof_mp4 = os.path.join(work_dir, f"ugc_proof_{idx:02d}.mp4")
                proof_w = canvas_w if canvas_h > canvas_w else int(canvas_w * 0.58)
                proof_h = int(canvas_h * 0.55) if canvas_h > canvas_w else canvas_h
                _prepare_proof_visual_mp4(
                    shot=shot,
                    theme=theme,
                    duration=dur,
                    proof_w=proof_w - (proof_w % 2),
                    proof_h=proof_h - (proof_h % 2),
                    out_mp4=proof_mp4,
                    work_dir=work_dir,
                    product_media_path=prod_local,
                    skia_img_path=item.get("skia_img"),
                )
                _render_ugc_split_screen_mp4(
                    avatar_mp4=avatar_mp4,
                    proof_mp4=proof_mp4,
                    duration=dur,
                    width=canvas_w,
                    height=canvas_h,
                    accent_hex=accent_hex,
                    split_ratio=split_ratio,
                    out_mp4=scene_mp4,
                )
                scene_mp4s.append(scene_mp4)
            else:
                fallback_scenes += 1
                hf_out, _vars_path = render_hyperframes_scene(
                    shot=shot,
                    theme=theme,
                    duration=dur,
                    width=canvas_w,
                    height=canvas_h,
                    out_mp4=scene_mp4,
                    work_dir=work_dir,
                    mouth_cues=mouth_cues,
                    lip_sync_fps=15,
                    captions=captions,
                    caption_phrases=caption_phrases,
                    caption_style=caption_style,
                    brand_kit=brand_kit,
                )
                if hf_out:
                    scene_mp4s.append(hf_out)
                else:
                    prod_local = (
                        download_product_media(shot.get("product_media_url", ""), work_dir, idx)
                        if shot.get("product_media_url")
                        else None
                    )
                    _prepare_proof_visual_mp4(
                        shot=shot,
                        theme=theme,
                        duration=dur,
                        proof_w=canvas_w,
                        proof_h=canvas_h,
                        out_mp4=scene_mp4,
                        work_dir=work_dir,
                        product_media_path=prod_local,
                        skia_img_path=item.get("skia_img"),
                    )
                    scene_mp4s.append(scene_mp4)
    finally:
        cleanup_staged_audio(staged_objects)

    mixed_audio_path = os.path.join(work_dir, "master_ugc_mixed.wav")
    final_audio = mix_2d_audio_with_micro_sfx(
        narration_wav=master_audio_path,
        planned_shots=planned_shots,
        theme_name=theme_name,
        total_duration=total_duration,
        work_dir=work_dir,
        out_wav=mixed_audio_path,
        bgm_enabled=bgm_enabled,
        pacing_preset=pacing_preset,
    )

    fade_sec = 0.0 if canvas_h > canvas_w else (0.15 if pacing_preset == "zack_explainer" else 0.35)
    stitch_scenes_with_xfade(
        scene_mp4s=scene_mp4s,
        durations=durations,
        master_audio_wav=final_audio,
        out_mp4=output_mp4,
        fade_sec=fade_sec,
    )
    print(
        f"[AudioAudit] final_audio={_probe_audio_duration(final_audio):.2f}s "
        f"video_full={sum(durations):.2f}s final_mp4={_probe_audio_duration(output_mp4):.2f}s",
        flush=True,
    )

    return {
        "output_mp4": output_mp4,
        "shots": len(planned_shots),
        "avatar_scenes": avatar_scenes,
        "fallback_scenes": fallback_scenes,
        "total_duration": round(total_duration, 2),
    }


def burn_synthetic_media_badge(
    input_mp4: str,
    output_mp4: str,
    label: str = "AI-Generated Presenter",
    width: int = 1080,
    height: int = 1920,
    work_dir: str = "/tmp/video-job",
) -> str:
    """Burn a high-contrast synthetic-media disclosure pill inside the platform safe zone."""
    if not input_mp4 or not os.path.isfile(input_mp4):
        return input_mp4
    badge_text = (label or "AI-Generated Presenter").strip() or "AI-Generated Presenter"

    from PIL import Image, ImageDraw, ImageFont

    font_size = 24 if height > width else 22
    font = None
    for fpath in (
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
    ):
        if os.path.isfile(fpath):
            try:
                font = ImageFont.truetype(fpath, font_size)
                break
            except Exception:
                pass
    if font is None:
        font = ImageFont.load_default()

    dummy = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    d_draw = ImageDraw.Draw(dummy)
    bbox = d_draw.textbbox((0, 0), badge_text, font=font)
    text_w = max(20, bbox[2] - bbox[0])
    text_h = max(16, bbox[3] - bbox[1])

    pad_x = 18
    pad_y = 10
    dot_r = 6
    dot_gap = 12
    pill_w = pad_x * 2 + dot_r * 2 + dot_gap + text_w
    pill_h = pad_y * 2 + text_h + 4
    pill_w += pill_w % 2
    pill_h += pill_h % 2

    img = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [(1, 1), (pill_w - 2, pill_h - 2)],
        radius=pill_h // 2,
        fill=(15, 23, 42, 228),
        outline=(245, 158, 11, 240),
        width=2,
    )
    dot_cx = pad_x + dot_r
    dot_cy = pill_h // 2
    draw.ellipse(
        [(dot_cx - dot_r, dot_cy - dot_r), (dot_cx + dot_r, dot_cy + dot_r)],
        fill=(245, 158, 11, 255),
    )
    text_x = dot_cx + dot_r + dot_gap
    text_y = (pill_h - text_h) // 2 - bbox[1]
    draw.text((text_x, text_y), badge_text, font=font, fill=(255, 255, 255, 255))

    os.makedirs(work_dir, exist_ok=True)
    badge_png = os.path.join(work_dir, "synthetic_media_badge.png")
    img.save(badge_png, "PNG")

    safe_x = 40
    safe_y = 144 if height > width else 36
    tmp_out = output_mp4 + ".badge_tmp.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-i", input_mp4,
            "-i", badge_png,
            "-filter_complex", f"[0:v][1:v]overlay=x={safe_x}:y={safe_y}:format=auto[vout]",
            "-map", "[vout]",
            "-map", "0:a?",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            "-movflags", "+faststart",
            tmp_out,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.replace(tmp_out, output_mp4)
    print(f"[Disclosure] Burned synthetic-media badge '{badge_text}' at ({safe_x}, {safe_y})")
    return output_mp4


def splice_course_slates_onto_video(
    body_mp4: str,
    intro_mp4: str | None,
    outro_mp4: str | None,
    width: int,
    height: int,
    out_mp4: str,
    work_dir: str,
    fade_sec: float = 0.25,
) -> str:
    """Normalize and splice intro_slate.mp4 + body_mp4 + outro_bridge.mp4 with 0.25s xfade & loudnorm."""
    segments = [p for p in (intro_mp4, body_mp4, outro_mp4) if p and os.path.isfile(p)]
    if len(segments) <= 1:
        if body_mp4 != out_mp4 and os.path.isfile(body_mp4):
            os.replace(body_mp4, out_mp4)
        return out_mp4

    from engine.doc_stitcher import _probe_duration, _probe_has_audio, _probe_stream_duration, build_concat_loudnorm_cmd, build_normalize_cmd

    norm_segs: list[str] = []
    durations: list[float] = []
    in_stream_info: list[str] = []
    for idx, seg in enumerate(segments):
        norm_p = os.path.join(work_dir, f"course_norm_{idx}.mp4")
        has_aud = _probe_has_audio(seg)
        v_in = _probe_stream_duration(seg, "v:0")
        a_in = _probe_stream_duration(seg, "a:0") if has_aud else v_in
        target_d = max(0.5, max(v_in, a_in))
        in_stream_info.append(f"s{idx}(v={v_in:.2f},a={a_in:.2f})")
        if idx == 1 and abs(v_in - a_in) > 1.0:
            print(
                f"WARNING: [CourseSlates] Severe body v/a mismatch (v={v_in:.2f}s, a={a_in:.2f}s, "
                f"diff={v_in - a_in:.2f}s); body video may be truncated!",
                flush=True,
            )
            # Do not silently mask a severe (>1s) body video truncation with tpad frame-cloning
            target_d = max(0.5, min(v_in, a_in)) if v_in < a_in else target_d
        cmd = build_normalize_cmd(
            seg, norm_p, width=width, height=height, has_audio=has_aud, target_duration=target_d
        )
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        norm_segs.append(norm_p)
        v_norm = _probe_stream_duration(norm_p, "v:0")
        a_norm = _probe_stream_duration(norm_p, "a:0")
        # Always drive xfade offset from min(v_norm, a_norm) so xfade never overshoots stream end
        durations.append(max(0.5, min(v_norm, a_norm)))

    concat_list = os.path.join(work_dir, "course_concat.txt")
    with open(concat_list, "w", encoding="utf-8") as cf:
        for p in norm_segs:
            cf.write(f"file '{os.path.abspath(p)}'\n")

    final_cmd = build_concat_loudnorm_cmd(
        norm_mp4s=norm_segs,
        out_mp4=out_mp4,
        concat_list_path=concat_list,
        crossfade_sec=fade_sec,
        durations=durations,
    )
    subprocess.run(final_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    final_v_dur = _probe_stream_duration(out_mp4, "v:0")
    final_a_dur = _probe_stream_duration(out_mp4, "a:0")
    final_dur = _probe_duration(out_mp4)
    expected_dur = sum(durations) - (fade_sec * max(0, len(durations) - 1))
    print(
        f"[CourseSlates] Stitched {len(durations)} segment(s): inputs=[{', '.join(in_stream_info)}] "
        f"durations={[round(d, 2) for d in durations]} expected_dur={expected_dur:.2f}s "
        f"final_dur={final_dur:.2f}s (v={final_v_dur:.2f}s,a={final_a_dur:.2f}s) fade={fade_sec:.2f}s",
        flush=True,
    )
    if expected_dur > 0 and min(final_v_dur, final_a_dur) < expected_dur - 0.35:
        print(
            f"WARNING: [CourseSlates] Truncated stitch detected! expected_dur={expected_dur:.2f}s "
            f"final_v={final_v_dur:.2f}s final_a={final_a_dur:.2f}s",
            flush=True,
        )
    return out_mp4


def composite_vp9_alpha_overlay(
    base_mp4: str,
    overlay_webm: str,
    out_mp4: str,
    *,
    scale_factor: float = 1.0,
    corner_margin: int = 36,
    position: str = "bottom_right",
) -> str:
    """Overlay a transparent VP9 WebM onto base_mp4; optionally scale into the quietest corner/band."""
    sf = max(0.3, min(1.0, float(scale_factor or 1.0)))
    m = int(corner_margin)
    pos_map = {
        "bottom_right": f"W-w-{m}:H-h-{m}",
        "bottom_left": f"{m}:H-h-{m}",
        "bottom_center": f"(W-w)/2:H-h-{m}",
        "top_left": f"{m}:{m}",
    }
    xy = pos_map.get(position, pos_map["bottom_right"])
    if sf < 0.999:
        fc = (
            f"[1:v]scale=iw*{sf:.3f}:ih*{sf:.3f}[ov];"
            f"[0:v][ov]overlay={xy}:eof_action=pass:shortest=0[vout]"
        )
    else:
        fc = "[0:v][1:v]overlay=0:0:eof_action=pass:shortest=0[vout]"
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        base_mp4,
        "-c:v",
        "libvpx-vp9",
        "-i",
        overlay_webm,
        "-filter_complex",
        fc,
        "-map",
        "[vout]",
        "-map",
        "0:a?",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "22",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        out_mp4,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out_mp4


def resolve_outro_text(
    brand_kit: dict[str, Any] | None,
    language: str = "mr-IN",
    outro_narration: str | None = None,
    *,
    prefer_cta: bool = True,
) -> tuple[str, str]:
    """Resolve outro spoken text and inject brand_name into generic 'Follow for ...' CTAs."""
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    bname = str(bk.get("brand_name") or bk.get("brandName") or bk.get("enterprise_name") or "").strip()
    lang_short = str(language or "mr-IN").split("-")[0].strip().lower()
    if prefer_cta:
        if lang_short == "en":
            default_line = f"Follow {bname} for daily updates." if bname else "Follow for daily updates."
        elif lang_short == "hi":
            default_line = f"दैनिक अपडेट्स के लिए {bname} को फॉलो करें।" if bname else "दैनिक अपडेट्स के लिए फॉलो करें।"
        else:
            default_line = f"दररोजच्या अपडेट्ससाठी {bname} ला फॉलो करा." if bname else "दररोजच्या अपडेट्ससाठी फॉलो करा."
        raw = str(outro_narration or bk.get("outro_cta") or bk.get("outro_tagline") or bk.get("cta_text") or "").strip()
    else:
        if lang_short == "en":
            default_line = "Follow and subscribe for more updates!"
        elif lang_short == "mr":
            default_line = "अशाच माहितीपूर्ण व्हिडिओंसाठी चॅनलला फॉलो आणि सबस्क्राईब करा!"
        else:
            default_line = "ऐसे ही जानकारीपूर्ण वीडियो के लिए चैनल को फॉलो और सब्सक्राइब करें!"
        raw = str(outro_narration or bk.get("outro_tagline") or bk.get("outro_cta") or "").strip()

    outro_text = raw or default_line
    if bname and bname.lower() not in outro_text.lower():
        outro_text = re.sub(
            r"\b(follow)\s+(?:us\s+)?(for|to)\b",
            lambda m: f"{'Follow' if m.start() == 0 else m.group(1)} {bname} {m.group(2)}",
            outro_text,
            count=1,
            flags=re.IGNORECASE,
        )
    return outro_text, bname


def _probe_audio_duration(audio_path: str) -> float:
    """Measure exact audio duration in seconds via ffprobe."""
    if not audio_path or not os.path.isfile(audio_path):
        return 0.0
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                audio_path,
            ],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return max(0.0, float(out))
    except Exception:
        return 0.0


def render_2d_animation_video(
    timeline_items: list[dict[str, Any]],
    audio_files: list[str],
    theme_name: str,
    theme: dict[str, Any],
    canvas_w: int,
    canvas_h: int,
    work_dir: str,
    master_audio_path: str,
    output_mp4: str,
    bgm_enabled: bool = True,
    brand_kit: dict[str, Any] | None = None,
    render_style: str = "2d_animation",
    pacing_preset: str = "standard",
    visual_preset: str = "auto",
    job_id: str = "",
    characters_cfg: dict[str, Any] | None = None,
    seamless_loop: bool = False,
    platform_target: str = "universal",
    outro_narration: str = "",
    language: str = "mr-IN",
    tts_provider: str | None = None,
    voice_gender: str | None = None,
    tts_model: str | None = None,
    tts_speaker: str | None = None,
    brand_pronunciation: str = "",
    include_outro: bool = True,
    enable_sfx: bool = True,
    mode: str = "",
    motion_template: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Orchestrate full 2D Explainer Animation render from timeline items to final MP4."""
    os.makedirs(work_dir, exist_ok=True)
    chapters = []
    for item in timeline_items:
        scene_raw = item.get("scene")
        scene_dict = scene_raw if isinstance(scene_raw, dict) else (item.get("scene_data") or {})
        scene_title = (
            item.get("scene_title")
            or item.get("title")
            or (scene_raw if isinstance(scene_raw, str) else scene_dict.get("scene_title") or scene_dict.get("title") or "")
        )
        narration_val = (
            item.get("narration_script")
            or item.get("narration")
            or item.get("text")
            or scene_dict.get("narration_script")
            or scene_dict.get("marathi_narration")
            or scene_dict.get("narration")
            or scene_dict.get("text")
            or ""
        )
        stat_val = item.get("highlight_stat") or item.get("stat") or scene_dict.get("highlight_stat") or scene_dict.get("stat") or ""
        bullets_val = item.get("bullets") or item.get("points") or scene_dict.get("bullets") or scene_dict.get("points") or scene_dict.get("steps") or []
        chapters.append(
            {
                "narration": narration_val,
                "title": scene_title,
                "scene_title": scene_title,
                "subtitle": scene_dict.get("subtitle", ""),
                "highlight_stat": stat_val,
                "bullets": bullets_val,
                "steps": scene_dict.get("steps") or bullets_val,
                "cta_text": scene_dict.get("cta_text") or "",
                "shot_type": scene_dict.get("shot_type") or "",
                "website_url": str(
                    item.get("website_url")
                    or item.get("snapshot_url")
                    or scene_dict.get("website_url")
                    or scene_dict.get("snapshot_url")
                    or ""
                ).strip(),
            }
        )
    planned_shots = (
        plan_25d_cutaway_shots(chapters, theme_name)
        if render_style == "25d_cutaway"
        else plan_2d_shots(chapters, theme_name)
    )
    caption_style = "center_pop" if pacing_preset == "zack_explainer" else "lower_third"
    fade_sec = 0.0 if canvas_h > canvas_w else (0.15 if pacing_preset == "zack_explainer" else 0.35)
    active_visual_preset = resolve_visual_preset(visual_preset, job_id=job_id)
    active_platform = resolve_platform_target(platform_target)
    print(
        f"[2D-Preset] visual_preset={active_visual_preset} platform_target={active_platform} "
        f"(requested={visual_preset!r}, job_id={job_id!r})",
        flush=True,
    )

    # Synthesize spoken Outro audio unless include_outro is explicitly false
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    has_branded_outro = (render_style == "2d_animation") and bool(include_outro)
    outro_dur = 0.0
    master_audio_for_mix = master_audio_path
    probed_audio_dur = _probe_audio_duration(master_audio_path)
    raw_durs = [max(1.5, float(item.get("duration") or 4.0)) for item in timeline_items]
    base_audio_dur = probed_audio_dur if probed_audio_dur > 0.5 else sum(raw_durs)

    outro_text_resolved = ""
    if has_branded_outro:
        outro_text, bname = resolve_outro_text(
            bk,
            language=language or "mr-IN",
            outro_narration=outro_narration or None,
            prefer_cta=True,
        )
        outro_text_resolved = outro_text
        outro_wav = os.path.join(work_dir, "audio_outro.wav")
        synthesize_marathi_tts(
            text=outro_text,
            output_path=outro_wav,
            lang_code=language or "mr-IN",
            label="outro",
            tts_model=tts_model,
            speaker=tts_speaker,
            pronunciation_overrides=bk.get("pronunciation_overrides") if isinstance(bk.get("pronunciation_overrides"), dict) else None,
            tts_provider=tts_provider,
            voice_gender=voice_gender,
            brand_name=bname,
            brand_pronunciation=brand_pronunciation,
        )
        outro_audio_dur = _probe_audio_duration(outro_wav)
        outro_dur = max(3.0, round(outro_audio_dur + 0.90, 3))
        _tts_has_brand = bool(bname and bname.lower() in outro_text.lower())
        print(
            f"[OutroAudit] path=render_2d tts_has_brand={_tts_has_brand} visual_matches_tts=True "
            f"outro_len={len(outro_text)} audio_dur={outro_audio_dur:.2f}s outro_dur={outro_dur:.2f}s",
            flush=True,
        )
        if os.path.isfile(master_audio_path) and os.path.isfile(outro_wav):
            merged_wav = os.path.join(work_dir, "master_with_outro.wav")
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-i", master_audio_path,
                    "-i", outro_wav,
                    "-filter_complex",
                    "[0:a]aresample=22050,aformat=sample_rates=22050:channel_layouts=mono[b];"
                    "anullsrc=r=22050:cl=mono:d=0.25[s1];"
                    "[1:a]aresample=22050,aformat=sample_rates=22050:channel_layouts=mono[o];"
                    "anullsrc=r=22050:cl=mono:d=0.65[s2];"
                    "[b][s1][o][s2]concat=n=4:v=0:a=1[out]",
                    "-map", "[out]", "-ar", "22050", "-ac", "1", "-c:a", "pcm_s16le", merged_wav,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            master_audio_for_mix = merged_wav
            print(
                f"[AudioAudit] audio_body={base_audio_dur:.2f}s audio_outro={outro_audio_dur:.2f}s "
                f"audio_full={_probe_audio_duration(merged_wav):.2f}s",
                flush=True,
            )

    # Preserve 100% of every scene's audio + full Outro slide (no 60s truncation)
    xfade_overlap = max(0, len(timeline_items) - 1) * fade_sec
    durations = [round(d, 3) for d in raw_durs]
    if base_audio_dur > sum(durations) - xfade_overlap + 0.1:
        scale_factor = (base_audio_dur + xfade_overlap) / max(0.1, sum(durations))
        durations = [round(max(1.5, d * scale_factor), 3) for d in durations]
    target_video_dur = round(sum(durations) + outro_dur - xfade_overlap, 3)
    print(
        f"[2D-Timing] chapters_audio={base_audio_dur:.2f}s outro={outro_dur:.2f}s "
        f"target_video={target_video_dur:.2f}s scenes_sum={sum(durations):.2f}s",
        flush=True,
    )
    is_long_form = (canvas_w > canvas_h) and (str(mode or "").strip().lower() == "long_form" or target_video_dur >= 180.0)
    if is_long_form:
        print(f"[2D-LongForm] Fast keyframe-state + ASS subtitle mode active ({canvas_w}x{canvas_h}, dur={target_video_dur:.1f}s)", flush=True)

    scene_roles = {
        str(
            it.get("speaker_role")
            or (it.get("scene_data") or {}).get("speaker")
            or ""
        ).strip().lower()
        for it in timeline_items
    }
    has_multi_speaker = len(scene_roles & {"host", "expert"}) >= 2

    scene_mp4s: list[str] = [""] * len(timeline_items)
    global_srt_words: list[dict[str, Any]] = []
    hf_count = 0
    pw_count = 0
    fb_count = 0
    total_duration = 0.0
    pw_tasks: list[dict[str, Any]] = []

    seen_site_urls: set[str] = set()
    for idx, item in enumerate(timeline_items):
        shot = planned_shots[idx] if idx < len(planned_shots) else planned_shots[-1]
        dur = durations[idx]
        shot["duration"] = dur
        shot["start_sec"] = round(total_duration, 3)
        scene_start_sec = total_duration
        total_duration += dur

        audio_path = audio_files[idx] if idx < len(audio_files) else ""
        mouth_cues = extract_mouth_cues(audio_path, fps=15) if audio_path and os.path.exists(audio_path) else [0]
        narration_txt = select_display_caption_text(item)
        captions = [{"start": 0.0, "end": round(dur, 2), "text": narration_txt}]
        extra_terms = [brand_kit.get("brand_name", "")] if isinstance(brand_kit, dict) and brand_kit.get("brand_name") else []
        caption_phrases = align_scene_words(
            audio_path=audio_path,
            script_text=narration_txt,
            display_text=narration_txt,
            keyterms=extract_keyterms(narration_txt, extra_terms=extra_terms),
            duration_hint=dur,
            caption_style=caption_style,
            language=language or "mr-IN",
        )
        scene_words_path = os.path.join(work_dir, f"scene_{idx}_words.json")
        try:
            with open(scene_words_path, "w", encoding="utf-8") as swf:
                json.dump(caption_phrases, swf, ensure_ascii=False)
            with open(scene_words_path, "r", encoding="utf-8") as swf:
                isolated_phrases = json.load(swf)
        except Exception:
            isolated_phrases = list(caption_phrases)
        offset_ms = int(round(scene_start_sec * 1000.0))
        for ph in caption_phrases:
            for w in (ph.get("words") or []):
                st_w = int(w["start_ms"]) if w.get("start_ms") is not None else int(round(float(w.get("start") or 0.0) * 1000.0))
                en_w = int(w["end_ms"]) if w.get("end_ms") is not None else int(round(float(w.get("end") or 0.0) * 1000.0))
                global_srt_words.append(
                    {
                        "word": str(w.get("word") or w.get("text") or "").strip(),
                        "text": str(w.get("text") or w.get("word") or "").strip(),
                        "start_ms": offset_ms + st_w,
                        "end_ms": offset_ms + max(st_w + 40, en_w),
                    }
                )

        scene_mp4 = os.path.join(work_dir, f"scene_{idx:02d}_2d.mp4")
        hf_out, _vars_path = render_hyperframes_scene(
            shot=shot,
            theme=theme,
            duration=dur,
            width=canvas_w,
            height=canvas_h,
            out_mp4=scene_mp4,
            work_dir=work_dir,
            mouth_cues=mouth_cues,
            lip_sync_fps=15,
            captions=captions,
            caption_phrases=caption_phrases,
            caption_style=caption_style,
            brand_kit=brand_kit,
            chrome_swiftshader=(shot.get("shot_type") == "3d_cutaway_stage"),
        )
        if hf_out:
            hf_count += 1
            scene_mp4s[idx] = hf_out
            continue

        if render_style == "2d_animation":
            sc_data = item.get("scene_data") if isinstance(item.get("scene_data"), dict) else {}
            for extra_k in (
                "visual_type",
                "visual_icon_type",
                "scene_layout",
                "comparison",
                "chart_value",
                "chart_bars",
                "timeline_steps",
                "steps",
                "checklist",
                "checklist_items",
                "tags",
                "kicker",
                "hero_stat",
                "hero_label",
                "citations",
                "citation_label",
            ):
                if item.get(extra_k) is not None:
                    shot[extra_k] = item[extra_k]
                elif sc_data.get(extra_k) is not None:
                    shot[extra_k] = sc_data[extra_k]

            site_url = pick_preferred_snapshot_url(
                str(item.get("source_url") or ""),
                str(sc_data.get("source_url") or ""),
                str(shot.get("source_url") or ""),
                str(item.get("notice_url") or ""),
                str(sc_data.get("notice_url") or ""),
                str(item.get("website_url") or ""),
                str(item.get("snapshot_url") or ""),
                str(sc_data.get("website_url") or ""),
                str(sc_data.get("snapshot_url") or ""),
                str(shot.get("website_url") or ""),
            )
            site_snap = None
            has_structured_visual = any(
                bool(shot.get(k))
                for k in ("tags", "checklist", "checklist_items", "steps", "timeline_steps", "highlight_stat", "comparison", "chart_bars")
            )
            if site_url and not (site_url in seen_site_urls and has_structured_visual):
                site_snap = capture_website_snapshot(
                    site_url,
                    os.path.join(work_dir, f"site_snap_{idx:02d}.png"),
                    aspect_ratio="9:16" if canvas_h > canvas_w else "16:9",
                    language=language or "en-IN",
                )
                if site_snap:
                    seen_site_urls.add(site_url)
            sp_role = str(item.get("speaker_role") or sc_data.get("speaker") or "").strip().lower()
            char_id = str(item.get("character_id") or sc_data.get("character_id") or "").strip()
            is_news_or_monitor = bool(
                theme_name == "breaking_news"
                or site_url
                or sc_data.get("monitor_id")
                or item.get("monitor_id")
                or str(sc_data.get("source_type") or item.get("source_type") or "").strip().lower() in ("web_monitor", "news", "regulatory")
            )
            chars_on = (
                isinstance(characters_cfg, dict)
                and bool(characters_cfg)
                and bool(characters_cfg.get("enabled", True))
                and (not is_news_or_monitor or bool(char_id) or bool(characters_cfg.get("allow_on_news")))
            )
            char_dna = resolve_character_dna(characters_cfg, speaker_role=sp_role or "host", character_id=char_id) if chars_on else None
            char_pose = str(item.get("character_pose") or sc_data.get("character_pose") or "explaining").strip()
            char_framing = str(item.get("character_framing") or sc_data.get("character_framing") or "").strip()

            first_5_words = [
                str(w.get("text") or w.get("word") or "")
                for ph in isolated_phrases
                for w in (ph.get("words") or [])
            ][:5]
            print(f"[2D-Playwright] Scene {idx + 1} caption preview: {first_5_words}", flush=True)

            # Capability-gated Phase-1A locked HTML/GSAP template render (falls back cleanly to build_scene_html)
            from engine.gsap_template_renderer import (
                compute_visual_seed,
                render_gsap_template_with_fallback,
                resolve_scene_motion_template,
                sanitize_scene_headline,
            )

            eff_tpl_id, eff_tpl_meta, eff_tpl_reason = resolve_scene_motion_template(
                shot_or_scene={**sc_data, **shot},
                scene_index=idx,
                is_outro=False,
                has_website_snapshot=bool(site_snap),
                motion_template=motion_template,
                aspect_ratio="9:16" if canvas_h > canvas_w else "16:9",
            )
            print(
                f"[MotionGraphics] scene={idx + 1} template_id={eff_tpl_id or 'none'} reason={eff_tpl_reason}",
                flush=True,
            )
            if eff_tpl_id and not is_long_form:
                tpl_props = dict(sc_data.get("template_props") or {}) if isinstance(sc_data.get("template_props"), dict) else {}
                tpl_props.setdefault("style_preset", eff_tpl_meta.get("style_preset") or shot.get("style_preset") or sc_data.get("style_preset") or "editorial_light")
                tpl_props.setdefault("language", language or "en")
                tpl_props.setdefault("duration_sec", dur)
                tpl_props.setdefault("aspect_ratio", "9:16" if canvas_h > canvas_w else "16:9")
                tpl_props.setdefault("kicker", shot.get("kicker") or sc_data.get("kicker") or "")
                tpl_props.setdefault(
                    "headline",
                    sanitize_scene_headline(
                        shot.get("scene_title") or sc_data.get("title") or "",
                        fallback_narration=str(sc_data.get("narration") or sc_data.get("marathi_narration") or ""),
                        fallback_title=str(shot.get("kicker") or sc_data.get("kicker") or ""),
                    ),
                )
                tpl_props.setdefault("hero_stat", shot.get("highlight_stat") or sc_data.get("hero_stat") or "")
                tpl_props.setdefault("claim_short", shot.get("scene_title") or sc_data.get("title") or "")
                tpl_props.setdefault("citation_label", sc_data.get("citation_label") or "")
                tpl_props.setdefault("source_title", sc_data.get("source_title") or "")
                tpl_props.setdefault("page_number", sc_data.get("page_number") or "")
                tpl_props.setdefault("date_label", sc_data.get("date_label") or "")
                tpl_props.setdefault("highlight_quote", sc_data.get("highlight_quote") or "")
                tpl_props.setdefault("subtitle", shot.get("subtitle") or sc_data.get("subtitle") or "")
                if (shot.get("bullets") or sc_data.get("bullets")) and "bullets" not in tpl_props:
                    tpl_props["bullets"] = shot.get("bullets") or sc_data.get("bullets")
                if sc_data.get("items") and "items" not in tpl_props:
                    tpl_props["items"] = sc_data.get("items")
                if sc_data.get("snapshot_data_uri") and "snapshot_data_uri" not in tpl_props:
                    tpl_props["snapshot_data_uri"] = sc_data.get("snapshot_data_uri")
                if sc_data.get("motif_key") and "motif_key" not in tpl_props:
                    tpl_props["motif_key"] = sc_data.get("motif_key")
                tpl_props.setdefault("brand_name", (brand_kit or {}).get("brand_name") if isinstance(brand_kit, dict) else "")
                tpl_props.setdefault("handle", (brand_kit or {}).get("handle") if isinstance(brand_kit, dict) else "")
                tpl_props.setdefault("outro_tagline", (brand_kit or {}).get("outro_tagline") if isinstance(brand_kit, dict) else "")
                tpl_props.setdefault("primary_color", (brand_kit or {}).get("primary_color") if isinstance(brand_kit, dict) else "")
                tpl_props.setdefault("accent_color", (brand_kit or {}).get("accent_color") if isinstance(brand_kit, dict) else "")
                tpl_props.setdefault("logo_data_uri", (brand_kit or {}).get("logo_url") if isinstance(brand_kit, dict) else "")
                tpl_props.setdefault("scene_label", f"{idx + 1:02d}")
                tpl_props.setdefault("scene_index", idx + 1)
                tpl_props.setdefault("scene_total", len(timeline_items))
                if sc_data.get("hero_label") and "hero_label" not in tpl_props:
                    tpl_props["hero_label"] = sc_data.get("hero_label")
                if sc_data.get("tags") and "tags" not in tpl_props:
                    tpl_props["tags"] = sc_data.get("tags")
                if "visual_seed" not in tpl_props:
                    mt_vseed = (motion_template or {}).get("visual_seed") if isinstance(motion_template, dict) else None
                    if mt_vseed is not None:
                        tpl_props["visual_seed"] = int(mt_vseed) & 0x7FFFFFFF
                    else:
                        _jid_hint = os.environ.get("JOB_ID") or os.environ.get("GITHUB_RUN_ID") or ""
                        _first_hl = str((timeline_items[0][0].get("scene_title") if timeline_items else "") or "")
                        tpl_props["visual_seed"] = compute_visual_seed(_jid_hint, _first_hl)
                if sc_data.get("stat_unit") and "stat_unit" not in tpl_props:
                    tpl_props["stat_unit"] = sc_data.get("stat_unit")
                if isolated_phrases and "phrases" not in tpl_props:
                    tpl_props["phrases"] = isolated_phrases
                rendered_tpl = render_gsap_template_with_fallback(
                    template_id=eff_tpl_id,
                    props=tpl_props,
                    out_mp4=scene_mp4,
                    audio_wav=None,
                    width=canvas_w,
                    height=canvas_h,
                    fps=30,
                )
                if rendered_tpl and os.path.isfile(rendered_tpl):
                    scene_mp4s[idx] = rendered_tpl
                    continue

            _req_style_preset = (
                (motion_template or {}).get("style_preset")
                if isinstance(motion_template, dict)
                else ""
            ) or shot.get("style_preset") or sc_data.get("style_preset") or ""
            _scene_vp = align_snapshot_visual_preset(
                active_visual_preset,
                style_preset=str(_req_style_preset),
                has_website_snapshot=bool(site_snap),
            )
            html_doc = build_scene_html(
                shot=shot,
                theme=theme,
                width=canvas_w,
                height=canvas_h,
                duration=dur,
                scene_start=scene_start_sec,
                total_video_duration=max(1.0, target_video_dur),
                scene_index=idx,
                total_scenes=len(timeline_items),
                caption_phrases=isolated_phrases,
                brand_kit=brand_kit,
                website_snapshot=site_snap,
                speaker_role=sp_role,
                show_speaker_badge=has_multi_speaker,
                visual_preset=_scene_vp,
                characters_enabled=chars_on,
                character_dna=char_dna,
                character_pose=char_pose,
                character_framing=char_framing,
                seamless_loop=seamless_loop,
                platform_target=active_platform,
                custom_image_path=item.get("skia_img"),
                language=language or "mr-IN",
            )
            if is_long_form:
                html_doc = html_doc.replace("</head>", "<style>.caption-wrap{display:none!important;}</style></head>", 1)
            scene_html_path = os.path.join(work_dir, f"scene_{idx}.html")
            try:
                with open(scene_html_path, "w", encoding="utf-8") as shf:
                    shf.write(html_doc)
                with open(scene_html_path, "r", encoding="utf-8") as shf:
                    html_doc = shf.read()
            except Exception:
                pass
            n_bul = min(3, len(shot.get("bullets") or shot.get("points") or []) or 2)
            span_kf = max(0.8, dur * 0.70 - 0.25)
            kf_times = [0.05] + [round(0.25 + bi * (span_kf / max(1, n_bul)), 2) for bi in range(n_bul)] + [max(0.5, round(dur * 0.88, 2))]
            pw_tasks.append({
                "idx": idx,
                "html": html_doc,
                "dur": dur,
                "out_mp4": scene_mp4,
                "shot": shot,
                "caption_phrases": caption_phrases,
                "skia_img": item.get("skia_img"),
                "is_outro": False,
                "kf_times": kf_times,
            })
        else:
            fb_count += 1
            scene_mp4s[idx] = _render_fallback_2d_scene_mp4(
                shot=shot,
                theme=theme,
                duration=dur,
                width=canvas_w,
                height=canvas_h,
                out_mp4=scene_mp4,
                work_dir=work_dir,
                skia_img_path=item.get("skia_img"),
                caption_phrases=caption_phrases,
                brand_kit=brand_kit,
            )

    if has_branded_outro and render_style == "2d_animation":
        outro_mp4 = os.path.join(work_dir, "scene_outro_2d.mp4")
        from engine.gsap_template_renderer import (
            render_gsap_template_with_fallback,
            resolve_scene_motion_template,
        )

        outro_tpl_id, outro_tpl_meta, outro_tpl_reason = resolve_scene_motion_template(
            shot_or_scene={},
            scene_index=len(timeline_items),
            is_outro=True,
            motion_template=motion_template,
            aspect_ratio="9:16" if canvas_h > canvas_w else "16:9",
        )
        print(
            f"[MotionGraphics] scene=outro template_id={outro_tpl_id or 'none'} reason={outro_tpl_reason}",
            flush=True,
        )
        outro_rendered_gsap: str | None = None
        if outro_tpl_id and not is_long_form:
            outro_tagline_vis = outro_text_resolved or resolve_outro_text(
                bk,
                language=language or "mr-IN",
                outro_narration=outro_narration or None,
                prefer_cta=True,
            )[0]
            outro_rendered_gsap = render_gsap_template_with_fallback(
                template_id=outro_tpl_id,
                props={
                    "style_preset": outro_tpl_meta.get("style_preset") or "cinematic_dark",
                    "language": language or "mr-IN",
                    "aspect_ratio": "9:16" if canvas_h > canvas_w else "16:9",
                    "duration_sec": outro_dur,
                    "brand_name": str(bk.get("brand_name") or bk.get("brandName") or "").strip(),
                    "handle": str(bk.get("handle") or "").strip(),
                    "outro_tagline": outro_tagline_vis,
                    "primary_color": str(bk.get("primary_color") or "").strip(),
                    "accent_color": str(bk.get("accent_color") or "").strip(),
                    "logo_data_uri": str(bk.get("logo_url") or "").strip(),
                },
                out_mp4=outro_mp4,
                audio_wav=None,
                width=canvas_w,
                height=canvas_h,
                fps=30,
            )
        if outro_rendered_gsap and os.path.isfile(outro_rendered_gsap):
            scene_mp4s.append(outro_rendered_gsap)
            durations.append(outro_dur)
            print(f"[2D-Outro] Appended GSAP brand_bumper_3s outro ({outro_dur:.2f}s) -> {outro_rendered_gsap}", flush=True)
        else:
            outro_html = build_outro_html(
                theme=theme,
                width=canvas_w,
                height=canvas_h,
                duration=outro_dur,
                brand_kit=brand_kit,
                language=language or "mr-IN",
            )
            pw_tasks.append({
                "idx": len(timeline_items),
                "html": outro_html,
                "dur": outro_dur,
                "out_mp4": outro_mp4,
                "is_outro": True,
                "kf_times": [0.05, max(0.4, round(outro_dur * 0.6, 2))],
            })

    if pw_tasks:
        from concurrent.futures import ThreadPoolExecutor
        from engine.progress import report as report_progress

        frames_total = max(1, sum(max(1, int(round(float(t.get("dur") or 1.0) * 30))) for t in pw_tasks))
        frames_done = 0
        progress_lock = threading.Lock()
        report_progress("rendering", 0, {"scenes_total": len(pw_tasks)}, job_id=job_id)

        def _pw_worker(worker_tasks: list[dict[str, Any]]) -> tuple[int, int, str | None]:
            nonlocal frames_done
            w_pw = 0
            w_fb = 0
            outro_res: str | None = None
            try:
                with Playwright2DSession(canvas_w, canvas_h) as sess:
                    for t_item in worker_tasks:
                        try:
                            if is_long_form:
                                sess.render_longform_keyframes_mp4(
                                    t_item["html"],
                                    duration=t_item["dur"],
                                    keyframe_times=t_item.get("kf_times") or [0.05],
                                    out_mp4=t_item["out_mp4"],
                                    fps=30,
                                )
                            else:
                                sess.render_scene_mp4(t_item["html"], duration=t_item["dur"], out_mp4=t_item["out_mp4"], fps=15, out_fps=30)
                            w_pw += 1
                            if t_item.get("is_outro"):
                                outro_res = t_item["out_mp4"]
                                print(f"[2D-Playwright] Rendered {t_item['dur']:.2f}s Branded Outro Card (15fps->30fps)", flush=True)
                            else:
                                scene_mp4s[t_item["idx"]] = t_item["out_mp4"]
                                print(f"[2D-Playwright] Rendered scene {t_item['idx'] + 1}/{len(timeline_items)} ({t_item['dur']:.2f}s @ 15fps->30fps)", flush=True)
                            with progress_lock:
                                frames_done += max(1, int(round(float(t_item.get("dur") or 1.0) * 30)))
                                pct = min(99, int(frames_done * 100 / frames_total))
                            report_progress("rendering", pct, {"scenes_total": len(pw_tasks)}, job_id=job_id)
                        except Exception as exc:
                            print(f"[2D-Playwright] Task {t_item['idx']} failed ({exc}); using Pillow fallback.", flush=True)
                            if t_item.get("is_outro"):
                                outro_res = _render_fallback_outro_mp4(
                                    theme=theme,
                                    duration=t_item["dur"],
                                    width=canvas_w,
                                    height=canvas_h,
                                    out_mp4=t_item["out_mp4"],
                                    brand_kit=brand_kit,
                                    language=language or "en-IN",
                                )
                            else:
                                w_fb += 1
                                scene_mp4s[t_item["idx"]] = _render_fallback_2d_scene_mp4(
                                    shot=t_item["shot"],
                                    theme=theme,
                                    duration=t_item["dur"],
                                    width=canvas_w,
                                    height=canvas_h,
                                    out_mp4=t_item["out_mp4"],
                                    work_dir=work_dir,
                                    skia_img_path=t_item.get("skia_img"),
                                    caption_phrases=t_item.get("caption_phrases"),
                                    brand_kit=brand_kit,
                                    total_scenes=len(timeline_items),
                                )
            except Exception as exc:
                print(f"[2D-Playwright] Worker session failed ({exc}); using Pillow fallback.", flush=True)
                for t_item in worker_tasks:
                    if t_item.get("is_outro") and not outro_res:
                        outro_res = _render_fallback_outro_mp4(
                            theme=theme,
                            duration=t_item["dur"],
                            width=canvas_w,
                            height=canvas_h,
                            out_mp4=t_item["out_mp4"],
                            brand_kit=brand_kit,
                            language=language or "en-IN",
                        )
                    elif not t_item.get("is_outro") and not scene_mp4s[t_item["idx"]]:
                        w_fb += 1
                        scene_mp4s[t_item["idx"]] = _render_fallback_2d_scene_mp4(
                            shot=t_item["shot"],
                            theme=theme,
                            duration=t_item["dur"],
                            width=canvas_w,
                            height=canvas_h,
                            out_mp4=t_item["out_mp4"],
                            work_dir=work_dir,
                            skia_img_path=t_item.get("skia_img"),
                            caption_phrases=t_item.get("caption_phrases"),
                            brand_kit=brand_kit,
                            total_scenes=len(timeline_items),
                        )
            return w_pw, w_fb, outro_res

        buckets = [pw_tasks[0::2], pw_tasks[1::2]]
        buckets = [b for b in buckets if b]
        with ThreadPoolExecutor(max_workers=min(2, len(buckets))) as pool:
            for w_pw, w_fb, outro_res in pool.map(_pw_worker, buckets):
                pw_count += w_pw
                fb_count += w_fb
                if outro_res:
                    scene_mp4s.append(outro_res)
                    durations.append(outro_dur)
        if render_style == "2d_animation" and pw_count == 0:
            print(
                "::warning::[2D-Playwright] playwright_scenes == 0 in 2d_animation mode; all scenes rendered via Pillow fallback.",
                flush=True,
            )

    scene_mp4s = [p for p in scene_mp4s if p]

    mixed_audio_path = os.path.join(work_dir, "master_2d_mixed.wav")
    final_audio = mix_2d_audio_with_micro_sfx(
        narration_wav=master_audio_for_mix,
        planned_shots=planned_shots,
        theme_name=theme_name,
        total_duration=max(target_video_dur, _probe_audio_duration(master_audio_for_mix)),
        work_dir=work_dir,
        out_wav=mixed_audio_path,
        bgm_enabled=bgm_enabled,
        pacing_preset=pacing_preset,
        enable_sfx=enable_sfx,
    )

    # Guarantee final_audio reaches target_video_dur so -shortest never clips speech
    if _probe_audio_duration(final_audio) < target_video_dur - 0.05:
        padded_audio = os.path.join(work_dir, "master_2d_padded.wav")
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", final_audio,
                "-af", f"apad=whole_dur={target_video_dur:.3f}",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", padded_audio,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        final_audio = padded_audio

    if seamless_loop and target_video_dur > 0.6:
        loop_audio = os.path.join(work_dir, "master_2d_loop.wav")
        fade_st = max(0.2, target_video_dur - 0.35)
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", final_audio,
                "-af", f"afade=t=out:st={fade_st:.3f}:d=0.35",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", loop_audio,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        final_audio = loop_audio

    ebu_master_wav = os.path.join(work_dir, "master_2d_ebu_r128.wav")
    final_audio = master_audio_ebu_r128(final_audio, ebu_master_wav)

    ass_path: str | None = None
    if is_long_form and global_srt_words:
        ass_path = os.path.join(work_dir, "master_longform.ass")
        try:
            def _ass_ts(ms: int) -> str:
                cs = max(0, int(round(ms / 10.0)))
                h, rem = divmod(cs, 360000)
                m, rem = divmod(rem, 6000)
                s, c = divmod(rem, 100)
                return f"{h}:{m:02d}:{s:02d}.{c:02d}"

            ass_lines = [
                "[Script Info]",
                "ScriptType: v4.00+",
                f"PlayResX: {canvas_w}",
                f"PlayResY: {canvas_h}",
                "WrapStyle: 2",
                "",
                "[V4+ Styles]",
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
                "Style: Default,Noto Sans Devanagari,44,&H00FFFFFF,&H0000D4FF,&H00101828,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,80,80,54,1",
                "",
                "[Events]",
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            ]
            for ci in range(0, len(global_srt_words), 6):
                grp = global_srt_words[ci : ci + 6]
                st_ms = int(grp[0].get("start_ms") or 0)
                en_ms = max(st_ms + 250, int(grp[-1].get("end_ms") or st_ms + 400))
                txt = " ".join(str(w.get("text") or w.get("word") or "").strip() for w in grp).strip()
                if txt:
                    ass_lines.append(f"Dialogue: 0,{_ass_ts(st_ms)},{_ass_ts(en_ms)},Default,,0,0,0,,{txt}")
            with open(ass_path, "w", encoding="utf-8") as af:
                af.write("\n".join(ass_lines))
        except Exception as exc:
            print(f"[2D-LongForm] ASS subtitle build skipped ({exc})", flush=True)
            ass_path = None

    stitch_scenes_with_xfade(
        scene_mp4s=scene_mp4s,
        durations=durations,
        master_audio_wav=final_audio,
        out_mp4=output_mp4,
        fade_sec=fade_sec,
        ass_subtitle_path=ass_path,
    )
    print(
        f"[AudioAudit] final_audio={_probe_audio_duration(final_audio):.2f}s "
        f"video_full={sum(durations):.2f}s final_mp4={_probe_audio_duration(output_mp4):.2f}s",
        flush=True,
    )

    out_dir = os.path.dirname(os.path.abspath(output_mp4))
    srt_name = f"{job_id or 'final'}.srt"
    srt_path = os.path.join(out_dir, srt_name)
    srt_content = export_words_to_srt(global_srt_words, srt_path, max_words_per_cue=7) if global_srt_words else ""

    return {
        "output_mp4": output_mp4,
        "shots": len(planned_shots),
        "hyperframes_scenes": hf_count,
        "playwright_scenes": pw_count,
        "fallback_scenes": fb_count,
        "total_duration": round(target_video_dur, 2),
        "srt_path": srt_path if srt_content else "",
        "srt_content": srt_content,
    }


def render_outro_only_mp4(
    *,
    theme: dict[str, Any],
    canvas_w: int,
    canvas_h: int,
    work_dir: str,
    output_mp4: str,
    brand_kit: dict[str, Any] | None = None,
    outro_narration: str | None = None,
    language: str = "mr-IN",
    tts_provider: str | None = None,
    voice_gender: str | None = None,
    tts_model: str | None = None,
    tts_speaker: str | None = None,
    brand_pronunciation: str = "",
) -> dict[str, Any]:
    """Render a standalone branded Outro MP4 with unified-voice narration + tail silence."""
    os.makedirs(work_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(output_mp4)), exist_ok=True)
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    outro_text, bname_only = resolve_outro_text(
        bk,
        language=language or "mr-IN",
        outro_narration=outro_narration,
        prefer_cta=False,
    )
    outro_wav = os.path.join(work_dir, "outro_only.wav")
    try:
        from tts_sarvam import synthesize_marathi_tts
        synthesize_marathi_tts(
            text=outro_text,
            output_path=outro_wav,
            lang_code=language or "mr-IN",
            label="outro_only",
            tts_model=tts_model,
            speaker=tts_speaker,
            tts_provider=tts_provider,
            voice_gender=voice_gender,
            brand_name=str(bk.get("brand_name") or ""),
            brand_pronunciation=brand_pronunciation,
        )
    except Exception:
        pass
    aud_dur = _probe_audio_duration(outro_wav) if os.path.isfile(outro_wav) else 0.0
    outro_dur = max(2.8, round(aud_dur + 0.90, 2))
    outro_html = build_outro_html(
        theme=theme,
        width=canvas_w,
        height=canvas_h,
        duration=outro_dur,
        brand_kit=bk,
        language=language or "mr-IN",
    )
    raw_vid = os.path.join(work_dir, "outro_only_vid.mp4")
    with Playwright2DSession(canvas_w, canvas_h) as sess:
        sess.render_longform_keyframes_mp4(
            outro_html,
            duration=outro_dur,
            keyframe_times=[0.05, max(0.4, round(outro_dur * 0.6, 2))],
            out_mp4=raw_vid,
        )
    if os.path.isfile(outro_wav) and aud_dur > 0.1:
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", raw_vid, "-i", outro_wav,
                "-af", "apad=pad_dur=0.65",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                "-t", f"{outro_dur:.2f}", "-movflags", "+faststart", output_mp4,
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    else:
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", raw_vid, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-t", f"{outro_dur:.2f}",
                "-movflags", "+faststart", output_mp4,
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    return {"output_mp4": output_mp4, "duration_sec": outro_dur}
