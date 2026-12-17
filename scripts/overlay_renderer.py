"""Broadcast-grade Skia/uharfbuzz overlays, stat pills, captions, and xfade stitching."""

import os
import re
import subprocess
import unicodedata

import numpy as np
import skia

from make_map import _draw_label, _get_font_resources, _measure_label

_STAT_EXTRACT_RE = re.compile(
    r"(₹\s*[\d,.\u0966-\u096F]+(?:\s*(?:लाख|कोटी|हजार|Lakh|Crore))?|"
    r"[\d,.\u0966-\u096F]+\s*(?:%|टक्के|लाख|कोटी))",
    re.IGNORECASE,
)

XFADE_TRANSITIONS = ("fade", "slideleft", "smoothup")


def _extract_numeric_stat(scene: dict) -> str | None:
    explicit = scene.get("highlight_stat") or scene.get("stamp_text")
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    for field in (scene.get("scene"), scene.get("marathi_narration")):
        if not field:
            continue
        m = _STAT_EXTRACT_RE.search(str(field))
        if m:
            return m.group(1).strip()
    return None


def _wrap_text(text: str, font: skia.Font, max_w: float, hb_font, upem: int) -> list[str]:
    words = unicodedata.normalize("NFC", " ".join((text or "").split())).split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        if _measure_label(cand, font, hb_font, upem) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _phrase_captions(narration: str, duration: float, words_per_chunk: int = 5) -> list[dict]:
    words = unicodedata.normalize("NFC", " ".join((narration or "").split())).split()
    if not words:
        return []
    chunks = [" ".join(words[i : i + words_per_chunk]) for i in range(0, len(words), words_per_chunk)]
    step = max(0.2, duration) / len(chunks)
    return [
        {"text": ch, "start": idx * step, "end": (idx + 1) * step}
        for idx, ch in enumerate(chunks)
    ]


