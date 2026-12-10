"""Two-pass EBU R128 broadcast loudness mastering via FFmpeg loudnorm."""

from __future__ import annotations

import json
import os
import re
import subprocess


def _parse_loudnorm_json(stderr_text: str) -> dict | None:
    """Extract the loudnorm JSON measurement block from FFmpeg stderr."""
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_text or "", flags=re.DOTALL)
    if not matches:
        return None
    try:
        return json.loads(matches[-1])
    except Exception:
        return None


def master_audio_ebu_r128(
    input_audio_path: str,
    output_audio_path: str,
    target_i: float = -14.0,
    target_tp: float = -1.5,
    target_lra: float = 11.0,
) -> str:
    """Apply two-pass linear EBU R128 loudnorm at 48 kHz with near-silent fallback guard."""
    if not input_audio_path or not os.path.isfile(input_audio_path) or os.path.getsize(input_audio_path) <= 0:
        raise FileNotFoundError(f"Missing or empty input audio for EBU R128 mastering: {input_audio_path}")

    os.makedirs(os.path.dirname(os.path.abspath(output_audio_path)), exist_ok=True)
    is_wav = output_audio_path.lower().endswith(".wav")
    codec_args = ["-c:a", "pcm_s16le"] if is_wav else ["-c:a", "aac", "-b:a", "192k"]

    # Pass 1: Measure integrated loudness, true peak, LRA, threshold, and offset
    pass1_filter = f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json"
    p1 = subprocess.run(
        ["ffmpeg", "-y", "-i", input_audio_path, "-af", pass1_filter, "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    stats = _parse_loudnorm_json(p1.stderr) if p1.returncode == 0 else None

    use_two_pass = False
    if isinstance(stats, dict):
        try:
            in_i = float(stats["input_i"])
            if in_i > -65.0:
                use_two_pass = True
        except Exception:
            use_two_pass = False

    if use_two_pass and stats is not None:
        pass2_filter = (
            f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:linear=true:"
            f"measured_I={stats['input_i']}:measured_TP={stats['input_tp']}:"
            f"measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}:"
            f"offset={stats['target_offset']}"
        )
        print(
            f"[AudioMaster] Two-pass EBU R128: input_I={stats['input_i']} LUFS -> target={target_i} LUFS @ 48kHz",
            flush=True,
        )
    else:
        pass2_filter = f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
        print(
            f"[AudioMaster] Single-pass EBU R128 fallback (near-silent or unmeasured) -> target={target_i} LUFS @ 48kHz",
            flush=True,
        )

    p2 = subprocess.run(
        [
            "ffmpeg", "-y", "-i", input_audio_path,
            "-af", pass2_filter,
            "-ar", "48000",
            *codec_args,
            output_audio_path,
        ],
        capture_output=True,
        text=True,
    )
    if p2.returncode != 0 or not os.path.isfile(output_audio_path) or os.path.getsize(output_audio_path) <= 0:
        raise RuntimeError(f"FFmpeg EBU R128 Pass 2 failed (rc={p2.returncode}): {(p2.stderr or '')[-500:]}")
    return output_audio_path
