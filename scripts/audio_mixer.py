"""Broadcast audio mastering: FFmpeg loudnorm + theme-matched -18dB BGM mixing."""

import os
import subprocess
import wave

import numpy as np


def generate_theme_bgm(theme_name: str, duration: float, out_wav: str) -> str:
    """Load assets/bgm/<theme>.wav if present, or synthesize a warm ambient loop."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    asset_wav = os.path.join(repo_root, "assets", "bgm", f"{theme_name}.wav")
    if os.path.isfile(asset_wav):
        return asset_wav

    sr = 44100
    n = max(1, int(round(duration * sr)))
    t = np.linspace(0.0, duration, n, endpoint=False)

    # Theme-matched chord roots
    chords = {
        "govt_scheme": (130.81, 196.00, 261.63),
        "agri_fresh": (146.83, 220.00, 293.66),
        "business_pro": (164.81, 246.94, 329.63),
        "breaking_news": (110.00, 164.81, 220.00),
    }
    f1, f2, f3 = chords.get(theme_name, chords["business_pro"])
    samples = (
        0.45 * np.sin(2.0 * np.pi * f1 * t)
        + 0.30 * np.sin(2.0 * np.pi * f2 * t)
        + 0.25 * np.sin(2.0 * np.pi * f3 * t)
    )
    # Gentle rhythmic pulse
    samples *= 0.85 + 0.15 * np.sin(2.0 * np.pi * 0.5 * t)

    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(out_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return out_wav


def master_broadcast_audio(
    narration_wav: str,
    theme_name: str,
    total_duration: float,
    out_wav: str,
    bgm_enabled: bool = True,
) -> str:
    """Apply FFmpeg loudnorm to narration and mix theme-matched BGM at -18dB with afade."""
    print("[legacy-hit] scripts/audio_mixer.py:master_broadcast_audio invoked", flush=True)
    if not bgm_enabled:
        proc = subprocess.run(
            [
                "ffmpeg", "-i", narration_wav,
                "-af", "loudnorm",
                "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", "-y", out_wav,
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"master_broadcast_audio (no-bgm) FFmpeg failed: {proc.stderr[-500:]}")
        return out_wav

    bgm_wav = generate_theme_bgm(theme_name, total_duration, f"{out_wav}.bgm.wav")
    fade_out_start = max(0.0, total_duration - 1.5)
    filter_complex = (
        f"[0:a]aresample=44100,loudnorm[voice];"
        f"[1:a]aresample=44100,volume=-18dB,"
        f"afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_start:.2f}:d=1.5[bgm];"
        f"[voice][bgm]amix=inputs=2:duration=first:normalize=0[outa]"
    )
    proc = subprocess.run(
        [
            "ffmpeg",
            "-i", narration_wav,
            "-stream_loop", "-1", "-i", bgm_wav,
            "-filter_complex", filter_complex,
            "-map", "[outa]",
            "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", "-y", out_wav,
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"master_broadcast_audio FFmpeg failed: {proc.stderr[-500:]}")
    return out_wav


def fit_visual_duration_to_audio(
    visual_path: str,
    target_duration: float,
    out_mp4: str,
    width: int = 1920,
    height: int = 1080,
) -> str:
    """Adjust a reused scene's visual (image or video) hold/loop/trim duration to match new TTS audio."""
    dur = max(1.0, float(target_duration))
    ext = os.path.splitext(visual_path)[1].lower()
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},fps=30,format=yuv420p"
    )
    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", visual_path,
            "-t", f"{dur:.3f}", "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-an", out_mp4,
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", visual_path,
            "-t", f"{dur:.3f}", "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-an", out_mp4,
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"fit_visual_duration_to_audio FFmpeg failed: {proc.stderr[-400:]}")
    return out_mp4
