"""Audio mastering + procedural pop/whoosh micro-SFX mixing for 2D animation mode."""

import os
import subprocess
import sys
import wave

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from audio_mixer import master_broadcast_audio
from make_sfx import ensure_sfx_assets


def generate_pop_sfx(output_path: str, duration: float = 0.14, sample_rate: int = 44100) -> str:
    """Synthesize a crisp UI pop.wav for 2D flowchart node reveals."""
    n = int(round(duration * sample_rate))
    t = np.linspace(0.0, duration, n, endpoint=False)
    freq = 320.0 + 420.0 * np.exp(-t * 35.0)
    phase = 2.0 * np.pi * np.cumsum(freq) / sample_rate
    samples = 0.70 * np.sin(phase) * np.exp(-t * 28.0) * np.minimum(1.0, t / 0.004)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(output_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return output_path


def generate_ding_sfx(output_path: str, duration: float = 0.28, sample_rate: int = 44100) -> str:
    """Synthesize a crisp UI ding.wav for 2d_data_chart completion."""
    n = int(round(duration * sample_rate))
    t = np.linspace(0.0, duration, n, endpoint=False)
    samples = (
        0.55 * np.sin(2.0 * np.pi * 880.0 * t)
        + 0.25 * np.sin(2.0 * np.pi * 1320.0 * t)
    ) * np.exp(-t * 14.0) * np.minimum(1.0, t / 0.005)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(output_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return output_path


ASSETS_AUDIO_DIR = os.path.join(REPO_ROOT, "assets", "audio")


def _ensure_lavfi_bgm(out_path: str, duration: float = 12.0) -> str:
    """Synthesize a subtle ambient corporate/documentary pad WAV via ffmpeg lavfi if absent."""
    if os.path.isfile(out_path) and os.path.getsize(out_path) > 1024:
        return out_path
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"sine=frequency=110:duration={duration:.1f}:sample_rate=44100",
            "-f", "lavfi",
            "-i", f"sine=frequency=164.81:duration={duration:.1f}:sample_rate=44100",
            "-f", "lavfi",
            "-i", f"sine=frequency=220:duration={duration:.1f}:sample_rate=44100",
            "-filter_complex",
            "[0:a][1:a][2:a]amix=inputs=3:normalize=1,lowpass=f=420,afade=t=in:st=0:d=1.0,afade=t=out:st=10.5:d=1.5[out]",
            "-map", "[out]", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", out_path,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return out_path


def build_beat_sfx_events(
    planned_shots: list[dict],
    pacing_preset: str = "standard",
) -> list[dict]:
    """Build timed micro-SFX schedule [{time_sec, sfx_name, gain_db}] from scene.beats & hero_stat reveals."""
    events: list[dict] = []
    for idx, shot in enumerate(planned_shots):
        start_s = float(shot.get("start_sec") or 0.0)
        end_s = float(shot.get("end_sec") or start_s + 3.0)
        if str(shot.get("highlight_stat") or shot.get("stat") or "").strip():
            events.append({"time_sec": round(start_s + 0.30, 3), "sfx_name": "pop.wav", "gain_db": -15.0})
        if pacing_preset == "zack_explainer":
            if idx == 0:
                events.append({"time_sec": round(start_s, 3), "sfx_name": "riser.wav", "gain_db": -12.0})
            for beat in (shot.get("beats") or []):
                t_b = start_s + float(beat.get("start") or 0.0)
                act = str(beat.get("action") or "callout_pop")
                if act in ("xray_peel", "3d_clip_cutaway"):
                    events.append({"time_sec": round(t_b, 3), "sfx_name": "scan_hum.wav", "gain_db": -14.0})
                elif act in ("loupe_target", "callout_pop", "punch_zoom"):
                    events.append({"time_sec": round(t_b, 3), "sfx_name": "click.wav", "gain_db": -13.0})
        if idx < len(planned_shots) - 1:
            cut_offset = 0.15 if pacing_preset == "zack_explainer" else 0.35
            events.append({"time_sec": round(max(0.0, end_s - cut_offset), 3), "sfx_name": "whoosh.wav", "gain_db": -15.0})
    return events


def mix_2d_audio_with_micro_sfx(
    narration_wav: str,
    planned_shots: list[dict],
    theme_name: str,
    total_duration: float,
    work_dir: str,
    out_wav: str,
    bgm_enabled: bool = True,
    pacing_preset: str = "standard",
    enable_sfx: bool = True,
) -> str:
    """Mix pop/ding/riser/scan_hum/click/whoosh micro-SFX, loudnorm voice, and -22 dB ducked BGM."""
    whoosh_path, _ = ensure_sfx_assets(work_dir)
    pop_path = os.path.join(work_dir, "pop.wav")
    ding_path = os.path.join(work_dir, "ding.wav")
    generate_pop_sfx(pop_path)
    generate_ding_sfx(ding_path)

    sfx_lookup = {
        "whoosh.wav": whoosh_path,
        "pop.wav": pop_path,
        "ding.wav": ding_path,
        "riser.wav": os.path.join(ASSETS_AUDIO_DIR, "riser.wav"),
        "scan_hum.wav": os.path.join(ASSETS_AUDIO_DIR, "scan_hum.wav"),
        "click.wav": os.path.join(ASSETS_AUDIO_DIR, "click.wav"),
    }

    sfx_events: list[tuple[str, float, float]] = []
    if enable_sfx:
        for ev in build_beat_sfx_events(planned_shots, pacing_preset=pacing_preset):
            p = sfx_lookup.get(ev["sfx_name"], "")
            if p and os.path.isfile(p):
                vol = 10 ** (float(ev["gain_db"]) / 20.0)
                sfx_events.append((p, float(ev["time_sec"]), vol))

        for idx, shot in enumerate(planned_shots):
            start_s = float(shot.get("start_sec") or 0.0)
            end_s = float(shot.get("end_sec") or start_s + 3.0)
            dur = max(0.5, end_s - start_s)

            if shot.get("shot_type") == "2d_process_flowchart":
                steps = shot.get("steps") or []
                n_steps = min(5, max(1, len(steps)))
                for s_idx in range(n_steps):
                    t_pop = start_s + 0.35 + (s_idx / max(1, n_steps)) * min(3.2, dur * 0.7)
                    sfx_events.append((pop_path, t_pop, 0.16))
            elif shot.get("shot_type") == "2d_data_chart":
                t_ding = start_s + min(2.2, dur * 0.55)
                sfx_events.append((ding_path, t_ding, 0.18))

    src_for_master = narration_wav
    if sfx_events:
        sfx_mixed = os.path.join(work_dir, "narration_plus_2d_sfx.wav")
        cmd: list[str] = ["ffmpeg", "-i", narration_wav]
        filters: list[str] = ["[0:a]aresample=44100[voice]"]
        mix_inputs: list[str] = ["[voice]"]

        # Cap to 24 SFX inputs to keep filtergraph fast
        for idx, (path, t_sec, vol) in enumerate(sfx_events[:24], start=1):
            cmd.extend(["-i", path])
            delay_ms = max(0, int(round(t_sec * 1000.0)))
            filters.append(f"[{idx}:a]aresample=44100,adelay={delay_ms}|{delay_ms},volume={vol:.2f}[s{idx}]")
            mix_inputs.append(f"[s{idx}]")

        filters.append(
            f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=0:normalize=0[outa]"
        )
        cmd.extend(
            [
                "-filter_complex", ";".join(filters),
                "-map", "[outa]",
                "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", "-y", sfx_mixed,
            ]
        )
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            src_for_master = sfx_mixed
        except subprocess.CalledProcessError as exc:
            print(f"SFX amix warning (rc={exc.returncode}): {(exc.stderr or '')[-300:]}")
            src_for_master = narration_wav

    if bgm_enabled:
        bgm_src = os.path.join(ASSETS_AUDIO_DIR, "bgm_curiosity.wav")
        if not (os.path.isfile(bgm_src) and os.path.getsize(bgm_src) > 1024):
            bgm_src = _ensure_lavfi_bgm(os.path.join(work_dir, "ambient_bgm.wav"))
        if os.path.isfile(bgm_src) and os.path.getsize(bgm_src) > 0:
            mix_dur = max(1.5, float(total_duration or 0.0))
            fade_out_st = max(0.0, mix_dur - 1.0)
            try:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        src_for_master,
                        "-stream_loop",
                        "-1",
                        "-i",
                        bgm_src,
                        "-t",
                        f"{mix_dur:.3f}",
                        "-filter_complex",
                        "[0:a]aformat=sample_rates=44100:channel_layouts=stereo,loudnorm=I=-14:TP=-1.5:LRA=11,asplit=2[vo_sc][vo_mix];"
                        f"[1:a]aformat=sample_rates=44100:channel_layouts=stereo,volume=-22dB,afade=t=in:st=0:d=0.5,afade=t=out:st={fade_out_st:.3f}:d=1.0[bgm];"
                        "[bgm][vo_sc]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=180[ducked];"
                        "[vo_mix][ducked]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[out]",
                        "-map",
                        "[out]",
                        "-ar",
                        "44100",
                        "-ac",
                        "2",
                        out_wav,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                return out_wav
            except subprocess.CalledProcessError as exc:
                print(f"BGM ducking failed (rc={exc.returncode}): {(exc.stderr or '')[-400:]}")
        # Fallback cleanly to loudnorm-normalized voiceover
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    src_for_master,
                    "-af",
                    "loudnorm=I=-14:TP=-1.5:LRA=11",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    out_wav,
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            return out_wav
        except subprocess.CalledProcessError as exc:
            print(f"Voiceover loudnorm fallback warning (rc={exc.returncode}): {(exc.stderr or '')[-300:]}")

    return master_broadcast_audio(
        src_for_master, theme_name, total_duration, out_wav, bgm_enabled=bgm_enabled
    )
