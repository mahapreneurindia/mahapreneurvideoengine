"""Headless Chromium / Playwright 30fps HTML5+SVG motion-graphics renderer for 2d_animation."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from engine.character_rig import VALID_FRAMINGS, render_character_svg
from tts_sarvam import transliterate_marathi_text

VISUAL_PRESETS = (
    "obsidian_mesh",
    "editorial_light",
    "blueprint_grid",
    "spotlight_stage",
    "aurora_glass",
)
LIGHT_STYLE_PRESETS = frozenset(
    {
        "editorial_light",
        "paper_print",
        "pastel_playful",
        "brutalist_mono",
        "flat_pop_photos",
    }
)
CHOREOGRAPHY_MODES = ("slide_up", "zoom_pop", "lateral_reveal", "card_tilt_in")
VALID_PLATFORM_TARGETS = ("universal", "meta", "youtube")


def align_snapshot_visual_preset(
    visual_preset: str,
    style_preset: str | None = None,
    has_website_snapshot: bool = False,
) -> str:
    """Use editorial_light on website-snapshot Scene 1 when a light style_preset is requested."""
    if has_website_snapshot and str(style_preset or "").strip().lower() in LIGHT_STYLE_PRESETS:
        return "editorial_light"
    return visual_preset


def resolve_platform_target(requested: str | None = None) -> str:
    """Resolve platform_target ('universal' | 'meta' | 'youtube'), defaulting to 'universal'."""
    norm = str(requested or "").strip().lower()
    return norm if norm in VALID_PLATFORM_TARGETS else "universal"


def resolve_visual_preset(requested: str | None = None, job_id: str = "") -> str:
    """Resolve explicit visual_preset or deterministically rotate by job_id hash."""
    norm = str(requested or "").strip().lower()
    if norm in VISUAL_PRESETS:
        return norm
    digest = hashlib.sha256((job_id or "default").encode("utf-8")).hexdigest()
    return VISUAL_PRESETS[int(digest[:8], 16) % len(VISUAL_PRESETS)]


def _rgb_to_hex(color: Any, fallback: str = "#0B1F3A") -> str:
    if isinstance(color, str) and color.startswith("#"):
        return color
    if isinstance(color, (list, tuple)) and len(color) >= 3:
        return f"#{int(color[0]):02X}{int(color[1]):02X}{int(color[2]):02X}"
    return fallback


def _font_face_css() -> str:
    """Build @font-face rules pointing to local Noto Sans Devanagari / Lohit Devanagari fonts."""
    candidates = [
        ("Noto Sans Devanagari", 400, "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf"),
        ("Noto Sans Devanagari", 700, "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf"),
        ("Noto Sans Devanagari", 400, "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Regular.ttf"),
        ("Noto Sans Devanagari", 700, "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Bold.ttf"),
        ("Lohit Devanagari", 400, "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf"),
        ("Noto Sans Devanagari", 400, "C:/Windows/Fonts/Nirmala.ttf"),
        ("Noto Sans Devanagari", 700, "C:/Windows/Fonts/NirmalaB.ttf"),
    ]
    rules: list[str] = []
    for family, weight, path in candidates:
        if os.path.isfile(path):
            uri = Path(path).resolve().as_uri()
            rules.append(
                f"@font-face {{ font-family: '{family}'; font-weight: {weight}; "
                f"font-style: normal; src: url('{uri}') format('truetype'); }}"
            )
    return "\n".join(rules)


def _truncate_words_safely(text: str, max_chars: int = 34, max_words: int = 5) -> str:
    """Truncate text strictly on word boundaries so Devanagari matras/words are never clipped mid-word."""
    words = [w for w in str(text or "").strip().split() if w]
    if not words:
        return ""
    chosen: list[str] = []
    cur_len = 0
    for w in words[:max_words]:
        add_len = len(w) + (1 if chosen else 0)
        if chosen and cur_len + add_len > max_chars:
            break
        chosen.append(w)
        cur_len += add_len
    if not chosen:
        return words[0]
    res = " ".join(chosen)
    if len(chosen) < len(words):
        return f"{res}…"
    return res


def _wrap_svg_lines(text: str, max_chars_per_line: int = 14, max_lines: int = 2) -> list[str]:
    """Wrap short step labels into 1-2 word-safe lines for SVG <tspan> rendering."""
    words = [w for w in str(text or "").strip().split() if w]
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        if len(cur) + 1 + len(w) <= max_chars_per_line:
            cur = f"{cur} {w}"
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if len(lines) < max_lines and cur:
        lines.append(cur)
    return lines[:max_lines]


def _is_date_like_stat(stat_txt: str) -> bool:
    """Return True for numeric dates, compact dates ('20DEC', '5JAN', 'Dec 20'), or years ('2026')."""
    s = str(stat_txt or "").strip()
    if not s:
        return False
    if re.fullmatch(r"\d{1,4}[-/]\d{1,2}(?:[-/]\d{1,4})?|\d{1,4}\.\d{1,2}\.\d{1,4}", s):
        return True
    if re.match(r"^\d{1,2}\s*[-/]?\s*(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)\b", s, re.IGNORECASE):
        return True
    if re.match(r"^(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)\s*[-/]?\s*\d{1,2}\b", s, re.IGNORECASE):
        return True
    if re.fullmatch(r"20\d{2}", s):
        return True
    if not any(sym in s for sym in ("%", "₹", "$", "€", "£")) and re.search(r"\b20\d{2}\b", s):
        return True
    return False


def _is_grounded_stat(stat_txt: str, shot: dict[str, Any]) -> bool:
    """Reject dates/date-fragments and unitless bare integer stats unless grounded in scene copy or paired with a unit/symbol."""
    s = str(stat_txt or "").strip()
    if not s:
        return False
    # Never render dates, compact dates ("20DEC"), or years ("2026") inside stat gauges/donuts
    if _is_date_like_stat(s):
        return False
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        if any(sym in s for sym in ("%", "₹", "$", "€", "£", "+")):
            return True
        copy_blob = " ".join([
            str(shot.get("title") or shot.get("scene_title") or shot.get("headline") or ""),
            str(shot.get("narration") or shot.get("marathi_narration") or ""),
            " ".join(str(b) for b in (shot.get("bullets") or shot.get("points") or shot.get("steps") or shot.get("checklist") or [])),
        ])
        return bool(re.search(rf"(?<!\d){re.escape(s)}(?!\d)", copy_blob))
    return True


def select_hero_svg_type(shot: dict[str, Any], scene_index: int = 0, total_scenes: int = 1) -> str:
    """Pick a topic-matched animated SVG scene type (never blank or generic silhouette)."""
    explicit = str(shot.get("visual_icon_type") or shot.get("scene_layout") or "").strip().lower()
    explicit_map = {
        "comparison_split": "comparison_split",
        "before_after": "comparison_split",
        "donut_chart": "donut_chart",
        "subsidy_gauge": "donut_chart",
        "pie_chart": "donut_chart",
        "bar_chart": "bar_chart",
        "growth_chart": "bar_chart",
        "roi_chart": "bar_chart",
        "timeline_steps": "timeline_steps",
        "process_timeline": "timeline_steps",
        "milestone_flow": "timeline_steps",
        "domicile_local": "domicile_maharashtra",
        "domicile_maharashtra": "domicile_maharashtra",
    }
    if explicit in explicit_map:
        return explicit_map[explicit]
    if isinstance(shot.get("comparison"), dict) and shot["comparison"]:
        return "comparison_split"
    if isinstance(shot.get("chart_bars"), list) and shot["chart_bars"]:
        return "bar_chart"
    if shot.get("chart_value") is not None and str(shot.get("chart_value")).strip():
        return "donut_chart"
    if isinstance(shot.get("timeline_steps"), list) and shot["timeline_steps"]:
        return "timeline_steps"

    shot_type = str(shot.get("shot_type") or "").strip().lower()
    if shot_type == "cta_endcard" or (total_scenes > 1 and scene_index == total_scenes - 1 and shot.get("cta_text")):
        cta_blob = f"{shot.get('title', '')} {shot.get('narration', '')}".lower()
        if any(k in cta_blob for k in ("फॉलो", "follow", "सबस्क्राईब", "subscribe", "शेअर", "कमेंट", "संपर्क", "लिंक", "अधिक माहिती")):
            return "cta_outro"

    blob = " ".join(
        [
            str(shot.get("title") or shot.get("scene_title") or ""),
            str(shot.get("highlight_stat") or ""),
            str(shot.get("narration") or ""),
            " ".join(str(b) for b in (shot.get("bullets") or shot.get("steps") or [])),
            str(shot.get("prop") or ""),
        ]
    ).lower()

    explicit_vtype = str(shot.get("visual_type") or "").strip().lower()
    if explicit_vtype in (
        "hook_alert", "pill_grid", "doc_checklist", "documents_checklist",
        "timeline_bar", "timeline_steps", "cta_share_card", "stat_spotlight",
        "comparison_split", "bar_chart",
    ):
        if explicit_vtype == "doc_checklist":
            return "documents_checklist"
        if explicit_vtype == "timeline_bar":
            return "timeline_steps"
        if explicit_vtype == "stat_spotlight":
            raw_s = str(shot.get("highlight_stat") or shot.get("stat") or "").strip()
            if not _is_grounded_stat(raw_s, shot):
                return "documents_checklist" if (shot.get("bullets") or shot.get("checklist") or shot.get("steps")) else "pill_grid"
        if explicit_vtype == "cta_share_card" and (shot.get("bullets") or shot.get("checklist") or shot.get("steps")):
            return "documents_checklist"
        return explicit_vtype

    has_pros_cons = bool(
        isinstance(shot.get("pros"), list) and shot.get("pros")
        and isinstance(shot.get("cons"), list) and shot.get("cons")
    ) or bool(
        isinstance(shot.get("comparison"), dict)
        and shot["comparison"].get("left_points")
        and shot["comparison"].get("right_points")
    )
    if has_pros_cons:
        return "comparison_split"
    if isinstance(shot.get("chart_data"), dict) or isinstance(shot.get("chart_bars"), list):
        return "bar_chart"
    if shot_type == "cta_endcard":
        return "cta_share_card"
    if scene_index == 0:
        return "hook_alert"
    raw_stat = str(shot.get("highlight_stat") or shot.get("stat") or "").strip()
    if raw_stat and len(raw_stat) <= 6 and re.search(r"\d", raw_stat) and _is_grounded_stat(raw_stat, shot):
        return "stat_spotlight"
    if total_scenes >= 3 and scene_index == total_scenes - 1:
        if shot.get("bullets") or shot.get("checklist") or shot.get("steps"):
            return "documents_checklist"
        return "cta_share_card"
    rot_pool = ("pill_grid", "documents_checklist", "timeline_steps")
    return rot_pool[(scene_index - 1) % len(rot_pool)]


_ABBR_DOT_RE = re.compile(
    r"(?i)\b(?:dr|mr|mrs|ms|prof|sr|jr|rs|no|dept|govt|ltd|pvt|inc|co|st|vs|etc|e\.g|i\.e|approx|fig|vol|u\.s|u\.k)\.(?=\s)"
    r"|\b[A-Za-z]\.(?=\s+[A-Za-z])"
    r"|(?<=\d)\.(?=\d)"
)


def _split_sentences_abbr_safe(text: str) -> list[str]:
    """Split text into complete sentences without breaking abbreviations, initials, or decimals."""
    raw = str(text or "").strip()
    if not raw:
        return []
    protected = _ABBR_DOT_RE.sub(lambda m: m.group(0).replace(".", "\u0000"), raw)
    parts = [
        p.replace("\u0000", ".").strip()
        for p in re.split(r"(?<=[।.!?])\s+|\s*[।]\s*", protected)
        if p.strip()
    ]
    return parts


_NUM_RE = re.compile(r"(₹\s*[\d०-९.,–-]+(?:\s*(?:लाख|कोटी|हजार|%))?|[\d०-९]+(?:[.,–-][\d०-९]+)*\s*(?:%|लाख|कोटी|हजार|\+))")


def _highlight_numbers_html(text: str) -> str:
    """Escape text and wrap numbers/currency/percentages in accent highlight spans."""
    parts: list[str] = []
    last = 0
    for m in _NUM_RE.finditer(text):
        if m.start() > last:
            parts.append(html.escape(text[last:m.start()]))
        parts.append(f'<span class="num-hl">{html.escape(m.group(0))}</span>')
        last = m.end()
    if last < len(text):
        parts.append(html.escape(text[last:]))
    return "".join(parts)


def _parse_chart_pct(raw: Any, fallback: float = 35.0) -> float:
    """Extract numeric percentage (1..100) from chart_value or highlight_stat."""
    if raw is None:
        return fallback
    txt = str(raw).translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    m = re.search(r"(\d+(?:\.\d+)?)", txt)
    if not m:
        return fallback
    val = float(m.group(1))
    return max(5.0, min(100.0, val))


def _hero_svg_markup(svg_type: str, accent: str, stat_txt: str, shot: dict[str, Any] | None = None, lang_short: str = "en") -> str:
    """Return self-contained animated SVG vector scene markup driven by JS __setTime(t)."""
    shot_d = shot if isinstance(shot, dict) else {}
    stat_short = html.escape((stat_txt or "")[:18])
    lang = (lang_short or "en").split("-")[0].strip().lower()

    if svg_type == "comparison_split":
        cmp = shot_d.get("comparison") if isinstance(shot_d.get("comparison"), dict) else {}
        def_l = "Pros" if lang == "en" else ("लाभ" if lang == "hi" else "फायदे")
        def_r = "Cons" if lang == "en" else ("चुनौतियाँ" if lang == "hi" else "मर्यादा")
        left_lbl = html.escape(transliterate_marathi_text(str(cmp.get("left_label") or def_l).strip()))
        right_lbl = html.escape(transliterate_marathi_text(str(cmp.get("right_label") or def_r).strip()))
        raw_l = cmp.get("left_points") or [
            transliterate_marathi_text(str(b)) for b in (shot_d.get("bullets") or [])[:2]
        ]
        raw_r = cmp.get("right_points") or [
            transliterate_marathi_text(str(b)) for b in (shot_d.get("bullets") or [])[2:4]
        ]
        l_items = "".join(
            f'<div class="cmp-pt cmp-pt-r">✓ {html.escape(transliterate_marathi_text(str(p))[:44])}</div>'
            for p in list(raw_l)[:3]
        )
        r_items = "".join(
            f'<div class="cmp-pt cmp-pt-l">✕ {html.escape(transliterate_marathi_text(str(p))[:44])}</div>'
            for p in list(raw_r)[:3]
        )
        return f"""
        <div class="cmp-wrap" data-kind="comparison_split">
          <div class="cmp-col cmp-right" id="cmp-left">
            <div class="cmp-head cmp-head-r">{left_lbl}</div>
            {l_items}
          </div>
          <div class="cmp-vs" id="cmp-vs">VS</div>
          <div class="cmp-col cmp-left" id="cmp-right">
            <div class="cmp-head cmp-head-l">{right_lbl}</div>
            {r_items}
          </div>
        </div>"""

    if svg_type == "donut_chart":
        pct = _parse_chart_pct(shot_d.get("chart_value") if shot_d.get("chart_value") is not None else stat_txt, 35.0)
        lbl = stat_short or f"{int(round(pct))}%"
        cd = shot_d.get("chart_data") if isinstance(shot_d.get("chart_data"), dict) else {}
        lbl_main = html.escape(str(cd.get("primary_label") or ("Highlight" if lang == "en" else ("मुख्य हिस्सा" if lang == "hi" else "मुख्य भाग")))[:18])
        lbl_rest = html.escape(str(cd.get("secondary_label") or ("Remaining" if lang == "en" else ("शेष" if lang == "hi" else "उर्वरित")))[:18])
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="donut_chart" data-target-pct="{pct:.1f}">
          <g transform="translate(150, 130)">
            <circle cx="0" cy="0" r="76" fill="rgba(15,23,42,0.88)" stroke="rgba(255,255,255,0.14)" stroke-width="16"/>
            <circle id="svg-donut" cx="0" cy="0" r="76" fill="none" stroke="{accent}" stroke-width="16"
                    stroke-linecap="round" stroke-dasharray="477.5" stroke-dashoffset="477.5"
                    data-circumference="477.5" data-pct="{pct:.1f}" transform="rotate(-90 0 0)"/>
            <text id="donut-val" x="0" y="10" text-anchor="middle" fill="#FFFFFF" font-size="28" font-weight="800">{lbl}</text>
          </g>
          <g transform="translate(265, 86)">
            <rect width="136" height="36" rx="10" fill="rgba(15,23,42,0.86)" stroke="{accent}" stroke-width="1.5"/>
            <circle cx="18" cy="18" r="6" fill="{accent}"/>
            <text x="32" y="23" fill="#FFFFFF" font-size="15" font-weight="700">{lbl_main}</text>
          </g>
          <g transform="translate(265, 136)">
            <rect width="136" height="36" rx="10" fill="rgba(15,23,42,0.86)" stroke="rgba(255,255,255,0.2)" stroke-width="1.5"/>
            <circle cx="18" cy="18" r="6" fill="#64748B"/>
            <text x="32" y="23" fill="#CBD5E1" font-size="15" font-weight="600">{lbl_rest}</text>
          </g>
        </svg>"""

    if svg_type == "bar_chart":
        cd = shot_d.get("chart_data") if isinstance(shot_d.get("chart_data"), dict) else {}
        raw_bars = shot_d.get("chart_bars") or cd.get("bars") or cd.get("items")
        if not isinstance(raw_bars, list) or not raw_bars:
            svg_type = "stat_pulse"
        else:
            bars = list(raw_bars)[:4]
            max_v = max([float(b.get("value") or 1) for b in bars] + [1.0])
            n_b = len(bars)
            slot_w = 340.0 / max(1, n_b)
            bar_w = min(56.0, slot_w * 0.56)
            bars_svg = []
            for bi, b in enumerate(bars):
                val = float(b.get("value") or 0)
                bar_h = max(18.0, (val / max_v) * 142.0)
                bx = 44.0 + bi * slot_w + (slot_w - bar_w) * 0.5
                fill_c = accent if b.get("highlight") or bi == n_b - 1 else "#38BDF8"
                lbl = html.escape(transliterate_marathi_text(str(b.get("label") or f"#{bi + 1}")[:12]))
                v_lbl = html.escape(str(int(val) if val.is_integer() else round(val, 1)))
                bars_svg.append(
                    f'<g class="anim-bar" data-idx="{bi}" data-target-h="{bar_h:.1f}" data-base-y="206">'
                    f'<rect id="bar-rect-{bi}" x="{bx:.1f}" y="206" width="{bar_w:.1f}" height="0" rx="8" fill="{fill_c}"/>'
                    f'<text id="bar-val-{bi}" x="{bx + bar_w / 2:.1f}" y="{200 - bar_h:.1f}" text-anchor="middle" fill="#FFFFFF" font-size="17" font-weight="800" opacity="0">{v_lbl}</text>'
                    f'<text x="{bx + bar_w / 2:.1f}" y="232" text-anchor="middle" fill="#CBD5E1" font-size="15" font-weight="600">{lbl}</text>'
                    f'</g>'
                )
            return f"""
            <svg viewBox="0 0 420 260" class="hero-svg" data-kind="bar_chart">
              <line x1="36" y1="206" x2="388" y2="206" stroke="rgba(255,255,255,0.22)" stroke-width="2"/>
              {''.join(bars_svg)}
            </svg>"""

    def _normalize_step_text(val: Any) -> str:
        """Defensively extract display text from a string or dict step/checklist entry."""
        if val is None:
            return ""
        if isinstance(val, str):
            return val.strip()
        if isinstance(val, dict):
            for pair in (("title", "description"), ("step", "detail"), ("label", "text"), ("heading", "body")):
                a = str(val.get(pair[0]) or "").strip()
                b = str(val.get(pair[1]) or "").strip()
                if a and b:
                    return f"{a}: {b}"
                if a:
                    return a
                if b:
                    return b
            for k in ("text", "label", "title", "step", "name", "description", "detail", "body", "value"):
                s = str(val.get(k) or "").strip()
                if s:
                    return s
            return ""
        return str(val).strip()

    if svg_type == "timeline_steps":
        raw_steps = shot_d.get("timeline_steps") or shot_d.get("steps") or shot_d.get("bullets") or []
        steps = []
        for s in list(raw_steps):
            lbl = _truncate_words_safely(transliterate_marathi_text(_normalize_step_text(s)), max_chars=48, max_words=8)
            if lbl:
                steps.append(lbl)
        if not steps and shot_d.get("bullets"):
            for s in list(shot_d.get("bullets") or []):
                lbl = _truncate_words_safely(transliterate_marathi_text(_normalize_step_text(s)), max_chars=48, max_words=8)
                if lbl:
                    steps.append(lbl)
        steps = steps[:4]
        if len(steps) < 2:
            svg_type = "stat_pulse"
        else:
            n_s = len(steps)
            xs = [96 + i * ((464 - 96) / max(1, n_s - 1)) for i in range(n_s)]
            nodes_svg = []
            for si, (sx, st_lbl) in enumerate(zip(xs, steps)):
                lines = _wrap_svg_lines(st_lbl, max_chars_per_line=20, max_lines=3)
                tl_fs = 18 if len(st_lbl) > 20 else 22
                tl_dy = 22 if tl_fs == 18 else 26
                tspans = "".join(
                    f'<tspan x="0" dy="{0 if li == 0 else tl_dy}">{html.escape(ln)}</tspan>'
                    for li, ln in enumerate(lines)
                )
                nodes_svg.append(
                    f'<g id="tl-node-{si}" transform="translate({sx:.1f}, 96)">'
                    f'<circle r="32" fill="#0F172A" stroke="{accent}" stroke-width="4" id="tl-circle-{si}"/>'
                    f'<text y="9" text-anchor="middle" fill="#FFFFFF" font-size="24" font-weight="800">{si + 1}</text>'
                    f'<text class="tl-label" y="64" text-anchor="middle" fill="#F8FAFC" font-size="{tl_fs}" font-weight="700">{tspans}</text>'
                    f'</g>'
                )
            return f"""
            <svg viewBox="0 0 560 260" class="hero-svg" data-kind="timeline_steps" data-steps="{n_s}">
              <line class="tl-track" x1="{xs[0]:.1f}" y1="96" x2="{xs[-1]:.1f}" y2="96" stroke="rgba(255,255,255,0.22)" stroke-width="7" stroke-linecap="round"/>
              <line id="tl-progress-line" x1="{xs[0]:.1f}" y1="96" x2="{xs[-1]:.1f}" y2="96" stroke="{accent}" stroke-width="7"
                    stroke-dasharray="{xs[-1] - xs[0]:.1f}" stroke-dashoffset="{xs[-1] - xs[0]:.1f}" data-len="{xs[-1] - xs[0]:.1f}" stroke-linecap="round"/>
              {''.join(nodes_svg)}
            </svg>"""
    if svg_type == "portal_apply":
        cta_lbl = "Apply Online" if lang == "en" else ("ऑनलाइन आवेदन" if lang == "hi" else "ऑनलाईन अर्ज")
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="portal_apply">
          <rect x="48" y="34" width="324" height="192" rx="16" fill="#0F172A" stroke="{accent}" stroke-width="2.5"/>
          <rect x="48" y="34" width="324" height="34" rx="16" fill="rgba(255,255,255,0.08)"/>
          <circle cx="72" cy="51" r="5" fill="#EF4444"/><circle cx="90" cy="51" r="5" fill="#F59E0B"/><circle cx="108" cy="51" r="5" fill="#22C55E"/>
          <rect x="132" y="42" width="180" height="18" rx="9" fill="rgba(255,255,255,0.12)"/>
          <rect x="76" y="88" width="268" height="22" rx="8" fill="rgba(255,255,255,0.10)"/>
          <rect x="76" y="122" width="190" height="18" rx="8" fill="rgba(255,255,255,0.08)"/>
          <g id="svg-portal-btn" transform="translate(135, 160)">
            <rect width="150" height="44" rx="12" fill="{accent}"/>
            <text x="75" y="29" text-anchor="middle" fill="#0F172A" font-size="18" font-weight="800">{cta_lbl}</text>
          </g>
          <g id="svg-cursor" transform="translate(260, 195)">
            <polygon points="0,0 0,28 8,21 15,32 20,29 13,18 23,18" fill="#FFFFFF" stroke="#0F172A" stroke-width="2"/>
          </g>
          <g id="svg-portal-ok" transform="translate(322, 22)" opacity="0">
            <circle cx="24" cy="24" r="22" fill="#22C55E" stroke="#FFFFFF" stroke-width="2.5"/>
            <path d="M13 24 L21 32 L36 16" fill="none" stroke="#FFFFFF" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
          </g>
        </svg>"""

    def _loc_svg(val: str) -> str:
        return transliterate_marathi_text(val) if lang == "mr" else val

    if svg_type == "documents_checklist":
        raw_chk = shot_d.get("checklist") or shot_d.get("checklist_items") or shot_d.get("steps") or shot_d.get("bullets") or []
        chk_items: list[str] = []
        for c in list(raw_chk):
            norm_c = _normalize_step_text(c)
            txt_c = _truncate_words_safely(_loc_svg(norm_c), max_chars=96, max_words=14) if norm_c else ""
            if txt_c:
                chk_items.append(txt_c)
        if not chk_items:
            for fb in list(shot_d.get("bullets") or shot_d.get("points") or []):
                norm_fb = _normalize_step_text(fb)
                txt_fb = _truncate_words_safely(_loc_svg(norm_fb), max_chars=96, max_words=14) if norm_fb else ""
                if txt_fb:
                    chk_items.append(txt_fb)
        chk_items = chk_items[:3]
        if chk_items:
            font_cls = " chk-latin" if lang == "en" else ""
            rows_html = "".join(
                f'<div class="chk-row{font_cls}">'
                f'<span class="chk-num">{ci + 1}</span>'
                f'<span class="chk-txt">{html.escape(c_txt)}</span>'
                f'</div>'
                for ci, c_txt in enumerate(chk_items)
            )
            return f'<div class="glass-hero checklist-card" id="glass-hero" data-kind="documents_checklist">{rows_html}</div>'
        svg_type = "stat_pulse"

    if svg_type == "eligibility_age":
        badge_val = stat_short or "18+"
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="eligibility_age">
          <defs>
            <linearGradient id="ringGrad" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stop-color="{accent}"/>
              <stop offset="100%" stop-color="#38BDF8"/>
            </linearGradient>
          </defs>
          <circle cx="210" cy="130" r="96" fill="rgba(255,255,255,0.04)" stroke="rgba(255,255,255,0.14)" stroke-width="10"/>
          <circle id="svg-ring" cx="210" cy="130" r="96" fill="none" stroke="url(#ringGrad)" stroke-width="11"
                  stroke-linecap="round" stroke-dasharray="603" stroke-dashoffset="603" transform="rotate(-90 210 130)"/>
          <circle cx="210" cy="130" r="74" fill="rgba(15,23,42,0.85)" stroke="{accent}" stroke-width="2" stroke-opacity="0.55"/>
          <text x="210" y="142" text-anchor="middle" fill="#FFFFFF" font-size="46" font-weight="800">{badge_val}</text>
          <g id="svg-badge" transform="translate(278, 42)">
            <circle cx="24" cy="24" r="24" fill="#22C55E"/>
            <path d="M13 24 L21 32 L36 16" fill="none" stroke="#FFFFFF" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>
          </g>
        </svg>"""

    if svg_type == "education":
        grade_lbl = stat_short or "७वी / १०वी पास"
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="education">
          <g id="doc-card-1" transform="translate(52, 30)">
            <rect width="316" height="56" rx="12" fill="#0F172A" stroke="{accent}" stroke-width="2"/>
            <circle cx="32" cy="28" r="14" fill="#22C55E"/>
            <path d="M25 28 L30 33 L40 22" fill="none" stroke="#FFFFFF" stroke-width="3" stroke-linecap="round"/>
            <text x="62" y="35" fill="#FFFFFF" font-size="20" font-weight="700">पात्रता: {grade_lbl}</text>
          </g>
          <g id="doc-card-2" transform="translate(52, 102)">
            <rect width="316" height="56" rx="12" fill="#0F172A" stroke="{accent}" stroke-width="2"/>
            <circle cx="32" cy="28" r="14" fill="#22C55E"/>
            <path d="M25 28 L30 33 L40 22" fill="none" stroke="#FFFFFF" stroke-width="3" stroke-linecap="round"/>
            <text x="62" y="35" fill="#FFFFFF" font-size="20" font-weight="700">वय मर्यादा: १८+ वर्षे</text>
          </g>
          <g id="doc-card-3" transform="translate(52, 174)">
            <rect width="316" height="56" rx="12" fill="#0F172A" stroke="#22C55E" stroke-width="2"/>
            <circle cx="32" cy="28" r="14" fill="#22C55E"/>
            <path d="M25 28 L30 33 L40 22" fill="none" stroke="#FFFFFF" stroke-width="3" stroke-linecap="round"/>
            <text x="62" y="35" fill="#86EFAC" font-size="20" font-weight="700">महाराष्ट्र रहिवासी प्रमाणपत्र</text>
          </g>
        </svg>"""

    if svg_type in ("domicile_local", "domicile_maharashtra"):
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="domicile_maharashtra">
          <ellipse cx="210" cy="212" rx="88" ry="18" fill="rgba(255,255,255,0.07)"/>
          <circle id="svg-ripple-1" cx="210" cy="210" r="24" fill="none" stroke="{accent}" stroke-width="2.5" stroke-opacity="0.7"/>
          <circle id="svg-ripple-2" cx="210" cy="210" r="46" fill="none" stroke="{accent}" stroke-width="2" stroke-opacity="0.4"/>
          <g id="svg-pin" transform="translate(210, 118)">
            <path d="M0,-78 C38,-78 66,-48 66,-12 C66,34 0,90 0,90 C0,90 -66,34 -66,-12 C-66,-48 -38,-78 0,-78 Z"
                  fill="{accent}" stroke="#FFFFFF" stroke-width="3"/>
            <circle cx="0" cy="-14" r="26" fill="#0F172A"/>
            <path d="M-11,-14 L-3,-6 L13,-22" fill="none" stroke="#22C55E" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>
          </g>
          <g transform="translate(285, 34)">
            <path d="M24,0 L48,10 L48,30 C48,46 24,58 24,58 C24,58 0,46 0,30 L0,10 Z" fill="#0F172A" stroke="#22C55E" stroke-width="2.5"/>
            <path d="M14,29 L21,36 L35,21" fill="none" stroke="#22C55E" stroke-width="3.5" stroke-linecap="round"/>
          </g>
        </svg>"""

    if svg_type == "agriculture_dairy":
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="agriculture_dairy">
          <circle id="svg-sun" cx="315" cy="68" r="34" fill="{accent}" fill-opacity="0.85"/>
          <path d="M40,214 Q210,184 380,214 L380,234 L40,234 Z" fill="#15803D" fill-opacity="0.65"/>
          <g id="svg-sprout" transform="translate(210, 200)">
            <line x1="0" y1="0" x2="0" y2="-110" stroke="#4ADE80" stroke-width="8" stroke-linecap="round"/>
            <path d="M0,-58 C-48,-82 -76,-54 -56,-22 C-38,-2 -10,-22 0,-58 Z" fill="#22C55E" stroke="#BBF7D0" stroke-width="2"/>
            <path d="M0,-86 C52,-112 80,-80 58,-46 C38,-24 10,-46 0,-86 Z" fill="#4ADE80" stroke="#DCFCE7" stroke-width="2"/>
          </g>
        </svg>"""

    if svg_type == "supply_chain":
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="supply_chain">
          <line x1="82" y1="125" x2="338" y2="125" stroke="rgba(255,255,255,0.22)" stroke-width="5" stroke-linecap="round"/>
          <line id="svg-flow-line" x1="82" y1="125" x2="338" y2="125" stroke="{accent}" stroke-width="5"
                stroke-dasharray="14 10" stroke-dashoffset="0" stroke-linecap="round"/>
          <g id="svg-node-1" transform="translate(82, 125)">
            <circle r="36" fill="#0F172A" stroke="{accent}" stroke-width="3.5"/>
            <text y="8" text-anchor="middle" fill="#FFFFFF" font-size="24" font-weight="800">१</text>
            <text y="62" text-anchor="middle" fill="#CBD5E1" font-size="16" font-weight="600">शेतकरी / अर्ज</text>
          </g>
          <g id="svg-node-2" transform="translate(210, 125)">
            <circle r="36" fill="#0F172A" stroke="{accent}" stroke-width="3.5"/>
            <text y="8" text-anchor="middle" fill="#FFFFFF" font-size="24" font-weight="800">२</text>
            <text y="62" text-anchor="middle" fill="#CBD5E1" font-size="16" font-weight="600">प्रक्रिया / तपासणी</text>
          </g>
          <g id="svg-node-3" transform="translate(338, 125)">
            <circle r="36" fill="#22C55E" stroke="#FFFFFF" stroke-width="3"/>
            <path d="M-12,0 L-3,9 L14,-9" fill="none" stroke="#FFFFFF" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>
            <text y="62" text-anchor="middle" fill="#86EFAC" font-size="16" font-weight="700">ग्राहक / मंजुरी</text>
          </g>
        </svg>"""

    if svg_type == "cta_outro":
        return f"""
        <svg viewBox="0 0 420 260" class="hero-svg" data-kind="cta_outro">
          <circle id="svg-cta-r1" cx="210" cy="130" r="88" fill="none" stroke="{accent}" stroke-width="2.5" stroke-opacity="0.5"/>
          <circle id="svg-cta-r2" cx="210" cy="130" r="112" fill="none" stroke="{accent}" stroke-width="2" stroke-opacity="0.25"/>
          <circle cx="210" cy="130" r="66" fill="{accent}"/>
          <path d="M210,88 C192,88 180,102 180,122 L180,144 L168,156 L252,156 L240,144 L240,122 C240,102 228,88 210,88 Z" fill="#0F172A"/>
          <circle cx="210" cy="166" r="8" fill="#0F172A"/>
        </svg>"""

    # Hook alert, pill_grid, cta_share_card, and stat_spotlight (<=6 chars only)
    if svg_type == "pill_grid":
        raw_tags = shot_d.get("tags") or shot_d.get("bullets") or shot_d.get("points") or []
        candidates: list[str] = []
        for item_t in list(raw_tags):
            for part in re.split(r"[|/]+", str(item_t)):
                w_p = _truncate_words_safely(part.strip(), max_chars=96, max_words=14)
                if w_p:
                    candidates.append(w_p)
        # Deduplicate case-insensitively and drop prefix/token overlaps (e.g. 'Indus Food 2027' vs 'Indus Food 2027 stall')
        pills_txt: list[str] = []
        for cand in candidates:
            c_low = cand.lower().rstrip("….")
            c_toks = set(re.findall(r"[a-z0-9\u0900-\u097F]+", c_low))
            is_dup = False
            for idx_ex, ex in enumerate(pills_txt):
                e_low = ex.lower().rstrip("….")
                e_toks = set(re.findall(r"[a-z0-9\u0900-\u097F]+", e_low))
                if c_low == e_low or c_low in e_low or e_low in c_low:
                    if len(c_low) < len(e_low) and not cand.endswith("…"):
                        pills_txt[idx_ex] = cand
                    is_dup = True
                    break
                if c_toks and e_toks and (len(c_toks & e_toks) / min(len(c_toks), len(e_toks))) >= 0.65:
                    is_dup = True
                    break
            if not is_dup:
                pills_txt.append(cand)
        if not pills_txt:
            t_words = [w for w in str(shot_d.get("title") or shot_d.get("scene_title") or "").split() if w]
            pills_txt = [" ".join(t_words[i : i + 2]) for i in range(0, min(6, len(t_words)), 2)] or ["Key Topic"]
        font_cls = " chk-latin" if lang == "en" else ""
        pills_html = "".join(
            f'<div class="tag-pill{font_cls}" id="tag-pill-{pi}" data-enter="{pi * 0.08:.2f}">'
            f'<span class="tag-dot"></span><span>{html.escape(_loc_svg(pt))}</span></div>'
            for pi, pt in enumerate(pills_txt[:4])
        )
        return f'<div class="glass-hero pill-grid-card" id="glass-hero" data-kind="pill_grid">{pills_html}</div>'

    if svg_type == "cta_share_card":
        cta_head = html.escape(transliterate_marathi_text(str(shot_d.get("title") or shot_d.get("scene_title") or ("Save & Share" if lang == "en" else "सेव्ह आणि शेअर करा"))[:40]))
        save_lbl = "Bookmark" if lang == "en" else ("सेव करें" if lang == "hi" else "सेव्ह करा")
        share_lbl = "Share" if lang == "en" else ("शेयर करें" if lang == "hi" else "शेअर करा")
        return f"""
        <div class="glass-hero cta-share-card" id="glass-hero" data-kind="cta_share_card">
          <div class="cta-share-title">{cta_head}</div>
          <div class="cta-btn-row">
            <div class="cta-action-btn cta-btn-primary" id="cta-save-btn">🔖 {save_lbl}</div>
            <div class="cta-action-btn cta-btn-secondary">↗ {share_lbl}</div>
          </div>
        </div>"""

    if svg_type == "hook_alert" or (svg_type == "stat_spotlight" and len(stat_txt.strip()) > 6):
        kicker_lbl = html.escape(stat_short or ("ALERT" if lang == "en" else ("अपडेट" if lang == "hi" else "महत्त्वाचे")))
        hook_title = html.escape(transliterate_marathi_text(str(shot_d.get("title") or shot_d.get("scene_title") or "")[:54]))
        return f"""
        <div class="glass-hero hook-card" id="glass-hero" data-kind="hook_alert">
          <div class="hook-live-row">
            <span class="live-dot" id="hook-live-dot"></span>
            <span class="hook-kicker">{kicker_lbl}</span>
          </div>
          <div class="hook-headline">{hook_title}</div>
          <div class="hook-bar-track"><div class="hook-bar-fill" id="hook-bar-fill"></div></div>
        </div>"""

    # Stat spotlight: strictly for grounded short numeric stats (<= 6 chars, never dates) with overflow: visible
    if not _is_grounded_stat(stat_txt, shot_d):
        safe_title = html.escape(transliterate_marathi_text(str(shot_d.get("title") or shot_d.get("scene_title") or "")[:64]))
        return f"""
        <div class="glass-hero hook-card" id="glass-hero" data-kind="hook_alert">
          <div class="hook-live-row">
            <span class="live-dot" id="hook-live-dot"></span>
            <span class="hook-kicker">{html.escape(stat_txt.strip() or "UPDATE")}</span>
          </div>
          <div class="hook-headline">{safe_title}</div>
          <div class="hook-bar-track"><div class="hook-bar-fill" id="hook-bar-fill"></div></div>
        </div>"""
    ring_lbl = html.escape((stat_txt.strip() or f"#{shot_d.get('index', 0) + 1:02d}")[:6])
    ring_fs = 42 if len(ring_lbl) <= 4 else 32
    sub_lbl = html.escape(transliterate_marathi_text(str(shot_d.get("title") or shot_d.get("scene_title") or "")[:36]))
    return f"""
    <div class="glass-hero stat-card" id="glass-hero" data-kind="stat_spotlight">
      <svg viewBox="0 0 220 220" class="stat-ring-svg" style="overflow: visible;">
        <circle cx="110" cy="110" r="88" fill="rgba(15,23,42,0.72)" stroke="rgba(255,255,255,0.14)" stroke-width="14"/>
        <circle id="svg-donut" cx="110" cy="110" r="88" fill="none" stroke="{accent}" stroke-width="14"
                stroke-linecap="round" stroke-dasharray="552.9" stroke-dashoffset="552.9"
                data-circumference="552.9" data-pct="78" transform="rotate(-90 110 110)"/>
        <text x="110" y="122" text-anchor="middle" fill="#FFFFFF" font-size="{ring_fs}" font-weight="900">{ring_lbl}</text>
      </svg>
      <div class="stat-sub">{sub_lbl}</div>
    </div>"""


