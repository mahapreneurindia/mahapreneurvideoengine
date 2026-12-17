"""Magic AI Clipper 2.0: multimodal hotspot detection, 1.5s hysteresis face crop, branded karaoke & EBU R128 mastering."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
import wave
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine.audio_master import master_audio_ebu_r128
from engine.brand_kit import resolve_brand_kit
from engine.word_aligner import _get_whisper_model, export_words_to_srt


def _probe_video_info(video_path: str) -> tuple[float, int, int]:
    """Return (duration_sec, width, height) via ffprobe."""
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height:format=duration",
            "-of", "json", video_path,
        ],
        text=True,
    )
    info = json.loads(out)
    fmt = info.get("format") or {}
    streams = info.get("streams") or [{}]
    st = streams[0] if streams else {}
    return float(fmt.get("duration") or 0.0), int(st.get("width") or 1920), int(st.get("height") or 1080)


def download_source_video(source_url: str, out_mp4: str) -> str:
    """Download YouTube or direct MP4 source at <=1080p into out_mp4."""
    url = (source_url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Invalid source_url for clipper: {url!r}")
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)

    is_direct_mp4 = url.lower().split("?")[0].endswith(".mp4")
    if is_direct_mp4:
        with requests.get(url, stream=True, timeout=60) as resp:
            resp.raise_for_status()
            with open(out_mp4, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
        if os.path.isfile(out_mp4) and os.path.getsize(out_mp4) > 1024:
            return out_mp4

    subprocess.run(
        [
            "yt-dlp",
            "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]",
            "--merge-output-format", "mp4",
            "--no-playlist",
            "-o", out_mp4,
            url,
        ],
        check=True,
    )
    return out_mp4


def compute_rms_energy_bins(wav_path: str, bin_sec: float = 0.5) -> list[float]:
    """Compute normalized RMS audio energy per 0.5s window from 16kHz mono PCM WAV."""
    with wave.open(wav_path, "rb") as wf:
        rate = wf.getframerate() or 16000
        raw = wf.readframes(wf.getnframes())
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return []
    step = max(1, int(round(rate * bin_sec)))
    rms = [
        float(np.sqrt(np.mean(samples[i : i + step] ** 2)))
        for i in range(0, samples.size, step)
    ]
    peak = max(rms) if rms else 1.0
    return [r / peak for r in rms] if peak > 1e-6 else rms


def detect_viral_hotspots(
    wav_path: str,
    language: str = "mr",
    max_clips: int = 3,
    min_duration_sec: float = 25.0,
    max_duration_sec: float = 55.0,
) -> list[dict[str, Any]]:
    """Combine faster-whisper sentence/word timestamps with RMS energy peaks to pick top viral clips."""
    lang_short = (language or "mr").split("-")[0].strip().lower() or "mr"
    model = _get_whisper_model()
    segments_iter, _ = model.transcribe(wav_path, language=lang_short, word_timestamps=True)
    segments = list(segments_iter)
    rms_bins = compute_rms_energy_bins(wav_path, bin_sec=0.5)

    if not segments:
        return []

    # Build sentence-snapped candidate windows [min_duration_sec .. max_duration_sec]
    candidates: list[dict[str, Any]] = []
    n_seg = len(segments)
    for i in range(n_seg):
        st = float(segments[i].start)
        words_acc: list[dict[str, Any]] = []
        texts_acc: list[str] = []
        for j in range(i, n_seg):
            seg = segments[j]
            en = float(seg.end)
            texts_acc.append(str(seg.text or "").strip())
            for w in (getattr(seg, "words", None) or []):
                words_acc.append(
                    {
                        "word": str(w.word or "").strip(),
                        "start_ms": max(0, int(round(float(w.start) * 1000.0))),
                        "end_ms": max(40, int(round(float(w.end) * 1000.0))),
                    }
                )
            dur = en - st
            if dur < min_duration_sec:
                continue
            if dur > max_duration_sec and j > i:
                break

            b0 = max(0, int(st / 0.5))
            b1 = min(len(rms_bins), max(b0 + 1, int(en / 0.5)))
            seg_rms = rms_bins[b0:b1]
            avg_e = float(np.mean(seg_rms)) if seg_rms else 0.4
            peak_e = float(np.max(seg_rms)) if seg_rms else 0.5
            hook_txt = texts_acc[0] if texts_acc else ""
            hook_bonus = 12.0 if ("?" in hook_txt or "!" in hook_txt or len(hook_txt) >= 12) else 4.0
            score = round(min(99.0, 45.0 + avg_e * 25.0 + peak_e * 18.0 + hook_bonus), 1)
            full_txt = " ".join(t for t in texts_acc if t).strip()
            candidates.append(
                {
                    "start_sec": round(st, 3),
                    "end_sec": round(en, 3),
                    "duration_sec": round(dur, 2),
                    "virality_score": score,
                    "title": (hook_txt[:64] or "Viral Highlight").strip(),
                    "hook_quote": hook_txt[:140].strip(),
                    "transcript": full_txt,
                    "words": [
                        {
                            "word": w["word"],
                            "start_ms": max(0, w["start_ms"] - int(round(st * 1000.0))),
                            "end_ms": max(40, w["end_ms"] - int(round(st * 1000.0))),
                        }
                        for w in words_acc
                        if w["word"]
                    ],
                }
            )
            if dur >= min_duration_sec + 10.0:
                break

    # Non-overlapping top-K selection
    candidates.sort(key=lambda c: c["virality_score"], reverse=True)
    selected: list[dict[str, Any]] = []
    for cand in candidates:
        overlaps = any(
            not (cand["end_sec"] <= s["start_sec"] + 1.0 or cand["start_sec"] >= s["end_sec"] - 1.0)
            for s in selected
        )
        if not overlaps:
            selected.append(cand)
            if len(selected) >= max(1, int(max_clips)):
                break

    selected.sort(key=lambda c: c["start_sec"])
    return selected


def compute_face_crop_center(
    video_path: str,
    start_sec: float,
    end_sec: float,
    sample_sec: float = 0.5,
    hysteresis_hold_sec: float = 1.5,
) -> float:
    """Detect active speaker face center (0.0..1.0) with >=1.5s cut hysteresis for stable 9:16 crop."""
    try:
        import cv2
    except ImportError:
        return 0.5

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return 0.5

    cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
    face_cascade = cv2.CascadeClassifier(cascade_path)
    raw_centers: list[float] = []
    try:
        t = float(start_sec)
        while t < float(end_sec):
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            h, w = frame.shape[:2]
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(40, 40))
            if len(faces) > 0:
                fx, _fy, fw, _fh = max(faces, key=lambda b: b[2] * b[3])
                raw_centers.append(min(0.85, max(0.15, (fx + fw * 0.5) / max(1.0, float(w)))))
            t += sample_sec
    finally:
        cap.release()

    if not raw_centers:
        return 0.5

    # Apply >=1.5s (3-sample) cut hysteresis so brief glitches never snap the crop center
    min_samples = max(1, int(round(hysteresis_hold_sec / sample_sec)))
    active = raw_centers[0]
    pending_count = 0
    stable_vals: list[float] = []
    for c in raw_centers:
        if abs(c - active) > 0.12:
            pending_count += 1
            if pending_count >= min_samples:
                active = c
                pending_count = 0
        else:
            pending_count = 0
            active = active * 0.7 + c * 0.3
        stable_vals.append(active)
    return float(np.median(stable_vals))


def _hex_to_ass_bgr(hex_color: str, fallback: str = "&H000BF5F5") -> str:
    """Convert #RRGGBB to ASS &H00BBGGRR color tag."""
    s = (hex_color or "").strip().lstrip("#")
    if len(s) == 6:
        r, g, b = s[0:2], s[2:4], s[4:6]
        return f"&H00{b}{g}{r}".upper()
    return fallback


