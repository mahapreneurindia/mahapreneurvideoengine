"""Skia-native animated vector diagram stage for course_engine (100% industry-agnostic).

Draws 7 deterministic, Brand-Kit-tinted vector diagrams driven by continuous beat progress
(0.0 -> 1.0) with zero Playwright/Chromium dependency, zero random(), and Devanagari-safe text.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Callable

import skia

DIAGRAM_MOTIFS: tuple[str, ...] = (
    "radial_gauge",
    "step_pathway",
    "comparison_split",
    "cycle_loop",
    "bar_analytics",
    "timeline_clock",
    "checklist_board",
)

_TIME_KW_RE = re.compile(r"\b(mins?|minutes?|hrs?|hours?|days?|weeks?|months?|years?|secs?|seconds?|phase|schedule|timeline|deadline)\b", re.IGNORECASE)
_COMPARE_KW_RE = re.compile(r"\b(vs|versus|before|after|compare|mistake|avoid|wrong|right|better|difference)\b", re.IGNORECASE)
_CYCLE_KW_RE = re.compile(r"\b(cycle|loop|repeat|retain|feedback|monitor|continuous|renew|workflow|ongoing)\b", re.IGNORECASE)
_STEP_KW_RE = re.compile(r"\b(step|process|flow|stage|first|next|then|finally|roadmap|method|procedure)\b", re.IGNORECASE)
_BAR_KW_RE = re.compile(r"\b(growth|metric|score|rate|volume|compare|trend|level|result|performance|share|ratio)\b", re.IGNORECASE)
_CHECK_KW_RE = re.compile(r"\b(check|checklist|list|verify|ensure|require|document|rule|standard|item)\b", re.IGNORECASE)
_NUMERIC_TOKEN_RE = re.compile(r"([₹$€£]?\s*\d+(?:\.\d+)?\s*(?:%|°C|°F|x|X|mins?|hr|hrs|days?|sec|kg|g|mg|L|K|M|B)?)")


def parse_hex_rgb(val: str | None, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    """Parse #RRGGBB into (r, g, b), returning fallback on invalid input."""
    s = str(val or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))
    return fallback


def is_numeric_kpi(text: str) -> bool:
    """Return True only when text contains an actual numeric digit (blocks bare acronyms like TQM/ROI)."""
    return bool(re.search(r"\d", str(text or "")))


def extract_first_kpi(heading: str, bullets: list[str]) -> tuple[str, float, str, bool]:
    """Extract (display_value, numeric_value, unit_context, is_percent) from heading/bullets."""
    combined = " ".join([str(heading or "")] + [str(b or "") for b in bullets])
    m = _NUMERIC_TOKEN_RE.search(combined)
    if not m:
        return ("", 0.0, "", False)
    raw = " ".join(m.group(1).split())
    nm = re.search(r"(\d+(?:\.\d+)?)", raw)
    num = float(nm.group(1)) if nm else 0.0
    is_pct = "%" in raw
    unit = str(heading or "").strip()
    if not unit and bullets:
        unit = str(bullets[0] or "").strip()
    return (raw, num, unit, is_pct)


def short_word_label(text: str, max_len: int = 12) -> str:
    """Truncate cleanly at a word boundary without mid-word chopping."""
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    if not cleaned:
        return ""
    words = cleaned.split(" ")
    acc = ""
    for w in words:
        cand = f"{acc} {w}".strip() if acc else w
        if len(cand) <= max_len:
            acc = cand
        elif not acc:
            return w[: max_len - 1] + "…"
        else:
            break
    return acc or words[0][:max_len]