def _image_to_data_uri(image_path: str, min_bytes: int = 5120) -> str:
    """Encode a verified local image file as a data:image/...;base64 URI, or '' if missing/tiny."""
    p = str(image_path or "").strip()
    if not p or not os.path.isfile(p):
        return ""
    try:
        size = os.path.getsize(p)
        if size <= min_bytes:
            print(f"[WebsiteSnapshot] Skipping tiny/blank image ({size} bytes): {p}", flush=True)
            return ""
        raw_b = Path(p).read_bytes()
        ext = Path(p).suffix.lower()
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext, "image/png")
        return f"data:{mime};base64,{base64.b64encode(raw_b).decode('ascii')}"
    except Exception as exc:
        print(f"[WebsiteSnapshot] Failed encoding image ({exc}): {p}", flush=True)
        return ""


def _website_mockup_markup(snapshot: dict[str, Any], is_portrait: bool) -> str:
    """Render macOS browser (16:9) or mobile phone frame (9:16) around captured screenshot."""
    img_uri = str(snapshot.get("image_data_uri") or "").strip()
    if not img_uri.startswith("data:image/"):
        img_uri = _image_to_data_uri(str(snapshot.get("image_path") or ""), min_bytes=5120)
    if not img_uri:
        return ""
    domain = html.escape(str(snapshot.get("domain") or "portal"))
    img_w = int(snapshot.get("img_width") or snapshot.get("image_width") or 0)
    img_h = int(snapshot.get("img_height") or snapshot.get("image_height") or 0)
    dim_attrs = f' data-img-w="{img_w}" data-img-h="{img_h}"' if (img_w > 0 and img_h > 0) else ""
    if is_portrait:
        return f"""
        <div class="device-frame phone-frame">
          <div class="phone-top">
            <span class="phone-notch"></span>
            <span class="domain-pill">https://{domain}</span>
          </div>
          <div class="mockup-viewport"><img id="website-shot" src="{img_uri}" alt="{domain}"{dim_attrs} /></div>
        </div>"""
    return f"""
    <div class="device-frame browser-frame">
      <div class="browser-top">
        <div class="traffic-lights">
          <span class="tl tl-red"></span><span class="tl tl-amber"></span><span class="tl tl-green"></span>
        </div>
        <div class="domain-pill">https://{domain}</div>
      </div>
      <div class="mockup-viewport"><img id="website-shot" src="{img_uri}" alt="{domain}"{dim_attrs} /></div>
    </div>"""


