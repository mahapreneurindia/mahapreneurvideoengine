"""Parametric 2D SVG Character Rig (Host & Expert) with poses, outfits, blinks, and lip-sync."""

from __future__ import annotations

import html
from typing import Any

VALID_OUTFIT_STYLES = ("business_blazer", "indian_kurta", "chef_apron", "smart_casual")
VALID_HAIR_STYLES = ("short_parted", "bun", "shoulder_wave", "cropped")
VALID_BEARDS = ("none", "stubble", "full_neat")
VALID_POSES = ("explaining", "pointing_chart", "asking_question", "celebrating_stat")
VALID_MOUTH_SHAPES = ("rest", "open_mid", "open_wide", "smile")
VALID_FRAMINGS = ("presenter_spotlight", "split_with_chart", "corner_pip", "chart_cutaway")

DEFAULT_HOST_DNA: dict[str, Any] = {
    "name": "आरव",
    "role_label": "सूत्रधार",
    "gender": "male",
    "outfit_style": "business_blazer",
    "skin_tone": "#D89B74",
    "hair_style": "short_parted",
    "hair_color": "#1E1B18",
    "beard": "stubble",
    "glasses": False,
}

DEFAULT_EXPERT_DNA: dict[str, Any] = {
    "name": "डॉ. अनन्या",
    "role_label": "तज्ज्ञ",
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
) -> dict[str, Any]:
    """Merge tenant character overrides onto Host/Expert defaults."""
    role = "expert" if str(speaker_role or "").strip().lower() == "expert" else "host"
    base = dict(DEFAULT_EXPERT_DNA if role == "expert" else DEFAULT_HOST_DNA)
    if isinstance(characters_cfg, dict):
        override = characters_cfg.get(role)
        if isinstance(override, dict):
            for k, v in override.items():
                if v is not None and v != "":
                    base[k] = v
    return base


def _torso_group(outfit_style: str, primary: str, accent: str, skin: str) -> str:
    style = outfit_style if outfit_style in VALID_OUTFIT_STYLES else "business_blazer"
    if style == "indian_kurta":
        return f"""
        <g id="torso_outfit">
          <path d="M90,260 L108,168 C114,154 186,154 192,168 L210,260 Z" fill="{primary}" stroke="#FFFFFF22" stroke-width="2"/>
          <path d="M138,162 L150,214 L162,162 Z" fill="{accent}"/>
          <line x1="150" y1="176" x2="150" y2="232" stroke="#FFFFFF55" stroke-width="2"/>
          <rect x="139" y="138" width="22" height="24" rx="8" fill="{skin}"/>
        </g>"""
    if style == "chef_apron":
        return f"""
        <g id="torso_outfit">
          <path d="M90,260 L108,168 C114,154 186,154 192,168 L210,260 Z" fill="{primary}"/>
          <rect x="118" y="176" width="64" height="84" rx="8" fill="#F8FAFC" stroke="{accent}" stroke-width="2.5"/>
          <line x1="126" y1="162" x2="126" y2="178" stroke="#F8FAFC" stroke-width="4"/>
          <line x1="174" y1="162" x2="174" y2="178" stroke="#F8FAFC" stroke-width="4"/>
          <rect x="139" y="138" width="22" height="24" rx="8" fill="{skin}"/>
        </g>"""
    if style == "smart_casual":
        return f"""
        <g id="torso_outfit">
          <path d="M90,260 L108,168 C114,154 186,154 192,168 L210,260 Z" fill="{primary}" stroke="{accent}" stroke-width="2"/>
          <path d="M134,162 Q150,180 166,162" fill="none" stroke="#FFFFFFCC" stroke-width="3"/>
          <rect x="139" y="138" width="22" height="24" rx="8" fill="{skin}"/>
        </g>"""
    # business_blazer
    return f"""
    <g id="torso_outfit">
      <path d="M88,260 L106,168 C114,152 186,152 194,168 L212,260 Z" fill="{primary}" stroke="#FFFFFF22" stroke-width="2"/>
      <polygon points="134,160 150,212 166,160" fill="#F8FAFC"/>
      <polygon points="146,166 154,166 152,208 148,208" fill="{accent}"/>
      <rect x="139" y="138" width="22" height="24" rx="8" fill="{skin}"/>
    </g>"""


