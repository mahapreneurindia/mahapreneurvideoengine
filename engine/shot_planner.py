"""Dynamic 2D Explainer Animation shot planner, character & prop selector."""

import re

from engine.lottie_resolver import resolve_lottie_asset

_NUMBER_STAT_RE = re.compile(
    r"(₹\s*[\d,.\u0966-\u096F]+|[\d,.\u0966-\u096F]+\s*(?:%|टक्के|लाख|कोटी))",
    re.IGNORECASE,
)


_VALID_RENDER_STYLES = ("hybrid", "2d_animation", "broll")


def _first_non_empty(sources: tuple[dict, ...], keys: tuple[str, ...]) -> str:
    for src in sources:
        if not isinstance(src, dict):
            continue
        for k in keys:
            val = src.get(k)
            if val is not None and str(val).strip():
                return str(val).strip()
    return ""


_CHART_PAIR_RE = re.compile(
    r"((?:₹\s*[\d,.\u0966-\u096F]+(?:\s*(?:लाख|कोटी|lakh|crore))?|[\d,.\u0966-\u096F]+\s*(?:%|टक्के)))\s*([^\d₹%।,.\n]{2,32})",
    re.IGNORECASE,
)


def _to_float_num(raw: str) -> float:
    trans = str.maketrans("०१२३४५६७८९", "0123456789")
    cleaned = re.sub(r"[^\d.]", "", raw.translate(trans))
    try:
        return float(cleaned) if cleaned else 0.0
    except ValueError:
        return 0.0


def extract_chart_data(scene: dict) -> dict | None:
    """Extract explicit chart_data or 2-5 labeled percentage/rupee figures for 2d_data_chart."""
    if isinstance(scene, dict) and isinstance(scene.get("chart_data"), dict):
        cd = scene["chart_data"]
        items = cd.get("items") or []
        if isinstance(items, list) and len(items) >= 2:
            mode = str(cd.get("mode") or "donut").strip().lower()
            if mode not in ("donut", "bar"):
                mode = "donut"
            return {
                "mode": mode,
                "items": items[:5],
                "center_label": str(cd.get("center_label") or items[0].get("display") or ""),
            }

    text = " ".join(
        str(scene.get(k) or "") for k in ("scene", "title", "marathi_narration", "narration", "script")
    ) if isinstance(scene, dict) else ""
    matches = _CHART_PAIR_RE.findall(text)
    if len(matches) < 2:
        return None
    items = []
    has_pct = False
    for val_str, lbl_str in matches[:5]:
        num = _to_float_num(val_str)
        if num <= 0:
            continue
        if "%" in val_str or "टक्के" in val_str:
            has_pct = True
        items.append({"label": lbl_str.strip(" :-"), "value": num, "display": val_str.strip()})
    if len(items) < 2:
        return None
    return {
        "mode": "donut" if has_pct else "bar",
        "items": items,
        "center_label": items[0]["display"],
    }


def detect_hybrid_chart_shots(chapters: list[dict]) -> dict[int, dict]:
    """Return {scene_index: chart_data} for hybrid/2d_animation scenes with chartable figures."""
    out: dict[int, dict] = {}
    for idx, ch in enumerate(chapters):
        cd = extract_chart_data(ch)
        if cd:
            out[idx] = cd
    return out


def resolve_render_style_and_theme(
    payload: dict,
    data: dict,
    script_data: dict,
    cli_render_style: str | None = None,
    cli_theme: str | None = None,
    env_render_style: str | None = None,
    env_theme: str | None = None,
) -> tuple[str, str]:
    """Resolve & normalize (render_style, theme) from payload -> CLI -> env -> defaults."""
    sources = (script_data, data, payload)

    raw_style = (
        _first_non_empty(sources, ("render_style", "renderStyle"))
        or (cli_render_style or "").strip()
        or (env_render_style or "").strip()
        or "hybrid"
    )
    render_style = raw_style.strip().lower()
    if render_style not in _VALID_RENDER_STYLES:
        render_style = "hybrid"

    branding = (
        (script_data.get("branding") if isinstance(script_data, dict) else None)
        or (data.get("branding") if isinstance(data, dict) else None)
        or {}
    )
    theme_sources = (
        script_data,
        data,
        payload,
        branding if isinstance(branding, dict) else {},
    )
    raw_theme = (
        _first_non_empty(theme_sources, ("theme", "brand_theme"))
        or (cli_theme or "").strip()
        or (env_theme or "").strip()
        or "auto"
    )
    theme = raw_theme.strip().lower() or "auto"

    if theme == "2d_explainer":
        render_style = "2d_animation"
        theme = "auto"

    return render_style, theme


def resolve_render_style(
    payload: dict,
    data: dict,
    script_data: dict,
    cli_render_style: str | None = None,
    env_render_style: str | None = None,
) -> str:
    """Resolve render_style ('hybrid' | 'broll' | '2d_animation'), supporting theme=='2d_explainer'."""
    render_style, _ = resolve_render_style_and_theme(
        payload=payload,
        data=data,
        script_data=script_data,
        cli_render_style=cli_render_style,
        env_render_style=env_render_style,
    )
    return render_style


