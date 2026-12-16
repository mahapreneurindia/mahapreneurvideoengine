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


def build_gamma_deck_input(
    video_title: str,
    chapters: list[dict[str, Any]],
    language: str = "Marathi",
    language_code: str = "mr",
) -> tuple[str, int]:
    """Build structured inputText with strict language rule and per-card visual directives."""
    blocks: list[str] = []
    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"Slide {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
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

        part = f"# {heading}\n{directive}"
        if stat:
            part += f"\nKey Stat: {stat}"
        if narration:
            part += f"\n{narration}"
        blocks.append(part)

    if not blocks:
        blocks.append(f"# {video_title or 'Overview'}\n[VISUAL DIRECTIVE: Render a 2D Editorial Vector Infographic Illustration]")
    elif video_title:
        blocks[0] = f"# {video_title}\n" + blocks[0]

    if language_code == "en":
        lang_rule = (
            "CRITICAL LANGUAGE RULE: Write ALL slide titles, headings, chart labels, table headers, "
            "and body text strictly in English (en). Do NOT write Marathi or Hindi text.\n\n"
        )
    else:
        lang_rule = (
            f"CRITICAL LANGUAGE RULE: Write ALL slide titles, headings, chart labels, table headers, "
            f"and body text strictly in {language} ({language_code}). "
            f"Do NOT write English headings or English body text.\n\n"
        )
    input_text = lang_rule + "\n---\n".join(blocks)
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


def _normalize_language(raw_lang: str, raw_code: str, chapters: list[dict[str, Any]] | None = None, title: str = "") -> tuple[str, str]:
    """Normalize (language, language_code) to ('Marathi'|'Hindi'|'English', 'mr'|'hi'|'en')."""
    blob = f"{raw_lang} {raw_code}".strip().lower()
    if any(k in blob for k in ("mr", "marathi", "मराठी")):
        return "Marathi", "mr"
    if any(k in blob for k in ("hi", "hindi", "हिंदी", "हिन्दी")):
        return "Hindi", "hi"
    if any(k in blob for k in ("en", "english")):
        return "English", "en"
    sample = f"{title} " + " ".join(str(ch.get("marathi_narration") or ch.get("narration") or "") for ch in (chapters or [])[:2])
    if any("\u0900" <= ch <= "\u097F" for ch in sample):
        return "Marathi", "mr"
    return "Marathi", "mr"


