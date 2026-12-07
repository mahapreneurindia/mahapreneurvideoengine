"""Deterministic FFmpeg documentary chapter stitcher with uniform normalization & loudnorm."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


def _is_valid_https_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    return parsed.scheme.lower() == "https" and bool(parsed.netloc)


def parse_and_sort_chapters(
    payload: dict[str, Any] | None = None,
    chapter_manifest_json: str | None = None,
) -> list[dict[str, Any]]:
    """Validate and sort >= 2 ordered chapter video URLs (ascending index/order, else input order)."""
    raw_items: Any = None
    if chapter_manifest_json and chapter_manifest_json.strip():
        raw_items = json.loads(chapter_manifest_json)

    if raw_items is None and isinstance(payload, dict):
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        for src in (payload, data):
            for key in ("chapter_manifest", "chapter_urls", "chapters"):
                val = src.get(key)
                if isinstance(val, list) and val:
                    raw_items = val
                    break
            if raw_items is not None:
                break

    if not isinstance(raw_items, list):
        raise ValueError("chapter_stitch requires a list of at least 2 chapter URLs/objects.")

    normalized: list[dict[str, Any]] = []
    for pos, item in enumerate(raw_items):
        if isinstance(item, str):
            url = item.strip()
            order_key = (1, pos)
            cover_url = ""
            title = f"Chapter {pos + 1}"
        elif isinstance(item, dict):
            url = str(
                item.get("video_url") or item.get("videoUrl") or item.get("url") or ""
            ).strip()
            raw_ord = item.get("index") if item.get("index") is not None else item.get("order")
            if raw_ord is not None:
                try:
                    order_key = (0, int(raw_ord), pos)  # type: ignore[assignment]
                except (TypeError, ValueError):
                    order_key = (1, pos)
            else:
                order_key = (1, pos)
            cover_url = str(item.get("cover_url") or item.get("thumbnail_url") or "").strip()
            title = str(item.get("title") or f"Chapter {pos + 1}").strip()
        else:
            continue

        if _is_valid_https_url(url):
            normalized.append(
                {
                    "url": url,
                    "order_key": order_key,
                    "cover_url": cover_url if _is_valid_https_url(cover_url) else "",
                    "title": title,
                }
            )

    if len(normalized) < 2:
        raise ValueError(
            f"chapter_stitch requires at least 2 valid https:// chapter URLs (got {len(normalized)})."
        )

    normalized.sort(key=lambda c: c["order_key"])
    for idx, ch in enumerate(normalized):
        ch["resolved_index"] = idx
    return normalized


def _probe_has_audio(mp4_path: str) -> bool:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type", "-of", "csv=p=0", mp4_path,
            ],
            text=True,
            timeout=15,
        ).strip()
        return bool(out)
    except Exception:
        return True


def _probe_duration(mp4_path: str) -> float:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", mp4_path,
            ],
            text=True,
            timeout=15,
        ).strip()
        return max(0.0, float(out))
    except Exception:
        return 0.0


def build_normalize_cmd(
    in_mp4: str,
    out_mp4: str,
    width: int = 1920,
    height: int = 1080,
    has_audio: bool = True,
) -> list[str]:
    """Build FFmpeg command normalizing video (W x H, 30fps, yuv420p) and audio (48kHz stereo)."""
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#090D16,"
        f"fps=30,format=yuv420p"
    )
    cmd = ["ffmpeg", "-y", "-i", in_mp4]
    if not has_audio:
        cmd.extend(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"])
    cmd.extend(["-vf", vf, "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p"])
    if has_audio:
        cmd.extend(["-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.extend(["-shortest", "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "192k"])
    cmd.append(out_mp4)
    return cmd


def build_concat_loudnorm_cmd(
    norm_mp4s: list[str],
    out_mp4: str,
    concat_list_path: str,
    crossfade_sec: float = 0.0,
    durations: list[float] | None = None,
) -> list[str]:
    """Build FFmpeg concat + unified loudnorm H.264/AAC +faststart command."""
    if len(norm_mp4s) < 2:
        raise ValueError("Need at least 2 normalized chapter MP4s to concatenate.")

    if crossfade_sec <= 0.0 or not durations or len(durations) != len(norm_mp4s):
        return [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", concat_list_path,
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:v", "libx264", "-crf", "21", "-preset", "medium",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            out_mp4,
        ]

    cmd: list[str] = ["ffmpeg", "-y"]
    for p in norm_mp4s:
        cmd.extend(["-i", p])

    v_filters: list[str] = []
    a_filters: list[str] = []
    prev_v = "0:v"
    prev_a = "0:a"
    offset = max(0.2, durations[0] - crossfade_sec)
    n = len(norm_mp4s)
    for i in range(1, n):
        v_out = "vout" if i == n - 1 else f"vx{i}"
        a_out = "araw" if i == n - 1 else f"ax{i}"
        v_filters.append(
            f"[{prev_v}][{i}:v]xfade=transition=fade:duration={crossfade_sec:.2f}:offset={offset:.3f}[{v_out}]"
        )
        a_filters.append(
            f"[{prev_a}][{i}:a]acrossfade=d={crossfade_sec:.2f}[{a_out}]"
        )
        prev_v = v_out
        prev_a = a_out
        if i < n - 1:
            offset += max(0.2, durations[i] - crossfade_sec)

    a_filters.append("[araw]loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
    cmd.extend(
        [
            "-filter_complex", ";".join(v_filters + a_filters),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-crf", "21", "-preset", "medium",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            out_mp4,
        ]
    )
    return cmd


def _download_file(url: str, out_path: str, min_bytes: int = 1024) -> str:
    resp = requests.get(url, timeout=120, stream=True)
    if resp.status_code != 200:
        raise RuntimeError(f"Failed to download {url} (HTTP {resp.status_code})")
    with open(out_path, "wb") as fh:
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                fh.write(chunk)
    size = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
    if size < min_bytes:
        raise RuntimeError(f"Downloaded file {url} is empty or corrupt ({size} bytes)")
    return out_path


def stitch_documentary_chapters(
    payload: dict[str, Any],
    output_mp4: str,
    job_id: str = "default",
    chapter_manifest_json: str | None = None,
    width: int = 1920,
    height: int = 1080,
    crossfade_sec: float = 0.0,
    work_root: str = "/tmp/video-job",
) -> dict[str, Any]:
    """Download ordered chapters, normalize streams, concat + loudnorm, and clean temp dir."""
    chapters = parse_and_sort_chapters(payload, chapter_manifest_json=chapter_manifest_json)
    safe_job = "".join(c for c in (job_id or "default") if c.isalnum() or c in "-_") or "default"
    stitch_dir = Path(work_root) / f"stitch_{safe_job}"
    stitch_dir.mkdir(parents=True, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(output_mp4)), exist_ok=True)

    cover_out = os.path.join(work_root, "stitched_cover.png")
    stitched_cover_path = ""

    try:
        norm_mp4s: list[str] = []
        durations: list[float] = []

        for idx, ch in enumerate(chapters):
            raw_mp4 = str(stitch_dir / f"raw_{idx:03d}.mp4")
            norm_mp4 = str(stitch_dir / f"norm_{idx:03d}.mp4")
            print(f"[DocStitch] Downloading chapter {idx + 1}/{len(chapters)}: {ch['url']}")
            _download_file(ch["url"], raw_mp4, min_bytes=1024)

            has_audio = _probe_has_audio(raw_mp4)
            cmd = build_normalize_cmd(raw_mp4, norm_mp4, width=width, height=height, has_audio=has_audio)
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not os.path.isfile(norm_mp4) or os.path.getsize(norm_mp4) < 1024:
                raise RuntimeError(f"Normalized chapter {idx} failed or produced empty file")
            norm_mp4s.append(norm_mp4)
            durations.append(_probe_duration(norm_mp4))

        concat_list = str(stitch_dir / "concat_list.txt")
        with open(concat_list, "w", encoding="utf-8") as cf:
            for p in norm_mp4s:
                cf.write(f"file '{os.path.abspath(p)}'\n")

        final_cmd = build_concat_loudnorm_cmd(
            norm_mp4s=norm_mp4s,
            out_mp4=output_mp4,
            concat_list_path=concat_list,
            crossfade_sec=crossfade_sec,
            durations=durations,
        )
        print(f"[DocStitch] Concatenating {len(norm_mp4s)} chapters -> {output_mp4} (crossfade={crossfade_sec}s)")
        subprocess.run(final_cmd, check=True)

        total_duration_sec = round(_probe_duration(output_mp4), 2)

        # Optional master cover from first chapter cover_url or frame extraction
        first_cover = chapters[0].get("cover_url") or ""
        if first_cover:
            try:
                _download_file(first_cover, cover_out, min_bytes=512)
                stitched_cover_path = cover_out
            except Exception:
                stitched_cover_path = ""
        if not stitched_cover_path:
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-ss", "1.0", "-i", output_mp4, "-frames:v", "1", cover_out],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if os.path.isfile(cover_out) and os.path.getsize(cover_out) > 512:
                    stitched_cover_path = cover_out
            except Exception:
                stitched_cover_path = ""

        return {
            "output_mp4": output_mp4,
            "is_stitched_master": True,
            "chapter_count": len(chapters),
            "total_duration_sec": total_duration_sec,
            "stitched_cover_path": stitched_cover_path,
        }
    finally:
        if stitch_dir.exists():
            shutil.rmtree(stitch_dir, ignore_errors=True)