def _seed_hash(visual_seed: int, key: str) -> int:
    digest = hashlib.sha256(f"{int(visual_seed)}:{key}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


def select_diagram_motif(
    heading: str,
    bullets: list[str] | None = None,
    visual_seed: int = 0,
    prev_motif: str | None = None,
) -> str:
    """Deterministically select a universal cross-industry diagram motif without repeating prev_motif."""
    blist = [str(b or "").strip() for b in (bullets or []) if str(b or "").strip()]
    blob = " ".join([str(heading or "")] + blist)
    has_num = is_numeric_kpi(blob)

    candidates: list[str] = []
    if has_num and _TIME_KW_RE.search(blob):
        candidates.append("timeline_clock")
    if has_num:
        candidates.append("radial_gauge")
    if _COMPARE_KW_RE.search(blob):
        candidates.append("comparison_split")
    if _CYCLE_KW_RE.search(blob):
        candidates.append("cycle_loop")
    if _TIME_KW_RE.search(blob):
        candidates.append("timeline_clock")
    if _STEP_KW_RE.search(blob):
        candidates.append("step_pathway")
    if _BAR_KW_RE.search(blob):
        candidates.append("bar_analytics")
    if _CHECK_KW_RE.search(blob):
        candidates.append("checklist_board")

    # Fill remainder in deterministic seeded order (excluding radial_gauge if non-numeric)
    base_pool = [m for m in DIAGRAM_MOTIFS if m != "radial_gauge" or has_num]
    order_idx = _seed_hash(visual_seed, heading)
    rotated = [base_pool[(order_idx + i) % len(base_pool)] for i in range(len(base_pool))]
    for m in rotated:
        if m not in candidates:
            candidates.append(m)

    for m in candidates:
        if m != prev_motif:
            return m
    return candidates[0] if candidates else "step_pathway"


def _ease_out_cubic(x: float) -> float:
    xc = max(0.0, min(1.0, x))
    return 1.0 - (1.0 - xc) ** 3


def draw_diagram_stage(
    canvas: skia.Canvas,
    rect: skia.Rect,
    motif: str,
    heading: str,
    bullets: list[str],
    progress_t: float,
    *,
    primary_rgb: tuple[int, int, int] = (15, 118, 110),
    accent_rgb: tuple[int, int, int] = (245, 158, 11),
    measure_text: Callable[[str, float], float],
    draw_text: Callable[[skia.Canvas, str, float, float, float, skia.Paint], None],
    fit_lines: Callable[[str, float, float, float, int], tuple[float, list[str]]],
) -> None:
    """Render an animated Skia vector diagram inside `rect` driven continuously by `progress_t` (0..1)."""
    t = max(0.0, min(1.0, float(progress_t)))
    intro_eased = _ease_out_cubic(min(1.0, t / 0.35))
    breathe = math.sin(t * math.pi * 2.0)

    rrect = skia.RRect.MakeRectXY(rect, 24, 24)
    # Subtle gradient panel tinted by tenant primary color
    bg_shader = skia.GradientShader.MakeLinear(
        points=[(rect.left(), rect.top()), (rect.right(), rect.bottom())],
        colors=[
            skia.ColorSetRGB(max(8, primary_rgb[0] // 5), max(14, primary_rgb[1] // 5), max(28, primary_rgb[2] // 4)),
            skia.ColorSetRGB(12, 19, 34),
        ],
    )
    canvas.drawRRect(rrect, skia.Paint(Shader=bg_shader, AntiAlias=True))

    canvas.save()
    canvas.clipRRect(rrect, doAntiAlias=True)

    # Subtle ambient moving grid lines so even calm beats stay visually alive
    grid_shift = (t * 28.0) % 44.0
    gp = skia.Paint(Color=skia.ColorSetARGB(28, 255, 255, 255), StrokeWidth=1.0, AntiAlias=True)
    gx = rect.left() + grid_shift
    while gx < rect.right():
        canvas.drawLine(gx, rect.top(), gx, rect.bottom(), gp)
        gx += 44.0
    gy = rect.top() + (grid_shift * 0.6)
    while gy < rect.bottom():
        canvas.drawLine(rect.left(), gy, rect.right(), gy, gp)
        gy += 44.0

    cx = rect.left() + rect.width() * 0.5
    cy = rect.top() + rect.height() * 0.48
    p_col = skia.ColorSetRGB(*primary_rgb)
    a_col = skia.ColorSetRGB(*accent_rgb)
    white_col = skia.ColorSetRGB(248, 250, 252)
    muted_col = skia.ColorSetRGB(148, 163, 184)
    track_col = skia.ColorSetARGB(72, 255, 255, 255)

    # Gentle floating badge pill top-left showing clean motif indicator
    active_idx = min(max(0, len(bullets) - 1), int(t * max(1, len(bullets))))
    if motif == "radial_gauge":
        _draw_radial_gauge(canvas, rect, cx, cy - 18.0, heading, bullets, t, intro_eased, breathe, p_col, a_col, white_col, muted_col, track_col, measure_text, draw_text, fit_lines)
    elif motif == "step_pathway":
        _draw_step_pathway(canvas, rect, cx, cy, bullets, t, breathe, p_col, a_col, white_col, track_col, measure_text, draw_text, fit_lines)
    elif motif == "comparison_split":
        _draw_comparison_split(canvas, rect, cx, cy, bullets, t, breathe, p_col, a_col, white_col, muted_col, measure_text, draw_text, fit_lines)
    elif motif == "cycle_loop":
        _draw_cycle_loop(canvas, cx, cy, bullets, t, breathe, p_col, a_col, white_col, track_col, measure_text, draw_text, fit_lines)
    elif motif == "bar_analytics":
        _draw_bar_analytics(canvas, rect, bullets, t, active_idx, p_col, a_col, white_col, muted_col, track_col, measure_text, draw_text)
    elif motif == "timeline_clock":
        _draw_timeline_clock(canvas, rect, cx, cy - 10.0, heading, bullets, t, p_col, a_col, white_col, muted_col, track_col, measure_text, draw_text, fit_lines)
    else:
        _draw_checklist_board(canvas, rect, bullets, t, active_idx, p_col, a_col, white_col, muted_col, measure_text, draw_text, fit_lines)

    # Subtle bottom beat progress strip inside diagram panel
    prog_w = rect.width() * t
    canvas.drawRect(
        skia.Rect.MakeXYWH(rect.left(), rect.bottom() - 8.0, rect.width(), 8.0),
        skia.Paint(Color=skia.ColorSetARGB(45, 255, 255, 255), AntiAlias=True),
    )
    canvas.drawRect(
        skia.Rect.MakeXYWH(rect.left(), rect.bottom() - 8.0, prog_w, 8.0),
        skia.Paint(Color=a_col, AntiAlias=True),
    )

    canvas.restore()
    canvas.drawRRect(
        rrect,
        skia.Paint(Color=skia.ColorSetARGB(120, *accent_rgb), Style=skia.Paint.kStroke_Style, StrokeWidth=2.5, AntiAlias=True),
    )


def _draw_radial_gauge(canvas, rect, cx, cy, heading, bullets, t, eased, breathe, p_col, a_col, white_col, muted_col, track_col, measure_text, draw_text, fit_lines) -> None:
    raw, num, unit, is_pct = extract_first_kpi(heading, bullets)
    if not raw:
        raw, num, unit, is_pct = "100%", 100.0, heading, True
    r = min(rect.width(), rect.height()) * 0.25
    # Outer rotating dashed orbit
    canvas.save()
    canvas.translate(cx, cy)
    canvas.rotate(t * 220.0)
    orbit_paint = skia.Paint(Color=a_col, Style=skia.Paint.kStroke_Style, StrokeWidth=3.0, AntiAlias=True)
    orbit_paint.setPathEffect(skia.DashPathEffect.Make([14.0, 12.0], 0.0))
    canvas.drawCircle(0.0, 0.0, r + 24.0, orbit_paint)
    canvas.restore()

    # Main track & animated progress sweep
    canvas.drawCircle(cx, cy, r, skia.Paint(Color=track_col, Style=skia.Paint.kStroke_Style, StrokeWidth=20.0, AntiAlias=True))
    frac = max(0.12, min(1.0, num / 100.0)) if is_pct else (0.72 + 0.06 * breathe)
    sweep_prog = _ease_out_cubic(min(1.0, t / 0.85))
    canvas.drawArc(
        skia.Rect.MakeLTRB(cx - r, cy - r, cx + r, cy + r),
        -90.0,
        360.0 * frac * sweep_prog,
        False,
        skia.Paint(Color=a_col, Style=skia.Paint.kStroke_Style, StrokeWidth=20.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True),
    )
    # Count-up value inside ring
    if num > 0 and is_pct:
        disp = f"{int(round(num * sweep_prog))}%"
    elif num > 0:
        cur = num * sweep_prog
        disp = f"{cur:.1f}" if "." in raw else f"{int(round(cur))}"
        if any(s in raw for s in ("₹", "$", "€", "£")):
            disp = raw[0] + disp
    else:
        disp = raw
    vsize, vlines = fit_lines(disp, 56.0, 30.0, r * 1.55, 1)
    if vlines:
        vw = measure_text(vlines[0], vsize)
        draw_text(canvas, vlines[0], cx - vw * 0.5, cy + vsize * 0.34, vsize, skia.Paint(Color=white_col, AntiAlias=True))

    # Wrapped unit/context label cleanly underneath ring
    sub = short_word_label(unit, 32)
    if sub:
        ssize, slines = fit_lines(sub, 26.0, 18.0, rect.width() - 80.0, 2)
        for li, ln in enumerate(slines):
            sw = measure_text(ln, ssize)
            draw_text(canvas, ln, cx - sw * 0.5, cy + r + 76.0 + li * (ssize + 8.0), ssize, skia.Paint(Color=muted_col, AntiAlias=True))


def _draw_step_pathway(canvas, rect, cx, cy, bullets, t, breathe, p_col, a_col, white_col, track_col, measure_text, draw_text, fit_lines) -> None:
    labels = [short_word_label(b, 14) for b in bullets[:4]] or ["Input", "Process", "Output"]
    n = max(2, len(labels))
    pad_y = 92.0
    top_y = rect.top() + pad_y
    bot_y = rect.bottom() - pad_y
    step_y = (bot_y - top_y) / max(1, n - 1)
    line_x = rect.left() + 110.0

    # Background track + animated vertical progress line
    canvas.drawLine(line_x, top_y, line_x, bot_y, skia.Paint(Color=track_col, StrokeWidth=8.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True))
    drawn_y = top_y + (bot_y - top_y) * min(1.0, t / 0.90)
    canvas.drawLine(line_x, top_y, line_x, drawn_y, skia.Paint(Color=a_col, StrokeWidth=8.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True))
    # Travelling glow pulse dot
    canvas.drawCircle(line_x, drawn_y, 12.0 + 3.0 * breathe, skia.Paint(Color=a_col, AntiAlias=True))

    active_i = min(n - 1, int(t * n))
    for i, lbl in enumerate(labels):
        ny = top_y + i * step_y
        reached = t >= (i / max(1, n)) * 0.9
        is_act = i == active_i
        rad = 30.0 if is_act else 24.0
        fill = a_col if is_act else (p_col if reached else skia.ColorSetRGB(30, 41, 59))
        canvas.drawCircle(line_x, ny, rad, skia.Paint(Color=fill, AntiAlias=True))
        canvas.drawCircle(line_x, ny, rad, skia.Paint(Color=white_col, Style=skia.Paint.kStroke_Style, StrokeWidth=3.0, AntiAlias=True))
        ntxt = str(i + 1)
        nw = measure_text(ntxt, 24.0)
        nc = skia.ColorSetRGB(15, 23, 42) if is_act else white_col
        draw_text(canvas, ntxt, line_x - nw * 0.5, ny + 8.0, 24.0, skia.Paint(Color=nc, AntiAlias=True))

        pill_x = line_x + 56.0
        pill_w = rect.right() - 48.0 - pill_x
        p_rect = skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(pill_x, ny - 30.0, pill_w, 60.0), 14, 14)
        p_bg = skia.ColorSetARGB(220 if is_act else 95, *(accent_rgb_from(a_col) if is_act else (255, 255, 255)))
        canvas.drawRRect(p_rect, skia.Paint(Color=p_bg, AntiAlias=True))
        fs, lines = fit_lines(lbl, 24.0, 18.0, pill_w - 30.0, 1)
        if lines:
            tc = skia.ColorSetRGB(15, 23, 42) if is_act else white_col
            draw_text(canvas, lines[0], pill_x + 18.0, ny + fs * 0.34, fs, skia.Paint(Color=tc, AntiAlias=True))


def accent_rgb_from(c: int) -> tuple[int, int, int]:
    return (skia.ColorGetR(c), skia.ColorGetG(c), skia.ColorGetB(c))


def _draw_comparison_split(canvas, rect, cx, cy, bullets, t, breathe, p_col, a_col, white_col, muted_col, measure_text, draw_text, fit_lines) -> None:
    l_lbl = short_word_label(bullets[0] if bullets else "Before", 18)
    r_lbl = short_word_label(bullets[1] if len(bullets) > 1 else "After", 18)
    gap = 28.0
    card_w = (rect.width() - 96.0 - gap) * 0.5
    card_h = rect.height() * 0.58
    top_y = cy - card_h * 0.5
    focus_right = t >= 0.45

    for idx, (bx, lbl, is_pos, active) in enumerate([
        (rect.left() + 48.0, l_lbl, False, not focus_right),
        (rect.left() + 48.0 + card_w + gap, r_lbl, True, focus_right),
    ]):
        lift = -8.0 if active else 4.0
        c_rect = skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bx, top_y + lift, card_w, card_h), 20, 20)
        bg = p_col if (is_pos and active) else skia.ColorSetARGB(180 if active else 90, 30, 41, 59)
        canvas.drawRRect(c_rect, skia.Paint(Color=bg, AntiAlias=True))
        canvas.drawRRect(c_rect, skia.Paint(Color=(a_col if active else muted_col), Style=skia.Paint.kStroke_Style, StrokeWidth=3.0 if active else 1.5, AntiAlias=True))
        ic_cx, ic_cy, ic_r = bx + card_w * 0.5, top_y + lift + card_h * 0.36, 30.0 + (2.0 * breathe if active else 0.0)
        ic_col = skia.ColorSetRGB(34, 197, 94) if is_pos else skia.ColorSetRGB(239, 68, 68)
        canvas.drawCircle(ic_cx, ic_cy, ic_r, skia.Paint(Color=ic_col, AntiAlias=True))
        p = skia.Path()
        if is_pos:
            p.moveTo(ic_cx - 12.0, ic_cy + 1.0)
            p.lineTo(ic_cx - 3.0, ic_cy + 11.0)
            p.lineTo(ic_cx + 14.0, ic_cy - 10.0)
        else:
            p.moveTo(ic_cx - 11.0, ic_cy - 11.0)
            p.lineTo(ic_cx + 11.0, ic_cy + 11.0)
            p.moveTo(ic_cx + 11.0, ic_cy - 11.0)
            p.lineTo(ic_cx - 11.0, ic_cy + 11.0)
        canvas.drawPath(p, skia.Paint(Color=white_col, Style=skia.Paint.kStroke_Style, StrokeWidth=5.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True))
        fs, lines = fit_lines(lbl, 26.0, 18.0, card_w - 32.0, 2)
        for li, ln in enumerate(lines):
            lw = measure_text(ln, fs)
            draw_text(canvas, ln, bx + (card_w - lw) * 0.5, top_y + lift + card_h * 0.68 + li * (fs + 8.0), fs, skia.Paint(Color=white_col, AntiAlias=True))