def _corner_watermark_html(brand_kit: dict[str, Any] | None, fallback_name: str = "") -> str:
    """Render semi-transparent corner logo watermark (or typographic monogram pill)."""
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    logo_path = str(bk.get("logo_path") or "").strip()
    bname = transliterate_marathi_text(str(bk.get("brand_name") or fallback_name or "").strip())
    if logo_path and os.path.isfile(logo_path):
        logo_uri = Path(logo_path).resolve().as_uri()
        lbl = f'<span class="wm-name">{html.escape(bname[:22])}</span>' if bname else ""
        return f'<div class="corner-wm"><img src="{logo_uri}" class="wm-img" alt="logo"/>{lbl}</div>'
    if bname:
        mono = html.escape(bname[0].upper())
        return (
            f'<div class="corner-wm"><span class="wm-mono">{mono}</span>'
            f'<span class="wm-name">{html.escape(bname[:22])}</span></div>'
        )
    return ""


def build_outro_html(
    theme: dict[str, Any],
    width: int,
    height: int,
    duration: float = 2.2,
    brand_kit: dict[str, Any] | None = None,
    language: str = "mr-IN",
) -> str:
    """Build 2.2-second animated Branded Outro Card HTML displaying logo, brand_name, handle, and outro_tagline."""
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    lang_short = (language or "mr").split("-")[0].strip().lower() or "mr"
    _loc = transliterate_marathi_text if lang_short == "mr" else (lambda s: s)
    brand_primary = _rgb_to_hex(bk.get("primary_color") or bk.get("primary_hex") or theme.get("bg_top"), "#0F172A")
    brand_accent = _rgb_to_hex(bk.get("accent_color") or bk.get("accent_hex") or theme.get("accent"), "#F59E0B")
    bg_bottom = _rgb_to_hex(theme.get("bg_bottom"), "#071428")
    brand_name = _loc(str(bk.get("brand_name") or "Updates").strip())
    handle = str(bk.get("handle") or bk.get("social_handle") or "").strip()
    if lang_short == "en":
        default_tag = f"Follow {brand_name} for daily updates."
    elif lang_short == "hi":
        default_tag = f"दैनिक अपडेट्स के लिए {brand_name} को फॉलो करें।"
    else:
        default_tag = f"दररोजच्या अपडेट्ससाठी {brand_name} ला फॉलो करा."
    tagline = _loc(str(bk.get("outro_tagline") or bk.get("outro_cta") or bk.get("cta_text") or default_tag).strip())
    logo_data_uri = str(bk.get("logo_data_uri") or "").strip()
    logo_path = str(bk.get("logo_path") or "").strip()
    if not logo_data_uri and logo_path and os.path.isfile(logo_path):
        try:
            import base64 as _b64
            raw_b = Path(logo_path).read_bytes()
            if raw_b:
                logo_data_uri = f"data:image/png;base64,{_b64.b64encode(raw_b).decode('ascii')}"
        except Exception:
            logo_data_uri = ""
    font_css = _font_face_css()

    if logo_data_uri.startswith("data:image/"):
        logo_el = f'<img src="{logo_data_uri}" class="outro-logo" alt=""/>'
    else:
        mono = html.escape((brand_name or "U")[0].upper())
        logo_el = f'<div class="outro-mono">{mono}</div>'

    handle_html = f'<div class="outro-handle" id="outro-handle">{html.escape(handle)}</div>' if handle else ""
    return f"""<!DOCTYPE html>
<html lang="{lang_short}">
<head>
<meta charset="utf-8" />
<style>
{font_css}
:root {{ --brand-primary: {brand_primary}; --brand-accent: {brand_accent}; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{
  width: {width}px; height: {height}px; overflow: hidden;
  font-family: 'Noto Sans Devanagari', 'Lohit Devanagari', sans-serif;
  background: radial-gradient(circle at 50% 35%, var(--brand-primary) 0%, {bg_bottom} 100%);
  color: #FFFFFF; display: flex; align-items: center; justify-content: center;
}}
.outro-card {{
  position: relative; z-index: 10; width: 82%; max-width: 900px;
  padding: 58px 48px; border-radius: 32px;
  background: rgba(15, 23, 42, 0.86);
  border: 3px solid var(--brand-accent);
  box-shadow: 0 28px 64px rgba(0,0,0,0.52);
  display: flex; flex-direction: column; align-items: center; text-align: center; gap: 22px;
}}
.outro-logo {{ max-width: 220px; max-height: 120px; width: auto; height: auto; object-fit: contain; border-radius: 18px; background: rgba(255,255,255,0.94); padding: 12px 18px; box-shadow: 0 4px 16px rgba(0,0,0,0.28); }}
.outro-mono {{
  width: 120px; height: 120px; border-radius: 30px;
  background: var(--brand-accent); color: var(--brand-primary);
  display: flex; align-items: center; justify-content: center;
  font-size: 56px; font-weight: 900;
}}
.outro-brand {{ font-size: 52px; font-weight: 800; color: #FFFFFF; }}
.outro-handle {{
  padding: 10px 28px; border-radius: 999px;
  background: var(--brand-accent); color: var(--brand-primary);
  font-size: 28px; font-weight: 800;
}}
.outro-tag {{ font-size: 34px; font-weight: 600; color: #E2E8F0; line-height: 1.38; }}
.citation-pill {{
  position: absolute; right: 56px; bottom: 26px; z-index: 35;
  padding: 6px 16px; border-radius: 999px;
  background: rgba(15, 23, 42, 0.84); border: 1px solid rgba(255,255,255,0.22);
  color: #CBD5E1; font-size: 16px; font-weight: 600;
  max-width: 620px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}}
.progress-track {{ position: absolute; left: 0; right: 0; bottom: 0; height: 10px; background: rgba(255,255,255,0.14); }}
.progress-fill {{ height: 100%; width: 100%; background: var(--brand-accent); }}
</style>
</head>
<body>
  <div class="outro-card" id="outro-card">
    {logo_el}
    <div class="outro-brand" id="outro-brand">{html.escape(brand_name)}</div>
    {handle_html}
    <div class="outro-tag" id="outro-tag">{html.escape(tagline)}</div>
  </div>
  <div class="progress-track"><div class="progress-fill"></div></div>
<script>
function easeOut(x) {{ const c = Math.max(0, Math.min(1, x)); return c === 1 ? 1 : 1 - Math.pow(2, -10 * c); }}
window.__setTime = function(t) {{
  const ep = easeOut(t / 0.35);
  const p = 0.85 + 0.15 * ep;
  const c = document.getElementById('outro-card');
  if (c) {{
    c.style.opacity = p.toFixed(3);
    c.style.transform = `translateY(${{((1 - ep) * 14).toFixed(1)}}px) scale(${{(0.97 + 0.03 * ep).toFixed(4)}})`;
  }}
}};
window.__setTime(0);
</script>
</body>
</html>"""


