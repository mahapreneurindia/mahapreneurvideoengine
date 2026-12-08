"""Gamma API v1.0 PNG-zip deck generator with editorial Pillow fallback & Ken Burns video renderer."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageOps

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from overlay_renderer import stitch_scenes_with_xfade  # noqa: E402

from engine.audio_mixer import mix_2d_audio_with_micro_sfx
from engine.course_slates import _hex_to_rgb, _load_devanagari_font, wrap_slate_text

GAMMA_API_BASE = "https://public-api.gamma.app/v1.0"
POLL_INTERVAL_SEC = 5.0
POLL_TIMEOUT_SEC = 240.0  # 4 minutes


def _natural_sort_key(path: str) -> list:
    base = os.path.basename(path)
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", base)]


def resolve_gamma_api_key(payload: dict[str, Any] | None = None) -> str:
    """Resolve GAMMA_API_KEY from payload or environment and mask in CI logs."""
    key = ""
    if isinstance(payload, dict):
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        for src in (payload, data):
            if src.get("gamma_api_key"):
                key = str(src["gamma_api_key"]).strip()
                break
    if not key:
        key = (os.environ.get("GAMMA_API_KEY") or "").strip()
    if key and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{key}")
    return key


def build_gamma_deck_input(video_title: str, chapters: list[dict[str, Any]]) -> tuple[str, int]:
    """Build structured inputText separated by \\n---\\n and numCards clamped to [4, 40]."""
    blocks: list[str] = []
    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"Slide {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
        stat = str(ch.get("highlight_stat") or "").strip()
        part = f"# {heading}"
        if stat:
            part += f"\nKey Highlight: {stat}"
        if narration:
            part += f"\n{narration}"
        blocks.append(part)

    if not blocks:
        blocks.append(f"# {video_title or 'Overview'}")
    elif video_title:
        blocks[0] = f"# {video_title}\n" + blocks[0]

    input_text = "\n---\n".join(blocks)
    num_cards = max(4, min(40, len(chapters) or 4))
    return input_text, num_cards


def _resize_pad_card(src_png: str, dst_png: str, width: int, height: int, bg_rgb: tuple[int, int, int]) -> str:
    with Image.open(src_png) as im:
        im_rgb = im.convert("RGB")
        fitted = ImageOps.pad(im_rgb, (width, height), method=Image.Resampling.LANCZOS, color=bg_rgb)
        fitted.save(dst_png, "PNG")
    return dst_png


def _render_editorial_fallback_cards(
    video_title: str,
    chapters: list[dict[str, Any]],
    width: int,
    height: int,
    cards_dir: str,
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
) -> list[str]:
    """Render clean local Noto Devanagari editorial cards when Gamma API is unavailable."""
    os.makedirs(cards_dir, exist_ok=True)
    primary = _hex_to_rgb(brand_kit.get("primary_hex") or "#0B1F3A", (11, 31, 58))
    accent = _hex_to_rgb(brand_kit.get("accent_hex") or "#F59E0B", (245, 158, 11))
    brand_name = str(brand_kit.get("brand_name") or theme.get("header_pill") or "Mahapreneur").strip()

    pill_font = _load_devanagari_font(26 if width > height else 24)
    title_font = _load_devanagari_font(54 if width > height else 46)
    body_font = _load_devanagari_font(34 if width > height else 30)

    out_paths: list[str] = []
    items = chapters or [{"scene": video_title or "प्रकरण १", "marathi_narration": ""}]
    for idx, ch in enumerate(items):
        img = Image.new("RGBA", (width, height), (*primary, 255))
        draw = ImageDraw.Draw(img, "RGBA")
        pad_x = int(width * 0.07)
        pad_y = int(height * 0.10)
        draw.rounded_rectangle(
            [pad_x, pad_y, width - pad_x, height - pad_y],
            radius=28,
            fill=(15, 39, 72, 230),
            outline=(*accent, 210),
            width=4,
        )
        inner_x = pad_x + 48
        inner_w = width - 2 * inner_x
        draw.rounded_rectangle([inner_x, pad_y + 42, inner_x + 360, pad_y + 96], radius=24, fill=(*accent, 255))
        draw.text((inner_x + 22, pad_y + 54), f"{brand_name} · {idx + 1}/{len(items)}", fill=(11, 31, 58, 255), font=pill_font)

        heading = str(ch.get("scene") or ch.get("title") or video_title or f"प्रकरण {idx + 1}").strip()
        y_cur = pad_y + 132
        for ln in wrap_slate_text(heading, title_font, inner_w):
            draw.text((inner_x, y_cur), ln, fill=(255, 255, 255, 255), font=title_font)
            y_cur += 66 if width > height else 58

        narration = str(ch.get("marathi_narration") or ch.get("narration") or "").strip()
        if narration:
            y_cur += 24
            for ln in wrap_slate_text(narration, body_font, inner_w):
                draw.text((inner_x, y_cur), ln, fill=(226, 232, 240, 240), font=body_font)
                y_cur += 48 if width > height else 44

        card_png = os.path.join(cards_dir, f"fallback_card_{idx:03d}.png")
        img.convert("RGB").save(card_png, "PNG")
        out_paths.append(card_png)
    return out_paths


def generate_gamma_deck_pngs(
    video_title: str,
    chapters: list[dict[str, Any]],
    aspect_ratio: str,
    gamma_api_key: str,
    work_dir: str,
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
) -> list[str]:
    """Generate PNG slides via Gamma API v1.0 (exportAs='png') or local editorial fallback."""
    width, height = (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)
    cards_dir = os.path.join(work_dir, "gamma_cards")
    os.makedirs(cards_dir, exist_ok=True)
    bg_rgb = _hex_to_rgb(brand_kit.get("primary_hex") or "#0B1F3A", (11, 31, 58))

    if not gamma_api_key:
        print("[GammaDeck] GAMMA_API_KEY missing; using local Noto Devanagari editorial fallback.")
        return _render_editorial_fallback_cards(video_title, chapters, width, height, cards_dir, theme, brand_kit)

    input_text, num_cards = build_gamma_deck_input(video_title, chapters)
    req_body = {
        "inputText": input_text,
        "textMode": "condense" if len(input_text) > 2500 else "preserve",
        "format": "social" if aspect_ratio == "9:16" else "presentation",
        "numCards": num_cards,
        "cardOptions": {"dimensions": "9x16" if aspect_ratio == "9:16" else "16x9"},
        "exportAs": "png",
    }
    headers = {"X-API-KEY": gamma_api_key, "Content-Type": "application/json"}

    try:
        print(f"[GammaDeck] Submitting Gamma v1.0 generation (numCards={num_cards}, format={req_body['format']})...")
        resp = requests.post(f"{GAMMA_API_BASE}/generations", json=req_body, headers=headers, timeout=30)
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"Gamma POST failed (HTTP {resp.status_code}): {resp.text[:200]}")
        gen_data = resp.json()
        gen_id = str(gen_data.get("generationId") or gen_data.get("id") or "").strip()
        if not gen_id:
            raise RuntimeError("Gamma response missing generationId")

        deadline = time.monotonic() + POLL_TIMEOUT_SEC
        export_url = ""
        while time.monotonic() < deadline:
            time.sleep(POLL_INTERVAL_SEC)
            poll = requests.get(f"{GAMMA_API_BASE}/generations/{gen_id}", headers={"X-API-KEY": gamma_api_key}, timeout=30)
            if poll.status_code not in (200, 201):
                continue
            pdata = poll.json()
            status = str(pdata.get("status") or "").lower()
            print(f"[GammaDeck] Poll status: {status}")
            if status == "completed":
                export_url = str(pdata.get("exportUrl") or pdata.get("export_url") or "").strip()
                break
            if status in ("failed", "error", "cancelled"):
                raise RuntimeError(f"Gamma generation failed: {pdata.get('error') or status}")

        if not export_url:
            raise TimeoutError(f"Gamma generation timed out or missing exportUrl after {POLL_TIMEOUT_SEC}s")

        zip_path = os.path.join(work_dir, "gamma_cards.zip")
        dl = requests.get(export_url, timeout=120, stream=True)
        dl.raise_for_status()
        with open(zip_path, "wb") as zf_out:
            for chunk in dl.iter_content(chunk_size=65536):
                if chunk:
                    zf_out.write(chunk)

        raw_extract_dir = os.path.join(cards_dir, "raw")
        os.makedirs(raw_extract_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(raw_extract_dir)

        raw_pngs: list[str] = []
        for root, _, files in os.walk(raw_extract_dir):
            for fname in files:
                if fname.lower().endswith(".png"):
                    raw_pngs.append(os.path.join(root, fname))
        raw_pngs.sort(key=_natural_sort_key)

        if not raw_pngs:
            raise RuntimeError("Gamma export zip contained zero PNG files")

        normalized: list[str] = []
        for idx, rp in enumerate(raw_pngs):
            dst = os.path.join(cards_dir, f"card_{idx:03d}.png")
            normalized.append(_resize_pad_card(rp, dst, width, height, bg_rgb))
        print(f"[GammaDeck] Prepared {len(normalized)} normalized PNG card(s) ({width}x{height}).")
        return normalized
    except Exception as exc:
        print(f"[GammaDeck] API fallback triggered ({exc})")
        return _render_editorial_fallback_cards(video_title, chapters, width, height, cards_dir, theme, brand_kit)


def _animate_card_ken_burns(
    card_png: str,
    out_mp4: str,
    width: int,
    height: int,
    duration: float,
    index: int,
) -> str:
    """Animate a single PNG card with alternating Ken Burns motion (1.00 <-> 1.05)."""
    dur = max(1.5, float(duration))
    fps = 30
    frames = max(45, int(round(dur * fps)))
    if index % 2 == 0:
        z_expr = "min(zoom+0.0005,1.05)"
        x_expr = "iw/2-(iw/zoom/2)"
    else:
        z_expr = "max(1.05-on*0.0004,1.00)"
        x_expr = "iw/2-(iw/zoom/2)+on*0.25"

    vf = (
        f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-loop", "1", "-i", card_png, "-t", f"{dur:.3f}",
            "-vf", vf, "-c:v", "libx264", "-preset", "fast", "-crf", "21",
            "-pix_fmt", "yuv420p", "-an", out_mp4,
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Gamma card Ken Burns FFmpeg failed (card {index}): {proc.stderr[-400:]}")
    return out_mp4


def render_gamma_deck_video(
    png_cards: list[str],
    timeline_items: list[dict[str, Any]],
    theme_name: str,
    theme: dict[str, Any],
    canvas_w: int,
    canvas_h: int,
    work_dir: str,
    master_audio_path: str,
    output_mp4: str,
    bgm_enabled: bool = True,
    pacing_preset: str = "standard",
) -> dict[str, Any]:
    """Animate PNG cards with Ken Burns motion, 0.3s cross-dissolves, and safe BGM ducking."""
    if not png_cards:
        raise ValueError("render_gamma_deck_video requires at least 1 PNG card")

    total_audio_dur = max(2.0, sum(float(it.get("duration") or 4.0) for it in timeline_items))
    n_cards = len(png_cards)
    if n_cards == len(timeline_items) and timeline_items:
        durations = [max(1.5, float(it.get("duration") or 4.0)) for it in timeline_items]
    else:
        per_card = max(2.0, total_audio_dur / float(n_cards))
        durations = [per_card] * n_cards

    fade_sec = 0.30
    # Compensate xfade overlap so total video duration covers narration cleanly
    if n_cards > 1:
        durations = [d + (fade_sec * (n_cards - 1) / float(n_cards)) for d in durations]

    scene_mp4s: list[str] = []
    planned_shots: list[dict[str, Any]] = []
    cursor = 0.0
    for idx, (card_png, dur) in enumerate(zip(png_cards, durations)):
        mp4_p = os.path.join(work_dir, f"gamma_card_anim_{idx:03d}.mp4")
        _animate_card_ken_burns(card_png, mp4_p, canvas_w, canvas_h, dur, index=idx)
        scene_mp4s.append(mp4_p)
        planned_shots.append({"start_sec": round(cursor, 3), "end_sec": round(cursor + dur, 3), "shot_type": "gamma_deck"})
        cursor += dur

    mixed_audio = os.path.join(work_dir, "master_gamma_deck_mixed.wav")
    final_audio = mix_2d_audio_with_micro_sfx(
        narration_wav=master_audio_path,
        planned_shots=planned_shots,
        theme_name=theme_name,
        total_duration=total_audio_dur,
        work_dir=work_dir,
        out_wav=mixed_audio,
        bgm_enabled=bgm_enabled,
        pacing_preset=pacing_preset,
    )

    stitch_scenes_with_xfade(
        scene_mp4s=scene_mp4s,
        durations=durations,
        master_audio_wav=final_audio,
        out_mp4=output_mp4,
        fade_sec=fade_sec,
    )

    return {
        "output_mp4": output_mp4,
        "cards": n_cards,
        "total_duration": round(total_audio_dur, 2),
    }
