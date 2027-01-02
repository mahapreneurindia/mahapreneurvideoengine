import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.request

import numpy as np
import skia
from PIL import Image

try:
    import uharfbuzz as hb
except ImportError:
    hb = None

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from engine.audio_master import master_audio_ebu_r128
from engine.brand_kit import resolve_brand_kit
from engine.compositor import (
    burn_synthetic_media_badge,
    render_2d_animation_video,
    render_ugc_clone_video,
    splice_course_slates_onto_video,
)
from engine.course_slates import parse_course_meta, render_lesson_slates
from engine.doc_stitcher import stitch_documentary_chapters
from engine.gamma_deck import (
    extract_gamma_options,
    generate_gamma_deck_pngs,
    render_gamma_deck_video,
    resolve_gamma_api_key,
)
from engine.pixabay_client import resolve_pixabay_api_key
from engine.shot_planner import (
    detect_hybrid_chart_shots,
    resolve_pacing_preset,
    resolve_render_style_and_theme,
    resolve_ugc_config,
)
from engine.thumbnail_generator import generate_job_covers
from engine.telemetry import init_telemetry, set_scene_cache_metrics, telemetry_stage
from engine.ugc_clone import resolve_fal_api_key

from audio_mixer import fit_visual_duration_to_audio, master_broadcast_audio
from data_cards import (
    draw_data_explainer_hud,
    draw_data_explainer_overlay,
    extract_data_cards,
)
from make_graphics import draw_vector_graphic
from make_map import draw_map_card
from make_sfx import ensure_sfx_assets
from media_fetcher import fetch_scene_broll
from overlay_renderer import composite_scene_overlays, stitch_scenes_with_xfade
from prep_assets import prepare_chapter_card
from themes import select_theme
from tts_sarvam import (
    get_pinned_edge_voice,
    reset_edge_voice_lock,
    resolve_edge_voice,
    resolve_scene_speaker,
    resolve_tts_provider,
    sanitize_tts_text,
    synthesize_marathi_tts,
    tighten_wav_silence,
)

WIDTH = 1920
HEIGHT = 1080
FPS = 30
WORK_DIR = os.environ.get("VIDEO_WORK_DIR", "/tmp/video-job")
TRANSITION_SEC = 0.8

THEMES = {
    "Documentary": {
        "bg_top": (28, 25, 23),
        "bg_bottom": (15, 23, 42),
        "grid_rgba": (255, 248, 235, 16),
        "path_rgba": (245, 158, 11, 110),
        "card_bg": (24, 24, 27),
        "card_border": (245, 158, 11, 160),
        "accent": (245, 158, 11),
    },
    "Product Ad": {
        "bg_top": (9, 9, 11),
        "bg_bottom": (17, 24, 39),
        "grid_rgba": (148, 163, 184, 16),
        "path_rgba": (56, 189, 248, 120),
        "card_bg": (15, 23, 42),
        "card_border": (56, 189, 248, 170),
        "accent": (56, 189, 248),
    },
}

TOPIC_PHOTO_REFINEMENTS: list[tuple[tuple[str, ...], list[str]]] = [
    (
        ("antibiotic", "medicine", "drug", "injection", "veterinary", "औषध", "अँटिबायोटिक"),
        ["dairy cow grazing", "veterinarian cow farm", "indian farmer cattle"],
    ),
    (
        ("immune", "health", "healthy", "family", "कुटुंब", "आरोग्य", "रोगप्रतिकार"),
        ["indian family smiling outdoors", "fresh vegetables fruits market India", "sunrise green farm"],
    ),
    (
        ("ayurvedic", "herbal", "herb", "tulsi", "neem", "आयुर्वेद", "वनस्पती"),
        ["green medicinal herbs leaves", "tulsi plant leaves", "fresh green leaves nature"],
    ),
    (
        ("milk", "dairy", "cow", "cattle", "दूध", "गाय", "गोठा", "डेअरी"),
        ["cow in green field", "milk pouring glass", "dairy cow grazing"],
    ),
]


def get_sarvam_audio(
    text: str,
    index: int,
    api_key: str,
    tts_model: str | None = None,
    speaker: str | None = None,
    speaker_slot: str = "primary",
    ugc_config: dict | None = None,
    lang_code: str = "mr-IN",
    pronunciation_overrides: dict[str, str] | None = None,
    tts_provider: str | None = None,
    voice_gender: str | None = None,
    brand_name: str = "",
    brand_pronunciation: str = "",
    edge_voice: str | None = None,
    scene_role: str = "",
    chapter_idx: int = 0,
    total_chapters: int = 1,
    edge_prosody_enabled: bool = True,
) -> str:
    """Generate voiceover audio via primary edge_tts or opt-in Sarvam AI TTS."""
    audio_path = os.path.join(WORK_DIR, f"audio_{index}.wav")
    return synthesize_marathi_tts(
        text=text,
        output_path=audio_path,
        api_key=api_key,
        lang_code=lang_code,
        label=f"chapter {index}",
        tts_model=tts_model,
        speaker=speaker,
        speaker_slot=speaker_slot,
        ugc_config=ugc_config,
        pronunciation_overrides=pronunciation_overrides,
        tts_provider=tts_provider,
        voice_gender=voice_gender,
        brand_name=brand_name,
        brand_pronunciation=brand_pronunciation,
        edge_voice=edge_voice,
        scene_role=scene_role,
        chapter_idx=chapter_idx,
        total_chapters=total_chapters,
        edge_prosody_enabled=edge_prosody_enabled,
    )


def get_audio_duration(audio_path: str) -> float:
    """Measure audio duration in seconds using ffprobe."""
    dur_cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        audio_path,
    ]
    return float(subprocess.check_output(dur_cmd).decode("utf-8").strip())


def build_master_audio(audio_files: list[str], master_path: str) -> str:
    """Concatenate all chapter WAVs into one uniform master narration track."""
    list_file = os.path.join(WORK_DIR, "master_audio_list.txt")
    with open(list_file, "w", encoding="utf-8") as f:
        for af in audio_files:
            f.write(f"file '{os.path.abspath(af)}'\n")

    subprocess.run(
        [
            "ffmpeg", "-f", "concat", "-safe", "0", "-i", list_file,
            "-ar", "22050", "-ac", "1", "-c:a", "pcm_s16le", "-y", master_path,
        ],
        check=True,
    )
    print(f"Built master narration track -> {master_path}")
    return master_path


def mix_master_audio(
    master_narration_path: str,
    sfx_events: list[tuple[str, float, float]],
    mix_output_path: str,
) -> str:
    """Mix procedural SFX events quietly beneath master_narration.wav via FFmpeg."""
    if not sfx_events:
        return master_narration_path

    cmd: list[str] = ["ffmpeg", "-i", master_narration_path]
    filter_parts: list[str] = ["[0:a]aresample=44100[voice]"]
    mix_inputs: list[str] = ["[voice]"]

    for idx, (sfx_path, start_sec, vol) in enumerate(sfx_events, start=1):
        cmd.extend(["-i", sfx_path])
        delay_ms = max(0, int(round(start_sec * 1000.0)))
        label = f"s{idx}"
        filter_parts.append(
            f"[{idx}:a]aresample=44100,adelay={delay_ms}|{delay_ms},volume={vol:.2f}[{label}]"
        )
        mix_inputs.append(f"[{label}]")

    amix_chain = (
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first"
        ":dropout_transition=0:normalize=0,loudnorm[outa]"
    )
    filter_parts.append(amix_chain)

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[outa]",
            "-ar",
            "44100",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            "-y",
            mix_output_path,
        ]
    )

    try:
        subprocess.run(cmd, check=True)
        print(f"Mixed {len(sfx_events)} SFX event(s) -> {mix_output_path}")
        return mix_output_path
    except subprocess.CalledProcessError as exc:
        print(f"WARNING: SFX audio mix failed ({exc}); using dry narration track.")
        return master_narration_path


def load_skia_image(image_path: str | None) -> skia.Image | None:
    """Load an image file into a Skia RGBA image via Pillow."""
    if not image_path or not os.path.isfile(image_path):
        return None
    pil_img = Image.open(image_path).convert("RGBA")
    arr = np.ascontiguousarray(np.asarray(pil_img, dtype=np.uint8))
    return skia.Image.fromarray(arr, colorType=skia.kRGBA_8888_ColorType)


def create_hb_font(font_path: str):
    """Create a HarfBuzz font and upem scale factor if uharfbuzz is available."""
    if hb is None or not os.path.isfile(font_path):
        return None, 1000
    try:
        blob = hb.Blob.from_file_path(font_path)
        face = hb.Face(blob)
        hb_font = hb.Font(face)
        return hb_font, face.upem or 1000
    except Exception as exc:
        print(f"WARNING: Failed to initialize uharfbuzz font: {exc}")
        return None, 1000


def shape_text(
    text: str, skia_font: skia.Font, hb_font, upem: int
) -> tuple[skia.TextBlob | None, float]:
    """Shape Devanagari/Marathi text with uharfbuzz into a Skia TextBlob."""
    if not text:
        return None, 0.0
    text = unicodedata.normalize("NFC", text)
    if hb is not None and hb_font is not None:
        try:
            buf = hb.Buffer()
            buf.add_str(text)
            buf.guess_segment_properties()
            hb.shape(hb_font, buf)

            scale = skia_font.getSize() / float(upem)
            glyphs = [info.codepoint for info in buf.glyph_infos]
            positions = []
            cur_x, cur_y = 0.0, 0.0
            for pos in buf.glyph_positions:
                positions.append(
                    skia.Point(
                        cur_x + pos.x_offset * scale,
                        cur_y - pos.y_offset * scale,
                    )
                )
                cur_x += pos.x_advance * scale
                cur_y -= pos.y_advance * scale

            if glyphs:
                builder = skia.TextBlobBuilder()
                builder.allocRunPos(skia_font, glyphs, positions)
                blob = builder.make()
                if blob is not None:
                    return blob, cur_x
        except Exception as exc:
            print(f"uharfbuzz shaping fallback for '{text[:20]}': {exc}")

    return None, float(skia_font.measureText(text))


def draw_shaped_text(
    canvas: skia.Canvas,
    text: str,
    x: float,
    y: float,
    skia_font: skia.Font,
    paint: skia.Paint,
    hb_font,
    upem: int,
) -> None:
    """Draw uharfbuzz-shaped TextBlob or fall back to Skia drawString."""
    blob, _ = shape_text(text, skia_font, hb_font, upem)
    if blob is not None:
        canvas.drawTextBlob(blob, x, y, paint)
    else:
        canvas.drawString(text, x, y, skia_font, paint)


def measure_shaped_width(
    text: str, skia_font: skia.Font, hb_font, upem: int
) -> float:
    """Measure shaped text width."""
    _, width = shape_text(text, skia_font, hb_font, upem)
    return width


def wrap_text(
    text: str, skia_font: skia.Font, max_width: float, hb_font, upem: int
) -> list[str]:
    """Wrap text into lines that fit within max_width."""
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if measure_shaped_width(candidate, skia_font, hb_font, upem) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def format_map_location(raw_map) -> str | None:
    """Normalize a map_location string or dict into a clean display string."""
    if not raw_map:
        return None
    if isinstance(raw_map, dict):
        loc = (
            raw_map.get("location_name")
            or raw_map.get("place")
            or raw_map.get("search_query")
            or raw_map.get("name")
            or ""
        )
        text = str(loc).strip()
        return text or None
    text = str(raw_map).strip()
    return text or None


def refine_photo_queries(
    wiki_query: str,
    map_location: str | None,
    scene_title: str,
    video_title: str,
) -> list[str]:
    """Expand vague/abstract terms into clean photographic Wikimedia search queries."""
    combined = " ".join(
        str(part)
        for part in (wiki_query, scene_title, video_title)
        if isinstance(part, str) and part.strip()
    ).lower()

    candidates: list[str] = []

    def _add(q: str | None) -> None:
        if isinstance(q, str):
            cleaned = q.strip()
            if cleaned and cleaned not in candidates:
                candidates.append(cleaned)

    for triggers, photo_queries in TOPIC_PHOTO_REFINEMENTS:
        if any(tok in combined for tok in triggers):
            for pq in photo_queries:
                _add(pq)

    _add(wiki_query)
    _add(format_map_location(map_location))
    _add(scene_title)
    _add(video_title)
    _add("dairy cow grazing")
    _add("Maharashtra agriculture farm")
    _add("indian farmer agriculture")
    return candidates


def fetch_chapter_image(
    index: int,
    custom_image_url: str | None,
    wiki_query: str,
    map_location: str | None,
    scene_title: str,
    video_title: str,
    excluded_urls: set[str] | None = None,
) -> skia.Image | None:
    """Prioritize custom_image_url, then Wikimedia Commons, and frame as a designed card."""
    candidates = refine_photo_queries(wiki_query, map_location, scene_title, video_title)
    card_path = prepare_chapter_card(
        index=index,
        custom_image_url=custom_image_url,
        wiki_candidates=candidates,
        work_dir=WORK_DIR,
        excluded_urls=excluded_urls,
    )
    return load_skia_image(card_path)


def parse_json_maybe(value):
    """Parse a JSON string (including markdown ```json ... ``` fences) if possible."""
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    if not (text.startswith("{") or text.startswith("[")):
        brace_idx = text.find("{")
        if brace_idx != -1 and '"chapters"' in text[brace_idx:]:
            text = text[brace_idx:]
        else:
            return None

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _extract_stat_target(ch: dict) -> tuple[int, str]:
    """Extract numeric target and suffix from highlight_stat or marathi_narration."""
    explicit_val = ch.get("target_value")
    explicit_suffix = ch.get("suffix") if ch.get("suffix") is not None else ch.get("unit")
    if explicit_val is not None:
        try:
            return int(float(explicit_val)), str(explicit_suffix or "")
        except (TypeError, ValueError):
            pass

    for field in (
        ch.get("highlight_stat"),
        ch.get("stamp_text"),
        ch.get("marathi_narration"),
        ch.get("narration"),
        ch.get("script"),
    ):
        if not field:
            continue
        normalized = str(field).translate(_DEVANAGARI_DIGITS)
        pct_match = re.search(r"(\d{1,4})\s*%", normalized)
        if pct_match:
            return int(pct_match.group(1)), "%"
        plus_match = re.search(r"(\d{1,5})\s*\+", normalized)
        if plus_match:
            return int(plus_match.group(1)), "+"
        num_match = re.search(r"\b(\d{1,5})\b", normalized)
        if num_match:
            return int(num_match.group(1)), str(explicit_suffix or "")

    return 100, str(explicit_suffix if explicit_suffix is not None else "%")


def build_vector_graphic_from_type(graphic_type: str, ch: dict) -> dict | None:
    """Build a valid vector_graphic spec dict from an explicit graphic_type string."""
    gtype = graphic_type.strip().lower()
    supported = (
        "checklist",
        "comparison",
        "stat_counter",
        "process_steps",
        "whiteboard",
        "stick_diagram",
        "blueprint",
    )
    if gtype not in supported:
        return None

    scene = str(ch.get("scene") or ch.get("title") or "").strip()
    narration = str(
        ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or ""
    ).strip()

    if gtype == "checklist":
        items = ch.get("items")
        if not isinstance(items, list) or not items:
            parts = [
                p.strip()
                for p in re.split(r"[।\n]+", narration)
                if p.strip()
            ][:3]
            items = parts or ["नैसर्गिक व शुद्ध", "प्रतिजैविकमुक्त", "उत्तम गुणवत्ता"]
        return {"type": "checklist", "title": scene or "मुख्य मुद्दे", "items": items}

    if gtype == "comparison":
        return {
            "type": "comparison",
            "left_title": str(ch.get("left_title") or "पारंपरिक"),
            "left_items": ch.get("left_items") or ["रासायनिक घटक", "कमी टिकवण क्षमता"],
            "right_title": str(ch.get("right_title") or scene or "शुद्ध पर्याय"),
            "right_items": ch.get("right_items") or ["१००% नैसर्गिक", "सुरक्षित व आरोग्यदायी"],
        }

    if gtype == "stat_counter":
        target_val, suffix = _extract_stat_target(ch)
        return {
            "type": "stat_counter",
            "target_value": target_val,
            "suffix": suffix,
            "subtitle": str(ch.get("subtitle") or scene or "शुद्ध आणि नैसर्गिक हमी"),
        }

    if gtype == "whiteboard":
        items = ch.get("items") or ch.get("steps") or ch.get("nodes")
        if not isinstance(items, list) or not items:
            raw_parts = [p.strip() for p in re.split(r"[।,\n]+", narration) if p.strip()]
            concise: list[str] = []
            for part in raw_parts[:4]:
                words = part.split()
                concise.append(" ".join(words[:5]))
            items = concise or ["संकल्पना", "प्रक्रिया", "परिणाम"]
        return {"type": "whiteboard", "title": scene or "मुख्य आराखडा", "items": items}

    if gtype == "stick_diagram":
        figures = ch.get("figures")
        items = ch.get("items") or ch.get("steps") or ch.get("nodes")
        spec: dict = {"type": "stick_diagram", "title": scene or "कृती आराखडा"}
        if isinstance(figures, list) and figures:
            spec["figures"] = figures
        elif isinstance(items, list) and items:
            spec["items"] = items
        else:
            spec["items"] = ["शेतकरी निवड", "शुद्ध तपासणी"]
        return spec

    if gtype == "blueprint":
        nodes = ch.get("nodes") or ch.get("steps") or ch.get("items")
        if not isinstance(nodes, list) or not nodes:
            nodes = ["घटक १", "प्रक्रिया २", "तपासणी ३", "अंतिम ४"]
        return {"type": "blueprint", "title": scene or "तांत्रिक आराखडा", "nodes": nodes}

    steps = ch.get("steps")
    if not isinstance(steps, list) or not steps:
        steps = ["निवड", "प्रक्रिया", "चाचणी", "वितरण"]
    return {"type": "process_steps", "title": scene or "कार्यपद्धती", "steps": steps}