def _preset_css_block(
    visual_preset: str,
    brand_primary: str,
    bg_bottom: str,
    accent: str,
    card_bg: str,
) -> tuple[str, str]:
    """Return (preset_css, extra_bg_markup) harmonized with --brand-primary & --brand-accent."""
    if visual_preset == "editorial_light":
        css = f"""
        html, body {{ background: linear-gradient(165deg, #F8FAFC 0%, #E2E8F0 100%); color: var(--brand-primary); }}
        .bg-zoom {{ background: linear-gradient(165deg, #F8FAFC 0%, #E2E8F0 100%); }}
        .dot-grid {{ background-image: radial-gradient(rgba(15,23,42,0.10) 1.5px, transparent 1.5px); opacity: 0.55; }}
        .card-box {{
          background: #FFFFFF; border: 2px solid rgba(15,23,42,0.10);
          border-left: 10px solid var(--brand-accent);
          box-shadow: 0 22px 48px rgba(15,23,42,0.10);
        }}
        .headline {{ color: var(--brand-primary); text-shadow: none; }}
        .bullet-item {{ color: #334155; }}
        .hero-box {{ background: rgba(255,255,255,0.92); border: 2px solid rgba(15,23,42,0.14); }}
        .glass-hero {{ background: rgba(255,255,255,0.95); border: 2px solid rgba(15,23,42,0.14); color: #0F172A; box-shadow: 0 18px 40px rgba(15,23,42,0.10); }}
        .hook-headline, .cta-share-title {{ color: #0F172A; }}
        .hook-live-row {{ background: rgba(15,23,42,0.06); }}
        .tag-pill {{ background: rgba(15,23,42,0.05); color: #0F172A; }}
        .chk-row {{ background: rgba(15,23,42,0.04); border-color: rgba(15,23,42,0.14); }}
        .chk-txt {{ color: #0F172A; }}
        .tl-label {{ fill: #1E293B; }}
        .tl-track {{ stroke: rgba(15,23,42,0.18); }}
        .stat-sub {{ color: #334155; }}
        .top-pill {{ background: var(--brand-primary); color: #FFFFFF; }}
        .caption-pill {{ color: #0F172A !important; text-shadow: 0 2px 12px rgba(255,255,255,0.95), 0 1px 2px rgba(255,255,255,0.98) !important; }}
        """
        return css, ""

    if visual_preset == "blueprint_grid":
        css = f"""
        html, body {{ background: linear-gradient(165deg, #071326 0%, var(--brand-primary) 100%); color: #FFFFFF; }}
        .bg-zoom {{ background: linear-gradient(165deg, #071326 0%, var(--brand-primary) 100%); }}
        .dot-grid {{
          background-image:
            linear-gradient(rgba(56,189,248,0.10) 1px, transparent 1px),
            linear-gradient(90deg, rgba(56,189,248,0.10) 1px, transparent 1px);
          background-size: 40px 40px; opacity: 0.75;
        }}
        .card-box {{
          background: rgba(10, 22, 44, 0.88);
          border: 2px solid rgba(56,189,248,0.45);
          border-radius: 14px;
        }}
        .stat-badge {{ border-radius: 8px; border: 1.5px solid #FFFFFF66; }}
        .bp-tick {{ position: absolute; width: 22px; height: 22px; border-color: var(--brand-accent); border-style: solid; z-index: 15; opacity: 0.85; }}
        .bp-tl {{ top: 22px; left: 22px; border-width: 3px 0 0 3px; }}
        .bp-tr {{ top: 22px; right: 22px; border-width: 3px 3px 0 0; }}
        .bp-bl {{ bottom: 22px; left: 22px; border-width: 0 0 3px 3px; }}
        .bp-br {{ bottom: 22px; right: 22px; border-width: 0 3px 3px 0; }}
        """
        ticks = '<div class="bp-tick bp-tl"></div><div class="bp-tick bp-tr"></div><div class="bp-tick bp-bl"></div><div class="bp-tick bp-br"></div>'
        return css, ticks

    if visual_preset == "spotlight_stage":
        css = f"""
        html, body {{ background: #050811; color: #FFFFFF; }}
        .bg-zoom {{
          background: radial-gradient(ellipse at 50% 14%, {brand_primary} 0%, #090D1A 52%, #03050B 100%);
        }}
        .stage {{ box-shadow: inset 0 0 120px rgba(0,0,0,0.72); }}
        .card-box {{
          background: rgba(12, 18, 34, 0.90);
          border: 2.5px solid var(--brand-accent);
          box-shadow: 0 28px 64px rgba(0,0,0,0.65);
        }}
        .stat-badge {{ align-self: center; font-size: 28px; padding: 12px 28px; }}
        """
        return css, ""

    if visual_preset == "aurora_glass":
        css = f"""
        html, body {{ background: var(--brand-primary); color: #FFFFFF; }}
        .bg-zoom {{
          background: linear-gradient(135deg, var(--brand-primary) 0%, #0F766E 48%, #312E81 100%);
        }}
        .card-box {{
          background: rgba(15, 23, 42, 0.54);
          backdrop-filter: blur(18px);
          border: 2px solid rgba(255,255,255,0.24);
        }}
        .bullet-item {{
          background: rgba(255,255,255,0.06);
          padding: 10px 16px; border-radius: 14px;
        }}
        """
        return css, ""

    # Default: obsidian_mesh
    css = f"""
    html, body {{ background: linear-gradient(165deg, var(--brand-primary) 0%, {bg_bottom} 100%); color: #FFFFFF; }}
    .bg-zoom {{ background: radial-gradient(circle at 20% 20%, var(--brand-primary) 0%, {bg_bottom} 100%); }}
    .card-box {{ background: {card_bg}D8; border: 2.5px solid var(--brand-accent); }}
    """
    return css, ""


def resolve_character_framing(requested: str | None, scene_index: int, total_scenes: int) -> str:
    """Resolve explicit character_framing or rotate framing across scenes to avoid talking-head fatigue."""
    norm = str(requested or "").strip().lower()
    if norm in VALID_FRAMINGS:
        return norm
    if scene_index == 0 or (total_scenes > 1 and scene_index == total_scenes - 1):
        return "presenter_spotlight"
    cycle = ("split_with_chart", "chart_cutaway", "corner_pip")
    return cycle[(scene_index - 1) % len(cycle)]


