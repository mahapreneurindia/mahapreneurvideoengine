"""Full-body articulated 2D SVG Character Rig with 9 profession archetypes, cast routing, and 30fps kinematics."""

from __future__ import annotations

import html
import math
from typing import Any

VALID_OUTFIT_STYLES = (
    "farmer",
    "engineer",
    "banker_advisor",
    "doctor_health",
    "teacher_educator",
    "chef_food",
    "retailer_merchant",
    "indian_kurta",
    "smart_casual",
)
_OUTFIT_ALIASES = {
    "business_blazer": "banker_advisor",
    "chef_apron": "chef_food",
    "advisor": "banker_advisor",
    "doctor": "doctor_health",
    "teacher": "teacher_educator",
    "retailer": "retailer_merchant",
    "chef": "chef_food",
}
VALID_HAIR_STYLES = ("short_parted", "bun", "shoulder_wave", "cropped")
VALID_BEARDS = ("none", "stubble", "full_neat")
VALID_POSES = ("explaining", "pointing_chart", "asking_question", "celebrating_stat")
VALID_MOUTH_SHAPES = ("rest", "open_mid", "open_wide", "smile")
VALID_FRAMINGS = ("presenter_spotlight", "split_with_chart", "corner_pip", "chart_cutaway")

DEFAULT_HOST_DNA: dict[str, Any] = {
    "name": "",
    "role_label": "",
    "gender": "male",
    "outfit_style": "banker_advisor",
    "skin_tone": "#D89B74",
    "hair_style": "short_parted",
    "hair_color": "#1E1B18",
    "beard": "stubble",
    "glasses": False,
}

DEFAULT_EXPERT_DNA: dict[str, Any] = {
    "name": "",
    "role_label": "",
    "gender": "female",
    "outfit_style": "indian_kurta",
    "skin_tone": "#DFAB86",
    "hair_style": "shoulder_wave",
    "hair_color": "#1E1B18",
    "beard": "none",
    "glasses": True,
}


def resolve_character_dna(
    characters_cfg: dict[str, Any] | None,
    speaker_role: str = "host",
    character_id: str = "",
) -> dict[str, Any]:
    """Resolve character DNA from characters.cast (dict/list) or host/expert defaults."""
    role = "expert" if str(speaker_role or "").strip().lower() == "expert" else "host"
    base = dict(DEFAULT_EXPERT_DNA if role == "expert" else DEFAULT_HOST_DNA)
    cid = str(character_id or "").strip()

    if isinstance(characters_cfg, dict):
        cast = characters_cfg.get("cast")
        cast_match: dict[str, Any] | None = None
        if cid and isinstance(cast, dict) and isinstance(cast.get(cid), dict):
            cast_match = cast[cid]
        elif cid and isinstance(cast, list):
            for entry in cast:
                if isinstance(entry, dict) and str(entry.get("id") or entry.get("character_id") or "").strip() == cid:
                    cast_match = entry
                    break
        elif not cid and isinstance(cast, dict) and isinstance(cast.get(role), dict):
            cast_match = cast[role]

        role_override = characters_cfg.get(role) if isinstance(characters_cfg.get(role), dict) else None
        for src in (role_override, cast_match):
            if isinstance(src, dict):
                for k, v in src.items():
                    if v is not None and v != "":
                        base[k] = v

    raw_outfit = str(base.get("outfit_style") or base.get("profession") or "banker_advisor").strip().lower()
    base["outfit_style"] = _OUTFIT_ALIASES.get(raw_outfit, raw_outfit if raw_outfit in VALID_OUTFIT_STYLES else "banker_advisor")

    # Infer female presentation from feminine name/honorific cues if gender wasn't explicitly set
    name_low = str(base.get("name") or "").strip().lower()
    explicit_gender = ""
    if isinstance(characters_cfg, dict):
        for k_g in ("gender",):
            if (characters_cfg.get(role) or {}).get(k_g):
                explicit_gender = str(characters_cfg[role][k_g]).strip().lower()
    if not explicit_gender and any(tok in name_low for tok in ("kavita", "ms.", "mrs.", "madam", "miss", "priya", "anita", "neha", "aarohi", "swara", "ritu", "sita")):
        base["gender"] = "female"
    if str(base.get("gender") or "").strip().lower() == "female":
        base["beard"] = "none"
        if str(base.get("hair_style") or "") in ("", "short_parted"):
            base["hair_style"] = "shoulder_wave"
    return base


