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
from engine.shot_planner import plan_25d_cutaway_shots, plan_2d_shots, plan_ugc_clone_shots
from engine.ugc_clone import (
    cleanup_staged_audio,
    download_product_media,
    generate_ugc_avatar_clip,
    resolve_avatar_for_scene,
    stage_audio_to_supabase,
)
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

    try:
        for idx, item in enumerate(timeline_items):
            shot = planned_shots[idx] if idx < len(planned_shots) else planned_shots[-1]
            dur = max(1.5, float(item.get("duration") or 4.0))
            shot["duration"] = dur
            shot["start_sec"] = round(total_duration, 3)
            shot["end_sec"] = round(total_duration + dur, 3)
            total_duration += dur
            durations.append(dur)

            audio_path = audio_files[idx] if idx < len(audio_files) else ""
            narration_txt = str(item.get("narration") or "")
            mouth_cues = extract_mouth_cues(audio_path, fps=15) if audio_path and os.path.exists(audio_path) else [0]
            captions = [{"start": 0.0, "end": round(dur, 2), "text": narration_txt}]
            extra_terms = [brand_kit.get("brand_name", "")] if isinstance(brand_kit, dict) and brand_kit.get("brand_name") else []
            caption_phrases = align_scene_words(
                audio_path=audio_path,
                script_text=narration_txt,
                keyterms=extract_keyterms(narration_txt, extra_terms=extra_terms),
                duration_hint=dur,
                caption_style=caption_style,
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
                # Proof-only or graceful fallback when FAL_API_KEY/avatar is unavailable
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
        "avatar_scenes": avatar_scenes,
        "fallback_scenes": fallback_scenes,
        "total_duration": round(total_duration, 2),
    }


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

    from engine.doc_stitcher import _probe_duration, _probe_has_audio, build_concat_loudnorm_cmd, build_normalize_cmd

    norm_segs: list[str] = []
    durations: list[float] = []
    for idx, seg in enumerate(segments):
        norm_p = os.path.join(work_dir, f"course_norm_{idx}.mp4")
        has_aud = _probe_has_audio(seg)
        cmd = build_normalize_cmd(seg, norm_p, width=width, height=height, has_audio=has_aud)
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        norm_segs.append(norm_p)
        durations.append(max(0.5, _probe_duration(norm_p)))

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

    try:
        for idx, item in enumerate(timeline_items):
            shot = planned_shots[idx] if idx < len(planned_shots) else planned_shots[-1]
            dur = max(1.5, float(item.get("duration") or 4.0))
            shot["duration"] = dur
            shot["start_sec"] = round(total_duration, 3)
            shot["end_sec"] = round(total_duration + dur, 3)
            total_duration += dur
            durations.append(dur)

            audio_path = audio_files[idx] if idx < len(audio_files) else ""
            narration_txt = str(item.get("narration") or "")
            mouth_cues = extract_mouth_cues(audio_path, fps=15) if audio_path and os.path.exists(audio_path) else [0]
            captions = [{"start": 0.0, "end": round(dur, 2), "text": narration_txt}]
            extra_terms = [brand_kit.get("brand_name", "")] if isinstance(brand_kit, dict) and brand_kit.get("brand_name") else []
            caption_phrases = align_scene_words(
                audio_path=audio_path,
                script_text=narration_txt,
                keyterms=extract_keyterms(narration_txt, extra_terms=extra_terms),
                duration_hint=dur,
                caption_style=caption_style,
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
                # Proof-only or graceful fallback when FAL_API_KEY/avatar is unavailable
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
        "avatar_scenes": avatar_scenes,
        "fallback_scenes": fallback_scenes,
        "total_duration": round(total_duration, 2),
    }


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

    from engine.doc_stitcher import _probe_duration, _probe_has_audio, build_concat_loudnorm_cmd, build_normalize_cmd

    norm_segs: list[str] = []
    durations: list[float] = []
    for idx, seg in enumerate(segments):
        norm_p = os.path.join(work_dir, f"course_norm_{idx}.mp4")
        has_aud = _probe_has_audio(seg)
        cmd = build_normalize_cmd(seg, norm_p, width=width, height=height, has_audio=has_aud)
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        norm_segs.append(norm_p)
        durations.append(max(0.5, _probe_duration(norm_p)))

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