def composite_scene_overlays(
    broll_mp4: str,
    out_mp4: str,
    scene: dict,
    scene_index: int,
    total_scenes: int,
    width: int,
    height: int,
    duration: float,
    theme: dict,
    brand_name: str,
    font_path: str,
) -> str:
    """Layer top/bottom scrims, brand header, progress bar, stat pill, and Marathi captions."""
    total_frames = max(1, int(round(duration * 30)))
    frame_bytes_len = width * height * 4
    typeface, hb_font, upem = _get_font_resources(font_path)

    is_portrait = height > width
    safe_x = width * (0.06 if is_portrait else 0.06)
    safe_w = width * (0.79 if is_portrait else 0.88)

    head_font = skia.Font(typeface, 42 if is_portrait else 48)
    badge_font = skia.Font(typeface, 24 if is_portrait else 26)
    cap_font = skia.Font(typeface, 32 if is_portrait else 34)

    raw_narration = str(scene.get("marathi_narration") or scene.get("narration") or "").strip()
    raw_heading = str(scene.get("scene") or scene.get("heading") or scene.get("title") or f"प्रकरण {scene_index + 1}").strip()
    if raw_narration and (raw_heading == raw_narration or len(raw_heading) > 72):
        # Summarize concise callout instead of repeating full narration verbatim
        heading = raw_heading.split("।")[0].split(",")[0].strip()[:60]
    else:
        heading = raw_heading
    heading_lines = _wrap_text(heading, head_font, safe_w - 40.0, hb_font, upem)[:2]
    stat_pill = _extract_numeric_stat(scene)
    captions = _phrase_captions(raw_narration, duration, words_per_chunk=5)

    header_label = brand_name.strip() or str(theme.get("header_pill") or "")
    accent = theme.get("accent", (245, 158, 11))
    stat_bg = theme.get("stat_bg", accent)
    stat_fg = theme.get("stat_fg", (15, 23, 42))

    err_log_path = f"{out_mp4}.ffmpeg.log"
    err_fh = open(err_log_path, "wb")
    dec_log_path = f"{out_mp4}.dec.log"
    dec_fh = open(dec_log_path, "wb")
    decoder = subprocess.Popen(
        ["ffmpeg", "-i", broll_mp4, "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{height}", "-r", "30", "-"],
        stdout=subprocess.PIPE,
        stderr=dec_fh,
    )
    encoder = subprocess.Popen(
        [
            "ffmpeg", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{height}", "-r", "30", "-i", "-",
            "-c:v", "libx264", "-preset", "fast", "-crf", "24", "-pix_fmt", "yuv420p", "-y", out_mp4,
        ],
        stdin=subprocess.PIPE,
        stderr=err_fh,
    )
    assert decoder.stdout is not None and encoder.stdin is not None

    top_scrim = skia.Paint(
        Shader=skia.GradientShader.MakeLinear(
            points=[(0, 0), (0, height * 0.28)],
            colors=[skia.ColorSetARGB(170, 0, 0, 0), skia.ColorSetARGB(0, 0, 0, 0)],
        )
    )
    bot_scrim = skia.Paint(
        Shader=skia.GradientShader.MakeLinear(
            points=[(0, height * 0.55), (0, height)],
            colors=[skia.ColorSetARGB(0, 0, 0, 0), skia.ColorSetARGB(195, 0, 0, 0)],
        )
    )

    last_frame: np.ndarray | None = None
    try:
        for f_idx in range(total_frames):
            t_sec = f_idx / 30.0
            raw = decoder.stdout.read(frame_bytes_len)
            if len(raw) == frame_bytes_len:
                last_frame = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 4)).copy()
            elif last_frame is None:
                last_frame = np.zeros((height, width, 4), dtype=np.uint8)
                last_frame[:, :, 3] = 255

            bg_img = skia.Image.fromarray(last_frame, colorType=skia.kRGBA_8888_ColorType)
            info = skia.ImageInfo.Make(width, height, skia.kRGBA_8888_ColorType, skia.kPremul_AlphaType)
            surface = skia.Surface.MakeRaster(info)
            canvas = surface.getCanvas()
            canvas.drawImage(bg_img, 0, 0)

            # 1. Top & Bottom gradient scrims
            canvas.drawRect(skia.Rect.MakeWH(width, height * 0.28), top_scrim)
            canvas.drawRect(skia.Rect.MakeXYWH(0, height * 0.55, width, height * 0.45), bot_scrim)

            # 2. Top animated slim progress bar
            overall_prog = (scene_index + (f_idx / max(1, total_frames))) / max(1, total_scenes)
            canvas.drawRect(skia.Rect.MakeWH(width, 6.0), skia.Paint(Color=skia.ColorSetARGB(70, 255, 255, 255)))
            canvas.drawRect(skia.Rect.MakeWH(width * overall_prog, 6.0), skia.Paint(Color=skia.ColorSetRGB(*accent)))

            # 3. Brand header badge / watermark
            if header_label:
                hw = _measure_label(header_label, badge_font, hb_font, upem)
                pill_r = skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(safe_x, 38.0, hw + 44.0, 44.0), 12, 12)
                canvas.drawRRect(pill_r, skia.Paint(Color=skia.ColorSetARGB(210, 15, 23, 42), AntiAlias=True))
                canvas.drawRRect(
                    pill_r,
                    skia.Paint(Color=skia.ColorSetRGB(*accent), Style=skia.Paint.kStroke_Style, StrokeWidth=2.0, AntiAlias=True),
                )
                _draw_label(canvas, header_label, safe_x + 22.0, 68.0, badge_font, skia.Paint(Color=skia.ColorWHITE, AntiAlias=True), hb_font, upem)

            # 4. Bold scene headline card
            hy_top = 104.0
            if heading_lines:
                hl_h = len(heading_lines) * (head_font.getSize() + 10.0) + 26.0
                hl_w = min(safe_w, max(_measure_label(ln, head_font, hb_font, upem) for ln in heading_lines) + 48.0)
                hl_r = skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(safe_x, hy_top, hl_w, hl_h), 16, 16)
                canvas.drawRRect(hl_r, skia.Paint(Color=skia.ColorSetARGB(190, 15, 23, 42), AntiAlias=True))
                for li, ln in enumerate(heading_lines):
                    _draw_label(
                        canvas,
                        ln,
                        safe_x + 24.0,
                        hy_top + 48.0 + li * (head_font.getSize() + 10.0),
                        head_font,
                        skia.Paint(Color=skia.ColorWHITE, AntiAlias=True),
                        hb_font,
                        upem,
                    )
                hy_top += hl_h + 16.0

            # 5. Highlighted numeric / stat callout pill
            if stat_pill:
                sw = _measure_label(stat_pill, badge_font, hb_font, upem)
                sp_r = skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(safe_x, hy_top, sw + 44.0, 46.0), 23, 23)
                canvas.drawRRect(sp_r, skia.Paint(Color=skia.ColorSetRGB(*stat_bg), AntiAlias=True))
                _draw_label(canvas, stat_pill, safe_x + 22.0, hy_top + 31.0, badge_font, skia.Paint(Color=skia.ColorSetRGB(*stat_fg), AntiAlias=True), hb_font, upem)

            # 6. Phrase-synced Marathi captions inside sleek translucent dark pill
            active_cap = None
            for cap in captions:
                if cap["start"] <= t_sec < cap["end"]:
                    active_cap = cap["text"]
                    break
            if active_cap:
                clines = _wrap_text(active_cap, cap_font, safe_w - 48.0, hb_font, upem)[:2]
                if clines:
                    cw = max(_measure_label(ln, cap_font, hb_font, upem) for ln in clines) + 52.0
                    ch = len(clines) * (cap_font.getSize() + 10.0) + 28.0
                    cx = safe_x + (safe_w - cw) * 0.5
                    cy = (height * 0.71 - ch * 0.5) if is_portrait else (height - 56.0 - ch)
                    c_rr = skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(cx, cy, cw, ch), 18, 18)
                    canvas.drawRRect(c_rr, skia.Paint(Color=skia.ColorSetARGB(215, 15, 23, 42), AntiAlias=True))
                    for li, ln in enumerate(clines):
                        lw = _measure_label(ln, cap_font, hb_font, upem)
                        _draw_label(
                            canvas,
                            ln,
                            cx + (cw - lw) * 0.5,
                            cy + 42.0 + li * (cap_font.getSize() + 10.0),
                            cap_font,
                            skia.Paint(Color=skia.ColorWHITE, AntiAlias=True),
                            hb_font,
                            upem,
                        )

            encoder.stdin.write(surface.toarray().tobytes())

        encoder.stdin.close()
        rc = encoder.wait()
        err_fh.close()
        if rc != 0:
            err_txt = ""
            if os.path.isfile(err_log_path):
                with open(err_log_path, "r", encoding="utf-8", errors="replace") as ef:
                    err_txt = ef.read()[-500:]
            raise RuntimeError(f"FFmpeg overlay failed for scene {scene_index}: {err_txt}")
        if os.path.isfile(err_log_path):
            try:
                os.remove(err_log_path)
            except OSError:
                pass
    finally:
        try:
            dec_fh.close()
        except Exception:
            pass
        if os.path.isfile(dec_log_path):
            try:
                os.remove(dec_log_path)
            except OSError:
                pass
        try:
            err_fh.close()
        except Exception:
            pass
        decoder.kill()
        decoder.wait()
        if encoder.poll() is None:
            encoder.kill()
            encoder.wait()

    return out_mp4