def _legs_groups(outfit_style: str, primary: str, left_deg: float, right_deg: float) -> tuple[str, str]:
    """Render articulated left_leg and right_leg pivot groups (hips at y=280, feet at y=496)."""
    if outfit_style in ("farmer", "indian_kurta"):
        pant_fill = "#E2E8F0"
        shoe_fill = "#78350F"
    elif outfit_style == "engineer":
        pant_fill = "#334155"
        shoe_fill = "#1E293B"
    elif outfit_style == "chef_food":
        pant_fill = "#1F2937"
        shoe_fill = "#0F172A"
    elif outfit_style == "doctor_health":
        pant_fill = "#0F766E"
        shoe_fill = "#F8FAFC"
    else:
        pant_fill = "#1E293B"
        shoe_fill = "#0F172A"

    left_leg = (
        f'<g id="left_leg" transform="rotate({left_deg:.2f} 112 282)">'
        f'<rect x="94" y="280" width="32" height="196" rx="14" fill="{pant_fill}" stroke="#FFFFFF1A" stroke-width="1.5"/>'
        f'<ellipse cx="106" cy="484" rx="22" ry="12" fill="{shoe_fill}"/>'
        f"</g>"
    )
    right_leg = (
        f'<g id="right_leg" transform="rotate({right_deg:.2f} 148 282)">'
        f'<rect x="134" y="280" width="32" height="196" rx="14" fill="{pant_fill}" stroke="#FFFFFF1A" stroke-width="1.5"/>'
        f'<ellipse cx="154" cy="484" rx="22" ry="12" fill="{shoe_fill}"/>'
        f"</g>"
    )
    return left_leg, right_leg


def _torso_group(outfit_style: str, primary: str, accent: str, skin: str) -> str:
    """Render profession-matched torso_outfit (shoulders y=156, waist y=292)."""
    neck = f'<rect x="119" y="132" width="22" height="28" rx="8" fill="{skin}"/>'
    base_body = f'<path d="M74,292 L88,164 C96,148 164,148 172,164 L186,292 Z" fill="{primary}" stroke="#FFFFFF22" stroke-width="2"/>'

    if outfit_style == "farmer":
        return (
            f'<g id="torso_outfit">{neck}'
            f'<path d="M74,298 L88,164 C96,148 164,148 172,164 L186,298 Z" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="2"/>'
            f'<path d="M96,154 L118,284 L132,284 L112,154 Z" fill="{accent}" opacity="0.95"/>'
            f'<line x1="130" y1="168" x2="130" y2="232" stroke="#94A3B8" stroke-width="2"/></g>'
        )
    if outfit_style == "engineer":
        return (
            f'<g id="torso_outfit">{neck}'
            f'<path d="M74,292 L88,164 C96,148 164,148 172,164 L186,292 Z" fill="#0284C7"/>'
            f'<path d="M98,158 L106,292 M162,158 L154,292" stroke="{accent}" stroke-width="8"/>'
            f'<rect x="118" y="198" width="26" height="32" rx="4" fill="#F8FAFC" stroke="#334155" stroke-width="1.5"/>'
            f'<line x1="130" y1="156" x2="131" y2="198" stroke="{accent}" stroke-width="3"/></g>'
        )
    if outfit_style == "doctor_health":
        return (
            f'<g id="torso_outfit">{neck}'
            f'<path d="M74,312 L88,164 C96,148 164,148 172,164 L186,312 Z" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="2"/>'
            f'<polygon points="116,154 130,206 144,154" fill="#0F766E"/>'
            f'<path d="M108,160 C106,204 154,204 152,160" fill="none" stroke="#334155" stroke-width="4" stroke-linecap="round"/>'
            f'<circle cx="130" cy="212" r="7" fill="{accent}" stroke="#334155" stroke-width="2"/></g>'
        )
    if outfit_style == "teacher_educator":
        return (
            f'<g id="torso_outfit">{neck}{base_body}'
            f'<path d="M98,154 L152,292 L174,292 L116,154 Z" fill="{accent}" opacity="0.9"/>'
            f'<rect x="136" y="218" width="38" height="46" rx="4" fill="#FEF3C7" stroke="#92400E" stroke-width="2"/></g>'
        )
    if outfit_style == "chef_food":
        return (
            f'<g id="torso_outfit">{neck}'
            f'<path d="M74,292 L88,164 C96,148 164,148 172,164 L186,292 Z" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="2"/>'
            f'<rect x="94" y="196" width="72" height="106" rx="8" fill="{accent}" opacity="0.92"/>'
            f'<circle cx="122" cy="176" r="3" fill="#334155"/><circle cx="138" cy="176" r="3" fill="#334155"/></g>'
        )
    if outfit_style == "retailer_merchant":
        return (
            f'<g id="torso_outfit">{neck}'
            f'<path d="M74,292 L88,164 C96,148 164,148 172,164 L186,292 Z" fill="#F1F5F9"/>'
            f'<path d="M90,164 L118,164 L118,292 L84,292 Z" fill="{primary}"/>'
            f'<path d="M170,164 L142,164 L142,292 L176,292 Z" fill="{primary}"/>'
            f'<rect x="146" y="196" width="22" height="12" rx="3" fill="{accent}"/></g>'
        )
    if outfit_style == "indian_kurta":
        return (
            f'<g id="torso_outfit">{neck}'
            f'<path d="M74,306 L88,164 C96,148 164,148 172,164 L186,306 Z" fill="{primary}" stroke="#FFFFFF22" stroke-width="2"/>'
            f'<path d="M118,156 L130,214 L142,156 Z" fill="{accent}"/>'
            f'<line x1="130" y1="176" x2="130" y2="240" stroke="#FFFFFF66" stroke-width="2"/></g>'
        )
    if outfit_style == "smart_casual":
        return (
            f'<g id="torso_outfit">{neck}{base_body}'
            f'<path d="M112,156 Q130,176 148,156" fill="none" stroke="{accent}" stroke-width="4"/></g>'
        )
    # banker_advisor
    return (
        f'<g id="torso_outfit">{neck}{base_body}'
        f'<polygon points="114,154 130,214 146,154" fill="#F8FAFC"/>'
        f'<polygon points="126,162 134,162 132,208 128,208" fill="{accent}"/></g>'
    )