def _draw_cycle_loop(canvas, cx, cy, bullets, t, breathe, p_col, a_col, white_col, track_col, measure_text, draw_text, fit_lines) -> None:
    r = 128.0
    canvas.drawCircle(cx, cy, r, skia.Paint(Color=track_col, Style=skia.Paint.kStroke_Style, StrokeWidth=10.0, AntiAlias=True))
    # Rotating highlight arc
    canvas.drawArc(
        skia.Rect.MakeLTRB(cx - r, cy - r, cx + r, cy + r),
        -90.0 + t * 360.0,
        110.0,
        False,
        skia.Paint(Color=a_col, Style=skia.Paint.kStroke_Style, StrokeWidth=12.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True),
    )
    n = 3
    active_i = int(t * n) % n
    for i in range(n):
        ang = math.radians(-90.0 + i * (360.0 / n) + t * 180.0)
        nx = cx + r * math.cos(ang)
        ny = cy + r * math.sin(ang)
        nr = 28.0 if i == active_i else 21.0
        canvas.drawCircle(nx, ny, nr, skia.Paint(Color=(a_col if i == active_i else p_col), AntiAlias=True))
        canvas.drawCircle(nx, ny, nr, skia.Paint(Color=white_col, Style=skia.Paint.kStroke_Style, StrokeWidth=3.5, AntiAlias=True))
        ntxt = str(i + 1)
        nw = measure_text(ntxt, 22.0)
        draw_text(canvas, ntxt, nx - nw * 0.5, ny + 8.0, 22.0, skia.Paint(Color=(skia.ColorSetRGB(15, 23, 42) if i == active_i else white_col), AntiAlias=True))

    lbl = short_word_label(bullets[active_i] if active_i < len(bullets) else "Cycle", 12)
    fs, lines = fit_lines(lbl, 26.0, 18.0, r * 1.45, 2)
    for li, ln in enumerate(lines):
        lw = measure_text(ln, fs)
        draw_text(canvas, ln, cx - lw * 0.5, cy + (li - (len(lines) - 1) * 0.5) * (fs + 6.0) + 8.0, fs, skia.Paint(Color=white_col, AntiAlias=True))