def _arms_groups(pose: str, primary: str, skin: str) -> tuple[str, str]:
    p = pose if pose in VALID_POSES else "explaining"
    if p == "pointing_chart":
        left = f'<g id="left_arm"><path d="M106,174 Q82,208 98,236" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="98" cy="238" r="9" fill="{skin}"/></g>'
        right = f'<g id="right_arm"><path d="M194,174 Q236,160 264,132" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="266" cy="130" r="10" fill="{skin}"/></g>'
    elif p == "asking_question":
        left = f'<g id="left_arm"><path d="M106,174 Q76,192 84,158" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="84" cy="154" r="9" fill="{skin}"/></g>'
        right = f'<g id="right_arm"><path d="M194,174 Q218,210 202,238" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="202" cy="240" r="9" fill="{skin}"/></g>'
    elif p == "celebrating_stat":
        left = f'<g id="left_arm"><path d="M106,174 Q68,144 78,108" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="78" cy="105" r="9" fill="{skin}"/></g>'
        right = f'<g id="right_arm"><path d="M194,174 Q232,144 222,108" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="222" cy="105" r="9" fill="{skin}"/></g>'
    else:  # explaining
        left = f'<g id="left_arm"><path d="M106,174 Q74,202 104,218" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="106" cy="218" r="9" fill="{skin}"/></g>'
        right = f'<g id="right_arm"><path d="M194,174 Q226,202 196,218" fill="none" stroke="{primary}" stroke-width="18" stroke-linecap="round"/><circle cx="194" cy="218" r="9" fill="{skin}"/></g>'
    return left, right


def _hair_group(hair_style: str, hair_color: str, gender: str) -> str:
    hs = hair_style if hair_style in VALID_HAIR_STYLES else ("shoulder_wave" if gender == "female" else "short_parted")
    if hs == "bun":
        return (
            f'<g id="hair">'
            f'<circle cx="150" cy="44" r="20" fill="{hair_color}"/>'
            f'<path d="M104,96 C104,56 196,56 196,96 C182,76 118,76 104,96 Z" fill="{hair_color}"/>'
            f"</g>"
        )
    if hs == "shoulder_wave":
        return (
            f'<g id="hair">'
            f'<path d="M98,146 C94,76 112,50 150,50 C188,50 206,76 202,146 C192,134 190,94 184,84 C162,74 138,74 116,84 C110,94 108,134 98,146 Z" fill="{hair_color}"/>'
            f"</g>"
        )
    if hs == "cropped":
        return f'<g id="hair"><path d="M106,92 C108,58 192,58 194,92 C178,78 122,78 106,92 Z" fill="{hair_color}"/></g>'
    # short_parted
    return f'<g id="hair"><path d="M104,96 C102,54 198,54 196,96 C184,74 134,70 104,96 Z" fill="{hair_color}"/></g>'


def _mouth_variants(mouth_shape: str, animated_all: bool = False) -> str:
    m_norm = mouth_shape if mouth_shape in VALID_MOUTH_SHAPES else "rest"

    def _vis(name: str) -> str:
        if not animated_all:
            return "" if name == m_norm else ' style="display:none"'
        return "" if name == m_norm else ' style="display:none"'

    return f"""
    <g id="mouth">
      <g id="char-mouth-rest"{_vis("rest")}><path d="M138,128 Q150,132 162,128" fill="none" stroke="#7C2D12" stroke-width="3.2" stroke-linecap="round"/></g>
      <g id="char-mouth-open_mid"{_vis("open_mid")}><ellipse cx="150" cy="129" rx="10" ry="5.5" fill="#7C2D12"/><path d="M142,126 L158,126" stroke="#FFFFFF" stroke-width="2"/></g>
      <g id="char-mouth-open_wide"{_vis("open_wide")}><ellipse cx="150" cy="130" rx="12" ry="9" fill="#7C2D12"/><ellipse cx="150" cy="134" rx="7" ry="3.5" fill="#FB7185"/></g>
      <g id="char-mouth-smile"{_vis("smile")}><path d="M136,126 Q150,138 164,126" fill="none" stroke="#7C2D12" stroke-width="3.5" stroke-linecap="round"/></g>
    </g>"""