def _sleeve_color(outfit_style: str, primary: str) -> str:
    if outfit_style in ("farmer", "doctor_health", "chef_food"):
        return "#F8FAFC"
    if outfit_style == "engineer":
        return "#0284C7"
    if outfit_style == "retailer_merchant":
        return "#F1F5F9"
    return primary


def _arms_groups(
    pose: str,
    sleeve: str,
    skin: str,
    l_fore_deg: float,
    r_fore_deg: float,
) -> tuple[str, str]:
    """Render articulated left/right upper_arm and forearm pivot groups."""
    p = pose if pose in VALID_POSES else "explaining"
    if p == "pointing_chart":
        lu_a, ru_a = 8.0, -58.0
    elif p == "asking_question":
        lu_a, ru_a = 24.0, -14.0
    elif p == "celebrating_stat":
        lu_a, ru_a = 52.0, -52.0
    else:
        lu_a, ru_a = 12.0, -12.0

    left = (
        f'<g id="left_upper_arm" transform="rotate({lu_a:.1f} 86 168)">'
        f'<rect x="76" y="164" width="20" height="62" rx="10" fill="{sleeve}"/>'
        f'<g id="left_forearm" transform="rotate({l_fore_deg:.2f} 86 222)">'
        f'<rect x="77" y="218" width="18" height="56" rx="9" fill="{skin}"/>'
        f'<circle cx="86" cy="276" r="10" fill="{skin}"/>'
        f"</g></g>"
    )
    right = (
        f'<g id="right_upper_arm" transform="rotate({ru_a:.1f} 174 168)">'
        f'<rect x="164" y="164" width="20" height="62" rx="10" fill="{sleeve}"/>'
        f'<g id="right_forearm" transform="rotate({r_fore_deg:.2f} 174 222)">'
        f'<rect x="165" y="218" width="18" height="56" rx="9" fill="{skin}"/>'
        f'<circle cx="174" cy="276" r="10" fill="{skin}"/>'
        f"</g></g>"
    )
    return left, right