def select_character(scene_text: str, theme_name: str) -> str:
    """Auto-select rigged SVG character ('farmer' | 'advisor' | 'entrepreneur' | 'officer')."""
    blob = (scene_text or "").lower()
    if any(k in blob for k in ("bank", "compliance", "verification", "officer", "बँक", "तपासणी", "अधिकारी", "मंजूरी")):
        return "officer"
    if any(k in blob for k in ("startup", "msme", "pmegp", "udyog", "entrepreneur", "उद्योग", "स्टार्टअप", "व्यवसाय")):
        return "entrepreneur"
    if theme_name == "agri_fresh" or any(
        k in blob for k in ("farm", "agri", "dairy", "poultry", "cow", "milk", "शेत", "कृषी", "दूध", "गोशाळा", "कुक्कुट")
    ):
        return "farmer"
    return "advisor"


def select_prop(scene_text: str, theme_name: str) -> str:
    """Auto-select vector prop icon from the 9-prop SVG kit."""
    blob = (scene_text or "").lower()
    if any(k in blob for k in ("₹", "rupee", "loan", "subsidy", "लाख", "कोटी", "अनुदान", "कर्ज", "निधी")):
        return "rupee"
    if any(k in blob for k in ("document", "form", "gr", "aadhaar", "pan", "कागदपत्र", "अर्ज", "शासन", "नियम")):
        return "document"
    if any(k in blob for k in ("bank", "account", "बँक", "खाते")):
        return "bank"
    if any(k in blob for k in ("dairy", "milk", "cow", "दूध", "डेअरी", "गाय")):
        return "dairy"
    if any(k in blob for k in ("poultry", "hen", "कुक्कुट", "कोंबडी")):
        return "poultry"
    if any(k in blob for k in ("farm", "crop", "agri", "शेत", "पीक", "कृषी")):
        return "farm"
    if any(k in blob for k in ("shield", "safe", "guarantee", "शुद्ध", "हमी", "सुरक्षा", "प्रतिजैविकमुक्त")):
        return "shield"
    if any(k in blob for k in ("chart", "growth", "profit", "नफा", "वाढ", "उत्पन्न")):
        return "chart"
    if any(k in blob for k in ("breaking", "announce", "alert", "ताज्या", "जाहिरात", "आवाहन")):
        return "megaphone"
    return "farm" if theme_name == "agri_fresh" else "document"


def extract_steps_from_scene(scene: dict) -> list[str]:
    """Extract 3-5 concise step labels for flowchart / whiteboard compositions."""
    for key in ("steps", "items", "bullets", "checklist_items"):
        val = scene.get(key)
        if isinstance(val, list) and len(val) >= 2:
            return [str(x).strip() for x in val if str(x).strip()][:5]

    narration = str(scene.get("marathi_narration") or scene.get("narration") or "").strip()
    parts = [p.strip() for p in re.split(r"[।\n]+", narration) if p.strip()]
    concise: list[str] = []
    for p in parts[:5]:
        words = p.split()
        concise.append(" ".join(words[:6]))
    return concise


def plan_2d_shots(chapters: list[dict], theme_name: str, job_id: str = "default") -> list[dict]:
    """Route chapters dynamically across 2D vector shot archetypes without repeating adjacent types."""
    n = len(chapters)
    planned: list[dict] = []
    story_alt = 0

    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"प्रकरण {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
        combined = f"{heading} {narration}"
        steps = extract_steps_from_scene(ch)
        chart_data = extract_chart_data(ch)
        explicit_lottie = str(ch.get("lottie_asset") or "").strip()

        if explicit_lottie and not ch.get("shot_type"):
            shot_type = "2d_lottie_spotlight"
        elif ch.get("shot_type"):
            shot_type = str(ch["shot_type"]).strip()
        elif idx == 0:
            shot_type = "2d_character_presenter"
        elif idx == n - 1 and n > 1:
            shot_type = "cta_endcard"
        elif chart_data is not None:
            shot_type = "2d_data_chart"
        elif any(
            k in combined.lower()
            for k in ("step", "process", "online form", "approval", "टप्पे", "प्रक्रिया", "अर्ज", "पद्धत", "मंजुरी")
        ) or (isinstance(ch.get("steps"), list) and len(ch["steps"]) >= 3):
            shot_type = "2d_process_flowchart"
        elif any(
            k in combined.lower()
            for k in ("rule", "document", "eligib", "नियम", "कागदपत्र", "पात्रता", "अटी", "फायदे")
        ):
            shot_type = "2d_whiteboard_sketch"
        elif _NUMBER_STAT_RE.search(combined) or ch.get("highlight_stat"):
            shot_type = "stat_counter_roll"
        else:
            shot_type = "2d_character_presenter" if story_alt % 2 == 0 else "2d_parallax_story"
            story_alt += 1

        # Avoid identical adjacent shots for middle scenes
        if idx > 0 and idx < n - 1 and shot_type == planned[-1]["shot_type"]:
            shot_type = "2d_parallax_story" if shot_type == "2d_character_presenter" else "2d_character_presenter"

        character = str(ch.get("character") or select_character(combined, theme_name))
        prop = str(ch.get("prop") or select_prop(combined, theme_name))
        lottie_req = explicit_lottie or ("subscribe_cta" if shot_type == "cta_endcard" else "")
        lottie_info = resolve_lottie_asset(lottie_asset=lottie_req or None, prop=prop, job_id=job_id)

        planned.append(
            {
                **ch,
                "index": idx,
                "scene": heading,
                "marathi_narration": narration,
                "shot_type": shot_type,
                "character": character,
                "prop": prop,
                "lottie_path": lottie_info.get("lottie_path", ""),
                "lottie_key": lottie_info.get("lottie_key", ""),
                "lottie_loop": bool(ch.get("lottie_loop", True)),
                "chart_data": chart_data,
                "steps": steps if steps else [heading],
            }
        )

    return planned