def render_character_svg(
    character_dna: dict[str, Any] | None = None,
    mouth_shape: str = "rest",
    is_blinking: bool = False,
    pose: str = "explaining",
    is_speaking: bool = False,
    include_all_visemes: bool = False,
) -> str:
    """Render layered 2D vector presenter SVG with customizable DNA, pose, blink, and lip-sync."""
    dna = dict(DEFAULT_HOST_DNA)
    if isinstance(character_dna, dict):
        for k, v in character_dna.items():
            if v is not None and v != "":
                dna[k] = v

    skin = html.escape(str(dna.get("skin_tone") or "#D89B74"))
    hair_color = html.escape(str(dna.get("hair_color") or "#1E1B18"))
    gender = str(dna.get("gender") or "male").lower()
    outfit_style = str(dna.get("outfit_style") or "business_blazer")
    hair_style = str(dna.get("hair_style") or ("shoulder_wave" if gender == "female" else "short_parted"))
    beard = str(dna.get("beard") or "none")
    glasses = bool(dna.get("glasses", False))
    primary = html.escape(str(dna.get("outfit_primary") or "var(--brand-primary, #0F172A)"))
    accent = html.escape(str(dna.get("outfit_accent") or "var(--brand-accent, #F59E0B)"))

    tilt_deg = -2.5 if pose == "asking_question" else (1.5 if is_speaking else 0.0)
    torso_svg = _torso_group(outfit_style, primary, accent, skin)
    left_arm_svg, right_arm_svg = _arms_groups(pose, primary, skin)
    hair_svg = _hair_group(hair_style, hair_color, gender)

    beard_svg = '<g id="beard">'
    if beard == "stubble":
        beard_svg += '<path d="M114,114 C116,144 184,144 186,114 C178,136 122,136 114,114 Z" fill="#1E1B18" opacity="0.28"/>'
    elif beard == "full_neat":
        beard_svg += '<path d="M110,110 C110,152 190,152 190,110 C180,124 166,120 150,120 C134,120 120,124 110,110 Z" fill="#1E1B18" opacity="0.88"/>'
    beard_svg += "</g>"

    glasses_svg = '<g id="glasses">'
    if glasses:
        glasses_svg += (
            '<rect x="118" y="92" width="26" height="18" rx="6" fill="rgba(255,255,255,0.12)" stroke="#E2E8F0" stroke-width="2.5"/>'
            '<rect x="156" y="92" width="26" height="18" rx="6" fill="rgba(255,255,255,0.12)" stroke="#E2E8F0" stroke-width="2.5"/>'
            '<line x1="144" y1="100" x2="156" y2="100" stroke="#E2E8F0" stroke-width="2.5"/>'
        )
    glasses_svg += "</g>"

    open_style = ' style="display:none"' if is_blinking else ""
    blink_style = "" if is_blinking else ' style="display:none"'
    eyes_svg = f"""
    <g id="eyes">
      <g id="char-eyes-open"{open_style}>
        <circle cx="131" cy="101" r="4.8" fill="#0F172A"/>
        <circle cx="169" cy="101" r="4.8" fill="#0F172A"/>
        <circle cx="132.5" cy="99.5" r="1.5" fill="#FFFFFF"/>
        <circle cx="170.5" cy="99.5" r="1.5" fill="#FFFFFF"/>
      </g>
      <g id="char-eyes-blink"{blink_style}>
        <path d="M124,101 Q131,106 138,101" fill="none" stroke="#0F172A" stroke-width="3" stroke-linecap="round"/>
        <path d="M162,101 Q169,106 176,101" fill="none" stroke="#0F172A" stroke-width="3" stroke-linecap="round"/>
      </g>
    </g>"""

    brows_svg = (
        '<g id="brows">'
        '<path d="M123,90 Q131,86 139,90" fill="none" stroke="#1E1B18" stroke-width="2.8" stroke-linecap="round"/>'
        '<path d="M161,90 Q169,86 177,90" fill="none" stroke="#1E1B18" stroke-width="2.8" stroke-linecap="round"/>'
        "</g>"
    )
    mouth_svg = _mouth_variants(mouth_shape, animated_all=include_all_visemes)

    return f"""<svg viewBox="0 0 300 265" class="char-svg" id="char-rig-root">
      {torso_svg}
      {left_arm_svg}
      {right_arm_svg}
      <g id="head" transform="rotate({tilt_deg:.1f} 150 115)">
        <circle cx="106" cy="106" r="9" fill="{skin}"/>
        <circle cx="194" cy="106" r="9" fill="{skin}"/>
        <rect x="108" y="60" width="84" height="86" rx="40" fill="{skin}"/>
        {hair_svg}
        {beard_svg}
        {eyes_svg}
        {brows_svg}
        {glasses_svg}
        {mouth_svg}
      </g>
    </svg>"""