def _hair_or_headgear_group(outfit_style: str, hair_style: str, hair_color: str, gender: str, accent: str) -> str:
    hs = hair_style if hair_style in VALID_HAIR_STYLES else ("shoulder_wave" if gender == "female" else "short_parted")
    if hs == "bun":
        hair = (
            f'<circle cx="130" cy="42" r="18" fill="{hair_color}"/>'
            f'<path d="M88,92 C88,54 172,54 172,92 C160,74 100,74 88,92 Z" fill="{hair_color}"/>'
        )
    elif hs == "shoulder_wave":
        hair = (
            f'<path d="M82,142 C78,74 96,48 130,48 C164,48 182,74 178,142 '
            f'C168,130 166,90 160,80 C140,72 120,72 100,80 C94,90 92,130 82,142 Z" fill="{hair_color}"/>'
        )
    elif hs == "cropped":
        hair = f'<path d="M90,90 C92,58 168,58 170,90 C156,76 104,76 90,90 Z" fill="{hair_color}"/>'
    else:
        hair = f'<path d="M88,92 C86,52 174,52 172,92 C160,72 114,68 88,92 Z" fill="{hair_color}"/>'

    headgear = ""
    if outfit_style == "engineer":
        headgear = (
            f'<path d="M82,74 C82,36 178,36 178,74 Z" fill="{accent}" stroke="#FFFFFF" stroke-width="2"/>'
            f'<rect x="76" y="70" width="108" height="9" rx="4.5" fill="{accent}"/>'
        )
    elif outfit_style == "chef_food":
        headgear = (
            '<path d="M88,68 C78,44 98,28 130,28 C162,28 182,44 172,68 Z" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="2"/>'
            '<rect x="88" y="64" width="84" height="14" rx="4" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1.5"/>'
        )
    elif outfit_style == "farmer":
        headgear = (
            f'<path d="M84,74 C86,44 174,44 176,74 C156,64 104,64 84,74 Z" fill="{accent}" opacity="0.95"/>'
            f'<path d="M92,62 Q130,48 168,62" fill="none" stroke="#FFFFFF88" stroke-width="3"/>'
        )
    return f'<g id="hair_or_headgear">{hair}{headgear}</g>'


def _mouth_variants(mouth_shape: str) -> str:
    m_norm = mouth_shape if mouth_shape in VALID_MOUTH_SHAPES else "rest"

    def _vis(name: str) -> str:
        return "" if name == m_norm else ' style="display:none"'

    return f"""
    <g id="mouth">
      <g id="char-mouth-rest"{_vis("rest")}><path d="M118,124 Q130,128 142,124" fill="none" stroke="#7C2D12" stroke-width="3.2" stroke-linecap="round"/></g>
      <g id="char-mouth-open_mid"{_vis("open_mid")}><ellipse cx="130" cy="125" rx="9" ry="5" fill="#7C2D12"/><path d="M122,122 L138,122" stroke="#FFFFFF" stroke-width="2"/></g>
      <g id="char-mouth-open_wide"{_vis("open_wide")}><ellipse cx="130" cy="126" rx="11" ry="8.5" fill="#7C2D12"/><ellipse cx="130" cy="130" rx="6.5" ry="3.2" fill="#FB7185"/></g>
      <g id="char-mouth-smile"{_vis("smile")}><path d="M116,122 Q130,134 144,122" fill="none" stroke="#7C2D12" stroke-width="3.5" stroke-linecap="round"/></g>
    </g>"""


