"""Offline verification script for FFmpeg documentary chapter-stitching mode."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine.doc_stitcher import (
    build_concat_loudnorm_cmd,
    build_normalize_cmd,
    parse_and_sort_chapters,
)
from upload_to_supabase import build_run_token, build_unique_object_key


def main() -> None:
    # 1. Sorting by index/order
    payload_unordered = {
        "chapter_urls": [
            {"index": 2, "video_url": "https://cdn.example.com/ch3.mp4", "title": "Ch 3"},
            {"index": 0, "video_url": "https://cdn.example.com/ch1.mp4", "title": "Ch 1"},
            {"index": 1, "video_url": "https://cdn.example.com/ch2.mp4", "title": "Ch 2"},
        ]
    }
    sorted_ch = parse_and_sort_chapters(payload_unordered)
    assert [c["url"] for c in sorted_ch] == [
        "https://cdn.example.com/ch1.mp4",
        "https://cdn.example.com/ch2.mp4",
        "https://cdn.example.com/ch3.mp4",
    ]

    # 2. Input order preservation + chapter_manifest_json
    manifest_json = json.dumps(["https://cdn.example.com/a.mp4", "https://cdn.example.com/b.mp4"])
    from_json = parse_and_sort_chapters(None, chapter_manifest_json=manifest_json)
    assert [c["url"] for c in from_json] == [
        "https://cdn.example.com/a.mp4",
        "https://cdn.example.com/b.mp4",
    ]

    # 3. Validation failures for < 2 or insecure URLs
    for bad in (
        {"chapter_urls": []},
        {"chapter_urls": ["https://cdn.example.com/only_one.mp4"]},
        {"chapter_urls": ["http://insecure.example.com/a.mp4", "https://cdn.example.com/b.mp4"]},
    ):
        try:
            parse_and_sort_chapters(bad)
            raise AssertionError(f"Expected ValueError for {bad}")
        except ValueError:
            pass

    # 4. Normalize command checks (16:9 and 9:16, with & without audio)
    norm_cmd = build_normalize_cmd("in.mp4", "out.mp4", width=1920, height=1080, has_audio=True)
    norm_str = " ".join(norm_cmd)
    assert "scale=1920:1080:force_original_aspect_ratio=decrease" in norm_str
    assert "fps=30,format=yuv420p" in norm_str and "48000" in norm_str

    norm_silent = build_normalize_cmd("in.mp4", "out.mp4", width=1080, height=1920, has_audio=False)
    assert "anullsrc=r=48000:cl=stereo" in " ".join(norm_silent)

    # 5. Concat + loudnorm command checks (hard cut & crossfade)
    concat_cmd = build_concat_loudnorm_cmd(["n0.mp4", "n1.mp4"], "master.mp4", "list.txt", crossfade_sec=0.0)
    concat_str = " ".join(concat_cmd)
    assert "-f concat -safe 0" in concat_str
    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in concat_str
    assert "-movflags +faststart" in concat_str and "-b:a 192k" in concat_str

    xfade_cmd = build_concat_loudnorm_cmd(
        ["n0.mp4", "n1.mp4"], "master.mp4", "list.txt", crossfade_sec=0.25, durations=[5.0, 5.0]
    )
    xfade_str = " ".join(xfade_cmd)
    assert "xfade=transition=fade:duration=0.25" in xfade_str and "acrossfade=d=0.25" in xfade_str

    # 6. Unique documentary_master storage key
    tok = build_run_token("777")
    doc_key = build_unique_object_key("tenant-a", "job-99", tok, ext="mp4", suffix="documentary_master")
    assert doc_key == f"videos/tenant-a/job-99/{tok}_documentary_master.mp4"

    print("verify_stitch_payload PASSED: chapter ordering, validation, FFmpeg concat/loudnorm, and unique master key verified.")


if __name__ == "__main__":
    main()