def _draw_bar_analytics(canvas, rect, bullets, t, active_idx, p_col, a_col, white_col, muted_col, track_col, measure_text, draw_text) -> None:
    count = 4
    base_y = rect.bottom() - 108.0
    max_h = rect.height() - 210.0
    left_x = rect.left() + 72.0
    usable_w = rect.width() - 144.0
    gap = 28.0
    bw = (usable_w - gap * (count - 1)) / count
    targets = [0.46, 0.68, 0.84, 0.96]

    canvas.drawLine(left_x - 16.0, base_y, left_x + usable_w + 16.0, base_y, skia.Paint(Color=track_col, StrokeWidth=3.0, AntiAlias=True))
    pts: list[tuple[float, float]] = []
    for i in range(count):
        local = _ease_out_cubic(max(0.0, min(1.0, (t - i * 0.14) / 0.45)))
        bh = max(14.0, max_h * targets[i] * local)
        bx = left_x + i * (bw + gap)
        by = base_y - bh
        is_act = i == min(count - 1, int(t * count))
        canvas.drawRRect(
            skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bx, by, bw, bh), 12, 12),
            skia.Paint(Color=(a_col if is_act else p_col), AntiAlias=True),
        )
        pts.append((bx + bw * 0.5, by - 14.0))
        lbl = short_word_label(bullets[i] if i < len(bullets) else f"P{i + 1}", 8)
        lw = measure_text(lbl, 19.0)
        draw_text(canvas, lbl, bx + (bw - lw) * 0.5, base_y + 34.0, 19.0, skia.Paint(Color=(white_col if is_act else muted_col), AntiAlias=True))

    # Sweeping trend line across top of bars
    if len(pts) > 1:
        tp = skia.Path()
        tp.moveTo(*pts[0])
        for px, py in pts[1:]:
            tp.lineTo(px, py)
        canvas.drawPath(tp, skia.Paint(Color=white_col, Style=skia.Paint.kStroke_Style, StrokeWidth=4.0, StrokeCap=skia.Paint.kRound_Cap, StrokeJoin=skia.Paint.kRound_Join, AntiAlias=True))
        cur_p = pts[min(len(pts) - 1, int(t * len(pts)))]
        canvas.drawCircle(cur_p[0], cur_p[1], 8.0, skia.Paint(Color=a_col, AntiAlias=True))