def _write_karaoke_ass(
    words: list[dict[str, Any]],
    out_ass_path: str,
    accent_hex: str = "#F59E0B",
) -> str:
    """Write 1080x1920 ASS subtitle file with >=320px bottom Shorts safe-zone margin & \\kf karaoke."""
    accent_ass = _hex_to_ass_bgr(accent_hex)
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Karaoke,Noto Sans Devanagari,54,{accent_ass},&H00FFFFFF,&H00000000,&HB0000000,"
        "-1,0,0,0,100,100,0,0,3,3,0,2,64,132,340,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    def _ass_ts(ms: int) -> str:
        c = max(0, int(ms))
        h, rem = divmod(c, 3_600_000)
        m, rem = divmod(rem, 60_000)
        s, rem_ms = divmod(rem, 1000)
        return f"{h}:{m:02d}:{s:02d}.{rem_ms // 10:02d}"

    lines = [header]
    for i in range(0, len(words), 5):
        chunk = words[i : i + 5]
        if not chunk:
            continue
        st_ms = chunk[0]["start_ms"]
        en_ms = chunk[-1]["end_ms"]
        k_parts = []
        for w in chunk:
            cs = max(5, (w["end_ms"] - w["start_ms"]) // 10)
            txt = str(w["word"]).replace("{", "").replace("}", "")
            k_parts.append(f"{{\\kf{cs}}}{txt}")
        lines.append(f"Dialogue: 0,{_ass_ts(st_ms)},{_ass_ts(en_ms)},Karaoke,,0,0,0,,{' '.join(k_parts)}\n")

    with open(out_ass_path, "w", encoding="utf-8") as af:
        af.writelines(lines)
    return out_ass_path


def _build_watermark_png(brand_kit: dict[str, Any], out_png: str) -> str:
    """Create a subtle top-right Brand Name/Logo watermark PNG for 1080x1920 clips."""
    brand_name = str(brand_kit.get("brand_name") or "").strip()
    logo_path = str(brand_kit.get("logo_path") or "").strip()
    accent = str(brand_kit.get("accent_hex") or "#F59E0B")
    img = Image.new("RGBA", (360, 64), (15, 23, 42, 180))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, 359, 63], radius=32, fill=(15, 23, 42, 190), outline=accent, width=2)
    x_txt = 24
    if logo_path and os.path.isfile(logo_path):
        try:
            lg = Image.open(logo_path).convert("RGBA").resize((40, 40), Image.Resampling.LANCZOS)
            img.paste(lg, (14, 12), lg)
            x_txt = 64
        except Exception:
            pass
    font = ImageFont.load_default()
    for fp in (
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if os.path.isfile(fp):
            font = ImageFont.truetype(fp, 24)
            break
    if brand_name:
        draw.text((x_txt, 18), brand_name[:20], fill=(255, 255, 255, 240), font=font)
    img.save(out_png, "PNG")
    return out_png


def render_branded_vertical_clip(
    source_mp4: str,
    clip_meta: dict[str, Any],
    brand_kit: dict[str, Any],
    out_mp4: str,
    work_dir: str,
    idx: int,
) -> dict[str, Any]:
    """Crop 16:9->9:16 with face hysteresis, burn karaoke ASS + watermark, and master EBU R128."""
    st = float(clip_meta["start_sec"])
    en = float(clip_meta["end_sec"])
    dur = max(2.0, en - st)
    _vdur, src_w, src_h = _probe_video_info(source_mp4)

    center_x = compute_face_crop_center(source_mp4, st, en)
    crop_w = min(src_w, max(2, int(round(src_h * 9.0 / 16.0)) & ~1))
    crop_x = max(0, min(src_w - crop_w, int(round(center_x * src_w - crop_w / 2.0))))

    ass_path = os.path.join(work_dir, f"clip_{idx}.ass")
    _write_karaoke_ass(clip_meta.get("words") or [], ass_path, accent_hex=str(brand_kit.get("accent_hex") or "#F59E0B"))
    wm_png = os.path.join(work_dir, f"clip_{idx}_wm.png")
    _build_watermark_png(brand_kit, wm_png)

    raw_audio = os.path.join(work_dir, f"clip_{idx}_raw.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", source_mp4, "-vn", "-ar", "48000", "-ac", "2", raw_audio],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    mastered_audio = os.path.join(work_dir, f"clip_{idx}_ebu.wav")
    master_audio_ebu_r128(raw_audio, mastered_audio)

    ass_esc = ass_path.replace("\\", "/").replace(":", "\\:")
    vf = (
        f"[0:v]crop={crop_w}:{src_h}:{crop_x}:0,scale=1080:1920:flags=lanczos,fps=30,"
        f"subtitles='{ass_esc}'[vsub];"
        f"[vsub][1:v]overlay=W-w-132:136,format=yuv420p[vout]"
    )
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", source_mp4,
            "-i", wm_png,
            "-i", mastered_audio,
            "-filter_complex", vf,
            "-map", "[vout]", "-map", "2:a",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", "-shortest", out_mp4,
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    srt_path = os.path.splitext(out_mp4)[0] + ".srt"
    srt_content = export_words_to_srt(clip_meta.get("words") or [], srt_path, max_words_per_cue=6)
    return {
        "index": idx,
        "title": clip_meta["title"],
        "hook_quote": clip_meta["hook_quote"],
        "virality_score": clip_meta["virality_score"],
        "start_sec": clip_meta["start_sec"],
        "end_sec": clip_meta["end_sec"],
        "duration_sec": clip_meta["duration_sec"],
        "mp4_path": out_mp4,
        "srt_path": srt_path,
        "srt_content": srt_content,
    }


def run_clipper_job(payload: dict[str, Any], work_dir: str = "/tmp/video-job") -> dict[str, Any]:
    """Execute full Magic AI Clipper 2.0 pipeline, upload clips to Supabase, and POST webhook."""
    from upload_to_supabase import upload_single_file

    pdata = payload.get("client_payload") if isinstance(payload.get("client_payload"), dict) else payload
    job_id = str(pdata.get("job_id") or pdata.get("jobId") or payload.get("job_id") or "clipjob").strip()
    job_token = str(os.environ.get("JOB_TOKEN") or pdata.get("job_token") or payload.get("job_token") or "").strip()
    if job_token and not os.environ.get("JOB_TOKEN"):
        os.environ["JOB_TOKEN"] = job_token
    tenant_id = str(pdata.get("tenant_id") or pdata.get("tenantId") or payload.get("tenant_id") or "default").strip()
    source_url = str(pdata.get("source_url") or payload.get("source_url") or "").strip()
    max_clips = int(pdata.get("max_clips") or 3)
    min_dur = float(pdata.get("min_duration_sec") or 25.0)
    max_dur = float(pdata.get("max_duration_sec") or 55.0)
    language = str(pdata.get("language") or "mr-IN").strip()
    webhook_url = str(pdata.get("webhook_url") or payload.get("webhook_url") or "").strip()

    os.makedirs(work_dir, exist_ok=True)
    brand_kit = resolve_brand_kit(pdata, {})
    source_mp4 = os.path.join(work_dir, "clipper_source.mp4")
    download_source_video(source_url, source_mp4)

    wav_16k = os.path.join(work_dir, "clipper_16k.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-i", source_mp4, "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav_16k],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    hotspots = detect_viral_hotspots(wav_16k, language=language, max_clips=max_clips, min_duration_sec=min_dur, max_duration_sec=max_dur)
    if not hotspots:
        vdur, _, _ = _probe_video_info(source_mp4)
        hotspots = [{
            "start_sec": 0.0, "end_sec": min(vdur, max_dur), "duration_sec": min(vdur, max_dur),
            "virality_score": 70.0, "title": "Highlight", "hook_quote": "", "transcript": "", "words": [],
        }]

    sb_url = (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
    sb_key = (os.environ.get("SUPABASE_SERVICE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    bucket = (os.environ.get("SUPABASE_STORAGE_BUCKET") or "media").strip() or "media"
    run_tok = (os.environ.get("GITHUB_RUN_ID") or uuid.uuid4().hex[:8]).strip()
    safe_t = re.sub(r"[^a-zA-Z0-9_-]", "_", tenant_id or "default")

    can_upload = bool((os.environ.get("NEXTJS_APP_URL") or "").strip()) or bool(sb_url and sb_key)
    uploaded_clips: list[dict[str, Any]] = []
    for idx, hs in enumerate(hotspots):
        out_mp4 = os.path.join(work_dir, f"clip_{idx}.mp4")
        rendered = render_branded_vertical_clip(source_mp4, hs, brand_kit, out_mp4, work_dir, idx)
        mp4_key = f"videos/{safe_t}/{job_id}/clip_{idx}_{run_tok}_9x16_clipper.mp4"
        srt_key = f"videos/{safe_t}/{job_id}/clip_{idx}_{run_tok}_9x16_clipper.srt"
        video_url = upload_single_file(out_mp4, job_id, sb_url, sb_key, bucket=bucket, object_key=mp4_key, tenant_id=tenant_id) if can_upload else ""
        srt_url = upload_single_file(rendered["srt_path"], job_id, sb_url, sb_key, bucket=bucket, content_type="text/plain; charset=utf-8", object_key=srt_key, tenant_id=tenant_id) if (can_upload and rendered["srt_content"]) else ""
        uploaded_clips.append({
            "index": idx,
            "title": rendered["title"],
            "hook_quote": rendered["hook_quote"],
            "virality_score": rendered["virality_score"],
            "start_sec": rendered["start_sec"],
            "end_sec": rendered["end_sec"],
            "duration_sec": rendered["duration_sec"],
            "video_url": video_url,
            "srt_url": srt_url,
            "srt_content": rendered["srt_content"],
        })

    result = {
        "job_id": job_id, "jobId": job_id, "job_token": job_token,
        "tenant_id": tenant_id, "tenantId": tenant_id,
        "mode": "clipper", "status": "completed",
        "video_url": uploaded_clips[0]["video_url"] if uploaded_clips else "",
        "clips": uploaded_clips,
    }
    with open(os.path.join(work_dir, "upload_result.json"), "w", encoding="utf-8") as rf:
        json.dump(result, rf, ensure_ascii=False)

    in_gha = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    nextjs_base = (os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
    is_canonical_webhook = (
        webhook_url.rstrip("/").endswith("/api/video/webhook")
        or (bool(nextjs_base) and webhook_url.startswith(nextjs_base))
    )
    if webhook_url and not (in_gha and is_canonical_webhook):
        sec = (os.environ.get("VIDEO_WEBHOOK_SECRET") or os.environ.get("WEBHOOK_SECRET") or "").strip()
        hdrs = {"Content-Type": "application/json"}
        if sec:
            hdrs["x-webhook-secret"] = sec
            hdrs["Authorization"] = f"Bearer {sec}"
        if job_token:
            hdrs["x-job-token"] = job_token
        requests.post(webhook_url, json=result, headers=hdrs, timeout=30)

    return result