def normalize_chapter(
    ch: dict,
    index: int,
    fallback_scene: str = "",
    fallback_wiki: str = "",
    fallback_map: str | None = None,
) -> dict:
    """Normalize chapter field variants into a canonical chapter dict."""
    scene = str(
        ch.get("scene")
        or ch.get("title")
        or fallback_scene
        or f"प्रकरण {index + 1}"
    )
    narration = str(
        ch.get("marathi_narration")
        or ch.get("narration")
        or ch.get("script")
        or ""
    )
    wiki = str(
        ch.get("wiki_image_search")
        or ch.get("image_search")
        or ch.get("keyword")
        or fallback_wiki
        or ""
    )
    map_loc = ch.get("map_location") or ch.get("location") or fallback_map
    custom_img = ch.get("custom_image_url") or ch.get("image_url")
    highlight_stat = ch.get("highlight_stat") or ch.get("stamp_text")
    graphic_type = ch.get("graphic_type")
    graphic_type_str = str(graphic_type).strip().lower() if graphic_type else None
    raw_vg = ch.get("vector_graphic") if isinstance(ch.get("vector_graphic"), dict) else None
    explicit_graphic = bool(raw_vg is not None or graphic_type_str)
    vector_graphic = raw_vg
    if vector_graphic is None and graphic_type_str:
        vector_graphic = build_vector_graphic_from_type(graphic_type_str, ch)

    part_number = ch.get("part_number")
    series_title = ch.get("series_title")
    brand_theme = ch.get("brand_theme")

    out = {
        **ch,
        "scene": scene,
        "marathi_narration": narration,
        "wiki_image_search": wiki,
        "map_location": map_loc,
        "custom_image_url": custom_img,
        "highlight_stat": str(highlight_stat).strip() if highlight_stat else None,
        "graphic_type": graphic_type_str,
        "vector_graphic": vector_graphic,
        "explicit_graphic": explicit_graphic,
        "part_number": part_number,
        "series_title": str(series_title).strip() if series_title else None,
        "brand_theme": str(brand_theme).strip() if brand_theme else None,
    }
    if ch.get("checklist") and not out.get("checklist_items"):
        out["checklist_items"] = ch.get("checklist")
    if ch.get("hero_stat") and not out.get("highlight_stat"):
        out["highlight_stat"] = str(ch.get("hero_stat")).strip()
    return out


def expand_nested_chapters(raw_chapters: list[dict]) -> list[dict]:
    """Expand any chapter whose narration contains a fenced/nested JSON chapters block."""
    expanded: list[dict] = []
    for ch in raw_chapters:
        if not isinstance(ch, dict):
            continue
        outer_scene = str(ch.get("scene") or ch.get("title") or "")
        outer_wiki = str(
            ch.get("wiki_image_search")
            or ch.get("image_search")
            or ch.get("keyword")
            or ""
        )
        outer_map = ch.get("map_location") or ch.get("location")
        raw_narration = (
            ch.get("marathi_narration")
            or ch.get("narration")
            or ch.get("script")
        )

        parsed = parse_json_maybe(raw_narration)
        if isinstance(parsed, dict) and isinstance(parsed.get("chapters"), list) and parsed["chapters"]:
            print(f"Unwrapped {len(parsed['chapters'])} nested chapter(s) from narration JSON.")
            for inner in parsed["chapters"]:
                if isinstance(inner, dict):
                    expanded.append(
                        normalize_chapter(
                            inner,
                            len(expanded),
                            fallback_scene=outer_scene,
                            fallback_wiki=outer_wiki,
                            fallback_map=outer_map,
                        )
                    )
            continue

        expanded.append(normalize_chapter(ch, len(expanded)))
    return expanded


def split_script_into_chapters(
    script_text: str,
    title: str,
    wiki_search: str,
    map_location: str | None,
) -> list[dict]:
    """Split a plain script string into narrative segments so long scripts are not collapsed."""
    segments = [s.strip() for s in re.split(r"\n+", script_text) if s.strip()]
    if len(segments) <= 1:
        segments = [
            s.strip()
            for s in re.split(r"(?<=[।.!?])\s+", script_text.strip())
            if s.strip()
        ]
    if not segments:
        return []

    chapters: list[dict] = []
    for idx, seg in enumerate(segments):
        scene_label = title if len(segments) == 1 else f"{title} ({idx + 1}/{len(segments)})"
        chapters.append(
            {
                "scene": scene_label,
                "marathi_narration": seg,
                "wiki_image_search": wiki_search,
                "map_location": map_location,
            }
        )
    return chapters


def _recover_chapters_from_truncated_json(text: str) -> tuple[list[dict], dict]:
    """Scan a truncated JSON payload for complete chapter objects inside `"chapters": [`."""
    meta: dict = {}
    title_match = re.search(r'"(?:video_title|title)"\s*:\s*"([^"]+)"', text)
    if title_match:
        meta["video_title"] = title_match.group(1)

    chap_match = re.search(r'"chapters"\s*:\s*\[', text)
    if not chap_match:
        return [], meta

    recovered: list[dict] = []
    pos = chap_match.end()
    n = len(text)
    in_string = False
    escape = False
    depth = 0
    obj_start = -1

    while pos < n:
        ch = text[pos]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                if depth == 0:
                    obj_start = pos
                depth += 1
            elif ch == "}":
                if depth > 0:
                    depth -= 1
                    if depth == 0 and obj_start != -1:
                        obj_str = text[obj_start : pos + 1]
                        try:
                            obj = json.loads(obj_str)
                            if isinstance(obj, dict) and ("scene" in obj or "marathi_narration" in obj):
                                recovered.append(normalize_chapter(obj, len(recovered)))
                        except json.JSONDecodeError:
                            pass
                        obj_start = -1
            elif ch == "]" and depth == 0:
                break
        pos += 1

    return recovered, meta


def reconstruct_split_json_chapters(raw_chapters: list[dict]) -> tuple[list[dict] | None, dict | None]:
    """Reconstruct inner chapters when a ```json ... ``` payload was sliced across wrapper chapters."""
    narrations = [
        str(
            ch.get("marathi_narration")
            or ch.get("narration")
            or ch.get("script")
            or ""
        )
        for ch in raw_chapters
        if isinstance(ch, dict)
    ]
    joined_check = "\n".join(narrations)
    if not any(tok in joined_check for tok in ("```json", '"chapters"', '"video_title"')):
        return None, None

    for sep in ("", "\n"):
        candidate = sep.join(narrations).strip()
        candidate = re.sub(r"```(?:json)?", "", candidate, flags=re.IGNORECASE).replace("```", "").strip()
        start_idx = candidate.find("{")
        end_idx = candidate.rfind("}")
        if start_idx != -1 and end_idx > start_idx:
            json_slice = candidate[start_idx : end_idx + 1]
            try:
                parsed = json.loads(json_slice)
                if isinstance(parsed, dict) and isinstance(parsed.get("chapters"), list) and parsed["chapters"]:
                    inner_list = [
                        normalize_chapter(inner, idx)
                        for idx, inner in enumerate(parsed["chapters"])
                        if isinstance(inner, dict)
                    ]
                    if inner_list:
                        print(f"Reconstructed {len(inner_list)} real chapters from split JSON payload")
                        return inner_list, parsed
            except json.JSONDecodeError:
                pass

        recovered, meta = _recover_chapters_from_truncated_json(candidate)
        if recovered:
            print(f"Recovered {len(recovered)} complete chapters from truncated JSON payload")
            return recovered, meta

    return None, None


def extract_chapters(payload: dict) -> tuple[dict, dict, list[dict], str]:
    """Normalize nested/flat payloads (including script_data) and extract chapters."""
    client_payload = parse_json_maybe(payload.get("client_payload"))
    data = client_payload if isinstance(client_payload, dict) else payload

    raw_script_data = data.get("script_data") or payload.get("script_data")
    script_data = parse_json_maybe(raw_script_data)
    if not isinstance(script_data, dict):
        script_data = {}

    video_title = str(
        script_data.get("video_title")
        or script_data.get("title")
        or data.get("video_title")
        or data.get("title")
        or payload.get("title")
        or "प्रकरण १"
    )

    raw_chapters = (
        script_data.get("chapters")
        or data.get("chapters")
        or payload.get("chapters")
    )
    parsed_chapters = parse_json_maybe(raw_chapters)
    if isinstance(parsed_chapters, list) and parsed_chapters:
        reconstructed, inner_meta = reconstruct_split_json_chapters(parsed_chapters)
        if reconstructed:
            if isinstance(inner_meta, dict):
                if inner_meta.get("video_title") or inner_meta.get("title"):
                    video_title = str(inner_meta.get("video_title") or inner_meta.get("title"))
                if isinstance(inner_meta.get("branding"), dict):
                    script_data = {**script_data, "branding": inner_meta["branding"]}
            return data, script_data, reconstructed, video_title

        expanded = expand_nested_chapters(parsed_chapters)
        if expanded:
            return data, script_data, expanded, video_title

    print(
        f"WARNING: 'chapters' list missing or empty. "
        f"Top-level keys={list(payload.keys())}, data keys={list(data.keys())}, "
        f"script_data keys={list(script_data.keys())}"
    )

    fallback_script = (
        script_data.get("script")
        or script_data.get("marathi_narration")
        or script_data.get("narration")
        or data.get("script")
        or data.get("marathi_narration")
        or data.get("narration")
        or payload.get("script")
        or payload.get("marathi_narration")
        or payload.get("narration")
        or ""
    )
    parsed_fallback = parse_json_maybe(fallback_script)
    if isinstance(parsed_fallback, dict) and isinstance(parsed_fallback.get("chapters"), list):
        expanded = expand_nested_chapters(parsed_fallback["chapters"])
        if expanded:
            print(f"Unwrapped {len(expanded)} chapter(s) from fallback script JSON.")
            return data, script_data, expanded, video_title

    wiki_search = str(
        script_data.get("wiki_image_search")
        or data.get("wiki_image_search")
        or data.get("image_search")
        or data.get("keyword")
        or ""
    )
    map_location = (
        script_data.get("map_location")
        or data.get("map_location")
        or data.get("location")
    )

    if isinstance(fallback_script, str) and fallback_script.strip():
        split_chapters = split_script_into_chapters(
            fallback_script, video_title, wiki_search, map_location
        )
        if split_chapters:
            print(f"Split fallback script into {len(split_chapters)} chapter(s).")
            return data, script_data, split_chapters, video_title

    return (
        data,
        script_data,
        [
            {
                "scene": video_title,
                "marathi_narration": "",
                "wiki_image_search": wiki_search,
                "map_location": map_location,
            }
        ],
        video_title,
    )


def _parse_hex_rgb(hex_color: str | None) -> tuple[int, int, int] | None:
    """Parse #RRGGBB or #RGB into an (r, g, b) tuple."""
    if not isinstance(hex_color, str):
        return None
    s = hex_color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return None
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return None


def resolve_theme(
    data: dict,
    script_data: dict,
    chapters: list[dict] | None = None,
    video_title: str = "",
    explicit_theme_override: str | None = None,
) -> tuple[str, dict]:
    """Select visual theme from branding/chapter brand_theme or smart auto-selection."""
    branding = script_data.get("branding") or data.get("branding") or {}
    if not isinstance(branding, dict):
        branding = {}

    chap_theme = ""
    if chapters:
        for ch in chapters:
            if ch.get("brand_theme"):
                chap_theme = str(ch["brand_theme"]).strip()
                break

    explicit_theme = str(
        explicit_theme_override
        or script_data.get("theme")
        or data.get("theme")
        or branding.get("theme")
        or branding.get("brand_theme")
        or data.get("brand_theme")
        or chap_theme
        or ""
    ).strip()
    if explicit_theme.lower() in ("auto", "2d_explainer"):
        explicit_theme = ""
    enterprise_name = str(branding.get("enterprise_name") or data.get("enterprise_name") or "").strip()

    theme_name, resolved = select_theme(
        explicit_theme=explicit_theme or None,
        title=video_title,
        brand_name=enterprise_name,
        chapters=chapters,
    )
    accent_rgb = _parse_hex_rgb(
        branding.get("accent_color") or data.get("accent_color")
    )
    if accent_rgb:
        resolved["accent"] = accent_rgb
        resolved["card_border"] = (*accent_rgb, 175)
        resolved["path_rgba"] = (*accent_rgb, 120)
    return theme_name, resolved


def split_caption_chunks(
    narration: str,
    caption_font: skia.Font,
    max_width: float,
    hb_font,
    upem: int,
) -> list[list[str]]:
    """Split chapter narration into readable 1-2 line Marathi caption chunks."""
    if not narration or not narration.strip():
        return []
    sentences = [
        s.strip()
        for s in re.split(r"(?<=[।.!?])\s+|\n+", narration.strip())
        if s.strip()
    ]
    chunks: list[list[str]] = []
    for sent in sentences:
        wrapped = wrap_text(sent, caption_font, max_width, hb_font, upem)
        for i in range(0, len(wrapped), 2):
            chunks.append(wrapped[i : i + 2])
    return chunks


def resolve_canvas_dimensions(aspect_ratio: str | None) -> tuple[str, int, int]:
    """Return (normalized_aspect_ratio, width, height) for 16:9 or 9:16."""
    ar = str(aspect_ratio or "16:9").strip()
    if ar == "9:16":
        return "9:16", 1080, 1920
    return "16:9", 1920, 1080


def layout_chapter_cards(
    timeline_items: list[dict],
    title_font: skia.Font,
    caption_font: skia.Font,
    hb_font,
    upem: int,
    canvas_w: int = WIDTH,
    canvas_h: int = HEIGHT,
) -> list[dict]:
    """Arrange chapter cards on a 2D virtual world canvas with spacing and tilt."""
    is_portrait = canvas_h > canvas_w
    card_w = 940.0 if is_portrait else 1600.0
    card_h = 1660.0 if is_portrait else 900.0
    col_step = 1320.0 if is_portrait else 2050.0
    row_step = 2050.0 if is_portrait else 1320.0
    rotations = [-1.8, 1.4, -1.2, 1.6, -1.5, 1.2]

    cards: list[dict] = []
    for idx, item in enumerate(timeline_items):
        row = idx // 2
        col = idx % 2 if row % 2 == 0 else (1 - (idx % 2))
        jitter_x = 90.0 if idx % 3 == 1 else (-60.0 if idx % 3 == 2 else 0.0)
        jitter_y = 70.0 if idx % 2 == 1 else -50.0
        cx = 1100.0 + col * col_step + jitter_x
        cy = 1000.0 + row * row_step + jitter_y
        angle = rotations[idx % len(rotations)]
        title_lines = wrap_text(item["scene"], title_font, card_w - 140.0, hb_font, upem)
        caption_chunks = split_caption_chunks(
            item.get("narration", ""), caption_font, card_w - 120.0, hb_font, upem
        )

        cards.append(
            {
                **item,
                "cx": cx,
                "cy": cy,
                "w": card_w,
                "h": card_h,
                "angle": angle,
                "title_lines": title_lines,
                "caption_chunks": caption_chunks,
                "caption_font": caption_font,
            }
        )
    return cards