def _draw_timeline_clock(canvas, rect, cx, cy, heading, bullets, t, p_col, a_col, white_col, muted_col, track_col, measure_text, draw_text, fit_lines) -> None:
    r = min(rect.width(), rect.height()) * 0.24
    canvas.drawCircle(cx, cy, r, skia.Paint(Color=track_col, Style=skia.Paint.kStroke_Style, StrokeWidth=14.0, AntiAlias=True))
    canvas.drawArc(
        skia.Rect.MakeLTRB(cx - r, cy - r, cx + r, cy + r),
        -90.0,
        360.0 * t,
        False,
        skia.Paint(Color=a_col, Style=skia.Paint.kStroke_Style, StrokeWidth=14.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True),
    )
    # 12 dial ticks
    for k in range(12):
        ang = math.radians(k * 30.0 - 90.0)
        x1, y1 = cx + (r - 22.0) * math.cos(ang), cy + (r - 22.0) * math.sin(ang)
        x2, y2 = cx + (r - 12.0) * math.cos(ang), cy + (r - 12.0) * math.sin(ang)
        canvas.drawLine(x1, y1, x2, y2, skia.Paint(Color=muted_col, StrokeWidth=2.5, AntiAlias=True))
    # Sweeping hand
    hand_ang = math.radians(-90.0 + t * 340.0)
    canvas.drawLine(cx, cy, cx + (r - 34.0) * math.cos(hand_ang), cy + (r - 34.0) * math.sin(hand_ang), skia.Paint(Color=white_col, StrokeWidth=6.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True))
    canvas.drawCircle(cx, cy, 10.0, skia.Paint(Color=a_col, AntiAlias=True))

    lbl = short_word_label(heading or (bullets[0] if bullets else "Timeline"), 24)
    fs, lines = fit_lines(lbl, 26.0, 18.0, rect.width() - 80.0, 2)
    for li, ln in enumerate(lines):
        lw = measure_text(ln, fs)
        draw_text(canvas, ln, cx - lw * 0.5, cy + r + 76.0 + li * (fs + 8.0), fs, skia.Paint(Color=white_col, AntiAlias=True))


