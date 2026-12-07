"""Offline verification script for ugc_clone routing, fal.ai model selection, duo voices, and budget cap."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine.shot_planner import plan_ugc_clone_shots, resolve_render_style, resolve_ugc_config
from engine.tts_sarvam import resolve_ugc_speaker
from engine.ugc_clone import (
    KLING_AVATAR_MODEL,
    LATENTSYNC_MODEL,
    build_kling_prompt,
    clamp_max_avatar_seconds,
    generate_ugc_avatar_clip,
    resolve_avatar_for_scene,
    select_fal_model_for_avatar,
)


def main() -> None:
    # 1. Alias normalization
    for alias in ("ugc", "avatar_ugc", "cartoon_ugc", "digital_clone", "ugc_clone"):
        assert resolve_render_style({"render_style": alias}, {}, {}) == "ugc_clone"

    # 2. ugc_config resolution & fal.ai model routing
    payload = {
        "job_id": "verify-ugc-001",
        "render_style": "ugc_clone",
        "ugc_config": {
            "default_layout": "smart_mix",
            "max_avatar_seconds": 12.0,
            "primary_avatar": {
                "name": "Raju Mascot",
                "media_type": "image",
                "media_url": "https://example.com/raju_3d.png",
                "voice_speaker": "shubh",
                "style_hint": "3d_cartoon",
            },
            "secondary_avatar": {
                "name": "Priya Advisor",
                "media_type": "video",
                "media_url": "https://example.com/priya_loop.mp4",
                "voice_speaker": "kavya",
                "style_hint": "realistic",
            },
        },
        "script": {
            "scenes": [
                {"title": "हुक", "narration": "फक्त पाच मिनिटांत ३५ टक्के सरकारी अनुदान कसे मिळते ते पहा.", "speaker_slot": "primary", "duration": 4.0},
                {"title": "चर्चा", "narration": "पण यासाठी बँक कर्ज किती मिळते?", "speaker_slot": "secondary", "duration": 4.0},
                {"title": "निधी रचना", "narration": "10% स्वतःचा वाटा, 55% बँक कर्ज आणि 35% सरकारी अनुदान मिळते.", "speaker_slot": "primary", "duration": 5.0},
                {"title": "प्रक्रिया", "narration": "ऑनलाइन पोर्टलवर अर्ज करून प्रकल्प अहवाल जोडावा लागतो.", "speaker_slot": "primary", "duration": 5.0},
                {"title": "अंतिम सल्ला", "narration": "आजच महाप्रेन्युअर पेजला फॉलो करा.", "speaker_slot": "primary", "duration": 4.0},
            ]
        },
    }

    ugc_cfg = resolve_ugc_config(payload, payload, payload["script"])
    assert clamp_max_avatar_seconds(ugc_cfg) == 12.0
    assert clamp_max_avatar_seconds({"max_avatar_seconds": 999.0}) == 45.0

    assert select_fal_model_for_avatar(ugc_cfg["primary_avatar"]) == KLING_AVATAR_MODEL
    assert select_fal_model_for_avatar(ugc_cfg["secondary_avatar"]) == LATENTSYNC_MODEL
    assert "3D animated cartoon" in build_kling_prompt(ugc_cfg["primary_avatar"])

    # 3. Two-speaker voice assignment
    assert resolve_ugc_speaker("primary", ugc_config=ugc_cfg) == "shubh"
    assert resolve_ugc_speaker("secondary", ugc_config=ugc_cfg) == "kavya"
    assert resolve_ugc_speaker("secondary", ugc_config={"primary_avatar": {"voice_speaker": "kavya"}}) == "shubh"

    # 4. Smart Mix / Duo Banter & max_avatar_seconds budget cap
    scenes = payload["script"]["scenes"]
    shots = plan_ugc_clone_shots(scenes, "govt_scheme", ugc_config=ugc_cfg, job_id="verify-ugc-001")
    assert len(shots) == 5
    assert shots[0]["shot_type"] == "ugc_fullscreen"
    assert shots[1]["shot_type"] == "ugc_fullscreen"  # Duo speaker switch
    assert shots[2]["shot_type"] == "2d_data_chart" and shots[2]["ugc_layout"] == "proof_only"
    assert shots[-1]["avatar_budget_used_sec"] <= 12.0
    assert resolve_avatar_for_scene(shots[1], ugc_cfg)["name"] == "Priya Advisor"

    # 5. Missing-key fallback safety (offline, zero network calls)
    with tempfile.TemporaryDirectory() as tmpdir:
        wav_p = os.path.join(tmpdir, "dummy.wav")
        Path(wav_p).write_bytes(b"RIFF0000WAVEfmt ")
        res = generate_ugc_avatar_clip(
            avatar=ugc_cfg["primary_avatar"],
            wav_path=wav_p,
            audio_url="https://example.com/dummy.wav",
            out_mp4=os.path.join(tmpdir, "out.mp4"),
            work_dir=tmpdir,
            fal_api_key="",
        )
        assert res is None

    print(
        f"verify_ugc_payload PASSED: {len(shots)} shots planned, "
        f"LatentSync/Kling routing, duo voices, and {shots[-1]['avatar_budget_used_sec']}s/{ugc_cfg['max_avatar_seconds']}s budget cap verified."
    )


if __name__ == "__main__":
    main()
