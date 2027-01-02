"""Gamma API v1.0 PNG-zip deck generator with editorial Pillow fallback & Ken Burns video renderer."""

from __future__ import annotations

import os
import random
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageOps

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
    """Resolve GAMMA_API_KEY: env secret -> Next.js /api/video/job-config -> legacy payload fallback."""
    key = (os.environ.get("GAMMA_API_KEY") or "").strip()

    if not key:
        nextjs_url = (os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
        sec = (os.environ.get("VIDEO_WEBHOOK_SECRET") or os.environ.get("WEBHOOK_SECRET") or "").strip()
        job_id = ""
        job_token = (os.environ.get("JOB_TOKEN") or "").strip()
        if isinstance(payload, dict):
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            job_id = str(payload.get("job_id") or payload.get("jobId") or data.get("job_id") or "").strip()
            job_token = job_token or str(payload.get("job_token") or data.get("job_token") or "").strip()
        if nextjs_url and (sec or job_token):
            try:
                hdrs = {}
                if sec:
                    hdrs["x-webhook-secret"] = sec
                if job_token:
                    hdrs["x-job-token"] = job_token
                q = f"?jobId={job_id}" if job_id else ""
                resp = requests.get(f"{nextjs_url}/api/video/job-config{q}", headers=hdrs, timeout=10)
                if resp.status_code == 200:
                    cfg = resp.json()
                    key = str(cfg.get("gammaApiKey") or cfg.get("gamma_api_key") or "").strip()
            except Exception:
                pass

    if not key and isinstance(payload, dict):
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        script = payload.get("script") if isinstance(payload.get("script"), dict) else {}
        for src in (script, data, payload):
            if isinstance(src, dict) and src.get("gamma_api_key"):
                key = str(src["gamma_api_key"]).strip()
                break

    if key and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{key}")
    return key


_FILLER_LEAD_RE = re.compile(
    r"^(?:in this (?:section|lesson|module|slide|video|part),?\s*|"
    r"it is important to (?:note|remember|understand) that\s+|"
    r"as we (?:can see|discussed|know),?\s*|"
    r"let'?s (?:look at|explore|examine|review)\s+)",
    re.IGNORECASE,
)


def _split_sentences_decimal_safe(text: str) -> list[str]:
    """Split text into sentences while protecting decimals (4.6, 3.3) and common abbreviations."""
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    if not cleaned:
        return []
    protected = re.sub(r"(?<=\d)\.(?=\d)", "\x00", cleaned)
    protected = re.sub(
        r"\b(e\.g|i\.e|Dr|Mr|Mrs|Ms|Prof|vs|No|Rs|U\.S|U\.K|etc)\.",
        lambda m: m.group(0).replace(".", "\x00"),
        protected,
        flags=re.IGNORECASE,
    )
    return [s.replace("\x00", ".").strip() for s in re.split(r"(?<=[।.!?])\s+", protected) if s.strip()]


_KPI_TOKEN_RE = re.compile(
    r"(?:[₹$€£]\s*-?\d+(?:\.\d+)?(?:\s*[KMBkmb])?|"
    r"-?\d+(?:\.\d+)?\s*(?:°[CF]\s*)?(?:[–-]|\bto\b)\s*-?\d+(?:\.\d+)?\s*(?:%|°[CF]|cm/hr|m/s|mg/kg|g/L|mins?|hrs?|days?|weeks?|months?|years?|secs?)?|"
    r"-?\d+(?:\.\d+)?\s*(?:%|°[CF]|cm/hr|m/s|mg/kg|g/L|pH|x|X|mins?|hrs?|days?|secs?|kg|g|mg|L)|"
    r"\bpH(?:\s+value)?\s*(?:of|above|below|<|>|<=|>=)?\s*\d+(?:\.\d+)?|"
    r"-?\d+\.\d+)",
    re.IGNORECASE,
)


def extract_key_metrics_verbatim(text: str, max_items: int = 4) -> list[str]:
    """Extract up to max_items exact numeric KPI tokens (decimals, negatives, ranges, units)."""
    seen: set[str] = set()
    out: list[str] = []
    for m in _KPI_TOKEN_RE.finditer(str(text or "")):
        tok = re.sub(r"\s+", " ", m.group(0)).strip(" ,.;:")
        # Skip bare 4-digit years or single standalone integers with no unit/decimal
        if re.fullmatch(r"(?:19|20)\d{2}", tok):
            continue
        if re.fullmatch(r"\d+", tok):
            continue
        key = tok.lower()
        if key not in seen:
            seen.add(key)
            out.append(tok)
            if len(out) >= max_items:
                break
    return out


_DANGLING_TRIM_WORDS = frozenset({
    "a", "an", "the", "of", "to", "for", "with", "in", "on", "at", "by", "from",
    "and", "or", "but", "as", "is", "are", "be", "that", "than", "above", "below",
    "over", "under", "around", "about", "between", "within",
})


def _trim_words_clean(text: str, max_words: int) -> str:
    """Trim cleanly at a clause/word boundary without mid-decimal or dangling number/preposition cuts."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    # Protect decimal tokens (e.g. 4.6, 71.7°C) as indivisible units
    protected = re.sub(r"(?<=\d)\.(?=\d)", "\x00", raw)
    words = [w for w in protected.split() if w]
    if len(words) <= max_words:
        return raw
    cut = max(1, max_words)
    # Never end right on a bare number when its decimal/unit follows immediately
    if cut < len(words) and re.search(r"\d(?:\x00\d+)?$", words[cut - 1]) and len(words[cut]) <= 10:
        cut += 1
    # Never end on a dangling preposition/article/comparison word
    if cut < len(words) and re.sub(r"[,;:\"'()]+$", "", words[cut - 1]).lower() in _DANGLING_TRIM_WORDS:
        # Prefer clean clause boundary if reasonably long
        clause_cut = 0
        for idx in range(cut - 1, max(2, cut // 2) - 1, -1):
            if re.search(r"[,;:.!?]$", words[idx - 1]):
                clause_cut = idx
                break
        if clause_cut > 0:
            cut = clause_cut
        else:
            while cut > 3 and re.sub(r"[,;:\"'()]+$", "", words[cut - 1]).lower() in _DANGLING_TRIM_WORDS:
                cut -= 1
    out = " ".join(words[:cut]).replace("\x00", ".")
    return out.rstrip(",;:-—–")


def condense_slide_brief(
    heading: str,
    narration_or_bullets: str | list[str],
    max_bullets: int = 5,
    max_words_per_bullet: int = 24,
    max_card_words: int = 95,
) -> list[str]:
    """Condense verbatim narration into crisp non-redundant bullets while keeping decimals intact."""
    if isinstance(narration_or_bullets, list):
        raw_items = [str(x or "").strip() for x in narration_or_bullets if str(x or "").strip()]
    else:
        raw_items = _split_sentences_decimal_safe(str(narration_or_bullets or ""))

    bullets: list[str] = []
    used_words = len(str(heading or "").split())
    seen: set[str] = set()
    for item in raw_items:
        if len(bullets) >= max_bullets:
            break
        cleaned = _FILLER_LEAD_RE.sub("", item).strip(" -•*\t")
        if not cleaned:
            continue
        remaining = max_card_words - used_words
        if remaining < 3:
            break
        cap = min(max_words_per_bullet, remaining)
        brief = _trim_words_clean(cleaned, cap)
        sig = re.sub(r"\W+", "", brief.lower())
        if not brief or sig in seen:
            continue
        seen.add(sig)
        bullets.append(brief)
        used_words += len(brief.split())
    return bullets


def enforce_gamma_template_theme_exclusion(req_body: dict[str, Any]) -> dict[str, Any]:
    """Guarantee templateId and themeId are never both sent in the same Gamma v1.0 POST body."""
    body = dict(req_body or {})
    if body.get("templateId") and body.get("themeId"):
        print("[GammaDeck] Template: template_excluded_theme_id=True (dropping themeId because templateId is set).")
        body.pop("themeId", None)
    return body


_ALLOWED_LOGO_BACKDROPS = ("light_pill", "dark_pill", "transparent", "auto")


def resolve_logo_backdrop(brand_kit: dict[str, Any] | None, payload: dict[str, Any] | None = None) -> str:
    """Resolve logo_backdrop enum across brand_kit, client_payload, job_config, script_data, data, and payload.

    Explicit values ('light_pill' | 'dark_pill' | 'transparent') always beat default 'auto'.
    """
    sources: list[dict[str, Any]] = []
    if isinstance(brand_kit, dict):
        sources.append(brand_kit)
    if isinstance(payload, dict):
        cp = payload.get("client_payload") if isinstance(payload.get("client_payload"), dict) else None
        if cp:
            for nested in ("brand_kit", "job_config", "script_data", "data"):
                sub = cp.get(nested)
                if isinstance(sub, dict):
                    sources.append(sub)
            sources.append(cp)
        for nested in ("brand_kit", "job_config", "script_data", "data"):
            sub = payload.get(nested)
            if isinstance(sub, dict):
                sources.append(sub)
        sources.append(payload)
    saw_auto = False
    for src in sources:
        for key in ("logo_backdrop", "logoBackdrop", "brand_logo_backdrop"):
            val = str(src.get(key) or "").strip().lower().replace(" ", "_").replace("-", "_")
            if val in ("light_pill", "dark_pill", "transparent"):
                return val
            if val == "auto":
                saw_auto = True
    return "auto" if saw_auto else "auto"


def choose_effective_backdrop(mode: str, mean_luma: float, luma_std: float = 0.0) -> str:
    """Choose effective pill style from mode + top-right ROI luminance AND texture/edge variance."""
    norm = mode if mode in _ALLOWED_LOGO_BACKDROPS else "auto"
    if norm == "auto":
        # Pick crisp light_pill when background is dark OR busy/textured (e.g., ceiling hardware, photos)
        return "light_pill" if (float(mean_luma) < 165.0 or float(luma_std) > 22.0) else "transparent"
    return norm


def apply_logo_watermark_pil(
    card_png: str,
    logo_path: str,
    dst_png: str | None = None,
    backdrop_mode: str = "auto",
) -> str:
    """Composite a top-right Brand Kit logo watermark with high-opacity inset pill backdrop."""
    out_path = dst_png or card_png
    with Image.open(card_png) as base_im, Image.open(logo_path) as logo_im:
        canvas = base_im.convert("RGBA")
        cw, ch = canvas.size
        logo_rgba = logo_im.convert("RGBA")
        target_h = max(32, int(ch * 0.048))
        ratio = target_h / max(1.0, float(logo_rgba.height))
        target_w = min(int(cw * 0.16), max(24, int(round(logo_rgba.width * ratio))))
        if logo_rgba.width > target_w:
            logo_rgba = ImageOps.contain(logo_rgba, (target_w, target_h), method=Image.Resampling.LANCZOS)
        else:
            logo_rgba = logo_rgba.resize((target_w, target_h), Image.Resampling.LANCZOS)

        pad_x, pad_y = 18, 10
        pill_w = logo_rgba.width + pad_x * 2
        pill_h = logo_rgba.height + pad_y * 2
        px2 = cw - max(32, int(cw * 0.02))
        px1 = max(12, px2 - pill_w)
        py1 = max(24, int(ch * 0.024))
        py2 = py1 + pill_h

        roi = canvas.crop((px1, py1, px2, py2)).convert("L")
        hist = roi.histogram()
        total_px = max(1, sum(hist))
        mean_luma = sum(val * cnt for val, cnt in enumerate(hist)) / float(total_px)
        var = sum(((val - mean_luma) ** 2) * cnt for val, cnt in enumerate(hist)) / float(total_px)
        luma_std = var ** 0.5
        eff_mode = choose_effective_backdrop(backdrop_mode, mean_luma, luma_std)

        overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay, "RGBA")
        radius = max(10, pill_h // 2)
        if eff_mode == "light_pill":
            draw.rounded_rectangle([px1, py1, px2, py2], radius=radius, fill=(255, 255, 255, 240), outline=(15, 23, 42, 46), width=2)
        elif eff_mode == "dark_pill":
            draw.rounded_rectangle([px1, py1, px2, py2], radius=radius, fill=(15, 23, 42, 230), outline=(255, 255, 255, 58), width=2)

        lx = px1 + (pill_w - logo_rgba.width) // 2
        ly = py1 + (pill_h - logo_rgba.height) // 2
        overlay.paste(logo_rgba, (lx, ly), logo_rgba)
        composed = Image.alpha_composite(canvas, overlay).convert("RGB")
        composed.save(out_path, "PNG")
    return out_path


LAST_TEMPLATE_STATUS: str = "no_template_configured"
LAST_TEXT_MODE_USED: str = "preserve"


def build_gamma_deck_input(
    video_title: str,
    chapters: list[dict[str, Any]],
    language: str = "Marathi",
    language_code: str = "mr",
    locked_facts: list[str] | None = None,
) -> tuple[str, int]:
    """Build concise, non-redundant inputText with strict language, verbatim facts & clean-layout rules."""
    blocks: list[str] = []
    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"Slide {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
        raw_bullets = ch.get("bullets") if isinstance(ch.get("bullets"), list) else None
        concise_bullets = condense_slide_brief(
            heading,
            raw_bullets if raw_bullets else narration,
            max_bullets=5,
            max_words_per_bullet=24,
            max_card_words=95,
        )
        # Grounded sparse-slide enrichment: when explicit bullets total < 32 words and narration is rich,
        # pull 1-2 non-duplicate supporting sentences directly from this chapter's own narration.
        body_words = sum(len(b.split()) for b in concise_bullets)
        if raw_bullets and body_words < 32 and len(narration.split()) >= 25 and len(concise_bullets) < 5:
            used_words = len(heading.split()) + body_words
            existing_sigs = [re.sub(r"\W+", "", b.lower()) for b in concise_bullets]
            existing_tok_sets = [
                {t for t in re.findall(r"\w+", b.lower()) if len(t) > 2}
                for b in concise_bullets
            ]
            added = 0
            for sent in _split_sentences_decimal_safe(narration):
                if added >= 2 or len(concise_bullets) >= 5:
                    break
                cleaned_s = _FILLER_LEAD_RE.sub("", sent).strip(" -•*\t")
                if not cleaned_s:
                    continue
                sig_s = re.sub(r"\W+", "", cleaned_s.lower())
                if not sig_s or any(sig_s == es or (es and es in sig_s) for es in existing_sigs):
                    continue
                s_toks = {t for t in re.findall(r"\w+", cleaned_s.lower()) if len(t) > 2}
                if s_toks and any(
                    len(s_toks & et) / float(max(1, min(len(s_toks), len(et)))) >= 0.72
                    for et in existing_tok_sets if et
                ):
                    continue
                remaining = 95 - used_words
                if remaining < 5:
                    break
                cap = min(24, remaining)
                enriched = _trim_words_clean(cleaned_s, cap)
                if not enriched or len(enriched.split()) < 4:
                    continue
                concise_bullets.append(enriched)
                existing_sigs.append(re.sub(r"\W+", "", enriched.lower()))
                existing_tok_sets.append({t for t in re.findall(r"\w+", enriched.lower()) if len(t) > 2})
                used_words += len(enriched.split())
                added += 1
        stat = str(ch.get("highlight_stat") or "").strip()
        low = f"{heading} {narration}".lower()

        if ch.get("chart_data") or any(tok in low for tok in ("₹", "%", "लाख", "कोटी", "टक्के")):
            directive = "[VISUAL DIRECTIVE: Render a Data Comparison Table or Bar Breakdown chart with exact figures]"
        elif stat:
            directive = f'[VISUAL DIRECTIVE: Render a Big Stat Callout Card spotlighting "{stat}"]'
        elif ch.get("steps") or any(tok in low for tok in ("पायरी", "टप्पे", "प्रक्रिया", "अर्ज", "step")):
            directive = "[VISUAL DIRECTIVE: Render a Numbered Process Flowchart / Timeline]"
        else:
            directive = "[VISUAL DIRECTIVE: Render a 2D Editorial Vector Infographic Illustration]"

        part = f"## {heading}"
        beat_text = f"{heading} {narration} " + " ".join(str(b) for b in (raw_bullets or []))
        card_facts = [str(f).strip() for f in (ch.get("locked_facts") or []) if str(f).strip()]
        if not card_facts and locked_facts:
            for lf in locked_facts:
                lfs = str(lf or "").strip()
                if not lfs:
                    continue
                lf_metrics = extract_key_metrics_verbatim(lfs, max_items=4)
                if any(
                    re.search(rf"(?<![-\d.]){re.escape(m.strip())}(?!\d)", beat_text, re.IGNORECASE)
                    for m in lf_metrics
                ):
                    card_facts.append(lfs)
        if concise_bullets:
            part += "\n" + "\n".join(f"- {b}" for b in concise_bullets)
        slide_metrics = extract_key_metrics_verbatim(beat_text, max_items=6)
        if card_facts or slide_metrics:
            param_lines: list[str] = []
            seen_p: set[str] = set()
            for cf in card_facts[:4]:
                sig = cf.lower()
                if sig not in seen_p:
                    seen_p.add(sig)
                    param_lines.append(f"- {cf}")
            for sm in slide_metrics:
                if not any(re.search(rf"(?<![-\d.]){re.escape(sm.strip())}(?!\d)", pl, re.IGNORECASE) for pl in param_lines):
                    param_lines.append(f"- {sm}")
            if param_lines:
                part += "\nKey Parameters:\n" + "\n".join(param_lines)
        visual_cue = str(ch.get("visual_cue") or ch.get("visualCue") or "").strip()
        if visual_cue:
            part += f"\nVisual Hint: {visual_cue[:160]}"
        cite_lbl = str(ch.get("citation_label") or "").strip()
        if not cite_lbl and isinstance(ch.get("citations"), list) and ch["citations"]:
            c0 = ch["citations"][0]
            if isinstance(c0, dict):
                cite_lbl = str(c0.get("source_title") or c0.get("label") or c0.get("title") or "").strip()
        if cite_lbl:
            part += f"\nSource: {cite_lbl[:96]}"
        blocks.append(part)

    if not blocks:
        blocks.append(f"## {video_title or 'Overview'}")

    input_text = "\n---\n".join(blocks)
    num_cards = max(1, min(40, len(blocks)))
    return input_text, num_cards


def _strip_solid_side_bars(
    im_rgb: Image.Image,
    bar_min_ratio: float = 0.04,
    target_ratio: float | None = 16.0 / 9.0,
) -> Image.Image:
    """Detect and crop true contrasting pillarbox bars while preserving native 16:9 slide margins."""
    import numpy as np
    arr = np.asarray(im_rgb)
    h, w, _ = arr.shape
    if w < 100 or h < 100:
        return im_rgb
    col_std = arr.std(axis=0).max(axis=1)
    col_mean = arr.mean(axis=0)
    max_scan = int(w * 0.30)
    # Count flat low-variance uniform columns on left and right matching outer edge color
    left = 0
    while left < max_scan and col_std[left] < 6.0 and np.abs(col_mean[left] - col_mean[0]).max() < 10.0:
        left += 1
    right = 0
    while right < max_scan and col_std[w - 1 - right] < 6.0 and np.abs(col_mean[w - 1 - right] - col_mean[w - 1]).max() < 10.0:
        right += 1
    min_px = int(w * bar_min_ratio)
    if max(left, right) > 220 and abs(left - right) > 120:
        return im_rgb
    if left < min_px or right < min_px or (w - left - right) < int(w * 0.38):
        return im_rgb

    # Guard: verify side bands CONTRAST with inner top/bottom canvas (native margins != pillarboxes)
    side_rgb = np.vstack([
        arr[:, :left, :].reshape(-1, 3),
        arr[:, w - right:, :].reshape(-1, 3),
    ])
    side_med = np.median(side_rgb, axis=0)
    edge_h = max(8, min(24, int(h * 0.03)))
    top_inner = arr[:edge_h, left:w - right, :].reshape(-1, 3)
    bot_inner = arr[h - edge_h:, left:w - right, :].reshape(-1, 3)
    top_med = np.median(top_inner, axis=0)
    bot_med = np.median(bot_inner, axis=0)
    top_max_diff = float(np.abs(side_med - top_med).max())
    bot_max_diff = float(np.abs(side_med - bot_med).max())
    top_euclid = float(np.linalg.norm(side_med - top_med))
    bot_euclid = float(np.linalg.norm(side_med - bot_med))
    matches_canvas = (
        top_max_diff <= 28.0 or bot_max_diff <= 28.0
        or top_euclid <= 40.0 or bot_euclid <= 40.0
    )
    if matches_canvas:
        return im_rgb

    print(f"[GammaDeck] Stripped solid pillarbox bars (left={left}px, right={right}px).")
    return im_rgb.crop((left, 0, w - right, h))


def _detect_uniform_edge_pad_rgb(im: Image.Image) -> tuple[int, int, int] | None:
    """Return solid median edge RGB when outer left/right strips are uniform & match closely."""
    import numpy as np
    arr_rgba = np.asarray(im.convert("RGBA"))
    h, w, _ = arr_rgba.shape
    if w < 40 or h < 40:
        return None
    strip_w = max(8, min(16, int(w * 0.02)))
    left_strip = arr_rgba[:, :strip_w, :].reshape(-1, 4)
    right_strip = arr_rgba[:, w - strip_w:, :].reshape(-1, 4)
    left_rgb = left_strip[left_strip[:, 3] >= 16][:, :3]
    right_rgb = right_strip[right_strip[:, 3] >= 16][:, :3]
    if left_rgb.shape[0] < 20 or right_rgb.shape[0] < 20:
        return None
    left_std = float(left_rgb.std(axis=0).max())
    right_std = float(right_rgb.std(axis=0).max())
    if left_std > 14.0 or right_std > 14.0:
        return None
    left_med = np.median(left_rgb, axis=0)
    right_med = np.median(right_rgb, axis=0)
    if float(np.abs(left_med - right_med).max()) >= 18.0:
        return None
    both_med = np.median(np.vstack([left_rgb, right_rgb]), axis=0)
    return (int(round(float(both_med[0]))), int(round(float(both_med[1]))), int(round(float(both_med[2]))))


def _resize_pad_card(
    src_png: str,
    dst_png: str,
    width: int,
    height: int,
    bg_rgb: tuple[int, int, int],
) -> str:
    target_ratio = width / max(1.0, float(height))
    with Image.open(src_png) as im:
        im_rgb = _strip_solid_side_bars(im.convert("RGB"), target_ratio=target_ratio)
        sw, sh = im_rgb.size
        src_ratio = sw / max(1.0, float(sh))
        is_off_ratio = abs(src_ratio - target_ratio) > 0.08
        if width > height and is_off_ratio:
            solid_rgb = _detect_uniform_edge_pad_rgb(im_rgb)
            if solid_rgb is not None:
                print(
                    f"[GammaDeck] Off-ratio uniform card detected ({sw}x{sh}, ratio={src_ratio:.2f}, target={target_ratio:.2f}); "
                    f"applying solid edge pad rgb={solid_rgb} ({width}x{height})."
                )
                canvas = Image.new("RGB", (width, height), solid_rgb)
                fg = ImageOps.contain(im_rgb, (width, height), method=Image.Resampling.LANCZOS)
                fx = (width - fg.width) // 2
                fy = (height - fg.height) // 2
                canvas.paste(fg, (fx, fy))
                canvas.save(dst_png, "PNG")
            else:
                print(
                    f"[GammaDeck] Off-ratio card detected ({sw}x{sh}, ratio={src_ratio:.2f}, target={target_ratio:.2f}); "
                    f"applying blurred-background fill ({width}x{height})."
                )
                bg = ImageOps.fit(im_rgb, (width, height), method=Image.Resampling.LANCZOS)
                bg = bg.filter(ImageFilter.GaussianBlur(radius=28))
                # Slightly darken backdrop for crisp foreground separation
                dim = Image.new("RGBA", (width, height), (10, 16, 28, 110))
                canvas = Image.alpha_composite(bg.convert("RGBA"), dim)
                fg = ImageOps.contain(im_rgb, (width, height), method=Image.Resampling.LANCZOS)
                fx = (width - fg.width) // 2
                fy = (height - fg.height) // 2
                canvas.paste(fg.convert("RGBA"), (fx, fy))
                canvas.convert("RGB").save(dst_png, "PNG")
        else:
            fitted = ImageOps.fit(im_rgb, (width, height), method=Image.Resampling.LANCZOS)
            fitted.save(dst_png, "PNG")
    return dst_png


def align_gamma_card_count(raw_pngs: list[str], expected_count: int) -> list[str]:
    """Log card count mismatch and drop an unrequested leading cover slide if M == N + 1."""
    got = len(raw_pngs)
    if expected_count > 0 and got != expected_count:
        print(f"[GammaDeck] Card count mismatch: expected={expected_count} got={got}", flush=True)
        if got == expected_count + 1:
            print("[GammaDeck] Dropping unrequested leading Cover card to restore 1-to-1 beat alignment.", flush=True)
            return raw_pngs[1:]
    return raw_pngs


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


def extract_gamma_template_id(raw: str | None) -> str:
    """Extract Gamma template ID, stripping any https://gamma.app/docs/...- prefix."""
    val = str(raw or "").strip()
    if not val:
        return ""
    if "gamma.app/" in val:
        val = val.rstrip("/").split("/")[-1].split("?")[0]
        if "-" in val:
            val = val.rsplit("-", 1)[-1]
    return val


def _parse_explicit_lang_token(raw: str) -> tuple[str, str] | None:
    """Parse an explicit language code/name strictly (strips region tags like en-IN -> en)."""
    tok = str(raw or "").strip().lower()
    if not tok:
        return None
    primary = re.split(r"[-_\s/]", tok)[0]
    if primary in ("en", "eng", "english"):
        return "English", "en"
    if primary in ("hi", "hin", "hindi") or "हिंदी" in tok or "हिन्दी" in tok:
        return "Hindi", "hi"
    if primary in ("mr", "mar", "marathi") or "मराठी" in tok:
        return "Marathi", "mr"
    return None


def _normalize_language(raw_lang: str, raw_code: str, chapters: list[dict[str, Any]] | None = None, title: str = "") -> tuple[str, str]:
    """Normalize (language, language_code) with explicit language winning and safe 'en' default for Latin."""
    for candidate in (raw_lang, raw_code):
        parsed = _parse_explicit_lang_token(candidate)
        if parsed is not None:
            return parsed

    sample = f"{title} " + " ".join(
        str(ch.get("narration") or ch.get("marathi_narration") or ch.get("script") or "")
        for ch in (chapters or [])[:3]
    )
    if any("\u0900" <= ch <= "\u097F" for ch in sample):
        return "Marathi", "mr"
    return "English", "en"


def extract_gamma_options(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Extract gamma_template_id, gamma_theme_id, theme_hint, detected_subject, subject_config, and language."""
    if not isinstance(payload, dict):
        return {
            "gamma_template_id": "",
            "gamma_theme_id": "",
            "gamma_theme_hint": "",
            "detected_subject": "",
            "gamma_subject_config": {},
            "language": "English",
            "language_code": "en",
            "image_source": "pexels",
        }
    cp = payload.get("client_payload") if isinstance(payload.get("client_payload"), dict) else {}
    cp_data = cp.get("data") if isinstance(cp.get("data"), dict) else {}
    cp_sd = cp.get("script_data") if isinstance(cp.get("script_data"), dict) else {}
    cp_script = cp.get("script") if isinstance(cp.get("script"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    script_data = payload.get("script_data") if isinstance(payload.get("script_data"), dict) else {}
    script = payload.get("script") if isinstance(payload.get("script"), dict) else {}
    search_order = (cp_sd, cp_script, cp_data, cp, script_data, script, data, payload)

    def _pick(key: str) -> str:
        for src in search_order:
            if isinstance(src, dict) and src.get(key):
                return str(src[key]).strip()
        return ""

    subj_cfg = {}
    for src in search_order:
        if isinstance(src, dict) and isinstance(src.get("gamma_subject_config"), dict):
            subj_cfg = src["gamma_subject_config"]
            break

    lang_name, lang_code = _normalize_language(
        _pick("gammaLanguage") or _pick("language") or _pick("lang"),
        _pick("language_code") or _pick("ttsLanguageCode") or _pick("tts_language_code"),
        cp_sd.get("scenes") or script_data.get("scenes") or script.get("scenes") or cp_data.get("chapters") or data.get("chapters"),
        _pick("title"),
    )

    raw_tpl = (
        _pick("gamma_template_id")
        or _pick("gammaTemplateId")
        or _pick("gamma_template_url")
        or _pick("gammaTemplateUrl")
        or _pick("template_id")
    )
    return {
        "gamma_template_id": extract_gamma_template_id(raw_tpl),
        "gamma_theme_id": _pick("gamma_theme_id") or _pick("gammaThemeId") or _pick("theme_id"),
        "gamma_theme_hint": _pick("gamma_theme_hint"),
        "detected_subject": _pick("detected_subject"),
        "gamma_subject_config": subj_cfg,
        "language": lang_name,
        "language_code": lang_code,
        "image_source": _pick("imageSource") or _pick("image_source") or "pexels",
    }


def build_gamma_image_options(raw_source: str | None) -> dict[str, Any]:
    """Build Gamma imageOptions from aiGenerated | pexels | pictographic (default aiGenerated)."""
    norm = (raw_source or "aiGenerated").strip()
    if norm == "pexels":
        return {"source": "pexels"}
    if norm == "pictographic":
        return {"source": "pictographic"}
    return {
        "source": "aiGenerated",
        "style": "clean minimalist editorial illustration, strictly NO embedded text, NO words, NO labels, NO brand logos, NO watermarks",
    }


def _gamma_request_with_backoff(
    method: str,
    url: str,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    timeout: int = 30,
    max_retries: int = 3,
) -> requests.Response:
    """Execute Gamma HTTP request with jittered 429 Retry-After backoff (10-20s, max 3 retries)."""
    for attempt in range(max_retries + 1):
        resp = requests.request(method, url, headers=headers, json=json_body, timeout=timeout)
        if resp.status_code != 429 or attempt >= max_retries:
            return resp
        retry_after = resp.headers.get("Retry-After")
        try:
            wait_s = max(5.0, min(30.0, float(retry_after))) if retry_after else random.uniform(10.0, 20.0)
        except (TypeError, ValueError):
            wait_s = random.uniform(10.0, 20.0)
        print(f"[GammaDeck] HTTP 429 throttled on {method} {url}; backing off {wait_s:.1f}s (retry {attempt + 1}/{max_retries})...")
        time.sleep(wait_s)
    return resp


def _poll_generation(poll_url: str, api_key: str, label: str) -> str:
    """Poll a Gamma v1.0 generation endpoint every 5s up to 240s (4m) and return exportUrl."""
    deadline = time.monotonic() + POLL_TIMEOUT_SEC
    headers = {"X-API-KEY": api_key}
    while time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SEC)
        poll = _gamma_request_with_backoff("GET", poll_url, headers=headers, timeout=30)
        if poll.status_code not in (200, 201):
            continue
        pdata = poll.json()
        status = str(pdata.get("status") or "").lower()
        print(f"[GammaDeck] {label} poll status: {status}")
        if status == "completed":
            export_url = str(pdata.get("exportUrl") or pdata.get("export_url") or "").strip()
            if not export_url:
                raise RuntimeError(f"Gamma {label} completed without exportUrl")
            return export_url
        if status in ("failed", "error", "cancelled"):
            raise RuntimeError(f"Gamma {label} failed: {pdata.get('error') or status}")
    raise TimeoutError(f"Gamma {label} polling exceeded {int(POLL_TIMEOUT_SEC)}s cap; falling back to 2D slide renderer")


def match_gamma_theme_id(
    api_key: str,
    gamma_theme_hint: str = "",
    detected_subject: str = "",
) -> str | None:
    """Query GET /v1.0/themes and score theme names/keywords against hint & subject."""
    if not api_key:
        return None
    try:
        resp = requests.get(f"{GAMMA_API_BASE}/themes", headers={"X-API-KEY": api_key}, timeout=15)
        if resp.status_code != 200:
            return None
        raw = resp.json()
        themes = raw.get("data") or raw.get("themes") or (raw if isinstance(raw, list) else [])
        if not isinstance(themes, list) or not themes:
            return None

        subj_blob = f"{gamma_theme_hint} {detected_subject}".lower()
        keywords: list[str] = [w for w in re.split(r"[\s,_-]+", subj_blob) if len(w) > 2]
        if any(k in subj_blob for k in ("history", "documentary", "heritage", "मराठा", "इतिहास")):
            keywords.extend(["warm", "editorial", "classic", "history", "sepia", "ivory"])
        elif any(k in subj_blob for k in ("agri", "farm", "dairy", "rural", "शेत", "कृषी")):
            keywords.extend(["nature", "green", "earth", "leaf", "organic"])
        else:
            keywords.extend(["clean", "corporate", "modern", "navy", "slate", "business"])

        best_id: str | None = None
        best_score = 0
        for th in themes:
            if not isinstance(th, dict):
                continue
            tid = str(th.get("id") or th.get("themeId") or "").strip()
            if not tid:
                continue
            t_blob = " ".join(
                [
                    str(th.get("name") or ""),
                    str(th.get("description") or ""),
                    " ".join(str(x) for x in (th.get("keywords") or [])),
                ]
            ).lower()
            score = sum(2 if kw in t_blob else 0 for kw in keywords)
            if score > best_score:
                best_score = score
                best_id = tid
        if best_id:
            print(f"[GammaDeck] Matched themeId={best_id} (score={best_score})")
        return best_id
    except Exception as exc:
        print(f"[GammaDeck] Theme lookup skipped ({exc})")
        return None


def search_gamma_explore_template(
    api_key: str,
    gamma_theme_hint: str = "",
    detected_subject: str = "",
    subject_config: dict[str, Any] | None = None,
) -> str | None:
    """Query GET /v1.0/templates/search (exploreTemplates & workspaceTemplates) for best templateId."""
    if not api_key:
        return None
    try:
        cfg_kw = (subject_config or {}).get("searchKeywords") or []
        kw_list = [str(k).strip() for k in cfg_kw if str(k).strip()]
        subj_blob = f"{gamma_theme_hint} {detected_subject} {' '.join(kw_list)}".lower()

        if any(k in subj_blob for k in ("history", "documentary", "heritage", "मराठा", "इतिहास")):
            kw_list.extend(["caravan", "warm", "editorial", "classic", "history", "ivory"])
        elif any(k in subj_blob for k in ("agri", "farm", "dairy", "rural", "शेत", "कृषी")):
            kw_list.extend(["nature", "green", "earth", "organic", "leaf"])
        elif any(k in subj_blob for k in ("govt", "scheme", "yojana", "योजना", "शासन")):
            kw_list.extend(["emerald", "modern", "navy", "official", "clean"])
        else:
            kw_list.extend(["dark", "executive", "charcoal", "slate", "finance", "corporate"])

        params: dict[str, str] = {}
        if cfg_kw:
            params["query"] = str(cfg_kw[0])

        resp = requests.get(
            f"{GAMMA_API_BASE}/templates/search",
            params=params,
            headers={"X-API-KEY": api_key},
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        raw = resp.json()
        pool = list(raw.get("workspaceTemplates") or []) + list(raw.get("exploreTemplates") or [])
        if not pool and isinstance(raw.get("data"), list):
            pool = list(raw["data"])
        if not pool:
            return None

        best_id: str | None = None
        best_score = -1
        for tpl in pool:
            if not isinstance(tpl, dict):
                continue
            tid = str(tpl.get("id") or tpl.get("templateId") or tpl.get("gammaId") or "").strip()
            if not tid:
                continue
            t_blob = " ".join(
                [
                    str(tpl.get("name") or tpl.get("title") or ""),
                    str(tpl.get("description") or ""),
                    " ".join(str(x) for x in (tpl.get("keywords") or tpl.get("tags") or [])),
                ]
            ).lower()
            score = sum(2 if kw.lower() in t_blob else 0 for kw in kw_list)
            if score > best_score:
                best_score = score
                best_id = tid
        if best_id and best_score > 0:
            print(f"[GammaDeck] Selected exploreTemplateId={best_id} (score={best_score})")
            return best_id
        print(f"[GammaDeck] Skipping Path A (best_score={max(0, best_score)})")
        return None
    except Exception as exc:
        print(f"[GammaDeck] templates/search skipped ({exc})")
        return None


def generate_gamma_deck_pngs(
    video_title: str,
    chapters: list[dict[str, Any]],
    aspect_ratio: str,
    gamma_api_key: str,
    work_dir: str,
    theme: dict[str, Any],
    brand_kit: dict[str, Any],
    gamma_template_id: str = "",
    gamma_theme_id: str = "",
    gamma_theme_hint: str = "",
    detected_subject: str = "",
    gamma_subject_config: dict[str, Any] | None = None,
    language: str = "English",
    language_code: str = "en",
    image_source: str = "pexels",
    locked_facts: list[str] | None = None,
    gamma_text_mode: str = "preserve",
) -> list[str]:
    """Generate PNG slides via Gamma v1.0 (template-first or auto-theme, never both) or fallback."""
    width, height = (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)
    cards_dir = os.path.join(work_dir, "gamma_cards")
    os.makedirs(cards_dir, exist_ok=True)
    bg_rgb = _hex_to_rgb(brand_kit.get("primary_hex") or "#0B1F3A", (11, 31, 58))

    if not gamma_api_key:
        print("[GammaDeck] GAMMA_API_KEY missing; using local Noto Devanagari editorial fallback.")
        try:
            from engine.telemetry import add_fallback, telemetry_stage
            add_fallback("gamma_fallback_to_html")
            with telemetry_stage("slides_ms"):
                return _render_editorial_fallback_cards(video_title, chapters, width, height, cards_dir, theme, brand_kit)
        except Exception:
            return _render_editorial_fallback_cards(video_title, chapters, width, height, cards_dir, theme, brand_kit)

    input_text, num_cards = build_gamma_deck_input(
        video_title, chapters, language=language, language_code=language_code, locked_facts=locked_facts
    )
    fmt = "social" if aspect_ratio == "9:16" else "presentation"
    dims = "9x16" if aspect_ratio == "9:16" else "16x9"
    headers = {"X-API-KEY": gamma_api_key, "Content-Type": "application/json"}
    clean_tpl = extract_gamma_template_id(gamma_template_id)
    image_options = build_gamma_image_options(image_source)
    template_image_options = {
        "style": "clean minimalist editorial visual, strictly NO embedded text, NO labels, NO watermarks",
    }
    lang_exclusion = (
        "with zero Marathi or Hindi words."
        if language_code == "en"
        else "with zero English words."
    )
    consistency_instructions = (
        f"Generate EXACTLY {num_cards} cards matching the {num_cards} sections 1-to-1; do NOT prepend an extra standalone Cover/Title card. "
        f"Maintain one uniform background color palette and typography style across EVERY slide—do NOT alternate dark and light slides. "
        f"Never generate text, labels, or signboards inside AI illustrations. "
        f"Use clean native Gamma tables, bar charts, big stat callouts, and concise bullets instead of dense dark-box diagrams. "
        f"Preserve ALL decimal numbers, units, negatives, ranges, process labels, and duration qualifiers verbatim; never round, collapse ranges, "
        f"swap numeric outcomes across conditions, broaden subjects, strengthen qualifiers, or turn rate/delta/slope phrases into standalone rows. "
        f"Visuals policy: strictly clean, bright, non-graphic, professional photography or flat diagrams only (avoid graphic/disturbing/harsh imagery). "
        f"Write 100% of slide headings, chart labels, and body copy strictly in {language} ({language_code}) {lang_exclusion}"
    )

    try:
        export_url = ""
        matched_theme_id: str | None = str(gamma_theme_id or "").strip() or None

        # If no explicit templateId: check configured/matched workspace theme first, else search exploreTemplates
        if not clean_tpl:
            if not matched_theme_id:
                matched_theme_id = match_gamma_theme_id(
                    gamma_api_key, gamma_theme_hint=gamma_theme_hint, detected_subject=detected_subject
                )
            if not matched_theme_id:
                clean_tpl = (
                    search_gamma_explore_template(
                        gamma_api_key,
                        gamma_theme_hint=gamma_theme_hint,
                        detected_subject=detected_subject,
                        subject_config=gamma_subject_config,
                    )
                    or ""
                )

        # Path A: Template generation (never send themeId alongside templateId)
        global LAST_TEMPLATE_STATUS
        actual_tpl_status = "path_b_no_template"
        a1_http_code: int | None = None
        a2_http_code: int | str | None = None
        if clean_tpl:
            if matched_theme_id:
                matched_theme_id = None
            print(
                f"[GammaDeck] Template: workspace_template_id={clean_tpl} template_excluded_theme_id=True",
                flush=True,
            )
            try:
                print(f"[GammaDeck] Path A1: POST /v1.0/agent/generations (templateId={clean_tpl}, lang={language_code})...")
                a_resp = _gamma_request_with_backoff(
                    "POST",
                    f"{GAMMA_API_BASE}/agent/generations",
                    headers=headers,
                    json_body={
                        "prompt": input_text,
                        "templateId": clean_tpl,
                        "format": fmt,
                        "numCards": num_cards,
                        "exportAs": "png",
                    },
                    timeout=30,
                )
                a1_http_code = int(a_resp.status_code)
                if a_resp.status_code in (200, 201, 202):
                    ag_id = str(a_resp.json().get("generationId") or a_resp.json().get("id") or "").strip()
                    if ag_id:
                        export_url = _poll_generation(f"{GAMMA_API_BASE}/agent/generations/{ag_id}", gamma_api_key, "agent-template")
                        actual_tpl_status = f"path_a1_agent({clean_tpl})"
                elif a_resp.status_code == 403:
                    a1_snip = re.sub(r"\s+", " ", str(a_resp.text or "")[:300]).strip()
                    a2_http_code = "skipped"
                    print(
                        f"[GammaDeck] Path A1 inaccessible template (HTTP 403): {a1_snip}; "
                        f"verify template ID is owned/accessible by the Gamma workspace tied to GAMMA_API_KEY. Skipping Path A2 -> Path B.",
                        flush=True,
                    )
                elif a_resp.status_code in (400, 404):
                    a1_snip = re.sub(r"\s+", " ", str(a_resp.text or "")[:300]).strip()
                    print(f"[GammaDeck] Path A2: /agent/generations returned {a_resp.status_code} ({a1_snip}); retrying /generations/from-template...")
                    c_resp = _gamma_request_with_backoff(
                        "POST",
                        f"{GAMMA_API_BASE}/generations/from-template",
                        headers=headers,
                        json_body={
                            "gammaId": clean_tpl,
                            "prompt": input_text,
                            "imageOptions": template_image_options,
                            "exportAs": "png",
                        },
                        timeout=30,
                    )
                    if c_resp.status_code in (200, 201, 202):
                        cg_id = str(c_resp.json().get("generationId") or c_resp.json().get("id") or "").strip()
                        if cg_id:
                            export_url = _poll_generation(f"{GAMMA_API_BASE}/generations/{cg_id}", gamma_api_key, "from-template")
                            actual_tpl_status = f"path_a2_template({clean_tpl})"
                    else:
                        a2_http_code = int(c_resp.status_code)
                        err_snip = re.sub(r"\s+", " ", str(c_resp.text or "")[:300]).strip()
                        hint = (
                            " (verify template ID is owned/accessible by the Gamma workspace tied to GAMMA_API_KEY)"
                            if a2_http_code == 403
                            else ""
                        )
                        print(f"[GammaDeck] Path A2 failed (HTTP {a2_http_code}): {err_snip}{hint}; falling back to Path B.", flush=True)
                else:
                    a2_http_code = "skipped"
                    a1_snip = re.sub(r"\s+", " ", str(a_resp.text or "")[:300]).strip()
                    print(f"[GammaDeck] Path A1 failed (HTTP {a1_http_code}): {a1_snip}; falling back to Path B.", flush=True)
            except Exception as tpl_exc:
                print(f"[GammaDeck] Template generation fallback to Path B ({type(tpl_exc).__name__})")

        # Path B: Standard /v1.0/generations with textMode='preserve' (matching render_gamma_course.py)
        global LAST_TEXT_MODE_USED
        eff_text_mode = "preserve" if (locked_facts or gamma_text_mode != "condense") else "condense"
        LAST_TEXT_MODE_USED = eff_text_mode
        if not export_url:
            if clean_tpl:
                actual_tpl_status = f"fallback_path_b(configured={clean_tpl},a1_http={a1_http_code or 'error'},a2_http={a2_http_code or 'skipped'})"
            else:
                actual_tpl_status = "path_b_auto"
            if not matched_theme_id:
                matched_theme_id = match_gamma_theme_id(
                    gamma_api_key, gamma_theme_hint=gamma_theme_hint, detected_subject=detected_subject
                )
            text_opts: dict[str, Any] = {
                "language": language_code,
                "tone": "authoritative, engaging",
            }
            if eff_text_mode != "preserve":
                text_opts["amount"] = "medium"
            req_body: dict[str, Any] = {
                "inputText": input_text,
                "textMode": eff_text_mode,
                "cardSplit": "inputTextBreaks",
                "format": fmt,
                "numCards": num_cards,
                "cardOptions": {"dimensions": dims},
                "textOptions": text_opts,
                "imageOptions": image_options,
                "additionalInstructions": consistency_instructions,
                "exportAs": "png",
            }
            if matched_theme_id:
                req_body["themeId"] = matched_theme_id
            req_body = enforce_gamma_template_theme_exclusion(req_body)
            print(f"[GammaDeck] Path B: POST /v1.0/generations (numCards={num_cards}, lang={language_code}, themeId={matched_theme_id})...")
            resp = _gamma_request_with_backoff(
                "POST", f"{GAMMA_API_BASE}/generations", headers=headers, json_body=req_body, timeout=30
            )
            if resp.status_code not in (200, 201, 202):
                raise RuntimeError(f"Gamma POST failed (HTTP {resp.status_code}): {resp.text[:200]}")
            gen_id = str(resp.json().get("generationId") or resp.json().get("id") or "").strip()
            if not gen_id:
                raise RuntimeError("Gamma response missing generationId")
            export_url = _poll_generation(f"{GAMMA_API_BASE}/generations/{gen_id}", gamma_api_key, "auto-theme")
        LAST_TEMPLATE_STATUS = actual_tpl_status
        print(f"[GammaDeck] TemplateOutcome: {LAST_TEMPLATE_STATUS}", flush=True)

        # Download exportUrl (supports both .zip archive and single .png)
        dl_path = os.path.join(work_dir, "gamma_export_artifact")
        dl = requests.get(export_url, timeout=120, stream=True)
        dl.raise_for_status()
        with open(dl_path, "wb") as dl_out:
            for chunk in dl.iter_content(chunk_size=65536):
                if chunk:
                    dl_out.write(chunk)

        raw_pngs: list[str] = []
        if zipfile.is_zipfile(dl_path):
            raw_extract_dir = os.path.join(cards_dir, "raw")
            os.makedirs(raw_extract_dir, exist_ok=True)
            with zipfile.ZipFile(dl_path, "r") as zf:
                zf.extractall(raw_extract_dir)
            for root, _, files in os.walk(raw_extract_dir):
                for fname in files:
                    if fname.lower().endswith(".png"):
                        raw_pngs.append(os.path.join(root, fname))
            raw_pngs.sort(key=_natural_sort_key)
        else:
            single_png = os.path.join(cards_dir, "single_export.png")
            os.replace(dl_path, single_png)
            raw_pngs = [single_png]

        if not raw_pngs:
            raise RuntimeError("Gamma export contained zero PNG files")

        raw_pngs = align_gamma_card_count(raw_pngs, len(chapters) if chapters else num_cards)

        normalized: list[str] = []
        for idx, rp in enumerate(raw_pngs):
            dst = os.path.join(cards_dir, f"card_{idx:03d}.png")
            norm_p = _resize_pad_card(rp, dst, width, height, bg_rgb)
            if detect_broken_image_placeholder(norm_p):
                print(f"[GammaDeck] Warning: possible broken image placeholder on card {idx}", flush=True)
            normalized.append(norm_p)
        print(f"[GammaDeck] Prepared {len(normalized)} normalized PNG card(s) ({width}x{height}).")
        try:
            from engine.telemetry import inc_usage
            inc_usage("gamma_decks", 1)
        except Exception:
            pass
        return normalized
    except Exception as exc:
        print(f"[GammaDeck] API fallback triggered ({exc})")
        try:
            from engine.telemetry import add_fallback
            add_fallback("gamma_fallback_to_html")
        except Exception:
            pass
        return _render_editorial_fallback_cards(video_title, chapters, width, height, cards_dir, theme, brand_kit)


_BAD_STAT_CTX_RE = re.compile(
    r"^\s*(?:slide|beat|lesson|step|section|part|chapter|card)\s*\d+(?:\s+of\s+\d+)?\s*$|"
    r"^\s*\d+\s*(?:of|/)\s*\d+\s*$|"
    r"^\s*(?:19|20)\d{2}\s*$",
    re.IGNORECASE,
)


def _format_srt_timestamp(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000.0)))
    hrs = ms_total // 3_600_000
    rem = ms_total % 3_600_000
    mins = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    ms = rem % 1000
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


_SLIDE_PREFIX_RE = re.compile(
    r"^\s*(?:beat|slide|step|section|part|chapter)\s*\d+\s*(?:[—–\-:]\s*)+",
    re.IGNORECASE,
)


def resolve_burn_captions(payload: dict[str, Any] | None) -> bool:
    """Resolve opt-in burn_captions flag across nested payload/config dicts (default False)."""
    if not isinstance(payload, dict):
        return False
    sources: list[dict[str, Any]] = [payload]
    cp = payload.get("client_payload") if isinstance(payload.get("client_payload"), dict) else None
    if cp:
        sources.append(cp)
        for nested in ("script_data", "data", "job_config", "course_meta", "brand_kit"):
            sub = cp.get(nested)
            if isinstance(sub, dict):
                sources.append(sub)
    for nested in ("script_data", "data", "job_config", "course_meta", "brand_kit"):
        sub = payload.get(nested)
        if isinstance(sub, dict):
            sources.append(sub)

    for src in sources:
        for key in ("burn_captions", "burnCaptions"):
            if key in src and src[key] is not None:
                val = src[key]
                if isinstance(val, bool):
                    return val
                low = str(val).strip().lower()
                if low in ("true", "1", "yes", "on", "burned", "burn", "both"):
                    return True
                if low in ("false", "0", "no", "off", "srt_only", "sidecar"):
                    return False
        mode = str(src.get("captions_mode") or src.get("captionsMode") or "").strip().lower()
        if mode in ("burned", "burn", "both"):
            return True
        if mode in ("srt_only", "sidecar", "off"):
            return False
    return False


def _escape_ffmpeg_subtitles_path(path: str) -> str:
    """Escape POSIX/Windows file path safely for FFmpeg subtitles= filter."""
    s = str(path or "").replace("\\", "/")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    s = s.replace("[", "\\[").replace("]", "\\]")
    return s


def build_burn_srt_ffmpeg_cmd(
    input_mp4: str,
    srt_path: str,
    output_mp4: str,
    lang: str = "en",
) -> list[str]:
    """Build broadcast-styled FFmpeg command burning SRT onto 1920x1080 MP4 with audio copy."""
    lang_low = str(lang or "en").strip().lower()
    font_name = "Noto Sans Devanagari" if lang_low.startswith(("hi", "mr")) else "Noto Sans"
    esc_srt = _escape_ffmpeg_subtitles_path(os.path.abspath(srt_path))
    style = (
        f"FontName={font_name},FontSize=20,Alignment=2,"
        "BorderStyle=4,BackColour=&H90000000,OutlineColour=&H90000000,"
        "PrimaryColour=&H00FFFFFF,Outline=1,Shadow=0,MarginV=36,MarginL=80,MarginR=80"
    )
    vf = f"subtitles='{esc_srt}':force_style='{style}',setsar=1,format=yuv420p"
    return [
        "ffmpeg", "-y",
        "-i", input_mp4,
        "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "21",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        output_mp4,
    ]


def burn_srt_onto_video(
    input_mp4: str,
    srt_path: str,
    output_mp4: str,
    lang: str = "en",
) -> tuple[bool, str]:
    """Fail-soft burn of synchronized SRT captions onto final MP4 (preserves clean MP4 on error)."""
    if not os.path.isfile(input_mp4) or not os.path.isfile(srt_path):
        print("[GammaDeck] Burn captions skipped (missing_input_or_srt); keeping clean MP4 + .srt", flush=True)
        return (False, "missing_input_or_srt")
    same_path = os.path.abspath(input_mp4) == os.path.abspath(output_mp4)
    tmp_out = f"{output_mp4}.burned.tmp.mp4" if same_path else output_mp4
    cmd = build_burn_srt_ffmpeg_cmd(input_mp4, srt_path, tmp_out, lang=lang)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not os.path.isfile(tmp_out) or os.path.getsize(tmp_out) <= 0:
            err_tail = (proc.stderr or "").lower()
            reason = "no_subtitles_filter" if ("no such filter" in err_tail or "libass" in err_tail) else f"ffmpeg_exit_{proc.returncode}"
            if same_path and os.path.isfile(tmp_out):
                try:
                    os.remove(tmp_out)
                except OSError:
                    pass
            print(f"[GammaDeck] Burn captions skipped ({reason}); keeping clean MP4 + .srt", flush=True)
            return (False, reason)
        if same_path:
            os.replace(tmp_out, output_mp4)
        return (True, "ok")
    except Exception as exc:
        if same_path and os.path.isfile(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass
        reason = type(exc).__name__
        print(f"[GammaDeck] Burn captions skipped ({reason}); keeping clean MP4 + .srt", flush=True)
        return (False, reason)


def clean_slide_heading_label(heading: str) -> str:
    """Strip internal Beat/Slide/Step prefixes before rendering viewer-facing overlay text."""
    s = str(heading or "").strip()
    return _SLIDE_PREFIX_RE.sub("", s).strip()


_NUM_UNIT_PAIR_RE = re.compile(
    r"(-?\d+(?:[.,–-]\d+)*)\s+(days?|hrs?|hours?|mins?|minutes?|secs?|seconds?|weeks?|months?|years?|cm/hr|cm|mm|m/s|mg/kg|g/L|kg|mg|g|L|pH|percent|%)\b",
    re.IGNORECASE,
)
_LABEL_NUM_PAIR_RE = re.compile(r"\b(pH)\s+(\d+(?:\.\d+)?)\b", re.IGNORECASE)


_COMPOUND_METRIC_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!\w)pH\s+(?:of\s+|above\s+|below\s+|under\s+|over\s+|exceeds?\s+|<=?\s*|>=?\s*)?\d+(?:\.\d+)?(?:\s+or\s+(?:below|above|less|more|higher|lower))?", re.IGNORECASE),
    re.compile(r"(?<!\w)[-−]?\d+(?:\.\d+)?\s*°[CF]\s+for\s+\d+(?:\.\d+)?\s*(?:min(?:ute)?s?|sec(?:ond)?s?|h(?:ou)?rs?)", re.IGNORECASE),
    re.compile(r"(?<!\w)[-−]?\d+(?:\.\d+)?\s*°[CF]\s+or\s+(?:below|above|less|more|higher|lower)", re.IGNORECASE),
    re.compile(r"(?<!\w)\d+(?:\.\d+)?\s*(?:to|-|–)\s*\d+(?:\.\d+)?\s*(?:days?|hours?|mins?|minutes?|secs?|seconds?|°[CF]|%)", re.IGNORECASE),
)


def _group_atomic_tokens(text: str) -> list[str]:
    """Group compound metric phrases & number+unit pairs using explicit ASCII space split."""
    normalized = " ".join(str(text or "").split())
    protected = normalized
    for pat in _COMPOUND_METRIC_RES:
        protected = pat.sub(lambda m: m.group(0).replace(" ", "\u00A0"), protected)
    protected = _NUM_UNIT_PAIR_RE.sub(lambda m: f"{m.group(1)}\u00A0{m.group(2)}", protected)
    protected = _LABEL_NUM_PAIR_RE.sub(lambda m: f"{m.group(1)}\u00A0{m.group(2)}", protected)
    return [tok for tok in protected.split(" ") if tok]


def _wrap_srt_lines(text: str, max_chars: int = 42, max_lines: int = 2) -> list[str]:
    """Wrap cue text strictly within max_chars per line (never dumping overflow onto line 2)."""
    tokens = _group_atomic_tokens(text)
    if not tokens:
        return []
    lines: list[str] = []
    cur = tokens[0].replace("\u00A0", " ")
    for tok in tokens[1:]:
        plain = tok.replace("\u00A0", " ")
        if len(cur) + 1 + len(plain) <= max_chars:
            cur = f"{cur} {plain}"
        else:
            lines.append(cur)
            cur = plain
            if len(lines) >= max_lines:
                return lines
    lines.append(cur)
    return lines[:max_lines]


def _split_caption_clauses(text: str, max_cue_chars: int = 80) -> list[str]:
    """Split long sentences at natural phrase/clause boundaries so every SRT cue stays <= 2 lines x 42 chars."""
    sentences = _split_sentences_decimal_safe(text)
    if not sentences:
        return []

    def _chunk_tokens(phrase: str) -> list[str]:
        tokens = _group_atomic_tokens(phrase)
        chunks: list[str] = []
        buf: list[str] = []
        line1_len = 0
        line_num = 1
        for tok in tokens:
            plain = tok.replace("\u00A0", " ")
            if not buf:
                buf.append(plain)
                line1_len = len(plain)
                continue
            cand_len = line1_len + 1 + len(plain)
            if cand_len <= 42:
                buf.append(plain)
                line1_len = cand_len
            elif line_num == 1 and len(plain) <= 42:
                buf.append(plain)
                line_num = 2
                line1_len = len(plain)
            else:
                chunks.append(" ".join(buf))
                buf = [plain]
                line_num = 1
                line1_len = len(plain)
        if buf:
            chunks.append(" ".join(buf))
        return chunks

    cues: list[str] = []
    for sent in sentences:
        if len(sent) <= max_cue_chars:
            cues.extend(_chunk_tokens(sent))
            continue
        # First split on natural punctuation clauses (preserving punctuation on the left clause)
        raw_clauses = [c.strip() for c in re.split(r"(?<=[,;:])\s+", sent) if c.strip()]
        # Further split any clause still too long on natural conjunctions
        fine_clauses: list[str] = []
        for cl in raw_clauses:
            if len(cl) <= max_cue_chars:
                fine_clauses.append(cl)
            else:
                parts = [p.strip() for p in re.split(r"\s+(?=(?:while|whereas|because|and|but|or|so)\b)", cl, flags=re.IGNORECASE) if p.strip()]
                fine_clauses.extend(parts)
        for fc in fine_clauses:
            cues.extend(_chunk_tokens(fc))
    # 1. Merge 1-2 word sentence-opening micro-cues (e.g. 'Actually,') forward into the next cue
    _OPENER_RE = re.compile(
        r"^(?:actually|conversely|however|therefore|consequently|meanwhile|finally|instead|otherwise|specifically|similarly|additionally|furthermore|moreover)\b",
        re.IGNORECASE,
    )
    merged_fwd: list[str] = []
    i = 0
    while i < len(cues):
        cur = cues[i]
        is_micro_open = len(cur.split()) <= 2 and bool(re.search(r"[,:;]$", cur.strip()) or _OPENER_RE.match(cur.strip()))
        if is_micro_open and i + 1 < len(cues) and len(cur) + 1 + len(cues[i + 1]) <= 82:
            merged_fwd.append(f"{cur} {cues[i + 1]}")
            i += 2
        else:
            merged_fwd.append(cur)
            i += 1
    # 2. Merge tiny orphan trailing cues (<= 3 words) backward or rebalance cleanly from neighbor
    _TRANSITION_START_RE = re.compile(
        r"^(?:actually|conversely|however|therefore|consequently|meanwhile|finally|instead|otherwise|specifically|similarly|additionally|furthermore|moreover)[,;]?\s*$",
        re.IGNORECASE,
    )
    merged: list[str] = []
    for c in merged_fwd:
        is_trans_start = bool(_TRANSITION_START_RE.match(c.strip()))
        prev_ends_sent = bool(merged and re.search(r"[.!?]$", merged[-1].strip()))
        if merged and len(c.split()) <= 3 and not is_trans_start and not prev_ends_sent:
            if len(merged[-1]) + 1 + len(c) <= 82:
                merged[-1] = f"{merged[-1]} {c}"
                continue
            # Rebalance last 1-2 atomic tokens from previous cue into orphan so neither cue is <4 words
            prev_toks = _group_atomic_tokens(merged[-1])
            cur_toks = _group_atomic_tokens(c)
            if len(prev_toks) >= 5:
                move = 2 if len(prev_toks) >= 7 else 1
                new_prev = " ".join(t.replace("\u00A0", " ") for t in prev_toks[:-move])
                new_cur = " ".join(t.replace("\u00A0", " ") for t in (prev_toks[-move:] + cur_toks))
                if len(new_prev) <= 82 and len(new_cur) <= 82:
                    merged[-1] = new_prev
                    merged.append(new_cur)
                    continue
        merged.append(c)
    return merged


def compute_overlay_composite_offset(
    position: str,
    target_x: int,
    target_y: int,
    card_w: int = 500,
    card_h: int = 300,
    canvas_w: int = 1920,
    canvas_h: int = 1080,
    scale_factor: float = 0.62,
) -> tuple[int, int]:
    """Compute exact FFmpeg overlay (x, y) aligning citation_stat_card's painted box to (target_x, target_y).

    Inside citation_stat_card.html (.alpha-mode.landscape #stage):
    justify-content: flex-end; align-items: flex-end; padding: 64px 84px 120px 84px.
    At 0.62x scale, the card's bottom-right sits 52px from right and 74px from bottom of the overlay canvas.
    """
    ov_w = int(round(canvas_w * scale_factor))
    ov_h = int(round(canvas_h * scale_factor))
    right_pad = int(round(84 * scale_factor))
    bottom_pad = int(round(120 * scale_factor))
    ox = (target_x + card_w) - (ov_w - right_pad)
    oy = (target_y + card_h) - (ov_h - bottom_pad)
    return (int(ox), int(oy))


def detect_broken_image_placeholder(card_png: str) -> bool:
    """Detect non-fatal broken-image placeholder signature (large uniform mid-grey interior block)."""
    try:
        import numpy as np
        if not card_png or not os.path.isfile(card_png):
            return False
        with Image.open(card_png) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
        h, w, _ = rgb.shape
        if w < 200 or h < 200:
            return False
        # Inspect central interior region for a flat neutral mid-grey box (140..215, low chroma, low std)
        roi = rgb[int(h * 0.25):int(h * 0.75), int(w * 0.25):int(w * 0.75), :]
        chroma = np.max(roi, axis=2) - np.min(roi, axis=2)
        luma = roi.mean(axis=2)
        grey_flat = (luma >= 145.0) & (luma <= 215.0) & (chroma <= 8.0)
        frac = float(grey_flat.mean())
        if frac >= 0.45 and float(luma[grey_flat].std()) <= 5.0:
            return True
    except Exception:
        pass
    return False


def pick_quietest_overlay_position(
    card_png: str,
    ov_w: int = 500,
    ov_h: int = 300,
    margin: int = 36,
    max_density: float = 14.0,
    max_tile_density: float = 24.0,
    max_top_strip_density: float = 18.0,
    return_scores: bool = False,
    return_meta: bool = False,
) -> str | None | tuple[str | None, dict[str, float]] | tuple[str | None, dict[str, float], tuple[int, int, int, int]]:
    """Pick the quietest corner for the painted citation_stat_card box using global + 4x3 tile + top-strip checks."""
    import numpy as np
    if not card_png or not os.path.isfile(card_png):
        if return_meta:
            return ("bottom_left", {}, (margin, 1080 - min(ov_h, 1008) - margin, min(ov_w, 1848), min(ov_h, 1008)))
        return ("bottom_left", {}) if return_scores else "bottom_left"
    with Image.open(card_png) as im:
        gray = np.asarray(im.convert("L"), dtype=np.float32)
    h, w = gray.shape
    cw = min(ov_w, w - 2 * margin)
    ch = min(ov_h, h - 2 * margin)
    card_boxes = {
        "bottom_left": (margin, h - ch - margin),
        "bottom_center": (max(margin, (w - cw) // 2), h - ch - margin),
        "top_left": (margin, margin),
        "bottom_right": (w - cw - margin, h - ch - margin),
    }

    def _roi_score(sub: "np.ndarray") -> float:
        if sub.size == 0:
            return 0.0
        gx = float(np.abs(np.diff(sub, axis=1)).mean()) if sub.shape[1] > 1 else 0.0
        gy = float(np.abs(np.diff(sub, axis=0)).mean()) if sub.shape[0] > 1 else 0.0
        return round(float(float(sub.std()) * 0.6 + (gx + gy) * 2.5), 2)

    scores: dict[str, float] = {}
    bboxes: dict[str, tuple[int, int, int, int]] = {}
    best_pos: str | None = None
    best_score = float("inf")
    lowest_pos: str = "bottom_left"
    lowest_raw_score = float("inf")
    for name, (x, y) in card_boxes.items():
        # Include slight upward margin for protruding KEY FACT pill badge
        y_top = max(0, y - 16)
        roi = gray[y_top : y + ch, x : x + cw]
        if roi.size == 0:
            continue
        global_score = _roi_score(roi)
        if global_score < lowest_raw_score:
            lowest_raw_score = global_score
            lowest_pos = name
        # 4x3 tile max ink check (rejects 2-3 corner words diluted across blank pixels)
        rh, rw = roi.shape
        th, tw = max(1, rh // 3), max(1, rw // 4)
        peak_tile = 0.0
        for r_i in range(3):
            for c_i in range(4):
                ts = _roi_score(roi[r_i * th : (r_i + 1) * th, c_i * tw : (c_i + 1) * tw])
                if ts > peak_tile:
                    peak_tile = ts
        top_strip = _roi_score(roi[: max(1, rh // 4), :])
        scores[name] = global_score
        bboxes[name] = (int(x), int(y), int(cw), int(ch))
        if global_score <= max_density and peak_tile <= max_tile_density and top_strip <= max_top_strip_density:
            if global_score < best_score:
                best_score = global_score
                best_pos = name
    chosen = best_pos
    chosen_bbox = bboxes.get(chosen or lowest_pos, (margin, h - ch - margin, int(cw), int(ch)))
    if return_meta:
        return chosen, scores, chosen_bbox
    return (chosen, scores) if return_scores else chosen


def is_threshold_stat_value(stat_val: str) -> bool:
    """Return True when a stat is a threshold, pH, negative, temperature, or range (disable count-up)."""
    s = str(stat_val or "").strip()
    return bool(re.match(r"^\s*-", s) or re.search(r"(?:\bpH\b|°\s*[CF]|above|below|under|over|max|min|<=|>=|<|>|–)", s, re.IGNORECASE))


def write_gamma_srt(
    timeline_items: list[dict[str, Any]],
    out_srt_path: str,
    intro_offset_sec: float = 0.0,
    max_end_sec: float | None = None,
) -> bool:
    """Write monotonic UTF-8 SRT captions (<= 2 lines, <= 42 chars/line, punctuation intact, + intro offset)."""
    os.makedirs(os.path.dirname(os.path.abspath(out_srt_path)), exist_ok=True)
    cursor = max(0.0, float(intro_offset_sec))
    cue_idx = 1
    blocks: list[str] = []
    for item in timeline_items or []:
        dur = max(0.5, float(item.get("duration") or (float(item.get("end_sec") or 0.0) - float(item.get("start_sec") or 0.0)) or 4.0))
        # Prefer original un-normalized narration so commas, colons, hyphens, and decimals remain intact
        raw_txt = str(
            item.get("display_narration")
            or item.get("raw_narration")
            or item.get("caption_text")
            or item.get("display_text")
            or item.get("narration")
            or item.get("marathi_narration")
            or item.get("script")
            or ""
        ).strip()
        if not raw_txt:
            cursor += dur
            continue
        cues = _split_caption_clauses(raw_txt, max_cue_chars=80)
        if not cues:
            cursor += dur
            continue
        total_weight = max(1, sum(len(c) for c in cues))
        # Duration-aware split pass: split any cue exceeding 7.0s cleanly at midpoint boundary
        timed_cues: list[tuple[str, float, float]] = []
        seg_start = cursor
        for c_idx, cue_txt in enumerate(cues):
            frac = len(cue_txt) / float(total_weight)
            seg_end = (cursor + dur) if c_idx == len(cues) - 1 else min(cursor + dur - 0.04, seg_start + max(0.4, dur * frac))
            if seg_end <= seg_start:
                seg_end = seg_start + 0.4
            if max_end_sec is not None and seg_end > max_end_sec and max_end_sec >= seg_start + 0.5:
                seg_end = float(max_end_sec)
            if (seg_end - seg_start) > 7.0:
                toks = _group_atomic_tokens(cue_txt)
                if len(toks) >= 4:
                    mid = len(toks) // 2
                    left_txt = " ".join(t.replace("\u00A0", " ") for t in toks[:mid])
                    right_txt = " ".join(t.replace("\u00A0", " ") for t in toks[mid:])
                    lw = max(1, len(left_txt))
                    rw = max(1, len(right_txt))
                    split_t = seg_start + (seg_end - seg_start) * (lw / float(lw + rw))
                    timed_cues.append((left_txt, seg_start, split_t - 0.01))
                    timed_cues.append((right_txt, split_t + 0.01, seg_end))
                else:
                    timed_cues.append((cue_txt, seg_start, seg_end))
            else:
                timed_cues.append((cue_txt, seg_start, seg_end))
            seg_start = seg_end + 0.02
        # Duration-aware forward-merge for short standalone openers (<=1.7s comma opener, OR <1.5s <=2-word non-terminal cue)
        merged_timed: list[tuple[str, float, float]] = []
        ti = 0
        while ti < len(timed_cues):
            ct, ts, te = timed_cues[ti]
            c_dur = te - ts
            words = ct.split()
            is_comma_opener = len(words) == 1 and c_dur <= 1.7 and ct.strip().endswith(",")
            is_short_nonterm = len(words) <= 2 and c_dur < 1.5 and not re.search(r"[.?!]$", ct.strip())
            if (
                (is_comma_opener or is_short_nonterm)
                and ti + 1 < len(timed_cues)
                and len(ct) + 1 + len(timed_cues[ti + 1][0]) <= 82
                and (timed_cues[ti + 1][2] - ts) <= 7.0
            ):
                nxt_ct, _, nxt_te = timed_cues[ti + 1]
                merged_timed.append((f"{ct} {nxt_ct}", ts, nxt_te))
                ti += 2
            else:
                merged_timed.append((ct, ts, te))
                ti += 1
        for cue_txt, t_s, t_e in merged_timed:
            lines = _wrap_srt_lines(cue_txt, max_chars=42, max_lines=2)
            if lines:
                blocks.append(
                    f"{cue_idx}\n"
                    f"{_format_srt_timestamp(t_s)} --> {_format_srt_timestamp(t_e)}\n"
                    + "\n".join(lines)
                )
                cue_idx += 1
        cursor += dur
    if not blocks:
        return False
    with open(out_srt_path, "w", encoding="utf-8") as fh:
        fh.write("\n\n".join(blocks) + "\n")
    return True


def _is_valid_stat_candidate(cand: str) -> bool:
    s = str(cand or "").strip()
    if not s or len(s) > 28 or not re.search(r"\d", s):
        return False
    if _BAD_STAT_CTX_RE.match(s):
        return False
    return True


def _normalize_stat_key(val: str) -> str:
    """Normalize a stat string for cross-card deduplication (keeps digits + unit/word tokens)."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.%°/-]+", " ", str(val or "").lower())).strip()


def should_skip_redundant_overlay(
    item: dict[str, Any],
    stat_val: str,
    locked_facts: list[str] | None = None,
) -> str | None:
    """Skip KEY FACT overlays on multi-metric cards or when the stat already sits in Key Parameters."""
    beat_blob = " ".join([
        str(item.get("scene") or item.get("title") or ""),
        str(item.get("display_narration") or item.get("narration") or item.get("marathi_narration") or item.get("script") or ""),
        " ".join(str(b) for b in (item.get("bullets") or [])),
    ])
    card_metrics = extract_key_metrics_verbatim(beat_blob, max_items=6)
    if len(card_metrics) >= 3:
        return "multi_metric_card"

    stat_norm = _normalize_stat_key(stat_val)
    # Skip if the exact numeric token is already displayed in this card's heading or bullets
    visible_card_blob = " ".join([
        str(item.get("scene") or item.get("title") or ""),
        " ".join(str(b) for b in (item.get("bullets") or [])),
    ])
    m_num = re.search(r"-?\d+(?:\.\d+)?", str(stat_val or ""))
    if m_num and re.search(rf"(?<![-\d.]){re.escape(m_num.group(0))}(?!\d)", visible_card_blob):
        return "already_in_card_text"
    card_facts = [str(f).strip() for f in (item.get("locked_facts") or []) if str(f).strip()]
    fact_metrics: set[str] = set()
    for cf in card_facts:
        for fm in extract_key_metrics_verbatim(cf, max_items=6):
            fact_metrics.add(_normalize_stat_key(fm))
    for lf in (locked_facts or []):
        lfs = str(lf or "").strip()
        if not lfs:
            continue
        for fm in extract_key_metrics_verbatim(lfs, max_items=6):
            if re.search(rf"(?<![-\d.]){re.escape(fm.strip())}(?!\d)", beat_blob, re.IGNORECASE):
                fact_metrics.add(_normalize_stat_key(fm))
    if len(fact_metrics) >= 2 and stat_norm in fact_metrics:
        return "already_displayed_in_key_parameters"
    return None


def extract_verified_numeric_stat(
    item: dict[str, Any],
    locked_facts: list[str] | None = None,
    *,
    return_source: bool = False,
    exclude_stats: set[str] | None = None,
) -> str | tuple[str, str] | None:
    """Extract unused verified numeric KPI (priority: hero_stat/citation -> locked_facts -> beat_metric)."""
    excl = {_normalize_stat_key(x) for x in (exclude_stats or set()) if x}

    def _ok(val: str) -> bool:
        return _is_valid_stat_candidate(val) and _normalize_stat_key(val) not in excl

    def _wrap(val: str, src: str) -> str | tuple[str, str]:
        return (val, src) if return_source else val

    # 1. Explicit hero_stat / highlight_stat / citations[]
    for key, src_lbl in (("highlight_stat", "hero_stat"), ("hero_stat", "hero_stat")):
        cand = str(item.get(key) or "").strip()
        if _ok(cand):
            return _wrap(cand, src_lbl)

    cits = item.get("citations") if isinstance(item.get("citations"), list) else []
    for cit in cits:
        ctext = str(cit.get("label") or cit.get("value") or "") if isinstance(cit, dict) else str(cit or "")
        for tok in extract_key_metrics_verbatim(ctext, max_items=4):
            if _ok(tok):
                return _wrap(tok, "citation")

    _STOPWORDS = {"food", "temp", "temperature", "keep", "control", "value", "values", "time", "with", "that", "this", "from", "have", "must", "will", "should", "when", "into", "over", "under", "more", "less", "level", "levels", "step", "card", "slide", "beat"}

    def _metric_in_blob(tok: str, blob: str) -> bool:
        """Strict boundary check so '0°C' NEVER matches inside '-18°C', '10°C', or '20°C'."""
        escaped = re.escape(tok.strip())
        pattern = rf"(?<![-\d.]){escaped}(?![\d])"
        return bool(re.search(pattern, blob, re.IGNORECASE))

    beat_blob = " ".join([
        str(item.get("scene") or item.get("title") or ""),
        str(item.get("display_narration") or item.get("narration") or item.get("marathi_narration") or item.get("script") or ""),
        " ".join(str(b) for b in (item.get("bullets") or [])),
    ])
    beat_words = {w for w in re.findall(r"[a-zA-Z]{4,}", beat_blob.lower()) if w not in _STOPWORDS}

    # 2. Grounded locked_facts[] (strictly bound to THIS card's own text/metric — zero cross-slide leaks)
    card_facts = [str(f).strip() for f in (item.get("locked_facts") or []) if str(f).strip()]
    for cf in card_facts:
        for tok in extract_key_metrics_verbatim(cf, max_items=4):
            if _ok(tok) and _metric_in_blob(tok, beat_blob):
                return _wrap(tok, "locked_fact")

    for lf in (locked_facts or []):
        lfs = str(lf or "").strip()
        if not lfs:
            continue
        lf_words = {w for w in re.findall(r"[a-zA-Z]{4,}", lfs.lower()) if w not in _STOPWORDS}
        shared = beat_words & lf_words
        for tok in extract_key_metrics_verbatim(lfs, max_items=4):
            if _ok(tok) and _metric_in_blob(tok, beat_blob) and (len(shared) >= 2 or _metric_in_blob(tok, beat_blob)):
                return _wrap(tok, "locked_fact")

    # 3. Verbatim numeric metric extracted from beat narration/bullets
    for tok in extract_key_metrics_verbatim(beat_blob, max_items=4):
        if _ok(tok):
            return _wrap(tok, "beat_metric")

    return (None, "none") if return_source else None


def render_static_watermark_overlay_png(
    logo_path: str,
    out_png: str,
    width: int,
    height: int,
    backdrop_mode: str = "auto",
    sample_card_png: str | None = None,
) -> str:
    """Render a single transparent WxH PNG watermark matching course_slates.py coords identically."""
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")
    with Image.open(logo_path) as logo_im:
        logo_rgba = logo_im.convert("RGBA")
        target_h = max(32, int(height * 0.048))
        ratio = target_h / max(1.0, float(logo_rgba.height))
        target_w = min(int(width * 0.16), max(24, int(round(logo_rgba.width * ratio))))
        if logo_rgba.width > target_w:
            logo_rgba = ImageOps.contain(logo_rgba, (target_w, target_h), method=Image.Resampling.LANCZOS)
        else:
            logo_rgba = logo_rgba.resize((target_w, target_h), Image.Resampling.LANCZOS)

        pad_x, pad_y = 18, 10
        pill_w = logo_rgba.width + pad_x * 2
        pill_h = logo_rgba.height + pad_y * 2
        px2 = width - max(32, int(width * 0.02))
        px1 = max(12, px2 - pill_w)
        py1 = max(24, int(height * 0.024))
        py2 = py1 + pill_h

        mean_luma, luma_std = 40.0, 0.0
        if sample_card_png and os.path.isfile(sample_card_png):
            with Image.open(sample_card_png) as sc:
                roi = sc.convert("L").crop((px1, py1, px2, py2))
                hist = roi.histogram()
                tot = max(1, sum(hist))
                mean_luma = sum(v * c for v, c in enumerate(hist)) / float(tot)
                luma_std = (sum(((v - mean_luma) ** 2) * c for v, c in enumerate(hist)) / float(tot)) ** 0.5
        eff_mode = choose_effective_backdrop(backdrop_mode, mean_luma, luma_std)
        radius = max(10, pill_h // 2)
        if eff_mode == "light_pill":
            draw.rounded_rectangle([px1, py1, px2, py2], radius=radius, fill=(255, 255, 255, 240), outline=(15, 23, 42, 46), width=2)
        elif eff_mode == "dark_pill":
            draw.rounded_rectangle([px1, py1, px2, py2], radius=radius, fill=(15, 23, 42, 230), outline=(255, 255, 255, 58), width=2)
        overlay.paste(logo_rgba, (px1 + pad_x, py1 + pad_y), logo_rgba)
    overlay.save(out_png, "PNG")
    return out_png


def apply_static_watermark_post_xfade(
    in_mp4: str,
    watermark_png: str,
    out_mp4: str,
) -> str:
    """Composite a static transparent watermark PNG across the full stitched video (never truncating)."""
    cmd = [
        "ffmpeg", "-y",
        "-i", in_mp4,
        "-i", watermark_png,
        "-filter_complex", "[0:v][1:v]overlay=0:0:eof_action=repeat:shortest=0[vout]",
        "-map", "[vout]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "fast", "-crf", "21", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart",
        out_mp4,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out_mp4


def build_ken_burns_vf(width: int, height: int, frames: int, index: int, fps: int = 30) -> str:
    """Build 2x Lanczos-supersampled smooth alternating Ken Burns filter (1.00 <-> 1.025, anti-shimmer)."""
    if index % 2 == 0:
        z_expr = "min(zoom+0.00025,1.025)"
        x_expr = "iw/2-(iw/zoom/2)"
    else:
        z_expr = "max(1.025-on*0.00022,1.00)"
        x_expr = "iw/2-(iw/zoom/2)+on*0.12"
    return (
        f"scale={width * 2}:{height * 2}:flags=lanczos:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps},"
        f"setsar=1,format=yuv420p"
    )


def _animate_card_ken_burns(
    card_png: str,
    out_mp4: str,
    width: int,
    height: int,
    duration: float,
    index: int,
    brand_logo_path: str | None = None,
    logo_backdrop: str = "auto",
) -> str:
    """Animate a single PNG card with anti-shimmer Ken Burns motion & luminance-safe logo pill."""
    dur = max(1.5, float(duration))
    fps = 30
    frames = max(45, int(round(dur * fps)))
    src_png = card_png
    if brand_logo_path and os.path.isfile(brand_logo_path):
        stamped = f"{out_mp4}.logo.png"
        try:
            apply_logo_watermark_pil(card_png, brand_logo_path, dst_png=stamped, backdrop_mode=logo_backdrop)
            src_png = stamped
        except Exception as wm_exc:
            print(f"[GammaDeck] Logo watermark skipped for card {index} ({wm_exc})")

    vf = build_ken_burns_vf(width, height, frames, index, fps=fps)
    cmd = [
        "ffmpeg", "-y", "-loop", "1", "-i", src_png, "-t", f"{dur:.3f}",
        "-vf", vf, "-c:v", "libx264", "-preset", "fast", "-crf", "21",
        "-pix_fmt", "yuv420p", "-an", out_mp4,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Gamma card Ken Burns FFmpeg failed (card {index}): {proc.stderr[-400:]}")
    return out_mp4


def resolve_overlay_source_text(item: dict[str, Any]) -> str:
    """Resolve verified citation source text strictly from citation_label / citations[0].source_title (never headline)."""
    lbl = str(item.get("citation_label") or "").strip()
    if lbl:
        return lbl[:64]
    cites = item.get("citations")
    if isinstance(cites, list) and cites and isinstance(cites[0], dict):
        src_t = str(cites[0].get("source_title") or cites[0].get("label") or cites[0].get("title") or "").strip()
        if src_t:
            return src_t[:64]
    return str(item.get("source_title") or "").strip()[:64]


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
    brand_logo_path: str | None = None,
    brand_kit: dict[str, Any] | None = None,
    enable_stat_overlays: bool = True,
    logo_backdrop: str = "auto",
    locked_facts: list[str] | None = None,
    intro_offset_sec: float = 0.0,
) -> dict[str, Any]:
    """Animate PNG cards with anti-shimmer Ken Burns, logo pill watermark, cross-dissolves, SRT & diagnostics."""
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
    overlays_applied = 0
    overlays_skipped = 0
    overlay_sources: list[str] = []
    overlay_reason = "none"
    last_overlay_idx = -99
    used_overlay_stats: set[str] = set()
    configured_backdrop = logo_backdrop if logo_backdrop in _ALLOWED_LOGO_BACKDROPS else resolve_logo_backdrop(brand_kit, None)
    eff_backdrop = configured_backdrop
    has_static_logo = bool(brand_logo_path and os.path.isfile(brand_logo_path))
    for idx, (card_png, dur) in enumerate(zip(png_cards, durations)):
        mp4_p = os.path.join(work_dir, f"gamma_card_anim_{idx:03d}.mp4")
        # Do NOT bake logo onto individual slides before zoompan/xfade — applied once post-xfade instead
        _animate_card_ken_burns(
            card_png,
            mp4_p,
            canvas_w,
            canvas_h,
            dur,
            index=idx,
            brand_logo_path=None,
            logo_backdrop=configured_backdrop,
        )
        # Optional citation_stat_card VP9-alpha overlay (max 2, non-adjacent, deduped, pre-render density skip)
        avoid_first = n_cards > 2 and idx == 0
        non_adj_ok = (idx - last_overlay_idx) >= 2
        if enable_stat_overlays and overlays_applied < 2 and idx < len(timeline_items) and not avoid_first and non_adj_ok:
            stat_res = extract_verified_numeric_stat(
                timeline_items[idx],
                locked_facts=locked_facts,
                return_source=True,
                exclude_stats=used_overlay_stats,
            )
            stat_val, stat_src = stat_res if isinstance(stat_res, tuple) else (stat_res, "none")
            if stat_val:
                stat_key = _normalize_stat_key(stat_val)
                skip_reason = should_skip_redundant_overlay(timeline_items[idx], stat_val, locked_facts=locked_facts)
                if skip_reason:
                    overlays_skipped += 1
                    overlay_reason = skip_reason
                    print(
                        f"[GammaDeck] Overlay idx={idx} stat={stat_key} pos=skip reason={skip_reason}",
                        flush=True,
                    )
                    scene_mp4s.append(mp4_p)
                    planned_shots.append({"start_sec": round(cursor, 3), "end_sec": round(cursor + dur, 3), "shot_type": "gamma_deck"})
                    cursor += dur
                    continue
                # Actual painted citation_stat_card box at 0.62x scale (~500x300, NOT full 1190x670 canvas)
                ov_w_card = int(round(780 * 0.62)) + 16
                ov_h_card = int(round(460 * 0.62)) + 16
                ov_pos, ov_scores, ov_bbox = pick_quietest_overlay_position(
                    card_png, ov_w=ov_w_card, ov_h=ov_h_card, max_density=20.0, return_meta=True
                )
                best_label = ov_pos or (min(ov_scores, key=ov_scores.get) if ov_scores else "bottom_left")
                print(
                    f"[GammaDeck] Overlay idx={idx} stat={stat_key} pos={ov_pos or 'skip'} "
                    f"best_pos={best_label} bbox={ov_bbox[0]},{ov_bbox[1]},{ov_bbox[2]},{ov_bbox[3]} "
                    f"scores={ov_scores} threshold=20.0",
                    flush=True,
                )
                if ov_pos is None:
                    overlays_skipped += 1
                    overlay_reason = "all_regions_text_dense"
                else:
                    try:
                        from engine.compositor import composite_vp9_alpha_overlay
                        from engine.gsap_template_renderer import render_gsap_alpha_webm

                        ov_webm = os.path.join(work_dir, f"gamma_stat_ov_{idx:03d}.webm")
                        bk = brand_kit if isinstance(brand_kit, dict) else {}
                        verified_src = resolve_overlay_source_text(timeline_items[idx])
                        badge_lbl = (
                            "KEY FACT" if stat_src == "locked_fact"
                            else ("KEY METRIC" if stat_src == "beat_metric" else "SOURCE")
                        )
                        ov_props = {
                            "hero_stat": stat_val,
                            "no_count_up": is_threshold_stat_value(stat_val),
                            "claim_short": verified_src if verified_src else "",
                            "citation_label": badge_lbl,
                            "source_title": verified_src,
                            "duration_sec": min(4.5, max(2.0, dur * 0.55)),
                            "brand_name": str(bk.get("brand_name") or "").strip(),
                            "primary_color": str(bk.get("primary_color") or bk.get("primary_hex") or "#0F766E"),
                            "accent_color": str(bk.get("accent_color") or bk.get("accent_hex") or "#F59E0B"),
                        }
                        render_gsap_alpha_webm(
                            "citation_stat_card",
                            ov_props,
                            ov_webm,
                            width=canvas_w,
                            height=canvas_h,
                        )
                        if os.path.isfile(ov_webm):
                            ov_out = os.path.join(work_dir, f"gamma_card_anim_ov_{idx:03d}.mp4")
                            composite_vp9_alpha_overlay(
                                mp4_p, ov_webm, ov_out, scale_factor=0.62, corner_margin=36, position=ov_pos
                            )
                            mp4_p = ov_out
                            overlays_applied += 1
                            last_overlay_idx = idx
                            used_overlay_stats.add(stat_key)
                            overlay_sources.append(stat_src)
                            overlay_reason = "ok"
                        else:
                            overlays_skipped += 1
                            if overlay_reason == "none":
                                overlay_reason = "webm_not_created"
                    except Exception as ov_exc:
                        overlays_skipped += 1
                        overlay_reason = f"exception_{type(ov_exc).__name__}"
                        print(f"[GammaDeck] Stat alpha overlay skipped for card {idx} ({type(ov_exc).__name__})")
            else:
                overlays_skipped += 1
                if overlay_reason == "none":
                    overlay_reason = "no_unused_verified_numeric_stat"
        elif not enable_stat_overlays:
            overlays_skipped += 1
            overlay_reason = "disabled"
        else:
            overlays_skipped += 1
        scene_mp4s.append(mp4_p)
        planned_shots.append({"start_sec": round(cursor, 3), "end_sec": round(cursor + dur, 3), "shot_type": "gamma_deck"})
        cursor += dur

    print(
        f"[GammaDeck] Overlays: applied={overlays_applied} skipped={overlays_skipped} "
        f"sources={','.join(overlay_sources) or 'none'} reason={overlay_reason}",
        flush=True,
    )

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

    # Single static post-xfade watermark overlay (no Ken Burns scale jump, no horizontal slide during transitions)
    if has_static_logo and brand_logo_path:
        try:
            wm_png = os.path.join(work_dir, "gamma_static_watermark.png")
            render_static_watermark_overlay_png(
                brand_logo_path,
                wm_png,
                canvas_w,
                canvas_h,
                backdrop_mode=configured_backdrop,
                sample_card_png=png_cards[0] if png_cards else None,
            )
            wm_tmp = os.path.join(work_dir, "gamma_body_pre_wm.mp4")
            os.replace(output_mp4, wm_tmp)
            apply_static_watermark_post_xfade(wm_tmp, wm_png, output_mp4)
        except Exception as wm_exc:
            print(f"[GammaDeck] Post-xfade static watermark skipped ({type(wm_exc).__name__})")
            if os.path.isfile(os.path.join(work_dir, "gamma_body_pre_wm.mp4")) and not os.path.isfile(output_mp4):
                os.replace(os.path.join(work_dir, "gamma_body_pre_wm.mp4"), output_mp4)

    srt_path = os.path.join(work_dir, "captions.srt")
    srt_written = False
    try:
        srt_written = write_gamma_srt(timeline_items, srt_path, intro_offset_sec=intro_offset_sec)
    except Exception as srt_exc:
        print(f"[GammaDeck] SRT generation skipped ({type(srt_exc).__name__})")

    return {
        "output_mp4": output_mp4,
        "cards": n_cards,
        "body_duration": round(total_audio_dur, 2),
        "total_duration": round(total_audio_dur, 2),
        "overlays_applied": overlays_applied,
        "overlays_skipped": overlays_skipped,
        "overlay_sources": overlay_sources,
        "overlay_reason": overlay_reason,
        "logo_backdrop": configured_backdrop,
        "logo_backdrop_applied": eff_backdrop,
        "template_status": LAST_TEMPLATE_STATUS,
        "text_mode": LAST_TEXT_MODE_USED,
        "watermark": bool(brand_logo_path and os.path.isfile(brand_logo_path)),
        "srt_path": srt_path if srt_written else "",
        "srt_written": srt_written,
    }