def _draw_checklist_board(canvas, rect, bullets, t, active_idx, p_col, a_col, white_col, muted_col, measure_text, draw_text, fit_lines) -> None:
    items = [short_word_label(b, 20) for b in bullets[:4]] or ["Key Point 1", "Key Point 2", "Key Point 3"]
    bx = rect.left() + 56.0
    by = rect.top() + 72.0
    bw = rect.width() - 112.0
    bh = rect.height() - 144.0
    canvas.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bx, by, bw, bh), 20, 20), skia.Paint(Color=skia.ColorSetARGB(150, 15, 23, 42), AntiAlias=True))
    canvas.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bx + bw * 0.34, by - 14.0, bw * 0.32, 28.0), 14, 14), skia.Paint(Color=a_col, AntiAlias=True))
    n = len(items)
    row_h = (bh - 56.0) / max(1, n)
    for i, lbl in enumerate(items):
        ry = by + 34.0 + i * row_h + row_h * 0.5
        is_act = i == active_idx
        checked = t >= (i / max(1, n)) * 0.78
        if is_act:
            canvas.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bx + 18.0, ry - 30.0, bw - 36.0, 60.0), 12, 12), skia.Paint(Color=skia.ColorSetARGB(65, *accent_rgb_from(a_col)), AntiAlias=True))
        canvas.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bx + 36.0, ry - 16.0, 32.0, 32.0), 8, 8), skia.Paint(Color=(a_col if checked else skia.ColorSetRGB(51, 65, 85)), AntiAlias=True))
        if checked:
            p = skia.Path()
            p.moveTo(bx + 44.0, ry)
            p.lineTo(bx + 50.0, ry + 7.0)
            p.lineTo(bx + 61.0, ry - 7.0)
            canvas.drawPath(p, skia.Paint(Color=skia.ColorSetRGB(15, 23, 42), Style=skia.Paint.kStroke_Style, StrokeWidth=4.0, StrokeCap=skia.Paint.kRound_Cap, AntiAlias=True))
        fs, lines = fit_lines(lbl, 24.0, 18.0, bw - 116.0, 1)
        if lines:
            draw_text(canvas, lines[0], bx + 86.0, ry + fs * 0.34, fs, skia.Paint(Color=(white_col if is_act or checked else muted_col), AntiAlias=True))
