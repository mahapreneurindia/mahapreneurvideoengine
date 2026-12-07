"""2D Explainer Animation compositor orchestrating HyperFrames, lip-sync, micro-SFX, and FFmpeg xfade."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from overlay_renderer import stitch_scenes_with_xfade  # noqa: E402

from engine.audio_mixer import mix_2d_audio_with_micro_sfx
from engine.hyperframes_bridge import render_hyperframes_scene
from engine.lip_sync import extract_mouth_cues
from engine.shot_planner import plan_25d_cutaway_shots, plan_2d_shots
from engine.word_aligner import align_scene_words, extract_keyterms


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
    """Draw stylized 2D vector shapes behind the Skia/HarfBuzz text layer."""
    w, h = img.size
    draw = ImageDraw.Draw(img, "RGBA")
    accent = tuple(theme.get("accent", (245, 158, 11))[:3])
    card_bg = tuple(theme.get("card_bg", (15, 39, 72))[:3])
    shot_type = str(shot.get("shot_type") or "2d_character_presenter")

    # Subtle dot/grid texture
    step = max(48, w // 18)
    for gx in range(step, w, step):
        for gy in range(step, h, step):
            draw.ellipse([gx - 2, gy - 2, gx + 2, gy + 2], fill=(*accent, 28))

    # Decorative geometric shapes per 2D shot type
    if shot_type == "2d_whiteboard_sketch":
        pad_x = int(w * 0.06)
        pad_y = int(h * 0.14)
        draw.rounded_rectangle(
            [pad_x, pad_y, w - pad_x, h - pad_y],
            radius=28,
            fill=(255, 253, 247, 235),
            outline=(*accent, 220),
            width=5,
        )
    elif shot_type == "2d_parallax_story":
        horizon_y = int(h * 0.68)
        draw.pieslice(
            [int(w * 0.65), int(h * 0.12), int(w * 0.85), int(h * 0.12) + int(w * 0.2)],
            0,
            360,
            fill=(*accent, 55),
        )
        draw.polygon(
            [(0, h), (0, horizon_y), (int(w * 0.35), int(h * 0.56)), (int(w * 0.72), horizon_y + 20), (w, int(h * 0.60)), (w, h)],
            fill=(*card_bg, 210),
        )
        draw.polygon(
            [(0, h), (0, int(h * 0.78)), (int(w * 0.45), int(h * 0.70)), (w, int(h * 0.80)), (w, h)],
            fill=(*accent, 45),
        )
    elif shot_type == "2d_data_chart":
        cx = int(w * 0.5)
        cy = int(h * 0.44)
        r = int(min(w, h) * 0.22)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*card_bg, 225), outline=(*accent, 230), width=18)
        inner_r = int(r * 0.56)
        draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=(*tuple(theme.get("bg_top", (11, 31, 58))[:3]), 245))
    elif shot_type == "2d_process_flowchart":
        steps = shot.get("steps") or ["पायरी १", "पायरी २", "पायरी ३"]
        n = min(4, max(2, len(steps)))
        box_w = int(w * 0.76)
        box_x = (w - box_w) // 2
        start_y = int(h * 0.22)
        gap = int(h * 0.14)
        for i in range(n):
            by = start_y + i * gap
            draw.rounded_rectangle(
                [box_x, by, box_x + box_w, by + int(gap * 0.72)],
                radius=20,
                fill=(*card_bg, 215),
                outline=(*accent, 190),
                width=3,
            )
            draw.ellipse(
                [box_x + 18, by + 18, box_x + 58, by + 58],
                fill=(*accent, 255),
            )
    else:
        # 2d_character_presenter / stat_counter_roll / cta_endcard
        cx = int(w * 0.22) if w > h else int(w * 0.50)
        cy = int(h * 0.56) if w > h else int(h * 0.34)
        r = int(min(w, h) * 0.16)
        draw.ellipse([cx - r - 18, cy - r - 18, cx + r + 18, cy + r + 18], fill=(*accent, 35))
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*card_bg, 225), outline=(*accent, 210), width=4)
        # Stylized character head + shoulders silhouette
        hr = int(r * 0.34)
        draw.ellipse([cx - hr, cy - int(r * 0.48), cx + hr, cy - int(r * 0.48) + hr * 2], fill=(*accent, 235))
        draw.pieslice([cx - int(r * 0.62), cy + int(r * 0.05), cx + int(r * 0.62), cy + int(r * 1.1)], 180, 360, fill=(*accent, 200))


def _render_fallback_2d_scene_mp4(
    shot: dict[str, Any],
    theme: dict[str, Any],
    duration: float,
    width: int,
    height: int,
    out_mp4: str,
    work_dir: str,
    skia_img_path: str | None = None,
) -> str:
    """Render a crisp 2D animated scene MP4 using Pillow + Skia text layer + FFmpeg motion."""
    idx = int(shot.get("scene_index", shot.get("index", 0)))
    bg_top = tuple(theme.get("bg_top", (11, 31, 58)))
    bg_bottom = tuple(theme.get("bg_bottom", (7, 20, 40)))

    canvas = _draw_theme_gradient(width, height, bg_top, bg_bottom)
    _draw_2d_backdrop_layer(canvas, shot, theme)

    if skia_img_path and os.path.exists(skia_img_path):
        try:
            fg = Image.open(skia_img_path).convert("RGBA")
            if fg.size != (width, height):
                fg = fg.resize((width, height), Image.Resampling.LANCZOS)
            canvas = Image.alpha_composite(canvas, fg)
        except Exception as exc:
            print(f"Skia composite warning on 2D scene {idx}: {exc}")

    frame_png = os.path.join(work_dir, f"scene_{idx:02d}_2d_frame.png")
    canvas.convert("RGB").save(frame_png, "PNG")

    fps = 30
    total_frames = max(45, int(round(max(1.5, duration) * fps)))
    # Subtle 2D camera push-in (1.0 -> 1.05) using zoompan
    vf = (
        f"scale={width * 2}:{height * 2},"
        f"zoompan=z='min(zoom+0.0008,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={total_frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-i",
        frame_png,
        "-t",
        f"{max(1.5, duration):.3f}",
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
        out_mp4,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out_mp4


def composite_vp9_alpha_overlay(base_mp4: str, overlay_webm: str, out_mp4: str) -> str:
    """Overlay a transparent VP9 WebM onto base_mp4, explicitly decoding with libvpx-vp9."""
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
        "[0:v][1:v]overlay=0:0:shortest=1[vout]",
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
) -> dict[str, Any]:
    """Orchestrate full 2D Explainer Animation render from timeline items to final MP4."""
    os.makedirs(work_dir, exist_ok=True)
    chapters = []
    for item in timeline_items:
        scene_raw = item.get("scene")
        scene_dict = scene_raw if isinstance(scene_raw, dict) else (item.get("scene_data") or {})
        scene_title = scene_raw if isinstance(scene_raw, str) else scene_dict.get("title", "")
        chapters.append(
            {
                "narration": item.get("narration", ""),
                "title": item.get("title") or scene_title or "",
                "subtitle": scene_dict.get("subtitle", ""),
                "highlight_stat": item.get("highlight_stat") or "",
                "steps": scene_dict.get("steps") or [],
                "cta_text": scene_dict.get("cta_text") or "",
                "shot_type": scene_dict.get("shot_type") or "",
            }
        )
    planned_shots = (
        plan_25d_cutaway_shots(chapters, theme_name)
        if render_style == "25d_cutaway"
        else plan_2d_shots(chapters, theme_name)
    )
    caption_style = "center_pop" if pacing_preset == "zack_explainer" else "lower_third"

    scene_mp4s: list[str] = []
    durations: list[float] = []
    hf_count = 0
    fb_count = 0
    total_duration = 0.0

    for idx, item in enumerate(timeline_items):
        shot = planned_shots[idx] if idx < len(planned_shots) else planned_shots[-1]
        dur = max(1.5, float(item.get("duration") or 4.0))
        shot["duration"] = dur
        shot["start_sec"] = round(total_duration, 3)
        total_duration += dur
        durations.append(dur)

        audio_path = audio_files[idx] if idx < len(audio_files) else ""
        mouth_cues = extract_mouth_cues(audio_path, fps=15) if audio_path and os.path.exists(audio_path) else [0]
        narration_txt = str(item.get("narration") or "")
        captions = [{"start": 0.0, "end": round(dur, 2), "text": narration_txt}]
        extra_terms = [brand_kit.get("brand_name", "")] if isinstance(brand_kit, dict) and brand_kit.get("brand_name") else []
        caption_phrases = align_scene_words(
            audio_path=audio_path,
            script_text=narration_txt,
            keyterms=extract_keyterms(narration_txt, extra_terms=extra_terms),
            duration_hint=dur,
            caption_style=caption_style,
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
            scene_mp4s.append(hf_out)
        else:
            fb_count += 1
            fb_out = _render_fallback_2d_scene_mp4(
                shot=shot,
                theme=theme,
                duration=dur,
                width=canvas_w,
                height=canvas_h,
                out_mp4=scene_mp4,
                work_dir=work_dir,
                skia_img_path=item.get("skia_img"),
            )
            scene_mp4s.append(fb_out)

    mixed_audio_path = os.path.join(work_dir, "master_2d_mixed.wav")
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

    fade_sec = 0.15 if pacing_preset == "zack_explainer" else 0.35
    stitch_scenes_with_xfade(
        scene_mp4s=scene_mp4s,
        durations=durations,
        master_audio_wav=final_audio,
        out_mp4=output_mp4,
        fade_sec=fade_sec,
    )

    return {
        "output_mp4": output_mp4,
        "shots": len(planned_shots),
        "hyperframes_scenes": hf_count,
        "fallback_scenes": fb_count,
        "total_duration": round(total_duration, 2),
    }