def extract_gamma_options(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Extract gamma_template_id, theme_hint, detected_subject, subject_config, and language."""
    if not isinstance(payload, dict):
        return {
            "gamma_template_id": "",
            "gamma_theme_hint": "",
            "detected_subject": "",
            "gamma_subject_config": {},
            "language": "Marathi",
            "language_code": "mr",
        }
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    script_data = payload.get("script_data") if isinstance(payload.get("script_data"), dict) else {}
    script = payload.get("script") if isinstance(payload.get("script"), dict) else {}

    def _pick(key: str) -> str:
        for src in (script_data, script, data, payload):
            if isinstance(src, dict) and src.get(key):
                return str(src[key]).strip()
        return ""

    subj_cfg = {}
    for src in (script_data, script, data, payload):
        if isinstance(src, dict) and isinstance(src.get("gamma_subject_config"), dict):
            subj_cfg = src["gamma_subject_config"]
            break

    lang_name, lang_code = _normalize_language(
        _pick("gammaLanguage") or _pick("language"),
        _pick("language_code") or _pick("ttsLanguageCode"),
        script_data.get("scenes") or script.get("scenes") or data.get("chapters"),
        _pick("title"),
    )

    return {
        "gamma_template_id": extract_gamma_template_id(_pick("gamma_template_id")),
        "gamma_theme_hint": _pick("gamma_theme_hint"),
        "detected_subject": _pick("detected_subject"),
        "gamma_subject_config": subj_cfg,
        "language": lang_name,
        "language_code": lang_code,
        "image_source": _pick("imageSource") or _pick("image_source") or "pexels",
    }


def build_gamma_image_options(raw_source: str | None) -> dict[str, Any]:
    """Build Gamma imageOptions from pexels | pictographic | aiGenerated (default pexels)."""
    norm = (raw_source or "pexels").strip()
    if norm == "aiGenerated":
        return {
            "source": "aiGenerated",
            "style": "clean minimalist editorial illustration, strictly NO embedded text, NO words, NO labels, NO watermarks",
        }
    if norm == "pictographic":
        return {"source": "pictographic"}
    return {"source": "pexels"}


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
        if best_id:
            print(f"[GammaDeck] Selected exploreTemplateId={best_id} (score={best_score})")
        return best_id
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
    gamma_theme_hint: str = "",
    detected_subject: str = "",
    gamma_subject_config: dict[str, Any] | None = None,
    language: str = "Marathi",
    language_code: str = "mr",
    image_source: str = "pexels",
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
        video_title, chapters, language=language, language_code=language_code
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
        f"VISUAL CONSISTENCY & NO-TEXT IMAGE RULE: Maintain one uniform background color palette and "
        f"typography style across EVERY slide in this deck—do NOT alternate between dark navy slides "
        f"and white slides. Never generate text, labels, or signboards inside AI illustrations. "
        f"Use clean native Gamma tables, donut/bar charts, big stat callouts, and 3-step cards for all "
        f"text and numbers instead of tiny narrow chevron bars. Write 100% of slide headings, chart labels, and body copy strictly in "
        f"{language} ({language_code}) {lang_exclusion}"
    )

    try:
        export_url = ""
        matched_theme_id: str | None = None

        # If no explicit templateId: check custom workspace themes first, else search exploreTemplates
        if not clean_tpl:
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
        if clean_tpl:
            try:
                print(f"[GammaDeck] Path A1: POST /v1.0/agent/generations (templateId={clean_tpl}, lang={language_code})...")
                a_resp = _gamma_request_with_backoff(
                    "POST",
                    f"{GAMMA_API_BASE}/agent/generations",
                    headers=headers,
                    json_body={
                        "prompt": f"{input_text}\n\n{consistency_instructions}",
                        "templateId": clean_tpl,
                        "format": fmt,
                        "numCards": num_cards,
                        "imageOptions": image_options,
                        "additionalInstructions": consistency_instructions,
                        "exportAs": "png",
                    },
                    timeout=30,
                )
                if a_resp.status_code in (200, 201, 202):
                    ag_id = str(a_resp.json().get("generationId") or a_resp.json().get("id") or "").strip()
                    if ag_id:
                        export_url = _poll_generation(f"{GAMMA_API_BASE}/agent/generations/{ag_id}", gamma_api_key, "agent-template")
                elif a_resp.status_code in (400, 404):
                    print(f"[GammaDeck] Path A2: /agent/generations returned {a_resp.status_code}; retrying /generations/from-template...")
                    c_resp = _gamma_request_with_backoff(
                        "POST",
                        f"{GAMMA_API_BASE}/generations/from-template",
                        headers=headers,
                        json_body={
                            "gammaId": clean_tpl,
                            "prompt": f"{input_text}\n\n{consistency_instructions}",
                            "imageOptions": template_image_options,
                            "additionalInstructions": consistency_instructions,
                            "exportAs": "png",
                        },
                        timeout=30,
                    )
                    if c_resp.status_code in (200, 201, 202):
                        cg_id = str(c_resp.json().get("generationId") or c_resp.json().get("id") or "").strip()
                        if cg_id:
                            export_url = _poll_generation(f"{GAMMA_API_BASE}/generations/{cg_id}", gamma_api_key, "from-template")
            except Exception as tpl_exc:
                print(f"[GammaDeck] Template generation fallback to Path B ({tpl_exc})")

        # Path B: Standard /v1.0/generations with textOptions, imageOptions & optional themeId (no templateId)
        if not export_url:
            if not matched_theme_id:
                matched_theme_id = match_gamma_theme_id(
                    gamma_api_key, gamma_theme_hint=gamma_theme_hint, detected_subject=detected_subject
                )
            req_body: dict[str, Any] = {
                "inputText": input_text,
                "textMode": "condense" if len(input_text) > 2500 else "preserve",
                "format": fmt,
                "numCards": num_cards,
                "cardOptions": {"dimensions": dims},
                "textOptions": {
                    "language": language_code,
                    "amount": "medium",
                    "tone": "authoritative, engaging",
                },
                "imageOptions": image_options,
                "additionalInstructions": consistency_instructions,
                "exportAs": "png",
            }
            if matched_theme_id:
                req_body["themeId"] = matched_theme_id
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

        normalized: list[str] = []
        for idx, rp in enumerate(raw_pngs):
            dst = os.path.join(cards_dir, f"card_{idx:03d}.png")
            normalized.append(_resize_pad_card(rp, dst, width, height, bg_rgb))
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