def compute_dynamic_bitrate_budget(total_duration_sec: float) -> tuple[int, int]:
    """Compute duration-aware (max_video_kbps, audio_kbps) so final MP4 stays under ~42 MB."""
    dur = max(1.0, float(total_duration_sec or 0.0))
    audio_kbps = 64 if dur >= 180.0 else 96
    max_video_kbps = max(320, min(2200, int((42 * 8192) / dur - audio_kbps)))
    return max_video_kbps, audio_kbps


def stitch_scenes_with_xfade(
    scene_mp4s: list[str],
    durations: list[float],
    master_audio_wav: str,
    out_mp4: str,
    fade_sec: float = 0.35,
    ass_subtitle_path: str | None = None,
) -> str:
    """Stitch scene MP4s with rotating FFmpeg xfade transitions, optional ASS subs, and dynamic bitrate."""
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    n = len(scene_mp4s)
    for p in scene_mp4s + [master_audio_wav]:
        if not p or not os.path.isfile(p) or os.path.getsize(p) <= 0:
            raise FileNotFoundError(f"Missing or empty media input for xfade stitch: {p}")

    est_total_dur = max(1.0, sum(durations) - max(0, n - 1) * max(0.0, fade_sec))
    try:
        from engine.progress import report as report_progress
        report_progress("encoding", 0, {"scenes": n, "duration_sec": round(est_total_dur, 2)})
    except Exception:
        pass
    max_video_kbps, audio_kbps = compute_dynamic_bitrate_budget(est_total_dur)
    buf_kbps = max_video_kbps * 2
    sub_esc = ""
    if ass_subtitle_path and os.path.isfile(ass_subtitle_path):
        sub_esc = ass_subtitle_path.replace("\\", "/").replace(":", "\\:")

    if n == 1:
        vf_args = ["-vf", f"ass='{sub_esc}'"] if sub_esc else []
        proc = subprocess.run(
            [
                "ffmpeg", "-i", scene_mp4s[0], "-i", master_audio_wav,
                *vf_args,
                "-c:v", "libx264", "-preset", "fast", "-crf", "24",
                "-maxrate", f"{max_video_kbps}k", "-bufsize", f"{buf_kbps}k", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", f"{audio_kbps}k",
                "-movflags", "+faststart", "-y", out_mp4,
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg single-scene stitch failed: {proc.stderr[-500:]}")
        return out_mp4

    cmd = ["ffmpeg"]
    for p in scene_mp4s:
        cmd.extend(["-i", p])
    cmd.extend(["-i", master_audio_wav])

    filters: list[str] = []
    if fade_sec <= 0.0:
        in_pads = "".join(f"[{i}:v]" for i in range(n))
        filters.append(f"{in_pads}concat=n={n}:v=1:a=0[vout]")
        prev = "vout"
    else:
        prev = "0:v"
        offset = max(0.2, durations[0] - fade_sec)
        for i in range(1, n):
            trans = XFADE_TRANSITIONS[(i - 1) % len(XFADE_TRANSITIONS)]
            out_lbl = "vout" if i == n - 1 else f"vx{i}"
            filters.append(
                f"[{prev}][{i}:v]xfade=transition={trans}:duration={fade_sec:.2f}:offset={offset:.3f}[{out_lbl}]"
            )
            prev = out_lbl
            if i < n - 1:
                offset += max(0.2, durations[i] - fade_sec)

    if sub_esc:
        filters.append(f"[{prev}]ass='{sub_esc}'[vsub]")
        prev = "vsub"

    cmd.extend(
        [
            "-filter_complex", ";".join(filters),
            "-map", f"[{prev}]",
            "-map", f"{n}:a",
            "-c:v", "libx264", "-preset", "fast", "-crf", "24",
            "-maxrate", f"{max_video_kbps}k", "-bufsize", f"{buf_kbps}k", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", f"{audio_kbps}k",
            "-movflags", "+faststart", "-y", out_mp4,
        ]
    )
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg xfade stitch failed: {proc.stderr[-600:]}")
    return out_mp4