def render_character_svg(
    character_dna: dict[str, Any] | None = None,
    mouth_shape: str = "rest",
    is_blinking: bool = False,
    pose: str = "explaining",
    is_speaking: bool = False,
    t_ms: int = 0,
    scene_elapsed_ms: int = 1000,
    include_all_visemes: bool = False,
) -> str:
    """Render full-body articulated SVG character (260x520) with walk-in stride & speech gestures."""
    _ = include_all_visemes  # All viseme <g> nodes are always embedded for deterministic 30fps DOM toggling
    dna = dict(DEFAULT_HOST_DNA)
    if isinstance(character_dna, dict):
        for k, v in character_dna.items():
            if v is not None and v != "":
                dna[k] = v

    skin = html.escape(str(dna.get("skin_tone") or "#D89B74"))
    hair_color = html.escape(str(dna.get("hair_color") or "#1E1B18"))
    gender = str(dna.get("gender") or "male").lower()
    raw_outfit = str(dna.get("outfit_style") or dna.get("profession") or "banker_advisor").strip().lower()
    outfit_style = _OUTFIT_ALIASES.get(raw_outfit, raw_outfit if raw_outfit in VALID_OUTFIT_STYLES else "banker_advisor")
    hair_style = str(dna.get("hair_style") or ("shoulder_wave" if gender == "female" else "short_parted"))
    beard = str(dna.get("beard") or "none")
    glasses = bool(dna.get("glasses", False))
    primary = html.escape(str(dna.get("outfit_primary") or "var(--brand-primary, #0F172A)"))
    accent = html.escape(str(dna.get("outfit_accent") or "var(--brand-accent, #F59E0B)"))

    t_sec = max(0.0, float(t_ms) / 1000.0)
    elapsed = max(0, int(scene_elapsed_ms))

    # Walk-in 2-step stride during first 600ms, settling smoothly into standing stance
    if elapsed < 600:
        walk_p = elapsed / 600.0
        slide_x = -48.0 * (1.0 - walk_p)
        stride = math.sin(walk_p * math.pi * 2.0) * 10.0 * (1.0 - walk_p * 0.4)
        left_leg_deg, right_leg_deg = stride, -stride
    else:
        slide_x = 0.0
        left_leg_deg, right_leg_deg = 0.0, 0.0

    breath_y = math.sin(t_sec * 2.2) * 2.5

    # Speech-synced forearm gestures & gentle head nods
    if is_speaking:
        l_fore = -18.0 + math.sin(t_sec * 6.5) * 14.0
        r_fore = 18.0 - math.sin(t_sec * 6.5 + 0.9) * 14.0
        nod_deg = math.sin(t_sec * 4.2) * 2.8 + (-2.5 if pose == "asking_question" else 0.0)
    else:
        l_fore, r_fore = -4.0, 4.0
        nod_deg = -2.0 if pose == "asking_question" else 0.0

    left_leg_svg, right_leg_svg = _legs_groups(outfit_style, primary, left_leg_deg, right_leg_deg)
    torso_svg = _torso_group(outfit_style, primary, accent, skin)
    sleeve = _sleeve_color(outfit_style, primary)
    left_arm_svg, right_arm_svg = _arms_groups(pose, sleeve, skin, l_fore, r_fore)
    headgear_svg = _hair_or_headgear_group(outfit_style, hair_style, hair_color, gender, accent)

    beard_svg = '<g id="beard">'
    if beard == "stubble":
        beard_svg += '<path d="M94,110 C96,138 164,138 166,110 C158,132 102,132 94,110 Z" fill="#1E1B18" opacity="0.28"/>'
    elif beard == "full_neat":
        beard_svg += '<path d="M90,106 C90,148 170,148 170,106 C160,120 146,116 130,116 C114,116 100,120 90,106 Z" fill="#1E1B18" opacity="0.88"/>'
    beard_svg += "</g>"

    glasses_svg = '<g id="glasses">'
    if glasses:
        glasses_svg += (
            '<rect x="98" y="88" width="26" height="18" rx="6" fill="rgba(255,255,255,0.12)" stroke="#E2E8F0" stroke-width="2.5"/>'
            '<rect x="136" y="88" width="26" height="18" rx="6" fill="rgba(255,255,255,0.12)" stroke="#E2E8F0" stroke-width="2.5"/>'
            '<line x1="124" y1="96" x2="136" y2="96" stroke="#E2E8F0" stroke-width="2.5"/>'
        )
    glasses_svg += "</g>"

    open_style = ' style="display:none"' if is_blinking else ""
    blink_style = "" if is_blinking else ' style="display:none"'
    eyes_svg = f"""
    <g id="eyes">
      <g id="char-eyes-open"{open_style}>
        <circle cx="111" cy="97" r="4.6" fill="#0F172A"/>
        <circle cx="149" cy="97" r="4.6" fill="#0F172A"/>
        <circle cx="112.5" cy="95.5" r="1.4" fill="#FFFFFF"/>
        <circle cx="150.5" cy="95.5" r="1.4" fill="#FFFFFF"/>
      </g>
      <g id="char-eyes-blink"{blink_style}>
        <path d="M104,97 Q111,102 118,97" fill="none" stroke="#0F172A" stroke-width="3" stroke-linecap="round"/>
        <path d="M142,97 Q149,102 156,97" fill="none" stroke="#0F172A" stroke-width="3" stroke-linecap="round"/>
      </g>
    </g>"""

    brows_svg = (
        '<g id="brows">'
        '<path d="M103,86 Q111,82 119,86" fill="none" stroke="#1E1B18" stroke-width="2.6" stroke-linecap="round"/>'
        '<path d="M141,86 Q149,82 157,86" fill="none" stroke="#1E1B18" stroke-width="2.6" stroke-linecap="round"/>'
        "</g>"
    )
    mouth_svg = _mouth_variants(mouth_shape)

    return f"""<svg viewBox="0 0 260 520" class="char-svg" id="char-rig-root" data-pose="{html.escape(pose)}" style="transform: translate({slide_x:.1f}px, {breath_y:.2f}px)">
      {left_leg_svg}
      {right_leg_svg}
      {torso_svg}
      {left_arm_svg}
      {right_arm_svg}
      <g id="head" transform="rotate({nod_deg:.2f} 130 112)">
        <circle cx="86" cy="102" r="9" fill="{skin}"/>
        <circle cx="174" cy="102" r="9" fill="{skin}"/>
        <rect x="88" y="56" width="84" height="86" rx="40" fill="{skin}"/>
        {headgear_svg}
        {beard_svg}
        {eyes_svg}
        {brows_svg}
        {glasses_svg}
        {mouth_svg}
      </g>
    </svg>"""