def draw_world_background(
    canvas: skia.Canvas,
    cam_x: float,
    cam_y: float,
    cam_zoom: float,
    theme: dict,
    cards: list[dict],
    canvas_w: int = WIDTH,
    canvas_h: int = HEIGHT,
) -> None:
    """Draw themed 2D board backdrop, subtle grid, and connector path between cards."""
    half_w = (canvas_w / 2.0) / max(0.2, cam_zoom) + 400.0
    half_h = (canvas_h / 2.0) / max(0.2, cam_zoom) + 400.0
    left = cam_x - half_w
    top = cam_y - half_h
    right = cam_x + half_w
    bottom = cam_y + half_h

    bg_paint = skia.Paint(
        Shader=skia.GradientShader.MakeLinear(
            points=[(left, top), (right, bottom)],
            colors=[
                skia.ColorSetRGB(*theme["bg_top"]),
                skia.ColorSetRGB(*theme["bg_bottom"]),
            ],
        )
    )
    canvas.drawRect(skia.Rect.MakeLTRB(left, top, right, bottom), bg_paint)

    grid_paint = skia.Paint(
        Color=skia.ColorSetARGB(*theme["grid_rgba"]),
        StrokeWidth=2.0,
        AntiAlias=True,
    )
    step = 160
    start_gx = int(math.floor(left / step) * step)
    start_gy = int(math.floor(top / step) * step)
    for gx in range(start_gx, int(right) + step, step):
        canvas.drawLine(gx, top, gx, bottom, grid_paint)
    for gy in range(start_gy, int(bottom) + step, step):
        canvas.drawLine(left, gy, right, gy, grid_paint)

    if len(cards) > 1:
        path_paint = skia.Paint(
            Color=skia.ColorSetARGB(*theme["path_rgba"]),
            Style=skia.Paint.kStroke_Style,
            StrokeWidth=6.0,
            AntiAlias=True,
        )
        for i in range(len(cards) - 1):
            canvas.drawLine(
                cards[i]["cx"],
                cards[i]["cy"],
                cards[i + 1]["cx"],
                cards[i + 1]["cy"],
                path_paint,
            )


def draw_chapter_card(
    canvas: skia.Canvas,
    card: dict,
    total_cards: int,
    theme: dict,
    is_active: bool,
    local_progress: float,
    elapsed_sec: float,
    title_font: skia.Font,
    badge_font: skia.Font,
    hb_font,
    upem: int,
    font_path: str,
) -> None:
    """Draw a single chapter card on the 2D world canvas."""
    w, h = card["w"], card["h"]
    half_w, half_h = w / 2.0, h / 2.0
    card_rect = skia.Rect.MakeXYWH(-half_w, -half_h, w, h)
    rrect = skia.RRect.MakeRectXY(card_rect, 28, 28)

    canvas.save()
    canvas.translate(card["cx"], card["cy"])
    canvas.rotate(card["angle"])

    # Soft drop shadow
    shadow_rect = skia.RRect.MakeRectXY(
        skia.Rect.MakeXYWH(-half_w + 18, -half_h + 24, w, h), 28, 28
    )
    shadow_paint = skia.Paint(Color=skia.ColorSetARGB(135, 0, 0, 0), AntiAlias=True)
    canvas.drawRRect(shadow_rect, shadow_paint)

    # Clip card interior
    canvas.save()
    canvas.clipRRect(rrect, doAntiAlias=True)

    fill_paint = skia.Paint(Color=skia.ColorSetRGB(*theme["card_bg"]), AntiAlias=True)
    canvas.drawRect(card_rect, fill_paint)

    loc_text = format_map_location(card.get("map_location"))
    has_map = bool(loc_text)
    vg_spec = card.get("vector_graphic")
    has_vg = isinstance(vg_spec, dict)
    skia_img = card.get("skia_img")

    card_dur = float(card.get("duration") or 5.0)
    anim_window = min(4.0, max(0.5, card_dur * 0.75))
    vg_progress = min(1.0, max(0.0, elapsed_sec / anim_window)) if is_active else 1.0
    map_progress = min(1.0, max(0.0, elapsed_sec / 1.5)) if is_active else 1.0

    if h > w:
        # Vertical 9:16 portrait layout: stack visual elements cleanly without horizontal cramping
        inner_w = w - 84.0
        visual_top = -half_h + 168.0
        if has_vg and has_map and loc_text:
            draw_vector_graphic(
                canvas,
                skia.Rect.MakeXYWH(-inner_w / 2.0, visual_top, inner_w, h * 0.30),
                vg_spec,
                vg_progress,
                font_path,
            )
            draw_map_card(
                canvas,
                skia.Rect.MakeXYWH(-inner_w / 2.0, visual_top + h * 0.32, inner_w, h * 0.25),
                loc_text,
                map_progress,
                font_path,
            )
        elif skia_img is not None and (has_map or has_vg):
            img_w, img_h = skia_img.width(), skia_img.height()
            photo_h = h * 0.28
            scale = min(inner_w / img_w, photo_h / img_h) * (1.0 + (0.04 * local_progress if is_active else 0.0))
            drawn_w, drawn_h = img_w * scale, img_h * scale
            canvas.save()
            canvas.translate(-drawn_w / 2.0, visual_top + (photo_h - drawn_h) / 2.0)
            canvas.scale(scale, scale)
            canvas.drawImage(skia_img, 0, 0, skia.SamplingOptions(skia.FilterMode.kLinear))
            canvas.restore()
            second_rect = skia.Rect.MakeXYWH(-inner_w / 2.0, visual_top + photo_h + 24.0, inner_w, h * 0.27)
            if has_map and loc_text:
                draw_map_card(canvas, second_rect, loc_text, map_progress, font_path)
            elif has_vg and vg_spec is not None:
                draw_vector_graphic(canvas, second_rect, vg_spec, vg_progress, font_path)
        elif has_vg and vg_spec is not None:
            draw_vector_graphic(
                canvas,
                skia.Rect.MakeXYWH(-inner_w / 2.0, visual_top + 40.0, inner_w, h * 0.44),
                vg_spec,
                vg_progress,
                font_path,
            )
        elif has_map and loc_text:
            draw_map_card(
                canvas,
                skia.Rect.MakeXYWH(-inner_w / 2.0, visual_top + 40.0, inner_w, h * 0.44),
                loc_text,
                map_progress,
                font_path,
            )
        elif skia_img is not None:
            img_w, img_h = skia_img.width(), skia_img.height()
            if card.get("data_cards"):
                photo_h = h * 0.25
                scale = min(inner_w / img_w, photo_h / img_h) * (1.0 + (0.04 * local_progress if is_active else 0.0))
                drawn_w, drawn_h = img_w * scale, img_h * scale
                canvas.save()
                canvas.translate(-drawn_w / 2.0, visual_top + (photo_h - drawn_h) / 2.0)
                canvas.scale(scale, scale)
                canvas.drawImage(skia_img, 0, 0, skia.SamplingOptions(skia.FilterMode.kLinear))
                canvas.restore()
                dc_rect = skia.Rect.MakeXYWH(-inner_w / 2.0, visual_top + photo_h + 20.0, inner_w, h * 0.31)
                draw_data_explainer_overlay(canvas, dc_rect, card["data_cards"], vg_progress, font_path)
            else:
                photo_h = h * 0.46
                scale = min(inner_w / img_w, photo_h / img_h) * (1.0 + (0.04 * local_progress if is_active else 0.0))
                drawn_w, drawn_h = img_w * scale, img_h * scale
                canvas.save()
                canvas.translate(-drawn_w / 2.0, visual_top + 20.0 + (photo_h - drawn_h) / 2.0)
                canvas.scale(scale, scale)
                canvas.drawImage(skia_img, 0, 0, skia.SamplingOptions(skia.FilterMode.kLinear))
                canvas.restore()
        elif card.get("data_cards"):
            dc_rect = skia.Rect.MakeXYWH(-inner_w / 2.0, visual_top + 20.0, inner_w, h * 0.48)
            draw_data_explainer_overlay(canvas, dc_rect, card["data_cards"], vg_progress, font_path)
    elif has_vg and has_map and loc_text:
        # Co-render explicit vector graphic (left) and map card (right) without overlap
        vg_w = w * 0.54
        vg_h = h * 0.53
        vg_rect = skia.Rect.MakeXYWH(-half_w + 48.0, -half_h + 104.0, vg_w, vg_h)
        draw_vector_graphic(canvas, vg_rect, vg_spec, vg_progress, font_path)

        map_w = w * 0.34
        map_h = h * 0.53
        map_rect = skia.Rect.MakeXYWH(half_w - 48.0 - map_w, -half_h + 104.0, map_w, map_h)
        draw_map_card(canvas, map_rect, loc_text, map_progress, font_path)
    else:
        has_split = has_map or has_vg
        if skia_img is not None:
            img_w, img_h = skia_img.width(), skia_img.height()
            target_w = (w * 0.54) if has_split else (w * 0.86)
            target_h = (h * 0.55) if has_split else (h * 0.58)
            base_scale = min(target_w / img_w, target_h / img_h)
            zoom = 1.0 + (0.04 * local_progress if is_active else 0.0)
            scale = base_scale * zoom
            drawn_w = img_w * scale
            drawn_h = img_h * scale
            img_x = (-half_w + 48.0 + (target_w - drawn_w) / 2.0) if has_split else (-drawn_w / 2.0)
            img_y = (-half_h + 98.0 + (target_h - drawn_h) / 2.0) if has_split else (-half_h + 88.0 + (target_h - drawn_h) / 2.0)
            canvas.save()
            canvas.translate(img_x, img_y)
            canvas.scale(scale, scale)
            canvas.drawImage(
                skia_img,
                0,
                0,
                skia.SamplingOptions(skia.FilterMode.kLinear),
            )
            canvas.restore()

        if has_map and loc_text:
            map_w = w * 0.34
            map_h = h * 0.53
            map_rect = skia.Rect.MakeXYWH(half_w - 48.0 - map_w, -half_h + 104.0, map_w, map_h)
            draw_map_card(canvas, map_rect, loc_text, map_progress, font_path)
        elif has_vg and vg_spec is not None:
            vg_w = (w * 0.36) if skia_img is not None else (w * 0.78)
            vg_h = h * 0.53
            vg_x = (half_w - 48.0 - vg_w) if skia_img is not None else (-vg_w / 2.0)
            vg_rect = skia.Rect.MakeXYWH(vg_x, -half_h + 104.0, vg_w, vg_h)
            draw_vector_graphic(canvas, vg_rect, vg_spec, vg_progress, font_path)
        elif card.get("data_cards") and not has_map and not has_vg:
            dc_w = (w * 0.44) if skia_img is not None else (w * 0.84)
            dc_h = h * 0.54
            dc_x = (half_w - 48.0 - dc_w) if skia_img is not None else (-dc_w / 2.0)
            dc_rect = skia.Rect.MakeXYWH(dc_x, -half_h + 104.0, dc_w, dc_h)
            draw_data_explainer_overlay(canvas, dc_rect, card["data_cards"], vg_progress, font_path)

    if card.get("data_cards") and (has_map or has_vg) and not loc_text:
        draw_data_explainer_hud(canvas, w, h, card["data_cards"], font_path)

    # Bottom gradient scrim
    scrim_paint = skia.Paint(
        Shader=skia.GradientShader.MakeLinear(
            points=[(0, 0), (0, half_h)],
            colors=[
                skia.ColorSetARGB(0, 0, 0, 0),
                skia.ColorSetARGB(225, 2, 6, 23),
            ],
        )
    )
    canvas.drawRect(card_rect, scrim_paint)

    # Chapter number badge (top-right)
    num_text = f"{card['index'] + 1:02d} / {total_cards:02d}"
    num_w = measure_shaped_width(num_text, badge_font, hb_font, upem)
    num_pill = skia.RRect.MakeRectXY(
        skia.Rect.MakeXYWH(half_w - num_w - 84, -half_h + 36, num_w + 48, 52), 26, 26
    )
    canvas.drawRRect(
        num_pill,
        skia.Paint(Color=skia.ColorSetARGB(200, 15, 23, 42), AntiAlias=True),
    )
    draw_shaped_text(
        canvas,
        num_text,
        half_w - num_w - 60,
        -half_h + 73,
        badge_font,
        skia.Paint(Color=skia.ColorSetRGB(*theme["accent"]), AntiAlias=True),
        hb_font,
        upem,
    )

    # Map location badge (top-left)
    if loc_text:
        badge_w = measure_shaped_width(loc_text, badge_font, hb_font, upem)
        pill_rect = skia.RRect.MakeRectXY(
            skia.Rect.MakeXYWH(-half_w + 36, -half_h + 36, badge_w + 80, 52), 26, 26
        )
        canvas.drawRRect(
            pill_rect,
            skia.Paint(Color=skia.ColorSetARGB(205, 15, 23, 42), AntiAlias=True),
        )
        canvas.drawCircle(
            -half_w + 66,
            -half_h + 62,
            9,
            skia.Paint(Color=skia.ColorSetRGB(239, 68, 68), AntiAlias=True),
        )
        canvas.drawCircle(
            -half_w + 66,
            -half_h + 62,
            3.5,
            skia.Paint(Color=skia.ColorWHITE, AntiAlias=True),
        )
        draw_shaped_text(
            canvas,
            loc_text,
            -half_w + 88,
            -half_h + 73,
            badge_font,
            skia.Paint(Color=skia.ColorWHITE, AntiAlias=True),
            hb_font,
            upem,
        )

    # Series / part badge (subtle non-overlapping header label)
    series_title = card.get("series_title")
    part_number = card.get("part_number")
    series_parts: list[str] = []
    if series_title:
        series_parts.append(str(series_title).strip())
    if part_number is not None and str(part_number).strip():
        series_parts.append(f"भाग {str(part_number).strip()}")
    series_label = " · ".join(series_parts)
    if series_label:
        s_w = measure_shaped_width(series_label, badge_font, hb_font, upem)
        left_bound = (-half_w + 36 + (measure_shaped_width(loc_text, badge_font, hb_font, upem) + 96)) if loc_text else (-half_w + 36)
        right_bound = half_w - num_w - 104
        if card.get("highlight_stat"):
            right_bound -= measure_shaped_width(card["highlight_stat"], badge_font, hb_font, upem) + 84
        if right_bound - left_bound >= s_w + 40:
            sx = left_bound + ((right_bound - left_bound) - (s_w + 40)) * 0.5 if loc_text else (-half_w + 36)
            s_pill = skia.RRect.MakeRectXY(
                skia.Rect.MakeXYWH(sx, -half_h + 36, s_w + 40, 52), 26, 26
            )
            canvas.drawRRect(
                s_pill,
                skia.Paint(Color=skia.ColorSetARGB(185, 15, 23, 42), AntiAlias=True),
            )
            draw_shaped_text(
                canvas,
                series_label,
                sx + 20,
                -half_h + 73,
                badge_font,
                skia.Paint(Color=skia.ColorSetRGB(226, 232, 240), AntiAlias=True),
                hb_font,
                upem,
            )

    # Kinetic Marathi callout stamp (top-right next to counter pill, enters at 0.5s)
    stamp_text = card.get("highlight_stat")
    if stamp_text and (not is_active or elapsed_sec >= 0.5):
        stamp_t = min(1.0, max(0.0, (elapsed_sec - 0.5) / 0.25)) if is_active else 1.0
        # Overshoot scale-in (1.35 -> 1.0 over 0.25s)
        eased_stamp = 1.0 - (1.0 - stamp_t) ** 3
        overshoot = 0.08 * math.sin(math.pi * stamp_t)
        stamp_scale = 1.35 - 0.35 * eased_stamp - overshoot
        stamp_alpha = int(255 * min(1.0, stamp_t * 2.0))

        sw = measure_shaped_width(stamp_text, badge_font, hb_font, upem)
        pill_w = sw + 52.0
        pill_h = 52.0
        stamp_cx = (half_w - 36.0 - pill_w / 2.0) if (h > w) else (half_w - num_w - 110.0 - pill_w / 2.0)
        stamp_cy = (-half_h + 102.0 + pill_h / 2.0) if (h > w) else (-half_h + 36.0 + pill_h / 2.0)

        canvas.save()
        canvas.translate(stamp_cx, stamp_cy)
        canvas.rotate(-3.0)
        canvas.scale(stamp_scale, stamp_scale)

        stamp_rrect = skia.RRect.MakeRectXY(
            skia.Rect.MakeXYWH(-pill_w / 2.0, -pill_h / 2.0, pill_w, pill_h), 14, 14
        )
        canvas.drawRRect(
            stamp_rrect,
            skia.Paint(Color=skia.ColorSetARGB(int(235 * stamp_alpha / 255), *theme["accent"]), AntiAlias=True),
        )
        canvas.drawRRect(
            stamp_rrect,
            skia.Paint(
                Color=skia.ColorSetARGB(stamp_alpha, 255, 255, 255),
                Style=skia.Paint.kStroke_Style,
                StrokeWidth=2.5,
                AntiAlias=True,
            ),
        )
        draw_shaped_text(
            canvas,
            stamp_text,
            -sw / 2.0,
            11.0,
            badge_font,
            skia.Paint(Color=skia.ColorSetARGB(stamp_alpha, 15, 23, 42), AntiAlias=True),
            hb_font,
            upem,
        )
        canvas.restore()

    # Marathi scene title + synced Marathi caption bar at bottom of card
    caption_chunks: list[list[str]] = card.get("caption_chunks") or []
    caption_font = card.get("caption_font")
    active_chunk: list[str] = []
    if caption_chunks:
        chunk_idx = min(len(caption_chunks) - 1, max(0, int(local_progress * len(caption_chunks))))
        active_chunk = caption_chunks[chunk_idx]

    caption_line_h = 44.0
    caption_h = (len(active_chunk) * caption_line_h + 28.0) if active_chunk else 0.0
    caption_y = half_h - 28.0 - caption_h

    if active_chunk and caption_font is not None:
        cap_rrect = skia.RRect.MakeRectXY(
            skia.Rect.MakeXYWH(-half_w + 48.0, caption_y, w - 96.0, caption_h), 16, 16
        )
        canvas.drawRRect(
            cap_rrect,
            skia.Paint(Color=skia.ColorSetARGB(220, 2, 6, 23), AntiAlias=True),
        )
        cap_paint = skia.Paint(Color=skia.ColorSetRGB(226, 232, 240), AntiAlias=True)
        for ci, cline in enumerate(active_chunk):
            cw = measure_shaped_width(cline, caption_font, hb_font, upem)
            cx_pos = -cw / 2.0
            cy_pos = caption_y + 42.0 + ci * caption_line_h
            draw_shaped_text(canvas, cline, cx_pos, cy_pos, caption_font, cap_paint, hb_font, upem)

    title_lines = card["title_lines"]
    line_height = 68.0
    line_widths = [
        measure_shaped_width(line, title_font, hb_font, upem) for line in title_lines
    ]
    max_lw = max(line_widths) if line_widths else 0.0
    pad_x, pad_y = 40.0, 20.0
    box_w = min(w - 96.0, max_lw + pad_x * 2)
    box_h = len(title_lines) * line_height + pad_y * 2
    box_x = -box_w / 2.0
    box_y = (caption_y - 16.0 - box_h) if active_chunk else (half_h - 44.0 - box_h)
    box_rrect = skia.RRect.MakeRectXY(
        skia.Rect.MakeXYWH(box_x, box_y, box_w, box_h), 18, 18
    )
    canvas.drawRRect(
        box_rrect,
        skia.Paint(Color=skia.ColorSetARGB(205, 15, 23, 42), AntiAlias=True),
    )

    text_paint = skia.Paint(Color=skia.ColorSetRGB(*theme["accent"]), AntiAlias=True)
    start_y = box_y + pad_y + 48.0
    for li, line in enumerate(title_lines):
        lx = -line_widths[li] / 2.0
        ly = start_y + li * line_height
        draw_shaped_text(canvas, line, lx, ly, title_font, text_paint, hb_font, upem)

    canvas.restore()  # End card clip

    border_color = (
        skia.ColorSetARGB(*theme["card_border"])
        if is_active
        else skia.ColorSetARGB(70, 255, 255, 255)
    )
    border_paint = skia.Paint(
        Color=border_color,
        Style=skia.Paint.kStroke_Style,
        StrokeWidth=4.0 if is_active else 2.0,
        AntiAlias=True,
    )
    canvas.drawRRect(rrect, border_paint)
    canvas.restore()