def build_scene_html(
    shot: dict[str, Any],
    theme: dict[str, Any],
    width: int,
    height: int,
    duration: float,
    scene_start: float,
    total_video_duration: float,
    scene_index: int,
    total_scenes: int,
    caption_phrases: list[dict[str, Any]] | None = None,
    brand_kit: dict[str, Any] | None = None,
    website_snapshot: dict[str, Any] | None = None,
    speaker_role: str = "",
    show_speaker_badge: bool = False,
    visual_preset: str = "obsidian_mesh",
    characters_enabled: bool = False,
    character_dna: dict[str, Any] | None = None,
    character_pose: str = "explaining",
    character_framing: str = "",
    seamless_loop: bool = False,
    platform_target: str = "universal",
    custom_image_path: str | None = None,
    language: str = "mr-IN",
) -> str:
    """Build self-contained HTML5+CSS3+SVG motion-graphics document for one 2D scene."""
    is_portrait = height > width
    bk = brand_kit if isinstance(brand_kit, dict) else {}
    brand_primary = _rgb_to_hex(bk.get("primary_color") or bk.get("primary_hex") or theme.get("bg_top"), "#0F172A")
    bg_top = brand_primary
    bg_bottom = _rgb_to_hex(theme.get("bg_bottom"), "#071428")
    accent = _rgb_to_hex(bk.get("accent_color") or bk.get("accent_hex") or theme.get("accent"), "#F59E0B")
    card_bg = _rgb_to_hex(bk.get("surface_hex") or theme.get("card_bg"), "#0F2748")
    stat_bg = _rgb_to_hex(theme.get("stat_bg"), accent)
    stat_fg = _rgb_to_hex(theme.get("stat_fg"), "#0F172A")
    watermark_html = _corner_watermark_html(bk, fallback_name="")
    active_preset = resolve_visual_preset(visual_preset)
    preset_offset = VISUAL_PRESETS.index(active_preset)
    choreo_mode = CHOREOGRAPHY_MODES[(scene_index + preset_offset) % len(CHOREOGRAPHY_MODES)]
    preset_css, preset_bg_extra = _preset_css_block(active_preset, brand_primary, bg_bottom, accent, card_bg)

    lang_short = (language or "mr").split("-")[0].strip().lower() or "mr"
    _loc = transliterate_marathi_text if lang_short == "mr" else (lambda s: s)
    from engine.gsap_template_renderer import sanitize_scene_headline

    raw_title = str(shot.get("title") or shot.get("scene_title") or shot.get("scene") or "").strip()
    title_txt = _loc(
        sanitize_scene_headline(
            raw_title,
            fallback_narration=str(shot.get("narration") or shot.get("marathi_narration") or ""),
            fallback_title=str(shot.get("kicker") or shot.get("hero_label") or f"Section {scene_index + 1}"),
        )
        or f"Section {scene_index + 1}"
    )
    raw_stat_txt = str(shot.get("highlight_stat") or shot.get("stat") or "").strip()
    stat_txt = _loc(raw_stat_txt) if _is_grounded_stat(raw_stat_txt, shot) else ""
    header_txt = _loc(
        str((brand_kit or {}).get("brand_name") or "Updates").strip()
    )
    pill_logo_uri = str((brand_kit or {}).get("logo_data_uri") or "").strip()
    if not pill_logo_uri:
        pill_logo_path = str((brand_kit or {}).get("logo_path") or "").strip()
        if pill_logo_path and os.path.isfile(pill_logo_path):
            try:
                import base64 as _b64
                raw_b = Path(pill_logo_path).read_bytes()
                if raw_b:
                    pill_logo_uri = f"data:image/png;base64,{_b64.b64encode(raw_b).decode('ascii')}"
            except Exception:
                pill_logo_uri = ""
    if pill_logo_uri.startswith("data:image/"):
        pill_logo_html = f'<img src="{pill_logo_uri}" class="pill-logo" alt=""/>'
    else:
        pill_mono = html.escape((header_txt or "U")[0].upper())
        pill_logo_html = f'<span class="pill-mono">{pill_mono}</span>'
    safe_total = max(1, int(total_scenes))
    safe_idx = max(0, min(safe_total - 1, int(scene_index)))
    step_counter_txt = f"{safe_idx + 1:02d} / {safe_total:02d}"
    ch_title_short = str(shot.get("chapter_title") or "").strip()[:26]
    if not is_portrait and ch_title_short:
        step_counter_txt = f"{ch_title_short} · {step_counter_txt}"
    watermark_html = f'<div class="corner-wm step-badge">{html.escape(step_counter_txt)}</div>'

    raw_cite_lbl = str(shot.get("citation_label") or "").strip()
    if not raw_cite_lbl and isinstance(shot.get("citations"), list) and shot["citations"]:
        c0 = shot["citations"][0]
        if isinstance(c0, dict):
            c_parts = [str(c0.get("source_title") or c0.get("title") or "").strip()]
            if c0.get("page_number"):
                c_parts.append(f"p. {c0['page_number']}")
            if c0.get("section_ref"):
                c_parts.append(str(c0["section_ref"]).strip())
            raw_cite_lbl = " · ".join(p for p in c_parts if p)
        elif isinstance(c0, str):
            raw_cite_lbl = c0.strip()
    citation_html = (
        f'<div class="citation-pill" id="citation-pill">{html.escape(raw_cite_lbl[:72])}</div>'
        if raw_cite_lbl
        else ""
    )

    raw_bullets = shot.get("bullets") or shot.get("points") or []
    if not raw_bullets and shot.get("narration"):
        sents = _split_sentences_abbr_safe(str(shot["narration"]))
        # Drop 1-2 word filler interjections (e.g. "Heads up!", "Wait!", "Listen up!")
        sents = [
            s for s in sents
            if not (len(s.split()) <= 2 and s.rstrip("!.? ").lower() in (
                "heads up", "listen up", "wait", "note", "important", "breaking", "attention", "stop", "look"
            ))
        ]
        if len(sents) < 2 and len(sents) == 1 and len(sents[0]) > 60:
            clauses = [c.strip(" ,;-") for c in re.split(r",\s+|;\s+|\s+—\s+", sents[0]) if c.strip(" ,;-")]
            if len(clauses) >= 2:
                sents = clauses
        raw_bullets = sents[:3]
    bullets = []
    for b in raw_bullets:
        b_clean = _loc(str(b).strip())
        if not b_clean:
            continue
        b_words = b_clean.split()
        if len(b_words) > 12:
            b_clean = " ".join(b_words[:12]).rstrip(",;:") + "..."
        bullets.append(b_clean)
    bullets = bullets[:3]

    svg_type = ""
    website_markup = _website_mockup_markup(website_snapshot, is_portrait=is_portrait) if isinstance(website_snapshot, dict) else ""
    custom_img_uri = _image_to_data_uri(str(custom_image_path or ""), min_bytes=1024) if custom_image_path else ""
    if website_markup:
        base_visual_markup = website_markup
    elif custom_img_uri:
        chip_html = f'<div class="broll-chip">{html.escape(stat_txt)}</div>' if stat_txt else ""
        base_visual_markup = (
            f'<div class="custom-img-wrap" data-kind="broll_kenburns">'
            f'<img id="kenburns-img" src="{custom_img_uri}" class="custom-img" alt="scene"/>'
            f'<div class="broll-vignette"></div>{chip_html}</div>'
        )
    else:
        svg_type = select_hero_svg_type(shot, scene_index=scene_index, total_scenes=total_scenes)
        base_visual_markup = _hero_svg_markup(svg_type, accent, stat_txt, shot=shot, lang_short=lang_short)

    # Suppress redundant lower bullet list when documents_checklist or pill_grid already displays the same items
    deduped_lower_bullets = False
    if svg_type in ("documents_checklist", "pill_grid") and bullets:
        raw_hero_items = (
            (shot.get("checklist") or shot.get("bullets") or shot.get("points") or [])
            if svg_type == "documents_checklist"
            else (shot.get("tags") or shot.get("bullets") or shot.get("points") or [])
        )
        hero_norms = [
            re.sub(r"\s+", " ", str(x).strip().rstrip(".").lower())
            for x in raw_hero_items
            if str(x).strip()
        ]
        if hero_norms:
            matches = 0
            for b in bullets:
                b_norm = re.sub(r"\s+", " ", str(b).strip().rstrip(".").lower())
                if any(b_norm in h or h in b_norm for h in hero_norms):
                    matches += 1
            if (matches / len(bullets)) >= 0.70:
                bullets = []
                deduped_lower_bullets = True
    stage_balanced_cls = " stage-balanced" if (deduped_lower_bullets and is_portrait and svg_type in ("documents_checklist", "pill_grid")) else ""

    active_framing = resolve_character_framing(character_framing, scene_index, total_scenes) if characters_enabled else "chart_cutaway"
    # Omit floating corner_pip when a website mockup is rendered; retire stick avatar unless explicitly requested
    if characters_enabled and active_framing in ("corner_pip", "split_with_chart") and (character_framing or "").strip() and not (website_markup and active_framing == "corner_pip"):
        char_svg = render_character_svg(
            character_dna=character_dna,
            mouth_shape="rest",
            is_blinking=False,
            pose=character_pose or "explaining",
            is_speaking=True,
            include_all_visemes=True,
        )
        c_name = html.escape(str(shot.get("presenter_name") or shot.get("presenterName") or (character_dna or {}).get("presenter_name") or (character_dna or {}).get("name") or "").strip())
        c_role = html.escape(str((character_dna or {}).get("role_label") or "").strip())
        c_tag = f'<div class="char-tag">{c_name}{f" · {c_role}" if (c_name and c_role) else ""}</div>' if c_name else ""
        if active_framing == "presenter_spotlight":
            hero_inner_markup = f'<div class="char-spotlight" data-framing="presenter_spotlight">{char_svg}{c_tag}</div>'
        elif active_framing == "split_with_chart":
            hero_inner_markup = (
                f'<div class="char-split" data-framing="split_with_chart">'
                f'<div class="char-split-left">{char_svg}{c_tag}</div>'
                f'<div class="char-split-right">{base_visual_markup}</div>'
                f'</div>'
            )
        else:  # corner_pip
            hero_inner_markup = (
                f'<div class="char-pip-stage" data-framing="corner_pip">'
                f'{base_visual_markup}'
                f'<div class="char-pip-box">{char_svg}</div>'
                f'</div>'
            )
    else:
        hero_inner_markup = base_visual_markup

    # Progressive staggered bullet reveal times synced across scene duration
    n_b = max(1, len(bullets))
    span_b = max(0.8, duration * 0.70 - 0.25)
    b_times = [round(0.25 + (i * (span_b / max(1, n_b))), 2) for i in range(n_b)]

    bullets_html = "\n".join(
        f'<li class="bullet-item" data-enter="{b_times[i] if i < len(b_times) else 1.70}">'
        f'<span class="bullet-check">✓</span><span>{_highlight_numbers_html(b)}</span></li>'
        for i, b in enumerate(bullets)
    )

    stat_html = (
        f'<div class="stat-badge" id="stat-badge">{html.escape(stat_txt)}</div>'
        if stat_txt
        else ""
    )
    role_norm = str(speaker_role or "").strip().lower()
    speaker_badge_html = ""
    if show_speaker_badge and role_norm in ("host", "expert"):
        if lang_short == "en":
            sp_lbl = "🎙️ Host" if role_norm == "host" else "💡 Expert"
        elif lang_short == "hi":
            sp_lbl = "🎙️ होस्ट" if role_norm == "host" else "💡 विशेषज्ञ"
        else:
            sp_lbl = "🎙️ सूत्रधार" if role_norm == "host" else "💡 तज्ज्ञ"
        sp_cls = "speaker-host" if role_norm == "host" else "speaker-expert"
        speaker_badge_html = f'<div class="speaker-badge {sp_cls}" id="speaker-badge">{sp_lbl}</div>'

    trans_phrases: list[dict[str, Any]] = []
    for p in (caption_phrases or []):
        if isinstance(p, dict):
            np = dict(p)
            if np.get("text"):
                np["text"] = _loc(str(np["text"]))
            if isinstance(np.get("words"), list):
                np["words"] = [
                    {**w, "text": _loc(str(w.get("text") or ""))}
                    if isinstance(w, dict)
                    else w
                    for w in np["words"]
                ]
            trans_phrases.append(np)

    phrases_json = json.dumps(trans_phrases, ensure_ascii=False)
    fallback_cap_json = json.dumps(_loc(str(shot.get("narration") or "").strip()), ensure_ascii=False)
    font_css = _font_face_css()

    active_platform = resolve_platform_target(platform_target)
    if is_portrait and active_platform in ("universal", "meta"):
        stage_layout_css = """
        .stage { flex-direction: column; padding: 196px 128px 340px 54px; gap: 18px; justify-content: flex-start; }
        .hero-box { width: 100%; height: 42%; min-height: 460px; background: transparent !important; border: none !important; box-shadow: none !important; border-radius: 0 !important; }
        .card-box { width: 100%; height: 36%; min-height: 360px; padding: 8px 4px; background: transparent !important; border: none !important; box-shadow: none !important; border-radius: 0 !important; justify-content: flex-start; gap: 16px; }
        .headline { font-size: 40px; line-height: 1.24; }
        .bullet-item { font-size: 26px; line-height: 1.38; }
        .caption-wrap { bottom: 13%; left: 54px; right: 128px; }
        .caption-pill { width: 100%; font-size: 42px; font-weight: 800; padding: 8px 12px; background: transparent !important; border: none !important; box-shadow: none !important; text-shadow: 0 3px 16px rgba(0,0,0,0.96), 0 1px 4px rgba(0,0,0,0.98); }
        .top-pill { top: 136px; left: 54px; background: rgba(15, 23, 42, 0.72); border: 1.5px solid var(--brand-accent); font-size: 22px; padding: 8px 20px; }
        .corner-wm { top: 136px; right: 128px; }
        .speaker-badge { top: 196px; left: 54px; }
        """
    elif is_portrait:
        stage_layout_css = """
        .stage { flex-direction: column; padding: 190px 56px 320px 56px; gap: 18px; justify-content: flex-start; }
        .hero-box { width: 100%; height: 42%; min-height: 460px; background: transparent !important; border: none !important; box-shadow: none !important; border-radius: 0 !important; }
        .card-box { width: 100%; height: 36%; min-height: 360px; padding: 8px 4px; background: transparent !important; border: none !important; box-shadow: none !important; border-radius: 0 !important; justify-content: flex-start; gap: 16px; }
        .headline { font-size: 40px; line-height: 1.24; }
        .bullet-item { font-size: 26px; line-height: 1.38; }
        .caption-wrap { bottom: 13%; left: 56px; right: 56px; }
        .caption-pill { width: 100%; font-size: 42px; font-weight: 800; padding: 8px 12px; background: transparent !important; border: none !important; box-shadow: none !important; text-shadow: 0 3px 16px rgba(0,0,0,0.96), 0 1px 4px rgba(0,0,0,0.98); }
        .top-pill { top: 136px; left: 56px; background: rgba(15, 23, 42, 0.72); border: 1.5px solid var(--brand-accent); font-size: 22px; padding: 8px 20px; }
        .corner-wm { top: 136px; right: 152px; }
        """
    else:
        stage_layout_css = """
        .stage { flex-direction: row; align-items: center; padding: 108px 72px 156px 72px; gap: 48px; }
        .hero-box { width: 46%; height: 560px; background: transparent !important; border: none !important; box-shadow: none !important; border-radius: 0 !important; }
        .card-box { width: 54%; min-height: 460px; padding: 16px 12px; background: transparent !important; border: none !important; box-shadow: none !important; border-radius: 0 !important; justify-content: center; gap: 22px; }
        .headline { font-size: 44px; line-height: 1.22; }
        .bullet-item { font-size: 27px; line-height: 1.38; }
        .caption-wrap { bottom: 48px; left: 72px; right: 72px; }
        .caption-pill { width: 100%; max-width: 1520px; font-size: 40px; font-weight: 800; padding: 8px 14px; background: transparent !important; border: none !important; box-shadow: none !important; text-shadow: 0 3px 16px rgba(0,0,0,0.96), 0 1px 4px rgba(0,0,0,0.98); }
        .top-pill { top: 32px; left: 72px; background: rgba(15, 23, 42, 0.78); border: 1.5px solid var(--brand-accent); font-size: 22px; padding: 8px 20px; }
        .corner-wm { top: 32px; right: 72px; }
        """

    return f"""<!DOCTYPE html>
<html lang="{lang_short}">
<head>
<meta charset="utf-8" />
<style>
{font_css}
:root {{ --brand-primary: {brand_primary}; --brand-accent: {accent}; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{
  width: {width}px; height: {height}px; overflow: hidden;
  font-family: 'Noto Sans Devanagari', 'Lohit Devanagari', sans-serif;
  background: linear-gradient(165deg, var(--brand-primary) 0%, {bg_bottom} 100%);
  color: #FFFFFF;
}}
.bg-zoom {{
  position: absolute; inset: -24px;
  background: linear-gradient(165deg, var(--brand-primary) 0%, {bg_bottom} 100%);
  transform-origin: center center;
}}
.corner-wm {{
  position: absolute; top: 34px; right: 56px; z-index: 25;
  display: inline-flex; align-items: center; gap: 10px;
  padding: 8px 18px; border-radius: 999px;
  background: rgba(15, 23, 42, 0.92); border: 1.5px solid rgba(255,255,255,0.38);
  color: #FFFFFF; font-size: 20px; font-weight: 800;
  opacity: 1;
}}
.step-badge {{
  font-family: 'Inter', 'DejaVu Sans', 'Liberation Sans', Arial, sans-serif;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.04em;
}}
.wm-img {{ width: 32px; height: 32px; object-fit: contain; border-radius: 8px; }}
.wm-mono {{
  width: 28px; height: 28px; border-radius: 99px;
  background: var(--brand-accent); color: var(--brand-primary);
  font-size: 16px; font-weight: 900; display: inline-flex; align-items: center; justify-content: center;
}}
.wm-name {{ font-size: 20px; font-weight: 700; color: #F8FAFC; }}
.speaker-badge {{
  position: absolute; top: 96px; left: 58px; z-index: 24;
  display: inline-flex; align-items: center; gap: 8px;
  padding: 8px 20px; border-radius: 999px;
  font-size: 22px; font-weight: 800;
  box-shadow: 0 10px 24px rgba(0,0,0,0.35);
}}
.speaker-host {{
  background: var(--brand-primary); color: #FFFFFF; border: 2px solid var(--brand-accent);
}}
.speaker-expert {{
  background: var(--brand-accent); color: var(--brand-primary); border: 2px solid #FFFFFF;
}}
.char-spotlight {{
  width: 100%; height: 100%; display: flex; flex-direction: column;
  align-items: center; justify-content: center; position: relative; padding: 12px;
}}
.char-spotlight .char-svg {{ width: 76%; height: 82%; }}
.char-tag {{
  margin-top: 6px; padding: 6px 16px; border-radius: 999px;
  background: rgba(15,23,42,0.86); border: 1.5px solid var(--brand-accent);
  color: #FFFFFF; font-size: 18px; font-weight: 700;
}}
.char-split {{ width: 100%; height: 100%; display: flex; align-items: center; gap: 12px; padding: 12px; }}
.char-split-left {{ width: 38%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center; }}
.char-split-left .char-svg {{ width: 100%; height: 82%; }}
.char-split-right {{ width: 62%; height: 100%; display: flex; align-items: center; justify-content: center; }}
.char-pip-stage {{ position: relative; width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; }}
.char-pip-box {{
  position: absolute; right: 14px; bottom: 14px; width: 132px; height: 132px;
  border-radius: 22px; background: rgba(15,23,42,0.92);
  border: 2.5px solid var(--brand-accent); overflow: hidden;
  box-shadow: 0 10px 24px rgba(0,0,0,0.5);
  display: flex; align-items: flex-start; justify-content: center;
}}
.char-pip-box .char-svg {{ width: 100%; height: 195%; }}
.dot-grid {{
  position: absolute; inset: 0;
  background-image: radial-gradient(rgba(255,255,255,0.12) 1.5px, transparent 1.5px);
  background-size: 36px 36px;
  opacity: 0.45;
}}
.glow-a, .glow-b {{
  position: absolute; border-radius: 999px; filter: blur(90px); pointer-events: none;
}}
.glow-a {{ width: 520px; height: 520px; top: -120px; right: -100px; background: {accent}; opacity: 0.16; }}
.glow-b {{ width: 460px; height: 460px; bottom: 80px; left: -120px; background: #38BDF8; opacity: 0.12; }}

.top-pill {{
  position: absolute; top: 34px; left: 58px; z-index: 20;
  display: inline-flex; align-items: center; gap: 10px;
  padding: 10px 24px; border-radius: 999px;
  background: rgba(15, 23, 42, 0.86); border: 2px solid {accent};
  font-size: 24px; font-weight: 700; color: #FFFFFF;
  box-shadow: 0 10px 24px rgba(0,0,0,0.35);
}}
.top-pill::before {{
  display: none;
}}
.pill-logo {{ height: 32px; width: auto; max-width: 84px; object-fit: contain; border-radius: 10px; background: rgba(255,255,255,0.94); padding: 4px 8px; box-shadow: 0 2px 10px rgba(0,0,0,0.25); }}
.pill-mono {{
  width: 24px; height: 24px; border-radius: 99px;
  background: {accent}; color: #0F172A;
  font-size: 14px; font-weight: 900;
  display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
}}
.stage {{
  position: relative; z-index: 10; width: 100%; height: 100%; display: flex;
}}
{stage_layout_css}
.hero-box {{
  display: flex; align-items: center; justify-content: center;
  background: rgba(15, 23, 42, 0.56);
  border: 2px solid rgba(255, 255, 255, 0.14);
  border-radius: 28px;
  box-shadow: 0 22px 48px rgba(0,0,0,0.35);
  overflow: hidden;
}}
.hero-svg {{ width: 92%; height: 92%; }}
.custom-img-wrap {{ position: relative; width: 100%; height: 100%; border-radius: 26px; overflow: hidden; display: flex; align-items: center; justify-content: center; box-shadow: 0 20px 44px rgba(0,0,0,0.42); }}
.custom-img {{ width: 100%; height: 100%; object-fit: cover; will-change: transform; }}
.broll-vignette {{ position: absolute; inset: 0; background: linear-gradient(180deg, rgba(15,23,42,0.12) 0%, rgba(15,23,42,0.68) 100%); pointer-events: none; }}
.broll-chip {{ position: absolute; left: 20px; bottom: 20px; padding: 8px 18px; border-radius: 999px; background: rgba(15,23,42,0.82); border: 1.5px solid var(--brand-accent); color: #FFFFFF; font-size: 20px; font-weight: 800; backdrop-filter: blur(10px); }}
.glass-hero {{
  width: 94%; max-width: 820px; padding: 30px 32px; border-radius: 26px;
  background: rgba(15, 23, 42, 0.62); border: 1.5px solid rgba(255,255,255,0.18);
  box-shadow: 0 22px 48px rgba(0,0,0,0.38); backdrop-filter: blur(14px);
  display: flex; flex-direction: column; justify-content: center; gap: 18px;
}}
.hook-live-row {{ display: inline-flex; align-items: center; gap: 10px; align-self: flex-start; padding: 6px 16px; border-radius: 999px; background: rgba(255,255,255,0.10); border: 1px solid var(--brand-accent); }}
.live-dot {{ width: 12px; height: 12px; border-radius: 99px; background: var(--brand-accent); }}
.hook-kicker {{ font-size: 20px; font-weight: 800; color: var(--brand-accent); letter-spacing: 0.4px; }}
.hook-headline {{ font-size: 32px; font-weight: 800; color: #FFFFFF; line-height: 1.28; }}
.hook-bar-track {{ width: 100%; height: 8px; border-radius: 99px; background: rgba(255,255,255,0.14); overflow: hidden; }}
.hook-bar-fill {{ height: 100%; width: 0%; background: var(--brand-accent); border-radius: 99px; }}
.stat-card {{ align-items: center; text-align: center; padding: 20px 28px; }}
.stat-ring-svg {{ width: 210px; height: 210px; }}
.stat-sub {{ font-size: 22px; font-weight: 700; color: #E2E8F0; line-height: 1.3; }}
.checklist-card {{ gap: 14px; padding: 24px 26px; }}
.chk-row {{
  display: flex; align-items: center; gap: 14px;
  padding: 12px 18px; border-radius: 14px;
  background: rgba(255,255,255,0.08); border: 1.5px solid rgba(255,255,255,0.16);
}}
.chk-num {{
  flex: 0 0 32px; height: 32px; border-radius: 99px;
  background: var(--brand-accent); color: #0F172A;
  font-family: 'Inter', 'DejaVu Sans', 'Liberation Sans', Arial, sans-serif;
  font-size: 17px; font-weight: 900;
  display: inline-flex; align-items: center; justify-content: center;
}}
.chk-txt {{ font-size: 22px; font-weight: 700; color: #FFFFFF; line-height: 1.3; }}
.chk-latin {{ font-family: 'Inter', 'DejaVu Sans', 'Liberation Sans', Arial, sans-serif; }}
.pill-grid-card {{ flex-direction: row; flex-wrap: wrap; justify-content: center; align-items: stretch; gap: 16px; padding: 30px 26px; }}
.tag-pill {{
  display: inline-flex; align-items: center; gap: 12px;
  max-width: 100%; padding: 14px 22px; border-radius: 18px;
  background: rgba(255,255,255,0.08); border: 1.5px solid var(--brand-accent);
  color: #FFFFFF; font-size: 22px; font-weight: 800; line-height: 1.32;
  white-space: normal; word-break: normal; overflow-wrap: break-word; hyphens: none; text-align: left;
  box-shadow: 0 8px 20px rgba(0,0,0,0.28);
}}
.stage.stage-balanced {{ justify-content: center; gap: 36px; }}
.stage.stage-balanced .hero-box {{ height: auto; min-height: 460px; max-height: 54%; }}
.stage.stage-balanced .card-box {{ height: auto; min-height: 0; justify-content: center; align-items: center; text-align: center; }}
.stage.stage-balanced .headline {{ font-size: 46px; line-height: 1.24; }}
.stage.stage-balanced .pill-grid-card,
.stage.stage-balanced .checklist-card {{ padding: 36px 32px; gap: 18px; }}
.stage.stage-balanced .tag-pill {{ font-size: 24px; padding: 16px 26px; }}
.tag-dot {{ width: 10px; height: 10px; border-radius: 99px; background: var(--brand-accent); flex-shrink: 0; }}
.cta-share-card {{ align-items: center; text-align: center; gap: 22px; padding: 30px 26px; }}
.cta-share-title {{ font-size: 28px; font-weight: 800; color: #FFFFFF; line-height: 1.28; }}
.cta-btn-row {{ display: flex; gap: 16px; justify-content: center; flex-wrap: wrap; }}
.cta-action-btn {{ padding: 12px 24px; border-radius: 14px; font-size: 22px; font-weight: 800; }}
.cta-btn-primary {{ background: var(--brand-accent); color: #0F172A; box-shadow: 0 10px 24px rgba(0,0,0,0.35); }}
.cta-btn-secondary {{ background: rgba(255,255,255,0.12); color: #FFFFFF; border: 1.5px solid rgba(255,255,255,0.28); }}
.device-frame {{
  width: 100%; height: 100%; display: flex; flex-direction: column;
  background: #0B1220; border-radius: 22px; overflow: hidden;
  border: 2px solid rgba(255,255,255,0.18);
  box-shadow: 0 24px 52px rgba(0,0,0,0.55);
}}
.browser-top, .phone-top {{
  display: flex; align-items: center; gap: 14px;
  padding: 12px 18px; background: #1E293B; border-bottom: 1px solid rgba(255,255,255,0.10);
}}
.phone-top {{ justify-content: center; gap: 12px; padding: 10px 16px; }}
.phone-notch {{ width: 58px; height: 10px; border-radius: 99px; background: #020617; }}
.traffic-lights {{ display: flex; gap: 8px; }}
.tl {{ width: 12px; height: 12px; border-radius: 99px; display: inline-block; }}
.tl-red {{ background: #FF5F56; }} .tl-amber {{ background: #FFBD2E; }} .tl-green {{ background: #27C93F; }}
.domain-pill {{
  flex: 1; max-width: 78%; padding: 5px 14px; border-radius: 999px;
  background: rgba(15,23,42,0.85); color: #CBD5E1; font-size: 16px; font-weight: 600;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-align: center;
}}
.mockup-viewport {{ position: relative; flex: 1; overflow: hidden; background: #FFFFFF; }}
#website-shot {{
  width: 100%; height: auto; display: block; transform-origin: top center;
  will-change: transform;
}}
.cmp-wrap {{
  width: 100%; height: 100%; display: flex; align-items: stretch; justify-content: space-between;
  gap: 14px; padding: 20px; position: relative;
}}
.cmp-col {{
  flex: 1; border-radius: 20px; padding: 18px 16px;
  display: flex; flex-direction: column; justify-content: center; gap: 12px;
}}
.cmp-left {{ background: rgba(30, 41, 59, 0.85); border: 2px solid #EF4444AA; }}
.cmp-right {{ background: rgba(6, 78, 59, 0.85); border: 2.5px solid {accent}; }}
.cmp-head {{ font-size: 24px; font-weight: 800; }}
.cmp-head-l {{ color: #FCA5A5; }} .cmp-head-r {{ color: {accent}; }}
.cmp-pt {{ font-size: 18px; font-weight: 600; line-height: 1.35; }}
.cmp-pt-l {{ color: #CBD5E1; }} .cmp-pt-r {{ color: #ECFDF5; }}
.cmp-vs {{
  position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
  width: 52px; height: 52px; border-radius: 99px; background: {accent}; color: #0F172A;
  font-size: 20px; font-weight: 900; display: flex; align-items: center; justify-content: center;
  box-shadow: 0 8px 20px rgba(0,0,0,0.45);
}}
.card-box {{
  background: {card_bg}E8;
  border: 2.5px solid {accent}CC;
  border-radius: 28px;
  box-shadow: 0 24px 54px rgba(0,0,0,0.42);
  display: flex; flex-direction: column; justify-content: center; gap: 20px;
}}
.stat-badge {{
  align-self: flex-start;
  padding: 10px 24px; border-radius: 999px;
  background: {stat_bg}; color: {stat_fg};
  font-size: 26px; font-weight: 800;
  box-shadow: 0 8px 20px rgba(0,0,0,0.28);
}}
.headline {{
  font-weight: 800; color: #FFFFFF;
  text-shadow: 0 2px 12px rgba(0,0,0,0.35);
}}
.bullets {{ list-style: none; display: flex; flex-direction: column; gap: 16px; margin-top: 4px; }}
.bullet-item {{
  display: flex; align-items: flex-start; gap: 14px;
  color: #E2E8F0; font-weight: 500;
  padding: 6px 10px; border-left: 3px solid transparent; border-radius: 10px;
  transition: none;
}}
.bullet-active {{
  border-left: 4px solid var(--brand-accent);
  background: rgba(255, 255, 255, 0.08);
  color: #FFFFFF; font-weight: 700;
}}
.bullet-done {{ opacity: 0.72 !important; }}
.bullet-check {{
  flex: 0 0 28px; height: 28px; border-radius: 99px;
  background: var(--brand-accent); color: var(--brand-primary);
  font-size: 18px; font-weight: 900; margin-top: 6px;
  display: inline-flex; align-items: center; justify-content: center;
}}
.num-hl {{ color: {accent}; font-weight: 800; }}
.caption-wrap {{
  position: absolute; z-index: 30; display: flex; justify-content: center; pointer-events: none;
}}
.caption-pill {{
  background: rgba(7, 12, 24, 0.88);
  border: 2px solid rgba(255,255,255,0.16);
  border-radius: 18px;
  color: #F8FAFC; font-weight: 700; text-align: center; line-height: 1.4;
  box-shadow: 0 12px 30px rgba(0,0,0,0.45);
}}
.cap-active {{
  background: var(--brand-accent);
  color: #0F172A;
  border-radius: 10px;
  padding: 2px 12px;
  display: inline-block;
  transform: scale(1.08);
  box-shadow: 0 6px 18px rgba(0,0,0,0.38);
}}
.citation-pill {{
  position: absolute; right: 56px; bottom: 26px; z-index: 35;
  padding: 6px 16px; border-radius: 999px;
  background: rgba(15, 23, 42, 0.84); border: 1px solid rgba(255,255,255,0.22);
  color: #CBD5E1; font-size: 16px; font-weight: 600;
  max-width: 620px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}}
.progress-track {{
  position: absolute; left: 0; right: 0; bottom: 0; height: 10px;
  background: rgba(255,255,255,0.14); z-index: 40;
}}
.progress-fill {{
  height: 100%; width: 0%; background: var(--brand-accent);
}}
.loop-bridge {{
  position: absolute; inset: 0; z-index: 45; pointer-events: none; opacity: 0;
  background: linear-gradient(165deg, var(--brand-primary) 0%, {bg_bottom} 100%);
}}
{preset_css}
</style>
</head>
<body data-visual-preset="{active_preset}" data-choreography="{choreo_mode}">
  <div class="bg-zoom" id="bg-zoom">
    <div class="dot-grid" id="dot-grid"></div>
    <div class="glow-a" id="glow-a"></div>
    <div class="glow-b" id="glow-b"></div>
  </div>
  {preset_bg_extra}
  <div class="top-pill" id="top-pill">{pill_logo_html}{html.escape(header_txt)}</div>
  {speaker_badge_html}
  {watermark_html}
  <div class="stage{stage_balanced_cls}">
    <div class="hero-box" id="hero-box">{hero_inner_markup}</div>
    <div class="card-box{' chk-latin' if lang_short == 'en' else ''}" id="card-box">
      {stat_html}
      <div class="headline" id="headline">{html.escape(title_txt)}</div>
      {f'<ul class="bullets">{bullets_html}</ul>' if bullets_html else ''}
    </div>
  </div>
  <div class="caption-wrap"><div class="caption-pill" id="caption-pill"></div></div>
  {citation_html}
  <div class="progress-track"><div class="progress-fill" id="progress-fill"></div></div>
  <div class="loop-bridge" id="loop-bridge"></div>

<script>
const PHRASES = {phrases_json};
const FALLBACK_CAP = {fallback_cap_json};
const SCENE_DUR = {max(1.0, float(duration)):.4f};
const SCENE_START = {max(0.0, float(scene_start)):.4f};
const TOTAL_DUR = {max(1.0, float(total_video_duration)):.4f};
const CHOREO = {json.dumps(choreo_mode)};
const LOOP_BRIDGE = {json.dumps(bool(seamless_loop and scene_index == max(0, total_scenes - 1)))};

function easeOut(x) {{
  const c = Math.max(0, Math.min(1, x));
  return c === 1 ? 1 : 1 - Math.pow(2, -10 * c);
}}

function setAnim(el, t, start, dur, dx=0, dy=24, scaleFrom=1.0) {{
  if (!el) return;
  const p = easeOut((t - start) / Math.max(0.08, dur));
  el.style.opacity = p.toFixed(3);
  const s = scaleFrom + (1 - scaleFrom) * p;
  el.style.transform = `translate(${{(1-p)*dx}}px, ${{(1-p)*dy}}px) scale(${{s.toFixed(4)}})`;
}}

function setAnimChoreo(el, t, start, dur) {{
  if (!el) return;
  const p = easeOut((t - start) / Math.max(0.08, dur));
  el.style.opacity = (0.35 + 0.65 * p).toFixed(3);
  if (CHOREO === 'zoom_pop') {{
    const s = 0.94 + 0.06 * p;
    el.style.transform = `scale(${{s.toFixed(4)}})`;
  }} else if (CHOREO === 'lateral_reveal') {{
    el.style.transform = `translateX(${{((1 - p) * 18).toFixed(1)}}px)`;
  }} else if (CHOREO === 'card_tilt_in') {{
    const rx = (1 - p) * 4.0;
    const ty = (1 - p) * 10.0;
    el.style.transform = `perspective(900px) rotateX(${{rx.toFixed(2)}}deg) translateY(${{ty.toFixed(1)}}px)`;
  }} else {{
    el.style.transform = `translateY(${{((1 - p) * 10).toFixed(1)}}px)`;
  }}
}}

window.__setTime = function(t) {{
  const prog = Math.max(0, Math.min(1, t / SCENE_DUR));
  const bg = document.getElementById('bg-zoom');
  if (bg) bg.style.transform = `scale(${{(1 + 0.035 * prog).toFixed(4)}})`;
  const ga = document.getElementById('glow-a');
  if (ga) ga.style.transform = `translate(${{(prog * -18).toFixed(1)}}px, ${{(prog * 14).toFixed(1)}}px)`;
  const gb = document.getElementById('glow-b');
  if (gb) gb.style.transform = `translate(${{(prog * 16).toFixed(1)}}px, ${{(prog * -14).toFixed(1)}}px)`;
  const dg = document.getElementById('dot-grid');
  if (dg) dg.style.backgroundPosition = `${{(t * 14).toFixed(1)}}px ${{(t * 9).toFixed(1)}}px`;

  // Persistent header bar stays opacity: 1 from Frame 0 (zero blink on scene cuts)
  setAnimChoreo(document.getElementById('hero-box'), t, 0.0, 0.22);
  setAnimChoreo(document.getElementById('card-box'), t, 0.0, 0.22);
  document.querySelectorAll('.tag-pill').forEach((tp) => {{
    const ent = parseFloat(tp.getAttribute('data-enter') || '0.0');
    const ep = easeOut((t - ent) / 0.22);
    tp.style.opacity = (0.85 + 0.15 * ep).toFixed(3);
    tp.style.transform = `translateY(${{((1 - ep) * 6).toFixed(1)}}px) scale(${{(0.97 + 0.03 * ep).toFixed(4)}})`;
  }});
  const ctaBtn = document.getElementById('cta-save-btn');
  if (ctaBtn) ctaBtn.style.transform = `scale(${{(1.0 + 0.04 * Math.abs(Math.sin(t * 2.8))).toFixed(3)}})`;

  const bulletEls = Array.from(document.querySelectorAll('.bullet-item'));
  let activeBulletIdx = -1;
  bulletEls.forEach((el, bi) => {{
    const ent = parseFloat(el.getAttribute('data-enter') || '0.5');
    if (t >= ent) activeBulletIdx = bi;
  }});
  bulletEls.forEach((el, bi) => {{
    const ent = parseFloat(el.getAttribute('data-enter') || '0.5');
    setAnim(el, t, ent, 0.32, -18, 10);
    el.classList.toggle('bullet-active', bi === activeBulletIdx);
    el.classList.toggle('bullet-done', bi < activeBulletIdx && t >= ent + 0.35);
    if (bi < activeBulletIdx && t >= ent + 0.35) el.style.opacity = '0.72';
  }});
  const kbImg = document.getElementById('kenburns-img');
  if (kbImg) kbImg.style.transform = `scale(${{(1.0 + 0.08 * prog).toFixed(4)}})`;
  const hDot = document.getElementById('hook-live-dot');
  if (hDot) hDot.style.opacity = (0.45 + 0.55 * Math.abs(Math.sin(t * 3.5))).toFixed(2);
  const hBar = document.getElementById('hook-bar-fill');
  if (hBar) hBar.style.width = `${{(easeOut(t / Math.max(0.8, SCENE_DUR * 0.6)) * 100).toFixed(1)}}%`;

  // Full-Body Character Rig Kinematics: Walk-In Stride (<600ms), Speech-Synced Forearm Gestures & Head Nods, Lip-Sync & Blinks
  const charRoot = document.getElementById('char-rig-root');
  if (charRoot) {{
    const tMs = t * 1000.0;
    const breathY = Math.sin(t * 2.2) * 2.5;
    let slideX = 0.0;
    let lLegDeg = 0.0;
    let rLegDeg = 0.0;
    if (tMs < 600.0) {{
      const wp = tMs / 600.0;
      slideX = -48.0 * (1.0 - wp);
      const stride = Math.sin(wp * Math.PI * 2.0) * 10.0 * (1.0 - wp * 0.4);
      lLegDeg = stride;
      rLegDeg = -stride;
    }}
    charRoot.style.transform = `translate(${{slideX.toFixed(1)}}px, ${{breathY.toFixed(2)}}px)`;
    const lLeg = document.getElementById('left_leg');
    const rLeg = document.getElementById('right_leg');
    if (lLeg) lLeg.setAttribute('transform', `rotate(${{lLegDeg.toFixed(2)}} 112 282)`);
    if (rLeg) rLeg.setAttribute('transform', `rotate(${{rLegDeg.toFixed(2)}} 148 282)`);

    const blink = (t % 3.4) < 0.12;
    const eOpen = document.getElementById('char-eyes-open');
    const eBlink = document.getElementById('char-eyes-blink');
    if (eOpen) eOpen.style.display = blink ? 'none' : 'inline';
    if (eBlink) eBlink.style.display = blink ? 'inline' : 'none';

    let isSpeaking = false;
    for (const p of PHRASES) {{
      const words = p.words || [];
      for (const w of words) {{
        const stMs = (w.start_ms !== undefined) ? w.start_ms : ((w.start || 0) * 1000.0);
        const enMs = (w.end_ms !== undefined) ? w.end_ms : ((w.end || 0) * 1000.0);
        if (tMs >= stMs && tMs <= enMs) {{ isSpeaking = true; break; }}
      }}
      if (isSpeaking) break;
    }}
    if (!isSpeaking && PHRASES.length === 0 && FALLBACK_CAP) {{
      isSpeaking = t < Math.max(0.5, SCENE_DUR - 0.5);
    }}

    const poseName = charRoot.getAttribute('data-pose') || 'explaining';
    const lFore = document.getElementById('left_forearm');
    const rFore = document.getElementById('right_forearm');
    const headEl = document.getElementById('head');
    if (isSpeaking) {{
      const lfDeg = -18.0 + Math.sin(t * 6.5) * 14.0;
      const rfDeg = 18.0 - Math.sin(t * 6.5 + 0.9) * 14.0;
      const nodDeg = Math.sin(t * 4.2) * 2.8 + (poseName === 'asking_question' ? -2.5 : 0.0);
      if (lFore) lFore.setAttribute('transform', `rotate(${{lfDeg.toFixed(2)}} 86 222)`);
      if (rFore) rFore.setAttribute('transform', `rotate(${{rfDeg.toFixed(2)}} 174 222)`);
      if (headEl) headEl.setAttribute('transform', `rotate(${{nodDeg.toFixed(2)}} 130 112)`);
    }} else {{
      if (lFore) lFore.setAttribute('transform', 'rotate(-4.00 86 222)');
      if (rFore) rFore.setAttribute('transform', 'rotate(4.00 174 222)');
      if (headEl) headEl.setAttribute('transform', `rotate(${{(poseName === 'asking_question' ? -2.0 : 0.0).toFixed(2)}} 130 112)`);
    }}

    const visCycle = ['open_mid', 'open_wide', 'open_mid', 'smile'];
    const activeVis = isSpeaking ? visCycle[Math.floor(tMs / 110) % 4] : 'rest';
    ['rest', 'open_mid', 'open_wide', 'smile'].forEach((m) => {{
      const el = document.getElementById(`char-mouth-${{m}}`);
      if (el) el.style.display = (m === activeVis) ? 'inline' : 'none';
    }});
  }}

  // Clamped live website scroll-pan with hold -> easeInOutCubic -> hold pacing (zero overscroll void)
  const webShot = document.getElementById('website-shot');
  if (webShot && webShot.parentElement) {{
    const vpW = webShot.parentElement.clientWidth || 430;
    const vpH = webShot.parentElement.clientHeight || 360;
    const natW = parseFloat(webShot.getAttribute('data-img-w')) || webShot.naturalWidth || 0;
    const natH = parseFloat(webShot.getAttribute('data-img-h')) || webShot.naturalHeight || 0;
    const renderedH = (natW > 0 && natH > 0) ? (vpW * (natH / natW)) : (webShot.getBoundingClientRect().height || vpH);
    const rawMaxScroll = Math.max(0, renderedH - vpH);
    const maxPanPx = vpH * 1.1; // gentle 0.8x-1.3x mockup viewport travel cap
    const targetPan = Math.min(rawMaxScroll, maxPanPx);
    let ep = 0;
    if (targetPan > 0) {{
      if (prog <= 0.18) {{
        ep = 0;
      }} else if (prog >= 0.82) {{
        ep = 1;
      }} else {{
        const u = (prog - 0.18) / (0.82 - 0.18);
        ep = u < 0.5 ? 4 * u * u * u : 1 - Math.pow(-2 * u + 2, 3) / 2;
      }}
    }}
    const panY = -Math.max(0, Math.min(rawMaxScroll, targetPan * ep));
    const zoom = (targetPan > 0) ? (1.0 + 0.025 * ep) : 1.0;
    webShot.style.transform = `translateY(${{panY.toFixed(1)}}px) scale(${{zoom.toFixed(4)}})`;
  }}

  // SVG vector animations
  const cur = document.getElementById('svg-cursor');
  if (cur) {{
    const cp = easeOut(t / 0.85);
    cur.setAttribute('transform', `translate(${{(275 - 55 * cp).toFixed(1)}}, ${{(215 - 32 * cp).toFixed(1)}}) scale(${{(t > 0.85 && t < 1.1 ? 0.88 : 1.0).toFixed(2)}})`);
  }}
  const pok = document.getElementById('svg-portal-ok');
  if (pok) pok.setAttribute('opacity', easeOut((t - 0.9) / 0.35).toFixed(2));
  [1, 2, 3].forEach((n) => {{
    const tk = document.getElementById(`doc-tick-${{n}}`);
    if (tk) tk.setAttribute('opacity', (0.2 + 0.8 * easeOut((t - (0.3 + n * 0.4)) / 0.3)).toFixed(2));
  }});
  const ring = document.getElementById('svg-ring');
  if (ring) ring.style.strokeDashoffset = (603 * (1 - 0.86 * easeOut(t / 1.1))).toFixed(1);
  const donut = document.getElementById('svg-donut');
  if (donut) {{
    const circ = parseFloat(donut.getAttribute('data-circumference') || '427');
    const pct = parseFloat(donut.getAttribute('data-pct') || '72') / 100.0;
    donut.style.strokeDashoffset = (circ * (1 - pct * easeOut(t / 1.1))).toFixed(1);
  }}
  setAnim(document.getElementById('cmp-left'), t, 0.10, 0.38, -24, 0);
  setAnim(document.getElementById('cmp-right'), t, 0.25, 0.38, 24, 0);
  const cmpVs = document.getElementById('cmp-vs');
  if (cmpVs) cmpVs.style.opacity = easeOut((t - 0.18) / 0.30).toFixed(3);
  document.querySelectorAll('.anim-bar').forEach((bg) => {{
    const idx = parseInt(bg.getAttribute('data-idx') || '0', 10);
    const th = parseFloat(bg.getAttribute('data-target-h') || '60');
    const by = parseFloat(bg.getAttribute('data-base-y') || '206');
    const bp = easeOut((t - (0.18 + idx * 0.22)) / 0.45);
    const ch = th * bp;
    const rect = document.getElementById(`bar-rect-${{idx}}`);
    const vtxt = document.getElementById(`bar-val-${{idx}}`);
    if (rect) {{
      rect.setAttribute('y', (by - ch).toFixed(1));
      rect.setAttribute('height', ch.toFixed(1));
    }}
    if (vtxt) vtxt.setAttribute('opacity', bp.toFixed(2));
  }});
  const tlLine = document.getElementById('tl-progress-line');
  if (tlLine) {{
    const len = parseFloat(tlLine.getAttribute('data-len') || '300');
    tlLine.style.strokeDashoffset = (len * (1 - easeOut(t / Math.min(2.2, SCENE_DUR * 0.75)))).toFixed(1);
  }}
  for (let si = 0; si < 4; si++) {{
    const nc = document.getElementById(`tl-circle-${{si}}`);
    if (nc) {{
      const active = t >= si * 0.45;
      nc.setAttribute('fill', active ? '{accent}' : '#0F172A');
    }}
  }}
  const flow = document.getElementById('svg-flow-line');
  if (flow) flow.style.strokeDashoffset = (-t * 48).toFixed(1);
  const pin = document.getElementById('svg-pin');
  if (pin) pin.setAttribute('transform', `translate(210, ${{(118 + Math.sin(t * 3.0) * 6).toFixed(1)}})`);
  const r1 = document.getElementById('svg-ripple-1');
  if (r1) r1.setAttribute('r', (22 + ((t * 24) % 42)).toFixed(1));
  const cap = document.getElementById('svg-cap');
  if (cap) cap.setAttribute('transform', `translate(210, ${{(96 + Math.sin(t * 2.4) * 5).toFixed(1)}})`);
  const sprout = document.getElementById('svg-sprout');
  if (sprout) sprout.setAttribute('transform', `translate(210, 200) scale(${{(0.72 + 0.28 * easeOut(t / 0.9)).toFixed(3)}})`);
  const coins = document.getElementById('svg-coins');
  if (coins) coins.setAttribute('transform', `translate(115, ${{(178 - 10 * easeOut(t / 0.8) + Math.sin(t * 2.5) * 3).toFixed(1)}})`);

  // Synchronized karaoke caption pill bound strictly to THIS scene's local timestamp t_ms
  const localTMs = t * 1000.0;
  const capEl = document.getElementById('caption-pill');
  if (capEl) {{
    let active = null;
    let lastEnded = null;
    for (const p of PHRASES) {{
      const pStMs = (p.start_ms !== undefined) ? p.start_ms : ((p.start || 0) * 1000.0);
      const pEnMs = (p.end_ms !== undefined) ? p.end_ms : ((p.end || 9999) * 1000.0);
      if (localTMs >= pStMs && localTMs <= pEnMs) {{ active = p; break; }}
      if (localTMs > pEnMs) {{ lastEnded = p; }}
    }}
    if (!active && PHRASES.length) {{
      const firstSt = (PHRASES[0].start_ms !== undefined) ? PHRASES[0].start_ms : ((PHRASES[0].start || 0) * 1000.0);
      active = (localTMs < firstSt) ? PHRASES[0] : (lastEnded || PHRASES[PHRASES.length - 1]);
    }}
    if (active && active.words && active.words.length) {{
      capEl.innerHTML = active.words.map((w) => {{
        const stMs = (w.start_ms !== undefined) ? w.start_ms : ((w.start || 0) * 1000.0);
        const enMs = (w.end_ms !== undefined) ? w.end_ms : ((w.end || 0) * 1000.0);
        const isHit = localTMs >= stMs && localTMs <= enMs;
        const safe = String(w.text || w.word || '').replace(/&/g,'&amp;').replace(/</g,'&lt;');
        return isHit ? `<span class="cap-active">${{safe}}</span>` : safe;
      }}).join(' ');
      capEl.style.display = 'inline-block';
    }} else if (active && active.text) {{
      capEl.textContent = active.text;
      capEl.style.display = 'inline-block';
    }} else if (FALLBACK_CAP) {{
      capEl.textContent = FALLBACK_CAP;
      capEl.style.display = 'inline-block';
    }} else {{
      capEl.style.display = 'none';
    }}
  }}

  const pf = document.getElementById('progress-fill');
  if (pf) {{
    const globalPct = Math.max(0, Math.min(100, ((SCENE_START + t) / TOTAL_DUR) * 100));
    pf.style.width = globalPct.toFixed(2) + '%';
  }}
  const lb = document.getElementById('loop-bridge');
  if (lb && LOOP_BRIDGE) {{
    const rem = SCENE_DUR - t;
    lb.style.opacity = (rem < 0.35 ? Math.min(0.92, (0.35 - rem) / 0.35) : 0).toFixed(3);
  }}
}};
window.__setTime(0);
</script>
</body>
</html>"""


