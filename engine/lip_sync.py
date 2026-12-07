"""Lightweight FFmpeg PCM RMS audio-envelope lip-sync extractor."""

import math
import struct
import subprocess


def extract_mouth_cues(audio_path: str, fps: int = 15) -> list[int]:
    """Extract quantized mouth states (0=closed, 1=mid, 2=open) at `fps` via FFmpeg PCM pipe."""
    sample_rate = 16000
    samples_per_frame = max(1, int(round(sample_rate / float(fps))))

    try:
        raw_pcm = subprocess.check_output(
            [
                "ffmpeg",
                "-i",
                audio_path,
                "-f",
                "s16le",
                "-acodec",
                "pcm_s16le",
                "-ac",
                "1",
                "-ar",
                str(sample_rate),
                "-",
            ],
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return [0]

    total_samples = len(raw_pcm) // 2
    if total_samples == 0:
        return [0]

    rms_values: list[float] = []
    for start in range(0, total_samples, samples_per_frame):
        end = min(total_samples, start + samples_per_frame)
        count = end - start
        if count <= 0:
            continue
        chunk = struct.unpack_from(f"<{count}h", raw_pcm, start * 2)
        mean_sq = sum(s * s for s in chunk) / float(count)
        rms_values.append(math.sqrt(mean_sq) / 32768.0)

    if not rms_values:
        return [0]

    peak = max(rms_values)
    if peak <= 1e-4:
        return [0] * len(rms_values)

    # Quantize normalized energy into 0 (silence), 1 (mid), 2 (open)
    raw_cues: list[int] = []
    for val in rms_values:
        norm = val / peak
        if norm < 0.14:
            raw_cues.append(0)
        elif norm < 0.44:
            raw_cues.append(1)
        else:
            raw_cues.append(2)

    # Minimal smoothing to avoid single-frame flicker while keeping pauses closed
    smoothed = list(raw_cues)
    for i in range(1, len(raw_cues) - 1):
        if raw_cues[i - 1] == raw_cues[i + 1] and raw_cues[i] != raw_cues[i - 1]:
            smoothed[i] = raw_cues[i - 1]

    return smoothed