def compute_camera_state(cards: list[dict], t_sec: float) -> tuple[int, float, float, float, float]:
    """Compute (active_idx, cam_x, cam_y, cam_zoom, local_progress) at time t_sec."""
    active_idx = len(cards) - 1
    for i, card in enumerate(cards):
        if card["start_sec"] <= t_sec < card["end_sec"]:
            active_idx = i
            break

    curr = cards[active_idx]
    dur = max(0.01, curr["end_sec"] - curr["start_sec"])
    local_progress = max(0.0, min(1.0, (t_sec - curr["start_sec"]) / dur))

    cam_x = curr["cx"]
    cam_y = curr["cy"]
    cam_zoom = 1.08 + 0.04 * local_progress

    if active_idx < len(cards) - 1 and dur > TRANSITION_SEC:
        trans_start = curr["end_sec"] - TRANSITION_SEC
        if t_sec >= trans_start:
            nxt = cards[active_idx + 1]
            u = max(0.0, min(1.0, (t_sec - trans_start) / TRANSITION_SEC))
            eased = u * u * (3.0 - 2.0 * u)
            cam_x = curr["cx"] + (nxt["cx"] - curr["cx"]) * eased
            cam_y = curr["cy"] + (nxt["cy"] - curr["cy"]) * eased
            zoom_dip = 0.22 * math.sin(math.pi * u)
            cam_zoom = 1.12 - zoom_dip

    return active_idx, cam_x, cam_y, cam_zoom, local_progress


def render_world_canvas(
    cards: list[dict],
    master_audio_path: str,
    total_duration: float,
    theme: dict,
    title_font: skia.Font,
    badge_font: skia.Font,
    hb_font,
    upem: int,
    font_path: str,
    output_path: str,
    canvas_w: int = WIDTH,
    canvas_h: int = HEIGHT,
) -> None:
    """Render all chapters on one continuous 2D world canvas piped to FFmpeg."""
    audio_dur = get_audio_duration(master_audio_path) if os.path.isfile(master_audio_path) else 0.0
    effective_dur = min(total_duration, audio_dur) if audio_dur > 0 else total_duration
    total_frames = max(1, int(round(effective_dur * FPS)))
    info = skia.ImageInfo.Make(
        canvas_w, canvas_h, skia.kRGBA_8888_ColorType, skia.kPremul_AlphaType
    )
    surface = skia.Surface.MakeRaster(info)

    spotlight_paint = skia.Paint(
        Shader=skia.GradientShader.MakeRadial(
            center=(canvas_w / 2.0, canvas_h / 2.0),
            radius=max(canvas_w, canvas_h) * 0.68,
            colors=[
                skia.ColorSetARGB(0, 0, 0, 0),
                skia.ColorSetARGB(155, 2, 6, 23),
            ],
            positions=[0.55, 1.0],
        )
    )

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    ffmpeg_cmd = [
        "ffmpeg",
        "-f", "rawvideo",
        "-pix_fmt", "rgba",
        "-s", f"{canvas_w}x{canvas_h}",
        "-r", str(FPS),
        "-i", "-",
        "-i", master_audio_path,
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "27",
        "-maxrate", "2500k",
        "-bufsize", "5000k",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        "-shortest",
        "-y",
        output_path,
    ]

    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None

    try:
        for frame_idx in range(total_frames):
            t_sec = frame_idx / float(FPS)
            active_idx, cam_x, cam_y, cam_zoom, local_progress = compute_camera_state(
                cards, t_sec
            )

            canvas = surface.getCanvas()
            canvas.clear(skia.ColorSetRGB(*theme["bg_bottom"]))

            canvas.save()
            canvas.translate(canvas_w / 2.0, canvas_h / 2.0)
            canvas.scale(cam_zoom, cam_zoom)
            canvas.translate(-cam_x, -cam_y)

            draw_world_background(
                canvas, cam_x, cam_y, cam_zoom, theme, cards, canvas_w, canvas_h
            )

            for idx, card in enumerate(cards):
                is_curr = idx == active_idx
                elapsed_sec = max(0.0, t_sec - card["start_sec"]) if is_curr else 1.5
                draw_chapter_card(
                    canvas=canvas,
                    card=card,
                    total_cards=len(cards),
                    theme=theme,
                    is_active=is_curr,
                    local_progress=local_progress if is_curr else 0.0,
                    elapsed_sec=elapsed_sec,
                    title_font=title_font,
                    badge_font=badge_font,
                    hb_font=hb_font,
                    upem=upem,
                    font_path=font_path,
                )

            canvas.restore()

            # Soft radial spotlight / vignette keeping focus on active card
            canvas.drawRect(skia.Rect.MakeWH(canvas_w, canvas_h), spotlight_paint)

            try:
                proc.stdin.write(surface.toarray().tobytes())
            except BrokenPipeError:
                print(
                    f"FFmpeg closed stdin early at frame {frame_idx}/{total_frames} "
                    "(reached target/shortest duration); finalizing output...",
                    flush=True,
                )
                break

        try:
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        try:
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"FFmpeg failed with exit code {ret}")
        if not os.path.isfile(output_path) or os.path.getsize(output_path) <= 0:
            raise RuntimeError(f"FFmpeg produced missing or empty MP4: {output_path}")
        size_mb = os.path.getsize(output_path) / (1024 * 1024)
        print(f"Encoded MP4 size: {size_mb:.2f} MB ({output_path})", flush=True)
    except Exception:
        proc.kill()
        proc.wait()
        raise


def infer_vector_graphic(chapter: dict) -> dict | None:
    """Auto-infer a clean Skia vector graphic for abstract chapters without explicit specs."""
    if chapter.get("explicit_graphic") or isinstance(chapter.get("vector_graphic"), dict) or chapter.get("graphic_type"):
        return chapter.get("vector_graphic")
    if format_map_location(chapter.get("map_location")) or chapter.get("custom_image_url"):
        return None

    scene = str(chapter.get("scene") or "").strip()
    narration = str(chapter.get("marathi_narration") or "").strip()
    combined = f"{scene} {narration}".lower()

    if any(tok in combined for tok in ("१००%", "शंभर टक्के", "100%")):
        return {
            "type": "stat_counter",
            "target_value": 100,
            "suffix": "%",
            "subtitle": scene or "शुद्ध आणि नैसर्गिक हमी",
        }
    if any(tok in combined for tok in ("प्रक्रिया", "पद्धत", "टप्पे")):
        return {
            "type": "process_steps",
            "title": scene or "कार्यपद्धती",
            "steps": ["निवड", "प्रक्रिया", "चाचणी", "वितरण"],
        }
    if any(tok in combined for tok in ("फायदे", "हमी", "वैशिष्ट्ये", "गुणधर्म")):
        return {
            "type": "checklist",
            "title": scene or "मुख्य फायदे",
            "items": ["नैसर्गिक व शुद्ध", "प्रतिजैविकमुक्त", "आरोग्यदायी गुणवत्ता"],
        }
    return None


def apply_chapter_enhancements(chapters: list[dict], data: dict, script_data: dict) -> None:
    """Ensure a fallback map_location exists and derive kinetic Marathi stamps and vector graphics."""
    branding = script_data.get("branding") or data.get("branding") or {}
    enterprise_name = (
        str(branding.get("enterprise_name") or "").strip()
        if isinstance(branding, dict)
        else ""
    )

    raw_lang = str(
        script_data.get("tts_language_code")
        or script_data.get("ttsLanguageCode")
        or script_data.get("target_language")
        or script_data.get("language")
        or data.get("tts_language_code")
        or data.get("language")
        or "mr-IN"
    ).strip().lower()
    has_any_map = any(format_map_location(ch.get("map_location")) for ch in chapters)
    if not has_any_map and chapters and raw_lang.startswith("mr"):
        fallback_loc = f"{enterprise_name}, महाराष्ट्र" if enterprise_name else "महाराष्ट्र, भारत"
        markers = [m for m in (enterprise_name, "महाराष्ट्र", "गोशाळा", "फार्म") if m]
        target_idx = None
        for idx, ch in enumerate(chapters):
            blob = f"{ch.get('scene', '')} {ch.get('marathi_narration', '')}"
            if any(m in blob for m in markers):
                target_idx = idx
                break
        if target_idx is None:
            target_idx = 2 if len(chapters) >= 3 else 0
        chapters[target_idx]["map_location"] = fallback_loc
        print(f"Assigned fallback map_location to chapter {target_idx}: {fallback_loc!r}")

    auto_stamp_rules = [
        (("प्रतिजैविकमुक्त", "शंभर टक्के"), "१००% प्रतिजैविकमुक्त"),
        (("आयुर्वेदिक",), "आयुर्वेदिक पद्धत"),
        (("a2", "शुद्ध"), "शुद्ध A2 दूध"),
    ]
    used_auto_stamps: set[str] = set()
    auto_count = 0
    for ch in chapters:
        if not ch.get("vector_graphic"):
            inferred_vg = infer_vector_graphic(ch)
            if inferred_vg:
                ch["vector_graphic"] = inferred_vg
        if ch.get("highlight_stat"):
            continue
        if auto_count >= 3:
            break
        narration_lower = str(ch.get("marathi_narration") or "").lower()
        for tokens, badge in auto_stamp_rules:
            if badge in used_auto_stamps:
                continue
            if any(tok in narration_lower for tok in tokens):
                ch["highlight_stat"] = badge
                used_auto_stamps.add(badge)
                auto_count += 1
                break


def resolve_devanagari_font_path(target_language: str) -> str | None:
    """Verify and return a Devanagari-capable font path for mr/hi renders; warn loudly if missing."""
    lang_low = str(target_language or "").strip().lower()
    candidates = (
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
        "C:/Windows/Fonts/Nirmala.ttf",
    )
    found = next((p for p in candidates if os.path.isfile(p)), None)
    if not found:
        try:
            fc_out = subprocess.check_output(
                ["fc-match", "Noto Sans Devanagari", "-f", "%{file}"],
                text=True,
                timeout=5,
            ).strip()
            if fc_out and os.path.isfile(fc_out):
                found = fc_out
        except Exception:
            found = None
    if lang_low.startswith(("mr", "hi")):
        if found:
            print(f"[DevanagariFont] Verified font for {target_language}: {found}", flush=True)
        else:
            print(f"WARNING: No Devanagari font found for target_language={target_language}; glyphs may render as boxes.", flush=True)
    return found


def resolve_job_language(payload_dict: dict, data_dict: dict, script_dict: dict) -> str:
    """Honor explicit tts_language_code/ttsLanguageCode ahead of target_language/language defaults."""
    lang_map = {"en": "en-IN", "hi": "hi-IN", "mr": "mr-IN"}
    for src in (script_dict, data_dict, payload_dict):
        if not isinstance(src, dict):
            continue
        explicit = str(src.get("tts_language_code") or src.get("ttsLanguageCode") or "").strip()
        if explicit:
            return explicit
    for src in (script_dict, data_dict, payload_dict):
        if not isinstance(src, dict):
            continue
        raw = str(
            src.get("target_language")
            or src.get("language")
            or src.get("language_code")
            or src.get("gammaLanguage")
            or ""
        ).strip()
        if raw:
            return lang_map.get(raw.lower(), raw)
    return "mr-IN"


def merge_locked_terms_into_pronunciation(
    raw_pron: list | dict | None,
    locked_terms: list | None,
    job_language: str,
) -> list | dict | None:
    """Merge locked_terms pronunciation hints into TTS-only overrides without altering visible captions."""
    from engine.pronunciation import locked_terms_to_pronunciation_rules, normalize_pronunciation_rules

    hint_rules = locked_terms_to_pronunciation_rules(locked_terms, target_language=job_language)
    if not hint_rules:
        return raw_pron
    base_rules = normalize_pronunciation_rules(raw_pron) if raw_pron else []
    return base_rules + hint_rules