class Playwright2DSession:
    """Reusable headless Chromium session for rendering 30fps HTML5+SVG 2D scenes."""

    def __init__(self, width: int, height: int) -> None:
        self.width = int(width)
        self.height = int(height)
        self._pw = None
        self._browser = None
        self._page = None

    def __enter__(self) -> "Playwright2DSession":
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )
        self._page = None
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        finally:
            if self._pw is not None:
                self._pw.stop()

    def render_scene_mp4(
        self,
        html_content: str,
        duration: float,
        out_mp4: str,
        fps: int = 15,
        out_fps: int = 30,
    ) -> str:
        """Open a fresh Playwright page per scene, drive window.__setTime(t) at 15fps, and pipe to 30fps MP4."""
        assert self._browser is not None
        page = self._browser.new_page(viewport={"width": self.width, "height": self.height})
        try:
            page.set_content(html_content, wait_until="load")
            page.evaluate("document.fonts ? document.fonts.ready : Promise.resolve()")

            dur = max(1.5, float(duration))
            cap_fps = max(10, int(fps))
            target_fps = max(cap_fps, int(out_fps))
            total_frames = max(int(round(1.5 * cap_fps)), int(round(dur * cap_fps)))
            err_log = f"{out_mp4}.ffmpeg.log"
            os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
            err_fh = open(err_log, "wb")
            proc = subprocess.Popen(
                [
                    "ffmpeg", "-y",
                    "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(cap_fps), "-i", "-",
                    "-vf", f"fps={target_fps}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", out_mp4,
                ],
                stdin=subprocess.PIPE,
                stderr=err_fh,
            )
            assert proc.stdin is not None
            try:
                for f_idx in range(total_frames):
                    t_sec = f_idx / float(cap_fps)
                    page.evaluate(f"window.__setTime({t_sec:.4f})")
                    jpg_bytes = page.screenshot(type="jpeg", quality=90)
                    proc.stdin.write(jpg_bytes)
                proc.stdin.flush()
                proc.stdin.close()
            except BrokenPipeError:
                pass
            finally:
                rc = proc.wait()
                err_fh.close()

            if rc != 0 or not os.path.isfile(out_mp4) or os.path.getsize(out_mp4) <= 0:
                tail = ""
                if os.path.isfile(err_log):
                    with open(err_log, "r", encoding="utf-8", errors="ignore") as lf:
                        tail = lf.read()[-500:]
                raise RuntimeError(f"Playwright 2D FFmpeg pipe failed (rc={rc}): {tail}")
            return out_mp4
        finally:
            try:
                page.close()
            except Exception:
                pass

    def render_longform_keyframes_mp4(
        self,
        html_content: str,
        duration: float,
        keyframe_times: list[float],
        out_mp4: str,
        fps: int = 30,
    ) -> str:
        """Fast long-form 16:9 renderer: capture 3-5 progressive keyframe PNGs and animate via FFmpeg."""
        assert self._browser is not None
        dur = max(1.5, float(duration))
        times = sorted({round(max(0.0, min(dur - 0.05, float(t))), 3) for t in (keyframe_times or [0.05])})
        if not times:
            times = [0.05]
        times = times[:5]

        kf_dir = os.path.dirname(os.path.abspath(out_mp4))
        os.makedirs(kf_dir, exist_ok=True)
        stem = Path(out_mp4).stem
        png_paths: list[str] = []

        page = self._browser.new_page(viewport={"width": self.width, "height": self.height})
        try:
            page.set_content(html_content, wait_until="load")
            page.evaluate("document.fonts ? document.fonts.ready : Promise.resolve()")
            for ki, kt in enumerate(times):
                page.evaluate(f"window.__setTime({kt:.4f})")
                png_p = os.path.join(kf_dir, f"{stem}_kf_{ki:02d}.png")
                page.screenshot(path=png_p, type="png")
                png_paths.append(png_p)
        finally:
            try:
                page.close()
            except Exception:
                pass

        n_kf = len(png_paths)
        seg_durs: list[float] = []
        for ki in range(n_kf):
            if ki < n_kf - 1:
                sd = max(0.8, times[ki + 1] - times[ki])
            else:
                sd = max(0.8, dur - sum(seg_durs))
            seg_durs.append(sd)
        # Scale segment durations so total equals exact scene dur (accounting for 0.25s xfade overlaps)
        fade_s = 0.25 if n_kf > 1 else 0.0
        target_sum = dur + max(0, n_kf - 1) * fade_s
        scale_f = target_sum / max(0.1, sum(seg_durs))
        seg_durs = [max(0.6, round(sd * scale_f, 3)) for sd in seg_durs]

        cmd = ["ffmpeg", "-y"]
        for p, sd in zip(png_paths, seg_durs):
            cmd.extend(["-loop", "1", "-t", f"{sd:.3f}", "-i", p])

        filters: list[str] = []
        for ki in range(n_kf):
            filters.append(f"[{ki}:v]fps={fps},format=yuv420p[v{ki}]")
        if n_kf == 1:
            out_lbl = "v0"
        else:
            prev = "v0"
            offset = max(0.2, seg_durs[0] - fade_s)
            for ki in range(1, n_kf):
                lbl = "vout" if ki == n_kf - 1 else f"vx{ki}"
                filters.append(f"[{prev}][v{ki}]xfade=transition=fade:duration={fade_s:.2f}:offset={offset:.3f}[{lbl}]")
                prev = lbl
                if ki < n_kf - 1:
                    offset += max(0.2, seg_durs[ki] - fade_s)
            out_lbl = prev

        cmd.extend([
            "-filter_complex", ";".join(filters),
            "-map", f"[{out_lbl}]",
            "-t", f"{dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", out_mp4,
        ])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not os.path.isfile(out_mp4) or os.path.getsize(out_mp4) <= 0:
            raise RuntimeError(f"Long-form keyframe FFmpeg failed: {(proc.stderr or '')[-500:]}")
        return out_mp4
