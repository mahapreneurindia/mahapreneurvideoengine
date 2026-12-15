"""Offline verification script for 2D Explainer Animation shot planning and --variables-file JSON."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine.audio_mixer import build_beat_sfx_events
from engine.brand_kit import resolve_brand_kit
from engine.hyperframes_bridge import (
    COMPOSITION_2D_REGISTRY,
    build_scene_variables,
    render_hyperframes_scene,
)
from engine.lottie_resolver import load_lottie_manifest, resolve_lottie_asset
from engine.broll_providers import (
    USER_AGENT as BROLL_UA,
    generate_gemini_scene_still,
    search_coverr_videos,
    search_unsplash_photos,
)
from engine.model3d_resolver import load_3d_manifest, resolve_model_3d
from engine.pixabay_client import resolve_pixabay_api_key, select_best_pixabay_video_url
from engine.shot_planner import (
    plan_25d_cutaway_shots,
    plan_2d_shots,
    resolve_pacing_preset,
    resolve_render_style,
    resolve_render_style_and_theme,
)
from engine.thumbnail_generator import generate_job_covers
from engine.tts_sarvam import resolve_tts_model_and_speaker
from engine.word_aligner import align_scene_words
from themes import THEMES
from upload_to_supabase import build_run_token, build_unique_object_key


def main() -> None:
    sample_payload = {
        "job_id": "verify-2d-001",
        "render_style": "2d_animation",
        "theme": "govt_scheme",
        "aspect_ratio": "9:16",
        "script": {
            "title": "मुख्यमंत्री रोजगार निर्मिती कार्यक्रम (CMEGP)",
            "scenes": [
                {
                    "title": "योजनेची ओळख",
                    "narration": "महाराष्ट्रातील तरुणांसाठी ३५ टक्के अनुदानासह ५० लाखांपर्यंत व्यवसाय कर्ज उपलब्ध आहे.",
                    "highlight_stat": "35% अनुदान",
                },
                {
                    "title": "निधी रचना",
                    "narration": "10% स्वतःचा वाटा, 55% बँक कर्ज आणि 35% सरकारी अनुदान या पद्धतीने निधी मिळतो.",
                },
                {
                    "title": "अर्ज प्रक्रिया",
                    "narration": "पायरी १: पोर्टलवर नोंदणी करा. पायरी २: प्रकल्प अहवाल अपलोड करा. पायरी ३: बँक मंजुरी मिळवा.",
                    "steps": ["पोर्टलवर नोंदणी", "प्रकल्प अहवाल अपलोड", "बँक मंजुरी"],
                },
                {
                    "title": "आवश्यक कागदपत्रे",
                    "narration": "आधार कार्ड, पॅन कार्ड, वय दाखला आणि प्रकल्प अहवाल ही कागदपत्रे तयार ठेवा.",
                },
                {
                    "title": "शेतकरी व ग्रामीण उद्योग",
                    "narration": "ग्रामीण भागातील कृषी आणि दुग्ध व्यवसाय प्रकल्पांना विशेष प्राधान्य दिले जाते.",
                },
                {
                    "title": "मंजूरी प्रमाणपत्र",
                    "narration": "अर्ज मंजूर झाल्यावर डिजिटल प्रमाणपत्र त्वरित मिळते.",
                    "lottie_asset": "approval_stamp",
                },
                {
                    "title": "आजच अर्ज करा",
                    "narration": "अधिक माहितीसाठी आमच्या पेजला फॉलो करा आणि लिंकवर क्लिक करा.",
                },
            ],
        },
    }

    # 1. Verify render_style & theme resolution (payload > CLI > env > defaults)
    assert resolve_render_style(sample_payload, sample_payload, sample_payload["script"]) == "2d_animation"
    assert resolve_render_style({"theme": "2d_explainer"}, {}, {}) == "2d_animation"
    assert resolve_render_style({}, {}, {}) == "hybrid"

    assert resolve_render_style_and_theme(
        {}, {}, {}, env_render_style="2d_animation", env_theme="agri_fresh"
    ) == ("2d_animation", "agri_fresh")
    assert resolve_render_style_and_theme(
        {"renderStyle": "broll", "theme": "breaking_news"},
        {},
        {},
        cli_render_style="2d_animation",
        env_render_style="hybrid",
    ) == ("broll", "breaking_news")
    assert resolve_render_style_and_theme(
        {}, {}, {}, cli_render_style="2d_animation", cli_theme="govt_scheme", env_render_style="hybrid"
    ) == ("2d_animation", "govt_scheme")
    assert resolve_render_style_and_theme(
        {"theme": "2d_explainer"}, {}, {}
    ) == ("2d_animation", "auto")
    assert resolve_render_style_and_theme(
        {"render_style": "unknown_value"}, {}, {}
    ) == ("hybrid", "auto")

    # 2. Verify all 2D compositions and SVG asset kits exist
    for shot_type, html_path in COMPOSITION_2D_REGISTRY.items():
        assert html_path.exists(), f"Missing 2D composition HTML: {shot_type} -> {html_path}"

    chars_js = REPO_ROOT / "motion_engine" / "assets" / "svg" / "characters.js"
    props_js = REPO_ROOT / "motion_engine" / "assets" / "svg" / "props.js"
    assert chars_js.exists() and props_js.exists(), "Missing SVG asset kit JS files"

    # 3. Plan shots and verify --variables-file output for 9:16 and 16:9
    scenes = sample_payload["script"]["scenes"]
    theme = THEMES["govt_scheme"]
    shots = plan_2d_shots(scenes, "govt_scheme")
    assert len(shots) == len(scenes), f"Expected {len(scenes)} shots, got {len(shots)}"

    with tempfile.TemporaryDirectory() as tmpdir:
        for ar_label, (w, h) in [("9:16", (1080, 1920)), ("16:9", (1920, 1080))]:
            ar_dir = os.path.join(tmpdir, ar_label.replace(":", "x"))
            for shot in shots:
                vars_dict = build_scene_variables(
                    shot=shot,
                    theme=theme,
                    duration=5.5,
                    width=w,
                    height=h,
                    mouth_cues=[0, 1, 2, 1, 0],
                    lip_sync_fps=15,
                )
                assert vars_dict["aspect_ratio"] == ar_label
                assert vars_dict["character"] in ("advisor", "farmer", "entrepreneur", "officer")
                assert vars_dict["prop"] in (
                    "rupee", "document", "bank", "farm", "dairy", "poultry", "shield", "chart", "megaphone"
                )
                assert vars_dict["bg_top"].startswith("#")
                assert len(vars_dict["mouth_cues"]) == 5

                _mp4, vars_json_path = render_hyperframes_scene(
                    shot=shot,
                    theme=theme,
                    duration=5.5,
                    width=w,
                    height=h,
                    out_mp4=os.path.join(ar_dir, f"scene_{shot['index']:02d}.mp4"),
                    work_dir=ar_dir,
                    mouth_cues=[0, 1, 2, 1, 0],
                )
                assert os.path.exists(vars_json_path), f"Missing variables JSON: {vars_json_path}"
                loaded = json.loads(Path(vars_json_path).read_text(encoding="utf-8"))
                assert loaded["shot_type"] == shot["shot_type"]

    # 4. Verify TTS model resolution, brand_kit, word_aligner fallback, 2d_data_chart, and covers
    assert resolve_tts_model_and_speaker(tts_model="bulbul:v4-flash", speaker="amelia") == ("bulbul:v4-flash", "amelia")
    assert resolve_tts_model_and_speaker(speaker="abhilash") == ("bulbul:v3", "shubh")
    assert resolve_tts_model_and_speaker(speaker="shubh")[0] == "bulbul:v3"

    assert any(s["shot_type"] == "2d_data_chart" and s.get("chart_data") for s in shots), "Expected 2d_data_chart shot"

    brand_kit = resolve_brand_kit(
        {
            "brand_kit": {
                "brand_name": "महाप्रेन्युअर",
                "primary_hex": "#0B1F3A",
                "accent_hex": "#22C55E",
                "social_handle": "@mahapreneur",
                "disclaimer": "अटी व शर्ती लागू",
            }
        },
        theme,
    )
    assert brand_kit["brand_name"] == "महाप्रेन्युअर"
    assert brand_kit["accent_hex"] == "#22C55E"

    phrases = align_scene_words("", "महाराष्ट्रातील तरुणांसाठी ३५ टक्के अनुदानासह व्यवसाय कर्ज उपलब्ध आहे.", duration_hint=4.5)
    assert phrases and all("words" in p and 1 <= len(p["words"]) <= 5 for p in phrases)

    with tempfile.TemporaryDirectory() as cover_dir:
        covers = generate_job_covers(
            payload={"generate_covers": True},
            video_title="मुख्यमंत्री रोजगार निर्मिती कार्यक्रम",
            chapters=scenes,
            theme=theme,
            brand_kit=brand_kit,
            aspect_ratio="9:16",
            work_dir=cover_dir,
        )
        assert os.path.isfile(covers["reel_cover_path"]) and os.path.isfile(covers["thumbnail_path"])

    # 5. Verify Lottie manifest, resolver fallback on invalid URLs, and 2d_lottie_spotlight
    manifest = load_lottie_manifest()
    assert len(manifest) >= 7 and "approval_stamp" in manifest
    res_manifest = resolve_lottie_asset("approval_stamp")
    assert res_manifest["is_explicit"] and res_manifest["lottie_path"].endswith("approval_stamp.json")
    res_prop = resolve_lottie_asset(None, prop="bank")
    assert not res_prop["is_explicit"] and res_prop["lottie_path"].endswith("bank_building.json")
    res_bad = resolve_lottie_asset("http://insecure.example.com/bad.exe", prop="rupee")
    assert res_bad["lottie_path"].endswith("rupee_growth.json")
    assert any(s["shot_type"] == "2d_lottie_spotlight" and s.get("lottie_path") for s in shots)

    # 6. Verify zack_explainer pacing, 25d_cutaway shot planner, 3D resolver, pop captions, & micro-SFX
    assert resolve_render_style({"render_style": "zack_style"}, {}, {}) == "25d_cutaway"
    assert resolve_render_style({"render_style": "xray_cutaway"}, {}, {}) == "25d_cutaway"
    assert resolve_render_style({"render_style": "2.5d_cutaway"}, {}, {}) == "25d_cutaway"
    assert resolve_pacing_preset({}, {}, {}, render_style="25d_cutaway") == "zack_explainer"
    assert resolve_pacing_preset({}, {}, {}, render_style="hybrid") == "standard"

    manifest_3d = load_3d_manifest()
    assert len(manifest_3d) == 6 and "vault_finance" in manifest_3d
    assert resolve_model_3d("http://bad.example.com/model.glb", cutaway_subject="bank_flow")["model_3d_key"] == "bank_flow"

    shots_25d = plan_25d_cutaway_shots(scenes, "govt_scheme", job_id="verify-25d")
    assert len(shots_25d) == len(scenes)
    assert all(isinstance(s.get("beats"), list) and len(s["beats"]) >= 1 for s in shots_25d)
    assert sum(1 for s in shots_25d if s["shot_type"] == "3d_cutaway_stage") <= 2
    assert any(s["shot_type"] in ("25d_xray_cutaway", "25d_zoom_loupe", "25d_rapid_breakdown", "3d_cutaway_stage") for s in shots_25d)

    pop_phrases = align_scene_words(
        "",
        "महाराष्ट्रातील तरुणांसाठी ३५ टक्के अनुदानासह व्यवसाय कर्ज उपलब्ध आहे.",
        duration_hint=4.5,
        caption_style="center_pop",
    )
    assert pop_phrases and all(1 <= len(p["words"]) <= 3 for p in pop_phrases)

    for i, s in enumerate(shots_25d):
        s["start_sec"] = i * 4.0
        s["end_sec"] = (i + 1) * 4.0
    sfx_events = build_beat_sfx_events(shots_25d, pacing_preset="zack_explainer")
    sfx_names = {e["sfx_name"] for e in sfx_events}
    assert "riser.wav" in sfx_names and "whoosh.wav" in sfx_names
    for wav_name in ("riser.wav", "scan_hum.wav", "click.wav", "bgm_curiosity.wav"):
        assert (REPO_ROOT / "assets" / "audio" / wav_name).is_file(), f"Missing {wav_name}"

    # 7. Verify unique per-render Supabase Storage object keys
    t1 = build_run_token("991")
    t2 = build_run_token("991")
    assert t1 != t2 and t1.startswith("991_")
    v_key = build_unique_object_key("tenant/1", "job-42", t1, ext="mp4", aspect_ratio="9:16", render_style="25d_cutaway")
    assert v_key == f"videos/tenant_1/job-42/{t1}_9x16_25d_cutaway.mp4"
    assert build_unique_object_key("tenant/1", "job-42", t1, ext="png", suffix="reel_cover") == f"videos/tenant_1/job-42/{t1}_reel_cover.png"
    assert build_unique_object_key("tenant/1", "job-42", t1, ext="png", suffix="thumbnail") == f"videos/tenant_1/job-42/{t1}_thumbnail.png"

    # 8. Verify Pixabay key resolver & video rendition selector
    assert resolve_pixabay_api_key({"api_keys": {"pixabay_api_key": "pb_test_123"}}) == "pb_test_123"
    pb_hit = {
        "videos": {
            "tiny": {"url": "https://cdn.pixabay.com/tiny.mp4", "width": 640, "height": 360},
            "medium": {"url": "https://cdn.pixabay.com/med.mp4", "width": 1280, "height": 720},
            "large": {"url": "https://cdn.pixabay.com/large.mp4", "width": 1920, "height": 1080},
        }
    }
    assert select_best_pixabay_video_url(pb_hit, 1920, 1080) == "https://cdn.pixabay.com/large.mp4"
    assert select_best_pixabay_video_url(pb_hit, 1280, 720) == "https://cdn.pixabay.com/med.mp4"

    # 9. Verify keyless-first B-roll providers (empty-key safety & User-Agent)
    assert "MahapreneurVideoEngine/1.0" in BROLL_UA and "contact@mahapreneur.in" in BROLL_UA
    assert search_coverr_videos("farm", "") == []
    assert search_unsplash_photos("farm", "") == []
    assert generate_gemini_scene_still("farm", "", out_img="out.png") is None

    print(
        f"verify_2d_payload PASSED: {len(shots)} 2D shots + {len(shots_25d)} 2.5D/3D shots planned, "
        f"{len(COMPOSITION_2D_REGISTRY)} HTML compositions, Lottie ({len(manifest)}) & 3D ({len(manifest_3d)}) manifests verified."
    )


if __name__ == "__main__":
    main()