def _run_scene_cached_2d_pipeline(
    *,
    chapters: list[dict],
    theme_name: str,
    theme: dict,
    brand_kit: dict,
    aspect_ratio: str,
    canvas_w: int,
    canvas_h: int,
    work_dir: str,
    output_mp4: str,
    job_id: str,
    tenant_id: str,
    parent_job_id: str | None,
    parent_segments_index_url: str | None,
    job_language: str,
    tts_provider: str | None,
    voice_gender: str | None,
    tts_model: str | None,
    tts_speaker: str | None,
    speaker_voices: dict | None,
    pronunciation_overrides: list | dict | None,
    brand_pronunciation: str,
    bgm_enabled: bool,
    pacing_preset: str,
    visual_preset: str,
    seamless_loop: bool,
    platform_target: str,
    include_outro: bool,
    outro_narration: str,
    chapter_index_arg: int | None,
    api_key: str,
    motion_template: dict | None = None,
    orig_total_chapters: int | None = None,
) -> dict:
    """Render/reuse independent per-scene segments and stitch with post-concat audio mastering."""
    from engine.compositor import _probe_audio_duration, build_outro_html, resolve_outro_text
    from engine.playwright_2d_renderer import (
        Playwright2DSession,
        align_snapshot_visual_preset,
        build_scene_html,
        resolve_platform_target,
        resolve_visual_preset,
    )
    from engine.scene_cache import (
        compute_audio_hash,
        compute_visual_hash,
        fetch_parent_segments_index,
        try_reuse_cached_segment,
        upload_scene_segment_artifacts,
        upload_segments_index,
    )
    from engine.shot_planner import plan_2d_shots
    from engine.word_aligner import align_scene_words, extract_keyterms, select_display_caption_text
    from tts_sarvam import resolve_edge_voice

    os.makedirs(work_dir, exist_ok=True)
    parent_index = fetch_parent_segments_index(
        parent_job_id,
        parent_segments_index_url=parent_segments_index_url,
    ) if parent_job_id else {}
    planned_shots = plan_2d_shots(chapters, theme_name, job_id=job_id)
    resolved_preset = resolve_visual_preset(visual_preset, job_id=job_id)
    resolved_platform = resolve_platform_target(platform_target)
    has_nextjs = bool((os.environ.get("NEXTJS_APP_URL") or "").strip())

    segment_mp4s: list[str] = []
    audio_wavs: list[str] = []
    words_per_scene: list[list[dict]] = []
    index_entries: list[dict] = []
    reused_count = 0

    speaker_resolved_list: list[str] = []
    for i, ch in enumerate(chapters):
        narration = sanitize_tts_text(
            str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "")
        )
        raw_scene_speaker = str(ch.get("speaker") or ch.get("voice_speaker") or "").strip()
        _, scene_speaker = resolve_scene_speaker(
            scene_speaker=raw_scene_speaker,
            speaker_voices=speaker_voices if isinstance(speaker_voices, dict) else None,
            fallback_speaker=tts_speaker,
        )
        if scene_speaker:
            speaker_resolved_list.append(scene_speaker)
        voice_key = scene_speaker or resolve_edge_voice(job_language, voice_gender, scene_speaker)
        a_hash = compute_audio_hash(
            narration=narration,
            voice_id=voice_key,
            language=job_language,
            pronunciation_rules=pronunciation_overrides,
            tts_provider=tts_provider or "edge-tts",
        )
        v_hash = compute_visual_hash(
            scene=ch,
            theme=theme,
            brand_kit=brand_kit,
            aspect_ratio=aspect_ratio,
            audio_hash=a_hash,
        )

        cached = try_reuse_cached_segment(v_hash, parent_index, work_dir, i) if parent_index else None
        if cached:
            reused_count += 1
            segment_mp4s.append(cached["segment_mp4"])
            audio_wavs.append(cached["audio_wav"])
            words_per_scene.append(cached["words"])
            index_entries.append({
                "index": i,
                "visual_hash": v_hash,
                "audio_hash": a_hash,
                "segment_url": cached["segment_url"],
                "audio_url": cached["audio_url"],
                "words_url": cached["words_url"],
                "reused": True,
            })
            continue

        seg_dir = os.path.join(work_dir, f"seg_{i:02d}")
        os.makedirs(seg_dir, exist_ok=True)
        wav_path = os.path.join(seg_dir, "audio.wav")
        synthesize_marathi_tts(
            narration,
            wav_path,
            api_key=api_key,
            lang_code=job_language,
            label=f"scene_{i}",
            tts_model=tts_model,
            speaker=scene_speaker,
            pronunciation_overrides=pronunciation_overrides,
            tts_provider=tts_provider,
            voice_gender=voice_gender,
            brand_name=str(brand_kit.get("brand_name") or "") if isinstance(brand_kit, dict) else "",
            brand_pronunciation=brand_pronunciation,
        )
        tighten_wav_silence(wav_path)
        dur = max(1.8, _probe_audio_duration(wav_path))

        extra_terms = [brand_kit.get("brand_name", "")] if isinstance(brand_kit, dict) and brand_kit.get("brand_name") else []
        display_narration = select_display_caption_text(ch, fallback=narration)
        caption_phrases = align_scene_words(
            audio_path=wav_path,
            script_text=narration,
            display_text=display_narration,
            keyterms=extract_keyterms(display_narration, extra_terms=extra_terms),
            duration_hint=dur,
            caption_style="center_pop" if pacing_preset == "zack_explainer" else "lower_third",
            language=job_language,
        )
        scene_words: list[dict] = []
        for ph in caption_phrases:
            for w in (ph.get("words") or []):
                scene_words.append(w)
        words_json = os.path.join(seg_dir, "words.json")
        with open(words_json, "w", encoding="utf-8") as wf:
            json.dump(scene_words, wf, ensure_ascii=False)

        shot = planned_shots[i] if i < len(planned_shots) else ch
        seg_mp4 = os.path.join(seg_dir, "segment.mp4")
        rendered_seg: str | None = None
        from engine.gsap_template_renderer import (
            compute_visual_seed,
            render_gsap_template_with_fallback,
            resolve_scene_motion_template,
            sanitize_scene_headline,
        )

        has_site_url = bool(str(ch.get("website_url") or ch.get("snapshot_url") or shot.get("website_url") or "").strip())
        eff_tpl_id, eff_tpl_meta, eff_tpl_reason = resolve_scene_motion_template(
            shot_or_scene={**ch, **shot},
            scene_index=i,
            is_outro=False,
            has_website_snapshot=has_site_url,
            motion_template=motion_template,
            aspect_ratio="9:16" if canvas_h > canvas_w else "16:9",
        )
        print(
            f"[MotionGraphics] scene={i + 1} template_id={eff_tpl_id or 'none'} reason={eff_tpl_reason}",
            flush=True,
        )
        if eff_tpl_id:
            tpl_props = dict(ch.get("template_props") or {}) if isinstance(ch.get("template_props"), dict) else {}
            tpl_props.setdefault("style_preset", eff_tpl_meta.get("style_preset") or shot.get("style_preset") or ch.get("style_preset") or "editorial_light")
            tpl_props.setdefault("language", job_language or "en")
            tpl_props.setdefault("duration_sec", dur)
            tpl_props.setdefault("aspect_ratio", "9:16" if canvas_h > canvas_w else "16:9")
            tpl_props.setdefault("kicker", ch.get("kicker") or shot.get("kicker") or "")
            tpl_props.setdefault(
                "headline",
                sanitize_scene_headline(
                    ch.get("title") or shot.get("scene_title") or "",
                    fallback_narration=str(ch.get("narration") or ch.get("marathi_narration") or ""),
                    fallback_title=str(ch.get("kicker") or shot.get("kicker") or ""),
                ),
            )
            tpl_props.setdefault("hero_stat", ch.get("hero_stat") or shot.get("highlight_stat") or "")
            tpl_props.setdefault("claim_short", ch.get("title") or "")
            tpl_props.setdefault("citation_label", ch.get("citation_label") or "")
            tpl_props.setdefault("source_title", ch.get("source_title") or "")
            tpl_props.setdefault("page_number", ch.get("page_number") or "")
            tpl_props.setdefault("date_label", ch.get("date_label") or "")
            tpl_props.setdefault("highlight_quote", ch.get("highlight_quote") or "")
            tpl_props.setdefault("subtitle", ch.get("subtitle") or shot.get("subtitle") or "")
            if (ch.get("bullets") or shot.get("bullets")) and "bullets" not in tpl_props:
                tpl_props["bullets"] = ch.get("bullets") or shot.get("bullets")
            if ch.get("items") and "items" not in tpl_props:
                tpl_props["items"] = ch.get("items")
            if ch.get("snapshot_data_uri") and "snapshot_data_uri" not in tpl_props:
                tpl_props["snapshot_data_uri"] = ch.get("snapshot_data_uri")
            if ch.get("motif_key") and "motif_key" not in tpl_props:
                tpl_props["motif_key"] = ch.get("motif_key")
            tpl_props.setdefault("brand_name", brand_kit.get("brand_name") if isinstance(brand_kit, dict) else "")
            tpl_props.setdefault("handle", brand_kit.get("handle") if isinstance(brand_kit, dict) else "")
            tpl_props.setdefault("outro_tagline", brand_kit.get("outro_tagline") if isinstance(brand_kit, dict) else "")
            tpl_props.setdefault("primary_color", brand_kit.get("primary_color") if isinstance(brand_kit, dict) else "")
            tpl_props.setdefault("accent_color", brand_kit.get("accent_color") if isinstance(brand_kit, dict) else "")
            tpl_props.setdefault("logo_data_uri", brand_kit.get("logo_url") if isinstance(brand_kit, dict) else "")
            tpl_props.setdefault("scene_label", f"{i + 1:02d}")
            tpl_props.setdefault("scene_index", i + 1)
            tpl_props.setdefault("scene_total", len(chapters))
            if ch.get("hero_label") and "hero_label" not in tpl_props:
                tpl_props["hero_label"] = ch.get("hero_label")
            if ch.get("tags") and "tags" not in tpl_props:
                tpl_props["tags"] = ch.get("tags")
            if "visual_seed" not in tpl_props:
                mt_vseed = (motion_template or {}).get("visual_seed") if isinstance(motion_template, dict) else None
                if mt_vseed is not None:
                    tpl_props["visual_seed"] = int(mt_vseed) & 0x7FFFFFFF
                else:
                    _jid_hint = os.environ.get("JOB_ID") or os.environ.get("GITHUB_RUN_ID") or ""
                    _first_hl = str((chapters[0].get("title") if chapters else "") or "")
                    tpl_props["visual_seed"] = compute_visual_seed(_jid_hint, _first_hl)
            if ch.get("stat_unit") and "stat_unit" not in tpl_props:
                tpl_props["stat_unit"] = ch.get("stat_unit")
            if caption_phrases and "phrases" not in tpl_props:
                tpl_props["phrases"] = caption_phrases
            rendered_seg = render_gsap_template_with_fallback(
                template_id=eff_tpl_id,
                props=tpl_props,
                out_mp4=seg_mp4,
                audio_wav=wav_path,
                width=canvas_w,
                height=canvas_h,
                fps=30,
            )

        if not rendered_seg:
            _req_sp = (
                (motion_template or {}).get("style_preset")
                if isinstance(motion_template, dict)
                else ""
            ) or shot.get("style_preset") or ch.get("style_preset") or ""
            _seg_vp = align_snapshot_visual_preset(
                resolved_preset,
                style_preset=str(_req_sp),
                has_website_snapshot=bool(ch.get("website_url") or ch.get("snapshot_data_uri")),
            )
            _disp_idx = int(chapter_index_arg) if (chapter_index_arg is not None and len(chapters) == 1) else i
            _disp_total = int(orig_total_chapters) if (orig_total_chapters and orig_total_chapters > len(chapters)) else len(chapters)
            seg_html = build_scene_html(
                shot={**ch, **shot},
                theme=theme,
                width=canvas_w,
                height=canvas_h,
                duration=dur,
                scene_start=0.0,
                total_video_duration=dur * max(1, len(chapters)),
                scene_index=_disp_idx,
                total_scenes=_disp_total,
                brand_kit=brand_kit,
                visual_preset=_seg_vp,
                platform_target=resolved_platform,
                caption_phrases=caption_phrases,
            )
            with Playwright2DSession(canvas_w, canvas_h) as sess:
                sess.render_scene_mp4(seg_html, duration=dur, out_mp4=seg_mp4, fps=15, out_fps=30)

        segment_mp4s.append(seg_mp4)
        audio_wavs.append(wav_path)
        words_per_scene.append(scene_words)

        entry: dict = {"index": i, "visual_hash": v_hash, "audio_hash": a_hash, "reused": False}
        if has_nextjs:
            try:
                uploaded = upload_scene_segment_artifacts(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    visual_hash=v_hash,
                    segment_mp4=seg_mp4,
                    audio_wav=wav_path,
                    words_json=words_json,
                )
                entry.update(uploaded)
            except Exception as exc:
                print(f"[SceneCache] Segment {i} upload skipped: {exc}", flush=True)
        index_entries.append(entry)

    outro_mp4: str | None = None
    outro_wav: str | None = None
    if include_outro:
        outro_wav = os.path.join(work_dir, "outro_cache.wav")
        outro_text, bname_outro = resolve_outro_text(
            brand_kit if isinstance(brand_kit, dict) else None,
            language=job_language,
            outro_narration=outro_narration or None,
            prefer_cta=False,
        )
        outro_speaker = tts_speaker or (speaker_resolved_list[0] if speaker_resolved_list else None)
        synthesize_marathi_tts(
            outro_text,
            outro_wav,
            api_key=api_key,
            lang_code=job_language,
            label="outro",
            tts_model=tts_model,
            speaker=outro_speaker,
            pronunciation_overrides=pronunciation_overrides,
            tts_provider=tts_provider,
            voice_gender=voice_gender,
            brand_name=bname_outro,
            brand_pronunciation=brand_pronunciation,
        )
        o_dur = max(3.2, _probe_audio_duration(outro_wav) + 1.20)
        _tts_has_brand_c = bool(bname_outro and bname_outro.lower() in outro_text.lower())
        print(
            f"[OutroAudit] path=cached_2d tts_has_brand={_tts_has_brand_c} visual_matches_tts=True "
            f"outro_len={len(outro_text)} outro_dur={o_dur:.2f}s",
            flush=True,
        )
        outro_mp4 = os.path.join(work_dir, "outro_cache.mp4")
        from engine.gsap_template_renderer import (
            render_gsap_template_with_fallback,
            resolve_scene_motion_template,
        )

        outro_tpl_id, outro_tpl_meta, outro_tpl_reason = resolve_scene_motion_template(
            shot_or_scene={},
            scene_index=len(chapters),
            is_outro=True,
            motion_template=motion_template,
            aspect_ratio="9:16" if canvas_h > canvas_w else "16:9",
        )
        print(
            f"[MotionGraphics] scene=outro template_id={outro_tpl_id or 'none'} reason={outro_tpl_reason}",
            flush=True,
        )
        outro_rendered: str | None = None
        if outro_tpl_id:
            bk_dict = brand_kit if isinstance(brand_kit, dict) else {}
            outro_rendered = render_gsap_template_with_fallback(
                template_id=outro_tpl_id,
                props={
                    "style_preset": outro_tpl_meta.get("style_preset") or "cinematic_dark",
                    "language": job_language or "en",
                    "aspect_ratio": "9:16" if canvas_h > canvas_w else "16:9",
                    "duration_sec": o_dur,
                    "brand_name": str(bk_dict.get("brand_name") or "").strip(),
                    "handle": str(bk_dict.get("handle") or "").strip(),
                    "outro_tagline": outro_text,
                    "primary_color": str(bk_dict.get("primary_color") or "").strip(),
                    "accent_color": str(bk_dict.get("accent_color") or "").strip(),
                    "logo_data_uri": str(bk_dict.get("logo_url") or "").strip(),
                },
                out_mp4=outro_mp4,
                audio_wav=outro_wav,
                width=canvas_w,
                height=canvas_h,
                fps=30,
            )
        if not outro_rendered:
            outro_html = build_outro_html(theme=theme, width=canvas_w, height=canvas_h, duration=o_dur, brand_kit=brand_kit, language=job_language)
            with Playwright2DSession(canvas_w, canvas_h) as sess:
                sess.render_scene_mp4(outro_html, duration=o_dur, out_mp4=outro_mp4, fps=15, out_fps=30)

    from engine.doc_stitcher import stitch_scene_segments_with_post_audio
    out_dir = os.path.dirname(os.path.abspath(output_mp4))
    srt_path = os.path.join(out_dir, f"{job_id or 'final'}.srt")
    stitch_res = stitch_scene_segments_with_post_audio(
        segment_mp4s=segment_mp4s,
        audio_wavs=audio_wavs,
        words_per_scene=words_per_scene,
        planned_shots=planned_shots,
        output_mp4=output_mp4,
        out_srt_path=srt_path,
        theme_name=theme_name,
        bgm_enabled=bgm_enabled,
        pacing_preset=pacing_preset,
        fade_sec=0.25,
        seamless_loop=seamless_loop,
        outro_mp4=outro_mp4,
        outro_wav=outro_wav,
        work_root=work_dir,
    )
    if has_nextjs:
        try:
            upload_segments_index(tenant_id=tenant_id, job_id=job_id, segments=index_entries, work_dir=work_dir)
        except Exception as exc:
            print(f"[SceneCache] segments_index upload skipped: {exc}", flush=True)
    set_scene_cache_metrics(reused_count, scene_index=chapter_index_arg, work_dir=work_dir)
    print(f"[SceneCache] Completed render: reused={reused_count}/{len(chapters)} scenes", flush=True)
    return stitch_res


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Continuous 2D Cinematic Video")
    parser.add_argument("--payload", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--aspect-ratio", choices=["16:9", "9:16"], default=None)
    parser.add_argument("--render-style", default=None)
    parser.add_argument("--theme", default=None)
    parser.add_argument("--pacing-preset", default=None)
    parser.add_argument("--stitch-mode", default=None)
    parser.add_argument("--chapter-manifest-json", default=None)
    parser.add_argument("--chapter-index", type=int, default=None)
    parser.add_argument("--outro-only", action="store_true")
    args = parser.parse_args()

    os.makedirs(WORK_DIR, exist_ok=True)
    init_telemetry(WORK_DIR, reset=True)
    with open(args.payload, "r", encoding="utf-8") as f:
        loaded_payload = json.load(f)
    payload = loaded_payload if isinstance(loaded_payload, dict) else {}
    from engine.job_config import hydrate_payload_from_job_config
    payload = hydrate_payload_from_job_config(payload)
    pdata = payload.get("client_payload") if isinstance(payload.get("client_payload"), dict) else payload

    stitch_mode = str(
        pdata.get("stitch_mode")
        or payload.get("stitch_mode")
        or args.stitch_mode
        or os.environ.get("STITCH_MODE")
        or ""
    ).strip().lower()

    job_mode = str(pdata.get("mode") or payload.get("mode") or "").strip().lower()
    if job_mode == "clipper":
        from engine.clipper import run_clipper_job

        clip_res = run_clipper_job(payload, work_dir=WORK_DIR)
        print(f"[Clipper] Completed {len(clip_res.get('clips') or [])} clip(s).")
        return

    if stitch_mode == "chapter_stitch":
        job_id = str(pdata.get("job_id") or pdata.get("jobId") or payload.get("job_id") or "default").strip()
        tenant_id = str(pdata.get("tenant_id") or pdata.get("tenantId") or payload.get("tenant_id") or "default").strip()
        raw_ar = str(args.aspect_ratio or pdata.get("aspect_ratio") or "16:9")
        aspect_ratio, canvas_w, canvas_h = resolve_canvas_dimensions(raw_ar)
        crossfade_sec = float(pdata.get("crossfade_sec") or 0.0)
        manifest_json = args.chapter_manifest_json or os.environ.get("CHAPTER_MANIFEST_JSON") or None
        print(f"[DocStitch] Starting chapter_stitch for job_id={job_id} ({canvas_w}x{canvas_h}, crossfade={crossfade_sec}s)")
        stitch_res = stitch_documentary_chapters(
            payload=pdata,
            output_mp4=args.output,
            job_id=job_id,
            chapter_manifest_json=manifest_json,
            width=canvas_w,
            height=canvas_h,
            crossfade_sec=crossfade_sec,
            work_root=WORK_DIR,
        )
        with open(os.path.join(WORK_DIR, "render_meta.json"), "w", encoding="utf-8") as mf:
            json.dump(
                {
                    "stitch_mode": "chapter_stitch",
                    "is_stitched_master": True,
                    "chapter_count": stitch_res["chapter_count"],
                    "total_duration_sec": stitch_res["total_duration_sec"],
                    "stitched_cover_path": stitch_res.get("stitched_cover_path") or "",
                    "tenant_id": tenant_id,
                    "aspect_ratio": aspect_ratio,
                    "render_style": "documentary_master",
                },
                mf,
            )
        print(f"[DocStitch] Stitched master saved to {args.output}: {stitch_res}")
        return

    api_key = os.environ.get("SARVAM_API_KEY", "")

    data, script_data, chapters, video_title = extract_chapters(payload)

    _early_style = str(
        script_data.get("render_style") or data.get("render_style") or payload.get("render_style") or ""
    ).strip().lower()
    _early_lang = str(
        script_data.get("ttsLanguageCode")
        or script_data.get("language")
        or data.get("language")
        or payload.get("language")
        or "mr-IN"
    ).strip().lower().split("-")[0]
    _skip_mukta_download = _early_style == "gamma_deck" and _early_lang == "en"
    font_path = os.path.join(WORK_DIR, "Mukta-Bold.ttf")
    if not os.path.isfile(font_path):
        bundled_deva = os.path.join(REPO_ROOT, "assets", "fonts", "NotoSansDevanagari-Bold.ttf")
        if _skip_mukta_download and os.path.isfile(bundled_deva):
            font_path = bundled_deva
        elif _skip_mukta_download:
            font_path = os.path.join(REPO_ROOT, "assets", "fonts", "Inter-Bold.ttf")
        else:
            print("Downloading Marathi font...")
            try:
                urllib.request.urlretrieve(
                    "https://github.com/google/fonts/raw/main/ofl/mukta/Mukta-Bold.ttf",
                    font_path,
                )
            except Exception as exc:
                print(f"Font download failed ({exc}); searching local system Devanagari fonts...", flush=True)
                for cand in (
                    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
                    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
                    "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
                    "C:/Windows/Fonts/Nirmala.ttf",
                    "C:/Windows/Fonts/arial.ttf",
                ):
                    if os.path.isfile(cand):
                        font_path = cand
                        break
                else:
                    try:
                        fc_out = subprocess.check_output(
                            ["fc-match", "Noto Sans Devanagari", "-f", "%{file}"],
                            text=True,
                            timeout=5,
                        ).strip()
                        if fc_out and os.path.isfile(fc_out):
                            font_path = fc_out
                    except Exception:
                        pass

    typeface = skia.Typeface.MakeFromFile(font_path) or skia.Typeface.MakeDefault()
    hb_font, upem = create_hb_font(font_path)
    title_font = skia.Font(typeface, 58)
    badge_font = skia.Font(typeface, 30)

    print("=== INCOMING NEXT.JS PAYLOAD ===")
    print(f"Top-level payload keys: {list(payload.keys())}")
    orig_total_chapters = len(chapters)
    if args.chapter_index is not None:
        if args.chapter_index < 0 or args.chapter_index >= len(chapters):
            raise ValueError(f"--chapter-index {args.chapter_index} out of range for {len(chapters)} chapters")
        ch_sel = dict(chapters[args.chapter_index])
        ch_sel.setdefault("chapter_index", args.chapter_index)
        chapters = [ch_sel]
    apply_chapter_enhancements(chapters, data, script_data)
    _manifest_style = str(
        script_data.get("render_style") or data.get("render_style") or payload.get("render_style") or ""
    ).strip()
    render_style, requested_theme = resolve_render_style_and_theme(
        payload=payload,
        data=data,
        script_data=script_data,
        cli_render_style=_manifest_style or args.render_style,
        cli_theme=args.theme,
        env_render_style=None if _manifest_style else os.environ.get("RENDER_STYLE"),
        env_theme=os.environ.get("VIDEO_THEME"),
    )
    theme_name, theme = resolve_theme(
        data,
        script_data,
        chapters,
        video_title=video_title,
        explicit_theme_override=None if requested_theme == "auto" else requested_theme,
    )
    pacing_preset = resolve_pacing_preset(
        payload=payload,
        data=data,
        script_data=script_data,
        render_style=render_style,
        cli_pacing_preset=args.pacing_preset,
        env_pacing_preset=os.environ.get("PACING_PRESET"),
    )
    raw_ar = (
        args.aspect_ratio
        or script_data.get("aspect_ratio")
        or script_data.get("aspectRatio")
        or data.get("aspect_ratio")
        or data.get("aspectRatio")
        or payload.get("aspect_ratio")
        or payload.get("aspectRatio")
        or "16:9"
    )
    aspect_ratio, canvas_w, canvas_h = resolve_canvas_dimensions(raw_ar)
    brand_kit = resolve_brand_kit(payload, theme)
    course_meta = parse_course_meta(payload)
    ugc_config = resolve_ugc_config(payload, data, script_data, brand_kit=brand_kit)
    fal_api_key = resolve_fal_api_key(payload, ugc_config=ugc_config)
    job_id = str(payload.get("job_id") or payload.get("jobId") or data.get("job_id") or "default").strip()
    try:
        from engine.progress import report as report_progress
        report_progress("started", 0, {"render_style": render_style, "aspect_ratio": aspect_ratio, "chapters": len(chapters)}, job_id=job_id)
    except Exception:
        pass
    if args.outro_only:
        from engine.compositor import render_outro_only_mp4
        outro_narration = str(
            script_data.get("outro_narration")
            or script_data.get("outro_cta")
            or data.get("outro_narration")
            or payload.get("outro_narration")
            or ""
        ).strip() or None
        job_language = str(
            script_data.get("ttsLanguageCode")
            or script_data.get("language")
            or data.get("ttsLanguageCode")
            or data.get("language")
            or payload.get("language")
            or "mr-IN"
        ).strip()
        tts_provider = resolve_tts_provider({**payload, "data": data, "script_data": script_data, "brand_kit": brand_kit})
        voice_gender = str(script_data.get("voice_gender") or data.get("voice_gender") or payload.get("voice_gender") or "").strip().lower() or None
        tts_model = str(script_data.get("tts_model") or data.get("tts_model") or payload.get("tts_model") or "").strip() or None
        tts_speaker = str(
            script_data.get("speaker")
            or script_data.get("tts_speaker")
            or script_data.get("voice_id")
            or script_data.get("sarvam_speaker")
            or data.get("speaker")
            or data.get("tts_speaker")
            or data.get("voice_id")
            or payload.get("speaker")
            or payload.get("tts_speaker")
            or payload.get("voice_id")
            or ""
        ).strip() or None
        brand_pronunciation = str(
            script_data.get("brand_pronunciation") or data.get("brand_pronunciation") or payload.get("brand_pronunciation") or ""
        ).strip()
        outro_res = render_outro_only_mp4(
            theme=theme,
            canvas_w=canvas_w,
            canvas_h=canvas_h,
            work_dir=WORK_DIR,
            output_mp4=args.output,
            brand_kit=brand_kit,
            outro_narration=outro_narration,
            language=job_language,
            tts_provider=tts_provider,
            voice_gender=voice_gender,
            tts_model=tts_model,
            tts_speaker=tts_speaker,
            brand_pronunciation=brand_pronunciation,
        )
        print(f"[OutroOnly] Saved outro to {args.output}: {outro_res}")
        return
    covers = generate_job_covers(
        payload=payload,
        video_title=video_title,
        chapters=chapters,
        theme=theme,
        brand_kit=brand_kit,
        aspect_ratio=aspect_ratio,
        work_dir=WORK_DIR,
        course_meta=course_meta,
    )
    brand_pronunciation = str(
        script_data.get("brand_pronunciation") or data.get("brand_pronunciation") or payload.get("brand_pronunciation") or ""
    ).strip()
    presenter_name_root = str(
        script_data.get("presenter_name")
        or script_data.get("presenterName")
        or data.get("presenter_name")
        or data.get("presenterName")
        or payload.get("presenter_name")
        or payload.get("presenterName")
        or ""
    ).strip()
    raw_inc_outro = (
        script_data.get("include_outro")
        if "include_outro" in script_data
        else (data.get("include_outro") if "include_outro" in data else payload.get("include_outro", True))
    )
    include_outro = False if (args.chapter_index is not None or str(raw_inc_outro).strip().lower() in ("false", "0", "no") or raw_inc_outro is False) else True
    tts_provider = resolve_tts_provider({**payload, "data": data, "script_data": script_data, "brand_kit": brand_kit})
    _tts_cfg_ctx = {**payload, "data": data, "script_data": script_data, "brand_kit": brand_kit}
    edge_voice_override = resolve_edge_voice(
        language=str(script_data.get("ttsLanguageCode") or script_data.get("language") or data.get("language") or payload.get("language") or "en"),
        voice_gender=str(script_data.get("voice_gender") or data.get("voice_gender") or payload.get("voice_gender") or "").strip().lower() or None,
        payload_or_config=_tts_cfg_ctx,
    )
    edge_prosody_enabled = bool(
        script_data.get("edge_prosody_enabled", data.get("edge_prosody_enabled", payload.get("edge_prosody_enabled", True)))
    )
    budget_degraded = bool(
        pdata.get("budget_degraded")
        or script_data.get("budget_degraded")
        or data.get("budget_degraded")
        or (os.environ.get("BUDGET_DEGRADED") or "").strip().lower() in ("1", "true", "yes")
    )
    if budget_degraded:
        tts_provider = "edge_tts"
        os.environ["BUDGET_DEGRADED"] = "1"
        try:
            from engine.telemetry import add_fallback, set_degraded_by_budget, set_tts_provider
            set_degraded_by_budget(True, WORK_DIR)
            set_tts_provider("edge-tts", WORK_DIR)
            add_fallback("budget_degraded_mode", WORK_DIR)
        except Exception:
            pass
    voice_gender = str(
        script_data.get("voice_gender") or data.get("voice_gender") or payload.get("voice_gender") or ""
    ).strip().lower() or None
    tts_model = str(
        script_data.get("tts_model") or data.get("tts_model") or payload.get("tts_model") or ""
    ).strip() or None
    tts_speaker = str(
        script_data.get("speaker")
        or script_data.get("tts_speaker")
        or script_data.get("voice_id")
        or script_data.get("sarvam_speaker")
        or data.get("speaker")
        or data.get("tts_speaker")
        or data.get("voice_id")
        or payload.get("speaker")
        or payload.get("tts_speaker")
        or payload.get("voice_id")
        or ""
    ).strip() or None
    speaker_voices = (
        script_data.get("speaker_voices")
        or data.get("speaker_voices")
        or payload.get("speaker_voices")
    )
    hybrid_charts = detect_hybrid_chart_shots(chapters)
    tenant_id = str(payload.get("tenant_id") or payload.get("tenantId") or data.get("tenant_id") or "default").strip()
    presenter_mode = str(
        script_data.get("presenter_mode") or data.get("presenter_mode") or payload.get("presenter_mode") or ""
    ).strip().lower()
    explicit_synthetic = bool(
        script_data.get("contains_synthetic_media")
        or data.get("contains_synthetic_media")
        or payload.get("contains_synthetic_media")
    )
    raw_style_hint = str(
        (ugc_config.get("primary_avatar") or {}).get("style_hint")
        or script_data.get("style_hint")
        or ""
    ).strip().lower()
    raw_style_input = str(
        script_data.get("render_style") or data.get("render_style") or payload.get("render_style") or ""
    ).strip().lower()
    is_cartoon_or_2d = (
        render_style == "2d_animation"
        or raw_style_input == "cartoon_ugc"
        or raw_style_hint in ("3d_cartoon", "cartoon", "2d_vector")
        or presenter_mode in ("2d_vector", "cartoon", "2d_cartoon", "3d_cartoon")
    )
    contains_synthetic_media = bool(
        not is_cartoon_or_2d
        and (presenter_mode == "ugc_clone" or render_style == "ugc_clone" or explicit_synthetic)
    )
    synthetic_media_label = str(
        script_data.get("synthetic_media_label")
        or data.get("synthetic_media_label")
        or payload.get("synthetic_media_label")
        or "AI-Generated Presenter"
    ).strip() or "AI-Generated Presenter"
    print(f"[Engine] Resolved render_style={render_style} theme={theme_name} pacing_preset={pacing_preset} synthetic_media={contains_synthetic_media} chart_scenes={list(hybrid_charts.keys())}")
    with open(os.path.join(WORK_DIR, "render_meta.json"), "w", encoding="utf-8") as mf:
        json.dump(
            {
                "tenant_id": tenant_id,
                "aspect_ratio": aspect_ratio,
                "render_style": render_style,
                "theme": theme_name,
                "pacing_preset": pacing_preset,
                "thumbnail_path": covers.get("thumbnail_path"),
                "reel_cover_path": covers.get("reel_cover_path"),
                "contains_synthetic_media": contains_synthetic_media,
            },
            mf,
        )
    data_cards = extract_data_cards(payload, data, script_data)
    style_name = str(
        script_data.get("style") or data.get("style") or payload.get("style") or ""
    ).strip().lower()
    is_data_explainer = (style_name == "data_explainer") or bool(data_cards)
    if is_data_explainer and not data_cards:
        data_cards = {"source_badge": str(video_title or "Verified Explainer")}
    default_series = script_data.get("series_title") or data.get("series_title")
    default_part = script_data.get("part_number") or data.get("part_number")
    print(f"Normalized data keys: {list(data.keys())}")
    print(
        f"Using theme: {theme_name} | Style: {style_name or 'default'} | Render style: {render_style} "
        f"| Aspect ratio: {aspect_ratio} ({canvas_w}x{canvas_h}) | Total parsed chapters: {len(chapters)}"
    )

    # 1. Synthesize all chapter audio tracks and build master timeline
    set_scene_cache_metrics(0, scene_index=args.chapter_index, work_dir=WORK_DIR)
    parent_job_id = str(
        pdata.get("parent_job_id")
        or pdata.get("parentJobId")
        or script_data.get("parent_job_id")
        or script_data.get("parentJobId")
        or ""
    ).strip() or None
    parent_segments_index_url = str(
        pdata.get("parent_segments_index_url")
        or pdata.get("segments_index_url")
        or script_data.get("segments_index_url")
        or ""
    ).strip() or None
    use_scene_cache = bool(
        parent_job_id
        or pdata.get("use_scene_cache")
        or script_data.get("use_scene_cache")
    )
    _cache_use_stock_broll = bool(
        script_data.get("use_stock_broll")
        or data.get("use_stock_broll")
        or payload.get("use_stock_broll")
    )
    _raw_pron_cache = (
        (brand_kit.get("pronunciation_overrides") if isinstance(brand_kit, dict) else None)
        or script_data.get("pronunciation_overrides")
        or data.get("pronunciation_overrides")
        or payload.get("pronunciation_overrides")
    )
    _cache_pron_overrides = _raw_pron_cache if isinstance(_raw_pron_cache, (dict, list)) else None
    if use_scene_cache and render_style != "gamma_deck" and (render_style in ("2d_animation", "25d_cutaway") or (render_style == "hybrid" and not _cache_use_stock_broll)):
        job_language = str(
            script_data.get("ttsLanguageCode")
            or script_data.get("language")
            or script_data.get("language_code")
            or data.get("ttsLanguageCode")
            or data.get("language")
            or payload.get("language")
            or "mr-IN"
        ).strip()
        seamless_loop = bool(script_data.get("seamless_loop") or data.get("seamless_loop") or payload.get("seamless_loop"))
        platform_target = str(script_data.get("platform_target") or data.get("platform_target") or payload.get("platform_target") or "universal").strip().lower()
        outro_narration = str(script_data.get("outro_narration") or data.get("outro_narration") or payload.get("outro_narration") or "").strip()
        visual_preset = str(script_data.get("visual_preset") or data.get("visual_preset") or payload.get("visual_preset") or "auto").strip()
        bgm_enabled = bool(script_data.get("bgm_enabled", data.get("bgm_enabled", payload.get("bgm_enabled", True))))
        top_motion_template = (
            script_data.get("motion_template")
            or data.get("motion_template")
            or payload.get("motion_template")
        )
        cached_res = _run_scene_cached_2d_pipeline(
            chapters=chapters,
            theme_name=theme_name,
            theme=theme,
            brand_kit=brand_kit,
            aspect_ratio=aspect_ratio,
            canvas_w=canvas_w,
            canvas_h=canvas_h,
            work_dir=WORK_DIR,
            output_mp4=args.output,
            job_id=job_id,
            tenant_id=tenant_id,
            parent_job_id=parent_job_id,
            parent_segments_index_url=parent_segments_index_url,
            job_language=job_language,
            tts_provider=tts_provider,
            voice_gender=voice_gender,
            tts_model=tts_model,
            tts_speaker=tts_speaker,
            speaker_voices=speaker_voices if isinstance(speaker_voices, dict) else None,
            pronunciation_overrides=_cache_pron_overrides,
            brand_pronunciation=brand_pronunciation,
            bgm_enabled=bgm_enabled,
            pacing_preset=pacing_preset,
            visual_preset=visual_preset,
            seamless_loop=seamless_loop,
            platform_target=platform_target,
            include_outro=include_outro,
            outro_narration=outro_narration,
            chapter_index_arg=args.chapter_index,
            api_key=api_key,
            motion_template=top_motion_template if isinstance(top_motion_template, dict) else None,
            orig_total_chapters=orig_total_chapters,
        )
        srt_out = str(cached_res.get("srt_path") or "").strip()
        if srt_out and os.path.isfile(srt_out):
            meta_file = os.path.join(WORK_DIR, "render_meta.json")
            try:
                meta_d = json.load(open(meta_file, encoding="utf-8")) if os.path.isfile(meta_file) else {}
                meta_d["srt_path"] = srt_out
                json.dump(meta_d, open(meta_file, "w", encoding="utf-8"))
            except Exception:
                pass
        return

    try:
        from engine.progress import report as report_progress
        report_progress("tts", 0, {"chapters": len(chapters)}, job_id=job_id)
    except Exception:
        pass
    audio_files: list[str] = []
    timeline_items: list[dict] = []
    used_urls: set[str] = set()
    cursor_sec = 0.0

    job_language = resolve_job_language(payload, data, script_data)
    target_lang_meta = str(
        script_data.get("target_language") or data.get("target_language") or payload.get("target_language") or job_language
    ).strip()
    resolve_devanagari_font_path(target_lang_meta)
    locked_terms = (
        script_data.get("locked_terms")
        or data.get("locked_terms")
        or payload.get("locked_terms")
    )
    reuse_visuals = bool(
        script_data.get("reuse_visuals")
        or data.get("reuse_visuals")
        or payload.get("reuse_visuals")
    )
    source_visual_assets = (
        script_data.get("source_visual_assets")
        or data.get("source_visual_assets")
        or payload.get("source_visual_assets")
    )
    raw_pron = (
        (brand_kit.get("pronunciation_overrides") if isinstance(brand_kit, dict) else None)
        or script_data.get("pronunciation_overrides")
        or data.get("pronunciation_overrides")
        or payload.get("pronunciation_overrides")
    )
    pronunciation_overrides = merge_locked_terms_into_pronunciation(
        raw_pron if isinstance(raw_pron, (dict, list)) else None,
        locked_terms if isinstance(locked_terms, list) else None,
        job_language,
    )
    use_stock_broll = bool(
        script_data.get("use_stock_broll")
        or data.get("use_stock_broll")
        or payload.get("use_stock_broll")
    )
    first_body_speaker: str | None = None
    reset_edge_voice_lock()
    for i, chapter in enumerate(chapters):
        scene_title = str(
            chapter.get("scene") or chapter.get("title") or f"प्रकरण {i + 1}"
        )
        raw_display_narration = str(
            chapter.get("marathi_narration")
            or chapter.get("narration")
            or chapter.get("script")
            or ""
        ).strip()
        narration = sanitize_tts_text(raw_display_narration)
        # Dedupe closing CTA on final body scene when Branded Outro Card will speak it
        if i == len(chapters) - 1 and len(chapters) > 1 and (brand_kit.get("brand_name") or brand_kit.get("outro_tagline")):
            stripped_n = re.sub(
                r"(?:\s*(?:Follow\s+[^.!?]*?(?:for\s+daily\s+updates|for\s+more\s+insights|for\s+updates)[.!?]?|दररोज[^\u0964.!?]*फॉलो\s*करा[\u0964.!?]?|दैनिक[^\u0964.!?]*फॉलो\s*करें[\u0964.!?]?))\s*$",
                "",
                narration,
                flags=re.IGNORECASE,
            ).strip()
            if len(stripped_n) >= 12:
                narration = stripped_n
        if presenter_name_root and not chapter.get("presenter_name"):
            chapter["presenter_name"] = presenter_name_root
        map_location = chapter.get("map_location") or chapter.get("location")
        custom_image_url = chapter.get("custom_image_url") or chapter.get("image_url")
        highlight_stat = chapter.get("highlight_stat") or chapter.get("stamp_text")
        wiki_query = str(
            chapter.get("wiki_image_search")
            or chapter.get("image_search")
            or chapter.get("keyword")
            or ""
        )

        if render_style == "gamma_deck":
            print(
                f"Chapter {i}: keys={list(chapter.keys())}, "
                f"scene={scene_title!r}, narration_chars={len(narration)}, "
                f"custom_image_url={custom_image_url!r}, highlight_stat={highlight_stat!r}"
            )
        else:
            print(
                f"Chapter {i}: keys={list(chapter.keys())}, "
                f"scene={scene_title!r}, narration_chars={len(narration)}, "
                f"custom_image_url={custom_image_url!r}, highlight_stat={highlight_stat!r}, "
                f"wiki_image_search={wiki_query!r}, map_location={map_location!r}"
            )

        raw_scene_speaker = str(chapter.get("speaker") or chapter.get("voice_speaker") or "").strip()
        speaker_role, resolved_voice = resolve_scene_speaker(
            scene_speaker=raw_scene_speaker,
            speaker_voices=speaker_voices if isinstance(speaker_voices, dict) else None,
            fallback_speaker=tts_speaker,
        )
        if first_body_speaker is None and resolved_voice:
            first_body_speaker = resolved_voice
        prev_pinned = get_pinned_edge_voice()
        audio_file = get_sarvam_audio(
            narration,
            i,
            api_key,
            tts_model=tts_model,
            speaker=resolved_voice,
            speaker_slot=str(chapter.get("speaker_slot") or "primary"),
            ugc_config=ugc_config if render_style == "ugc_clone" else None,
            lang_code=job_language,
            pronunciation_overrides=_cache_pron_overrides,
            tts_provider=tts_provider,
            voice_gender=voice_gender,
            brand_name=brand_kit.get("brand_name", ""),
            brand_pronunciation=brand_pronunciation,
            edge_voice=edge_voice_override,
            scene_role=scene_title,
            chapter_idx=i,
            total_chapters=len(chapters),
            edge_prosody_enabled=edge_prosody_enabled,
        )
        curr_pinned = get_pinned_edge_voice()
        if not prev_pinned and curr_pinned:
            resynth_count = 0
            if i > 0:
                new_cursor = 0.0
                for prev_idx in range(i):
                    prev_item = timeline_items[prev_idx]
                    prev_ch = prev_item["scene_data"]
                    prev_speaker = str(prev_ch.get("speaker") or prev_ch.get("voice_speaker") or "").strip()
                    _, prev_voice = resolve_scene_speaker(
                        scene_speaker=prev_speaker,
                        speaker_voices=speaker_voices if isinstance(speaker_voices, dict) else None,
                        fallback_speaker=tts_speaker,
                    )
                    re_wav = get_sarvam_audio(
                        prev_item["narration"],
                        prev_idx,
                        api_key,
                        tts_model=tts_model,
                        speaker=prev_voice,
                        speaker_slot=str(prev_ch.get("speaker_slot") or "primary"),
                        ugc_config=ugc_config if render_style == "ugc_clone" else None,
                        lang_code=job_language,
                        pronunciation_overrides=_cache_pron_overrides,
                        tts_provider=tts_provider,
                        voice_gender=voice_gender,
                        brand_name=brand_kit.get("brand_name", ""),
                        brand_pronunciation=brand_pronunciation,
                    )
                    if pacing_preset == "zack_explainer":
                        re_wav = tighten_wav_silence(re_wav)
                    re_dur = get_audio_duration(re_wav)
                    audio_files[prev_idx] = re_wav
                    prev_item["duration"] = re_dur
                    prev_item["start_sec"] = new_cursor
                    prev_item["end_sec"] = new_cursor + re_dur
                    new_cursor += re_dur
                    resynth_count += 1
                cursor_sec = new_cursor
            print(
                f"[TTS-VoiceLock] pinned={curr_pinned} reason=primary_exhausted resynthesized={resynth_count}",
                flush=True,
            )
        if pacing_preset == "zack_explainer":
            audio_file = tighten_wav_silence(audio_file)
        duration = get_audio_duration(audio_file)
        audio_files.append(audio_file)

        has_structured_scene = bool(
            chapter.get("visual_type")
            or chapter.get("visual_icon_type")
            or chapter.get("bullets")
            or chapter.get("points")
            or chapter.get("website_url")
            or chapter.get("snapshot_url")
        )
        if custom_image_url:
            skia_img = fetch_chapter_image(
                index=i,
                custom_image_url=custom_image_url,
                wiki_query=wiki_query,
                map_location=map_location,
                scene_title=scene_title,
                video_title=video_title,
                excluded_urls=used_urls,
            )
        elif use_stock_broll and not has_structured_scene and render_style not in ("2d_animation", "25d_cutaway", "ugc_clone", "gamma_deck"):
            skia_img = fetch_chapter_image(
                index=i,
                custom_image_url=None,
                wiki_query=wiki_query,
                map_location=map_location,
                scene_title=scene_title,
                video_title=video_title,
                excluded_urls=used_urls,
            )
        else:
            skia_img = None

        start_sec = cursor_sec
        end_sec = cursor_sec + duration
        cursor_sec = end_sec
        print(f"Chapter {i}: timeline [{start_sec:.2f}s -> {end_sec:.2f}s] ({duration:.2f}s)")

        timeline_items.append(
            {
                "index": i,
                "scene": scene_title,
                "narration": narration,
                "display_narration": raw_display_narration,
                "map_location": map_location,
                "highlight_stat": highlight_stat,
                "vector_graphic": chapter.get("vector_graphic"),
                "data_cards": data_cards if is_data_explainer else None,
                "part_number": chapter.get("part_number") if chapter.get("part_number") is not None else default_part,
                "series_title": chapter.get("series_title") or default_series,
                "skia_img": skia_img,
                "scene_data": chapter,
                "speaker_role": speaker_role,
                "duration": duration,
                "start_sec": start_sec,
                "end_sec": end_sec,
            }
        )

    master_audio_path = os.path.join(WORK_DIR, "master_narration.wav")
    build_master_audio(audio_files, master_audio_path)

    # Synthesize and mix procedural SFX beneath narration
    whoosh_path, stamp_path = ensure_sfx_assets(WORK_DIR)
    sfx_events: list[tuple[str, float, float]] = []
    for idx, item in enumerate(timeline_items):
        if format_map_location(item.get("map_location")) or item.get("highlight_stat"):
            sfx_events.append((stamp_path, item["start_sec"] + 0.5, 0.20))
        if idx < len(timeline_items) - 1:
            sfx_events.append((whoosh_path, max(0.0, item["end_sec"] - 0.6), 0.19))

    master_mix_path = os.path.join(WORK_DIR, "master_mix.wav")
    final_audio_path = mix_master_audio(master_audio_path, sfx_events, master_mix_path)
    def _finalize_with_course_slates(body_mp4_path: str) -> None:
        # Parallel chapter chunks are stitched later and must never attach intro/outro slates mid-video
        if args.chapter_index is not None:
            return
        if course_meta:
            with telemetry_stage("slides_ms", WORK_DIR):
                slates = render_lesson_slates(
                    course_meta=course_meta,
                    theme=theme,
                    brand_kit=brand_kit,
                    width=canvas_w,
                    height=canvas_h,
                    work_dir=WORK_DIR,
                )
            if slates.get("intro_mp4") or slates.get("outro_mp4"):
                body_tmp = os.path.join(WORK_DIR, "lesson_body_noslates.mp4")
                os.replace(body_mp4_path, body_tmp)
                with telemetry_stage("render_ms", WORK_DIR):
                    splice_course_slates_onto_video(
                        body_mp4=body_tmp,
                        intro_mp4=slates.get("intro_mp4"),
                        outro_mp4=slates.get("outro_mp4"),
                        width=canvas_w,
                        height=canvas_h,
                        out_mp4=body_mp4_path,
                        work_dir=WORK_DIR,
                        fade_sec=0.25,
                    )
        if contains_synthetic_media:
            with telemetry_stage("render_ms", WORK_DIR):
                burn_synthetic_media_badge(
                    input_mp4=body_mp4_path,
                    output_mp4=body_mp4_path,
                    label=synthetic_media_label,
                    width=canvas_w,
                    height=canvas_h,
                    work_dir=WORK_DIR,
                )

    bgm_enabled = bool(data.get("bgm_enabled", True))
    if render_style == "ugc_clone":
        with telemetry_stage("render_ms", WORK_DIR):
            result_ugc = render_ugc_clone_video(
                timeline_items=timeline_items,
                audio_files=audio_files,
                theme_name=theme_name,
                theme=theme,
                canvas_w=canvas_w,
                canvas_h=canvas_h,
                work_dir=WORK_DIR,
                master_audio_path=master_audio_path,
                output_mp4=args.output,
                ugc_config=ugc_config,
                fal_api_key=fal_api_key,
                job_id=job_id,
                bgm_enabled=bgm_enabled,
                brand_kit=brand_kit,
                pacing_preset=pacing_preset,
            )
        _finalize_with_course_slates(args.output)
        print(f"Final ugc_clone video saved to {args.output}: {result_ugc}")
        return

    if render_style == "gamma_deck":
        gamma_key = resolve_gamma_api_key(payload)
        gamma_opts = extract_gamma_options(payload)
        with telemetry_stage("slides_ms", WORK_DIR):
            png_cards = generate_gamma_deck_pngs(
                video_title=video_title,
                chapters=chapters,
                aspect_ratio=aspect_ratio,
                gamma_api_key=gamma_key,
                work_dir=WORK_DIR,
                theme=theme,
                brand_kit=brand_kit,
                gamma_template_id=gamma_opts["gamma_template_id"],
                gamma_theme_id=gamma_opts.get("gamma_theme_id", ""),
                gamma_theme_hint=gamma_opts["gamma_theme_hint"],
                detected_subject=gamma_opts["detected_subject"],
                gamma_subject_config=gamma_opts["gamma_subject_config"],
                language=gamma_opts["language"],
                language_code=gamma_opts["language_code"],
                image_source=gamma_opts["image_source"],
            )
        gamma_logo_path = None
        if isinstance(brand_kit, dict):
            raw_logo = str(brand_kit.get("logo_path") or brand_kit.get("logo_url") or "").strip()
            if raw_logo and os.path.isfile(raw_logo):
                gamma_logo_path = raw_logo
        from engine.gamma_deck import resolve_logo_backdrop
        gamma_backdrop = resolve_logo_backdrop(brand_kit if isinstance(brand_kit, dict) else {}, payload)
        gamma_locked_facts = (
            script_data.get("locked_facts")
            or data.get("locked_facts")
            or payload.get("locked_facts")
            or []
        )
        if not isinstance(gamma_locked_facts, list):
            gamma_locked_facts = []
        b_intro = bool(course_meta.get("include_intro_slate")) if course_meta else False
        b_outro = bool(course_meta.get("include_outro_bridge")) if course_meta else False
        b_reason = "ok" if course_meta else "no_course_meta_or_flags"
        if course_meta and not b_intro and not b_outro:
            b_reason = "intro_and_outro_disabled_by_flag"
        intro_offset_sec = 2.8 if b_intro else 0.0
        with telemetry_stage("render_ms", WORK_DIR):
            result_gamma = render_gamma_deck_video(
                png_cards=png_cards,
                timeline_items=timeline_items,
                theme_name=theme_name,
                theme=theme,
                canvas_w=canvas_w,
                canvas_h=canvas_h,
                work_dir=WORK_DIR,
                master_audio_path=master_audio_path,
                output_mp4=args.output,
                bgm_enabled=bgm_enabled,
                pacing_preset=pacing_preset,
                brand_logo_path=gamma_logo_path,
                brand_kit=brand_kit if isinstance(brand_kit, dict) else {},
                logo_backdrop=gamma_backdrop,
                locked_facts=gamma_locked_facts,
                intro_offset_sec=intro_offset_sec,
            )
        print(f"[GammaDeck] Bookends: intro={b_intro} outro={b_outro} reason={b_reason}", flush=True)
        _finalize_with_course_slates(args.output)
        # Re-measure actual rendered intro slate, outro slate & final.mp4 durations so SRT matches bookends
        actual_intro_offset = 0.0
        actual_outro_dur = 0.0
        body_video_dur = float(result_gamma.get("total_duration") or 0.0)
        final_video_dur = body_video_dur
        try:
            from engine.doc_stitcher import _probe_duration
            if os.path.isfile(args.output):
                final_video_dur = _probe_duration(args.output)
            intro_slate_p = os.path.join(WORK_DIR, "course_norm_0.mp4")
            if b_intro and os.path.isfile(intro_slate_p):
                actual_intro_offset = max(0.0, _probe_duration(intro_slate_p) - 0.25)
            outro_slate_p = os.path.join(WORK_DIR, "outro_bridge.mp4")
            if b_outro and os.path.isfile(outro_slate_p):
                actual_outro_dur = max(0.0, _probe_duration(outro_slate_p) - 0.25)
        except Exception:
            actual_intro_offset = max(0.0, intro_offset_sec - 0.25) if b_intro else 0.0
        max_srt_end = max(0.5, final_video_dur - actual_outro_dur + 0.35) if final_video_dur > 0 else None
        srt_out = os.path.join(WORK_DIR, "captions.srt")
        srt_written = False
        try:
            from engine.gamma_deck import burn_srt_onto_video, resolve_burn_captions, write_gamma_srt
            srt_written = write_gamma_srt(
                timeline_items, srt_out, intro_offset_sec=actual_intro_offset, max_end_sec=max_srt_end
            )
            burn_requested = resolve_burn_captions(
                {**payload, "data": data, "script_data": script_data, "course_meta": course_meta, "brand_kit": brand_kit}
            )
        except Exception as srt_exc:
            burn_requested = False
            print(f"[GammaDeck] SRT rewrite skipped ({type(srt_exc).__name__})")
        captions_burned = False
        if burn_requested and srt_written and os.path.isfile(srt_out):
            captions_burned, _ = burn_srt_onto_video(
                args.output, srt_out, args.output, lang=gamma_opts["language_code"]
            )
        try:
            meta_p = os.path.join(WORK_DIR, "render_meta.json")
            meta_d = json.load(open(meta_p, "r", encoding="utf-8")) if os.path.isfile(meta_p) else {}
            if srt_written and os.path.isfile(srt_out):
                meta_d["srt_path"] = srt_out
            meta_d["captions_burned"] = bool(captions_burned)
            meta_d["tts_voice"] = str(edge_voice_override if tts_provider == "edge_tts" else (tts_speaker or "default"))
            if body_video_dur > 0:
                meta_d["body_duration"] = round(body_video_dur, 2)
            if final_video_dur > 0:
                meta_d["final_duration"] = round(final_video_dur, 2)
                meta_d["total_duration"] = round(final_video_dur, 2)
            with open(meta_p, "w", encoding="utf-8") as mf:
                json.dump(meta_d, mf, indent=2)
        except Exception:
            pass
        try:
            import tts_sarvam as _ts_mod
            _s_reason = getattr(_ts_mod, "LAST_SARVAM_REASON", "none")
            _r_tenant = int(getattr(_ts_mod, "LAST_TENANT_RULES_TOTAL", 0))
            _r_dict = int(getattr(_ts_mod, "LAST_RULES_TOTAL", 0))
            _r_skipped = int(getattr(_ts_mod, "LAST_RULES_SKIPPED", 0))
        except Exception:
            _s_reason, _r_tenant, _r_dict, _r_skipped = "none", 0, 0, 0
        _tpl_status = str(result_gamma.get("template_status") or "no_template_configured")
        _text_mode = str(result_gamma.get("text_mode") or "preserve")
        _cfg_bd = result_gamma.get("logo_backdrop", gamma_backdrop)
        _app_bd = result_gamma.get("logo_backdrop_applied", _cfg_bd)
        _resolved_qa_voice = (
            resolve_edge_voice(language=gamma_opts["language_code"], voice_gender=voice_gender, edge_voice=edge_voice_override, payload_or_config=_tts_cfg_ctx)
            if tts_provider == "edge_tts"
            else str(tts_speaker or "default")
        )
        print(
            f"[RenderQA] path=gamma_deck lang={gamma_opts['language_code']} "
            f"tts_provider={tts_provider} tts_voice={_resolved_qa_voice} edge_prosody={'enabled' if edge_prosody_enabled else 'flat'} "
            f"sarvam_reason={_s_reason} rules_total={_r_tenant}(dict={_r_dict}) rules_skipped={_r_skipped} "
            f"logo_backdrop={_cfg_bd}(applied={_app_bd}) "
            f"watermark={result_gamma.get('watermark', False)} gamma_condensed={_text_mode != 'preserve'} "
            f"template_status={_tpl_status} srt_written={srt_written} captions_burned={captions_burned} "
            f"intro_offset={actual_intro_offset:.2f} final_duration={final_video_dur:.2f} "
            f"overlays={result_gamma.get('overlays_applied', 0)} intro={b_intro} outro={b_outro}",
            flush=True,
        )
        summary_gamma = {**result_gamma, "final_duration": round(final_video_dur, 2), "captions_burned": bool(captions_burned)}
        summary_gamma.pop("total_duration", None)
        print(f"Final gamma_deck video saved to {args.output}: {summary_gamma}", flush=True)
        return

    if render_style in ("2d_animation", "25d_cutaway") or (render_style == "hybrid" and not use_stock_broll):
        effective_render_style = "25d_cutaway" if render_style == "25d_cutaway" else "2d_animation"
        requested_visual_preset = str(
            script_data.get("visual_preset")
            or data.get("visual_preset")
            or payload.get("visual_preset")
            or "auto"
        ).strip()
        characters_cfg = (
            script_data.get("characters")
            or data.get("characters")
            or payload.get("characters")
        )
        seamless_loop = bool(
            script_data.get("seamless_loop")
            or data.get("seamless_loop")
            or payload.get("seamless_loop")
        )
        platform_target = str(
            script_data.get("platform_target")
            or data.get("platform_target")
            or payload.get("platform_target")
            or "universal"
        ).strip().lower()
        outro_narration = str(
            script_data.get("outro_narration")
            or data.get("outro_narration")
            or payload.get("outro_narration")
            or ""
        ).strip()
        job_language = str(
            script_data.get("language")
            or data.get("language")
            or payload.get("language")
            or "mr-IN"
        ).strip()
        with telemetry_stage("render_ms", WORK_DIR):
            result_2d = render_2d_animation_video(
                timeline_items=timeline_items,
                audio_files=audio_files,
                theme_name=theme_name,
                theme=theme,
                canvas_w=canvas_w,
                canvas_h=canvas_h,
                work_dir=WORK_DIR,
                master_audio_path=master_audio_path,
                output_mp4=args.output,
                bgm_enabled=bgm_enabled,
                brand_kit=brand_kit,
                render_style=effective_render_style,
                pacing_preset=pacing_preset,
                visual_preset=requested_visual_preset,
                job_id=job_id,
                characters_cfg=characters_cfg if isinstance(characters_cfg, dict) else None,
                seamless_loop=seamless_loop,
                platform_target=platform_target,
                outro_narration=outro_narration,
                language=job_language,
                tts_provider=tts_provider,
                voice_gender=voice_gender,
                tts_model=tts_model,
                tts_speaker=tts_speaker or first_body_speaker,
                brand_pronunciation=brand_pronunciation,
                include_outro=include_outro,
                enable_sfx=(script_data.get("enable_sfx", data.get("enable_sfx", True)) is not False),
                mode=str(script_data.get("mode") or data.get("mode") or payload.get("mode") or "").strip(),
                motion_template=(
                    script_data.get("motion_template")
                    or data.get("motion_template")
                    or payload.get("motion_template")
                    if isinstance(
                        script_data.get("motion_template")
                        or data.get("motion_template")
                        or payload.get("motion_template"),
                        dict,
                    )
                    else None
                ),
            )
        _finalize_with_course_slates(args.output)
        srt_out = str(result_2d.get("srt_path") or "").strip()
        if srt_out and os.path.isfile(srt_out):
            if args.chapter_index is not None:
                ch_srt = os.path.splitext(args.output)[0] + ".srt"
                if os.path.abspath(srt_out) != os.path.abspath(ch_srt):
                    shutil.copyfile(srt_out, ch_srt)
                    srt_out = ch_srt
            meta_file = os.path.join(WORK_DIR, "render_meta.json")
            try:
                meta_d = json.load(open(meta_file, encoding="utf-8")) if os.path.isfile(meta_file) else {}
                meta_d["srt_path"] = srt_out
                json.dump(meta_d, open(meta_file, "w", encoding="utf-8"))
            except Exception:
                pass
        print(f"Final {render_style} video saved to {args.output}: { {k: v for k, v in result_2d.items() if k != 'srt_content'} }")
        return

    broadcast_audio_path = os.path.join(WORK_DIR, "broadcast_master.wav")
    final_audio_path = master_broadcast_audio(
        final_audio_path, theme_name, cursor_sec, broadcast_audio_path, bgm_enabled=bgm_enabled
    )
    broadcast_ebu_path = os.path.join(WORK_DIR, "broadcast_ebu_r128.wav")
    final_audio_path = master_audio_ebu_r128(final_audio_path, broadcast_ebu_path)

    pixabay_key = resolve_pixabay_api_key(payload)
    pexels_key = (os.environ.get("PEXELS_API_KEY") or "").strip()
    has_explicit_graphics = any(ch.get("explicit_graphic") for ch in chapters)
    use_broadcast_broll = bool(
        str(data.get("render_mode") or "").strip().lower() == "broadcast"
        or render_style == "broll"
        or (not is_data_explainer and not has_explicit_graphics)
    )

    if use_broadcast_broll:
        branding = script_data.get("branding") or data.get("branding") or {}
        brand_name = str(
            (branding.get("enterprise_name") if isinstance(branding, dict) else "")
            or data.get("enterprise_name")
            or ""
        ).strip()
        used_pexels_ids: set[str] = set()
        stock_attributions: list[dict] = []
        scene_mp4s: list[str] = []
        scene_durs: list[float] = []
        try:
            from engine.progress import report as report_progress
            report_progress("broll", 0, {"scenes": len(timeline_items)}, job_id=job_id)
        except Exception:
            pass
        reused_broll_count = 0
        from engine.scene_cache import try_reuse_source_visual_asset
        for idx, item in enumerate(timeline_items):
            ch_src = chapters[idx]
            dur = float(item["duration"])
            broll_mp4 = None
            if reuse_visuals and isinstance(source_visual_assets, list):
                reused_local = try_reuse_source_visual_asset(source_visual_assets, idx, WORK_DIR)
                if reused_local:
                    try:
                        fitted_mp4 = os.path.join(WORK_DIR, f"reused_fitted_{idx:02d}.mp4")
                        broll_mp4 = fit_visual_duration_to_audio(
                            reused_local, dur, fitted_mp4, width=canvas_w, height=canvas_h
                        )
                        reused_broll_count += 1
                    except Exception as exc:
                        print(f"[MultilangReuse] Scene {idx} visual fit failed ({exc}); regenerating scene visual.", flush=True)
                        broll_mp4 = None
            if not broll_mp4:
                with telemetry_stage("broll_ms", WORK_DIR):
                    broll_mp4 = fetch_scene_broll(
                        index=idx,
                        scene=ch_src,
                        width=canvas_w,
                        height=canvas_h,
                        duration=dur,
                        theme=theme,
                        work_dir=WORK_DIR,
                        used_ids=used_pexels_ids,
                        fallback_title=video_title,
                        pixabay_api_key=pixabay_key,
                        pexels_api_key=pexels_key,
                        brand_kit=brand_kit,
                        attributions_out=stock_attributions,
                    )
            overlaid_mp4 = os.path.join(WORK_DIR, f"scene_overlaid_{idx}.mp4")
            with telemetry_stage("render_ms", WORK_DIR):
                composite_scene_overlays(
                    broll_mp4=broll_mp4,
                    out_mp4=overlaid_mp4,
                    scene=ch_src,
                    scene_index=idx,
                    total_scenes=len(timeline_items),
                    width=canvas_w,
                    height=canvas_h,
                    duration=dur,
                    theme=theme,
                    brand_name=brand_name,
                    font_path=font_path,
                )
            scene_mp4s.append(overlaid_mp4)
            scene_durs.append(dur)
        if reused_broll_count > 0:
            set_scene_cache_metrics(reused_broll_count, scene_index=args.chapter_index, work_dir=WORK_DIR)

        if stock_attributions:
            meta_file = os.path.join(WORK_DIR, "render_meta.json")
            try:
                meta_d = json.load(open(meta_file, encoding="utf-8")) if os.path.isfile(meta_file) else {}
                meta_d["stock_attributions"] = stock_attributions
                json.dump(meta_d, open(meta_file, "w", encoding="utf-8"))
            except Exception:
                pass

        with telemetry_stage("render_ms", WORK_DIR):
            stitch_scenes_with_xfade(
                scene_mp4s=scene_mp4s,
                durations=scene_durs,
                master_audio_wav=final_audio_path,
                out_mp4=args.output,
                fade_sec=0.35,
            )
        _finalize_with_course_slates(args.output)
        print(f"Final broadcast video saved to {args.output}")
        return

    # 2. Auto-layout chapter cards onto 2D world canvas
    caption_font = skia.Font(typeface, 30 if canvas_h > canvas_w else 32)
    cards = layout_chapter_cards(
        timeline_items, title_font, caption_font, hb_font, upem, canvas_w, canvas_h
    )

    # 3. Render continuous 30fps 2D world canvas with smooth camera transitions
    with telemetry_stage("render_ms", WORK_DIR):
        render_world_canvas(
            cards=cards,
            master_audio_path=final_audio_path,
            total_duration=cursor_sec,
            theme=theme,
            title_font=title_font,
            badge_font=badge_font,
            hb_font=hb_font,
            upem=upem,
            font_path=font_path,
            output_path=args.output,
            canvas_w=canvas_w,
            canvas_h=canvas_h,
        )
    _finalize_with_course_slates(args.output)
    print(f"Final continuous 2D explainer video saved to {args.output}")


def classify_failure(exc: BaseException) -> tuple[str, str]:
    """Map an unhandled render/upload exception to a canonical failure_code and detail."""
    msg = str(exc or "").strip()
    low = msg.lower()
    if ("402" in low and "sarvam" in low) or "sarvam_quota" in low or "insufficient_quota" in low or "payment required" in low:
        code = "TTS_QUOTA"
    elif "tts" in low and ("exhausted" in low or "failed" in low or "edge-tts" in low):
        code = "TTS_FAILED"
    elif "413" in low or "entitytoolarge" in low or "file_too_large" in low:
        code = "FILE_TOO_LARGE"
    elif "signed-upload-url" in low or "signed put" in low or "upload failed" in low or "exhausted retries" in low:
        code = "UPLOAD_FAILED"
    elif "401" in low and ("token" in low or "unauthorized" in low or "webhook" in low or "job-config" in low):
        code = "TOKEN_EXPIRED"
    else:
        code = "UNKNOWN"
    return code, msg[:500]


def _write_failure_artifact(exc: BaseException) -> None:
    try:
        os.makedirs(WORK_DIR, exist_ok=True)
        code, detail = classify_failure(exc)
        with open(os.path.join(WORK_DIR, "failure.json"), "w", encoding="utf-8") as ff:
            json.dump({"failure_code": code, "failure_detail": detail}, ff)
    except Exception:
        pass


if __name__ == "__main__":
    import traceback

    try:
        main()
    except subprocess.CalledProcessError as exc:
        _write_failure_artifact(exc)
        print(f"FATAL subprocess error (rc={exc.returncode}): {exc.cmd}", flush=True)
        if exc.stdout:
            print(f"STDOUT:\n{exc.stdout}", flush=True)
        if exc.stderr:
            print(f"STDERR:\n{exc.stderr}", flush=True)
        print(traceback.format_exc(), flush=True)
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)
    except Exception as exc:
        _write_failure_artifact(exc)
        print(f"FATAL render error: {exc}", flush=True)
        print(traceback.format_exc(), flush=True)
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)
