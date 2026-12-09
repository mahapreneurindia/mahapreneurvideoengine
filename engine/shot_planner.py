"""Dynamic 2D Explainer Animation shot planner, character & prop selector."""

import re

from engine.lottie_resolver import resolve_lottie_asset

_NUMBER_STAT_RE = re.compile(
    r"(₹\s*[\d,.\u0966-\u096F]+|[\d,.\u0966-\u096F]+\s*(?:%|टक्के|लाख|कोटी))",
    re.IGNORECASE,
)


_VALID_RENDER_STYLES = ("hybrid", "2d_animation", "25d_cutaway", "ugc_clone", "gamma_deck", "broll")
_RENDER_STYLE_ALIASES = {
    "2d": "2d_animation",
    "2d_explainer": "2d_animation",
    "explainer": "2d_animation",
    "illustrated_explainer": "2d_animation",
    "2d_illustrated": "2d_animation",
    "zack_style": "25d_cutaway",
    "xray_cutaway": "25d_cutaway",
    "2.5d_cutaway": "25d_cutaway",
    "ugc": "ugc_clone",
    "avatar_ugc": "ugc_clone",
    "cartoon_ugc": "ugc_clone",
    "digital_clone": "ugc_clone",
    "gamma": "gamma_deck",
}
_VALID_PACING_PRESETS = ("standard", "zack_explainer")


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
    render_style = _RENDER_STYLE_ALIASES.get(raw_style.strip().lower(), raw_style.strip().lower())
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

    if theme in ("2d_explainer", "2d", "explainer", "illustrated_explainer"):
        render_style = "2d_animation"
        theme = "auto"

    return render_style, theme


def resolve_pacing_preset(
    payload: dict,
    data: dict,
    script_data: dict,
    render_style: str = "hybrid",
    cli_pacing_preset: str | None = None,
    env_pacing_preset: str | None = None,
) -> str:
    """Resolve pacing_preset ('standard' | 'zack_explainer'), defaulting to 'zack_explainer' for 25d_cutaway."""
    sources = (script_data, data, payload)
    explicit = _first_non_empty(sources, ("pacing_preset", "pacingPreset"))
    if explicit:
        val = explicit.strip().lower()
        return val if val in _VALID_PACING_PRESETS else "standard"
    if cli_pacing_preset and cli_pacing_preset.strip():
        val = cli_pacing_preset.strip().lower()
        if val == "zack_explainer":
            return "zack_explainer"
        if render_style == "25d_cutaway":
            return "zack_explainer"
        return val if val in _VALID_PACING_PRESETS else "standard"
    if env_pacing_preset and env_pacing_preset.strip():
        val = env_pacing_preset.strip().lower()
        if val == "zack_explainer":
            return "zack_explainer"
    if render_style == "25d_cutaway":
        return "zack_explainer"
    return "standard"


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


def resolve_ugc_config(
    payload: dict,
    data: dict,
    script_data: dict,
    brand_kit: dict | None = None,
) -> dict:
    """Resolve ugc_config from payload/data/script or brand_kit.ugc_clone."""
    cfg: dict = {}
    for src in (script_data, data, payload):
        if isinstance(src, dict) and isinstance(src.get("ugc_config"), dict) and src["ugc_config"]:
            cfg = dict(src["ugc_config"])
            break
    if not cfg:
        bk_raw = (payload.get("brand_kit") if isinstance(payload, dict) else None) or {}
        if isinstance(bk_raw, dict) and isinstance(bk_raw.get("ugc_clone"), dict):
            cfg = dict(bk_raw["ugc_clone"])
        elif isinstance(brand_kit, dict) and isinstance(brand_kit.get("ugc_clone"), dict):
            cfg = dict(brand_kit["ugc_clone"])

    return {
        "primary_avatar": dict(cfg.get("primary_avatar") or {}) if isinstance(cfg.get("primary_avatar"), dict) else {},
        "secondary_avatar": dict(cfg.get("secondary_avatar") or {}) if isinstance(cfg.get("secondary_avatar"), dict) else {},
        "default_layout": str(cfg.get("default_layout") or "smart_mix").strip().lower(),
        "split_ratio": float(cfg.get("split_ratio") or 0.45),
        "max_avatar_seconds": cfg.get("max_avatar_seconds", 20.0),
        "fal_api_key_ref": str(cfg.get("fal_api_key_ref") or "").strip(),
        "fal_api_key": str(cfg.get("fal_api_key") or "").strip(),
    }


def plan_ugc_clone_shots(
    chapters: list[dict],
    theme_name: str,
    ugc_config: dict | None = None,
    job_id: str = "default",
) -> list[dict]:
    """Plan Smart Mix / Duo Banter ugc_clone shots with max_avatar_seconds budget guard."""
    if not chapters:
        return []

    from engine.ugc_clone import clamp_max_avatar_seconds

    cfg = ugc_config if isinstance(ugc_config, dict) else {}
    max_avatar_sec = clamp_max_avatar_seconds(cfg)
    has_secondary = bool(isinstance(cfg.get("secondary_avatar"), dict) and cfg["secondary_avatar"].get("media_url"))
    default_layout = str(cfg.get("default_layout") or "smart_mix").strip().lower()

    n = len(chapters)
    planned: list[dict] = []
    used_avatar_sec = 0.0
    mid_alt = 0
    prev_slot = ""

    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"प्रकरण {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
        combined = f"{heading} {narration}"
        low = combined.lower()
        steps = extract_steps_from_scene(ch)
        chart_data = extract_chart_data(ch)
        character = str(ch.get("character") or select_character(combined, theme_name))
        prop = str(ch.get("prop") or select_prop(combined, theme_name))
        subject = str(ch.get("cutaway_subject") or select_cutaway_subject(combined, prop=prop, theme_name=theme_name))
        speaker_slot = str(ch.get("speaker_slot") or "primary").strip().lower()
        if speaker_slot not in ("primary", "secondary"):
            speaker_slot = "primary"

        est_dur = float(ch.get("duration") or max(3.0, min(9.0, len(narration.split()) * 0.42)))
        is_cta = idx == n - 1 and n > 1
        is_currency_scene = chart_data is not None or any(k in low for k in ("₹", "%", "लाख", "कोटी"))

        explicit_layout = str(ch.get("ugc_layout") or "").strip().lower()
        if explicit_layout in ("ugc_fullscreen", "fullscreen"):
            desired_layout = "fullscreen"
        elif explicit_layout in ("ugc_split_screen", "split_screen", "split"):
            desired_layout = "split_screen"
        elif explicit_layout == "proof_only":
            desired_layout = "proof_only"
        elif default_layout in ("fullscreen", "split_screen", "proof_only"):
            desired_layout = default_layout
        elif idx == 0:
            desired_layout = "fullscreen"
        elif is_cta:
            desired_layout = "fullscreen"
        elif is_currency_scene and chart_data is not None:
            desired_layout = "proof_only"
        elif has_secondary and prev_slot and speaker_slot != prev_slot:
            desired_layout = "fullscreen"
        else:
            desired_layout = "split_screen" if (mid_alt % 2 == 0) else "proof_only"
            mid_alt += 1

        # Enforce max_avatar_seconds budget cap on non-CTA scenes (and CTA if totally exhausted)
        if desired_layout in ("fullscreen", "split_screen"):
            if used_avatar_sec + est_dur > max_avatar_sec and not (idx == 0 and max_avatar_sec > 0):
                desired_layout = "proof_only"
            else:
                used_avatar_sec += est_dur

        if desired_layout == "fullscreen":
            shot_type = "ugc_fullscreen"
        elif desired_layout == "split_screen":
            shot_type = "ugc_split_screen"
        else:
            if is_cta:
                shot_type = "cta_endcard"
            elif chart_data is not None:
                shot_type = "2d_data_chart"
            else:
                shot_type = "25d_xray_cutaway"

        lottie_req = str(ch.get("lottie_asset") or "").strip() or ("subscribe_cta" if is_cta else "")
        lottie_info = resolve_lottie_asset(lottie_asset=lottie_req or None, prop=prop, job_id=job_id)
        beats = build_scene_beats({**ch, "steps": steps or [heading], "scene": heading}, est_dur, shot_type)
        prev_slot = speaker_slot

        planned.append(
            {
                **ch,
                "index": idx,
                "scene": heading,
                "marathi_narration": narration,
                "shot_type": shot_type,
                "ugc_layout": desired_layout,
                "speaker_slot": speaker_slot,
                "product_media_url": str(ch.get("product_media_url") or "").strip(),
                "character": character,
                "prop": prop,
                "cutaway_subject": subject,
                "beats": beats,
                "lottie_path": lottie_info.get("lottie_path", ""),
                "lottie_key": lottie_info.get("lottie_key", ""),
                "lottie_loop": bool(ch.get("lottie_loop", True)),
                "chart_data": chart_data,
                "steps": steps if steps else [heading],
                "avatar_budget_used_sec": round(used_avatar_sec, 2),
            }
        )

    return planned


_CUTAWAY_SUBJECTS = (
    "vault_finance",
    "agri_farm_shed",
    "document_stack",
    "factory_process",
    "bank_flow",
    "machine_gear",
)


def select_cutaway_subject(scene_text: str, prop: str = "", theme_name: str = "") -> str:
    """Auto-select a 2.5D/3D cutaway subject from scene text, prop, and theme."""
    blob = f"{scene_text or ''} {prop or ''}".lower()
    if any(k in blob for k in ("farm", "agri", "shed", "dairy", "cow", "crop", "शेत", "कृषी", "गोशाळा", "दूध")) or theme_name == "agri_fresh":
        return "agri_farm_shed"
    if any(k in blob for k in ("bank", "rbi", "branch", "account", "बँक", "खाते", "मंजूरी")):
        return "bank_flow"
    if any(k in blob for k in ("machine", "gear", "motor", "plant", "यंत्र", "मशीन", "प्रक्रिया")):
        return "machine_gear"
    if any(k in blob for k in ("factory", "industry", "msme", "udyog", "कारखाना", "उद्योग", "उत्पादन")):
        return "factory_process"
    if any(k in blob for k in ("document", "gr", "form", "aadhaar", "pan", "dpr", "कागदपत्र", "अर्ज", "नियम", "पात्रता")):
        return "document_stack"
    return "vault_finance"


def build_scene_beats(scene: dict, duration: float, shot_type: str) -> list[dict]:
    """Divide a scene into rapid 2.0-3.2s visual sub-beats without chopping audio."""
    explicit_beats = scene.get("beats")
    if isinstance(explicit_beats, list) and explicit_beats:
        return explicit_beats

    dur = max(2.0, float(duration or 5.0))
    step_dur = 2.4 if dur >= 4.8 else max(1.8, dur / 2.0)
    n_beats = max(1, min(5, int(round(dur / step_dur))))
    span = dur / n_beats

    action_map = {
        "3d_cutaway_stage": ["3d_clip_cutaway", "punch_zoom", "callout_pop"],
        "25d_xray_cutaway": ["xray_peel", "callout_pop", "punch_zoom"],
        "25d_zoom_loupe": ["loupe_target", "punch_zoom", "callout_pop"],
        "25d_rapid_breakdown": ["callout_pop", "punch_zoom", "xray_peel"],
        "2d_data_chart": ["callout_pop", "punch_zoom", "callout_pop"],
        "cta_endcard": ["punch_zoom", "callout_pop"],
    }
    actions = action_map.get(shot_type, ["punch_zoom", "callout_pop"])
    steps = scene.get("steps") or []
    heading = str(scene.get("scene") or scene.get("title") or "मुख्य मुद्दा").strip()

    beats: list[dict] = []
    for i in range(n_beats):
        st = round(i * span, 3)
        en = round(dur if i == n_beats - 1 else (i + 1) * span, 3)
        focus_label = str(steps[i]) if i < len(steps) else heading[:34]
        beats.append(
            {
                "start": st,
                "end": en,
                "focus_label": focus_label,
                "action": actions[i % len(actions)],
            }
        )
    return beats


def plan_25d_cutaway_shots(
    chapters: list[dict],
    theme_name: str,
    job_id: str = "default",
    enable_3d: bool = True,
) -> list[dict]:
    """Plan Zack D. style 25d_cutaway + optional 3D cutaway scenes with 2-3s sub-beats."""
    if not chapters:
        return []

    try:
        from engine.model3d_resolver import resolve_model_3d
    except Exception:
        resolve_model_3d = None  # type: ignore[assignment]

    n = len(chapters)
    planned: list[dict] = []
    used_3d_count = 0
    currency_alt = 0
    rot_alt = 0

    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"प्रकरण {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
        combined = f"{heading} {narration}"
        low = combined.lower()
        steps = extract_steps_from_scene(ch)
        chart_data = extract_chart_data(ch)
        character = str(ch.get("character") or select_character(combined, theme_name))
        prop = str(ch.get("prop") or select_prop(combined, theme_name))
        subject = str(ch.get("cutaway_subject") or select_cutaway_subject(combined, prop=prop, theme_name=theme_name))

        explicit_3d = str(ch.get("model_3d") or "").strip()
        model_3d_info = (
            resolve_model_3d(explicit_3d or subject, cutaway_subject=subject, job_id=job_id)
            if (enable_3d and resolve_model_3d is not None)
            else {"model_3d_key": "", "model_3d_path": "", "has_glb": False}
        )
        can_use_3d = bool(enable_3d and used_3d_count < 2 and (explicit_3d or model_3d_info.get("model_3d_key")))

        if ch.get("shot_type"):
            shot_type = str(ch["shot_type"]).strip()
        elif idx == n - 1 and n > 1:
            shot_type = "cta_endcard"
        elif idx == 0:
            shot_type = "3d_cutaway_stage" if can_use_3d else "25d_xray_cutaway"
        elif explicit_3d and can_use_3d:
            shot_type = "3d_cutaway_stage"
        elif chart_data is not None or any(k in low for k in ("₹", "%", "लाख", "कोटी")):
            shot_type = "2d_data_chart" if (currency_alt % 2 == 0 and chart_data is not None) else "25d_zoom_loupe"
            currency_alt += 1
        elif any(k in low for k in ("कसे", "कार्यपद्धती", "आत", "रचना", "mechanism", "inside", "how")):
            shot_type = "25d_xray_cutaway"
        elif any(k in low for k in ("कागदपत्र", "पात्रता", "अटी", "नियम", "दस्तऐवज", "document", "eligib", "fine print")):
            shot_type = "25d_zoom_loupe"
        elif any(k in low for k in ("पायरी", "टप्पे", "step", "sequence", "breakdown")) or (
            isinstance(ch.get("steps"), list) and len(ch["steps"]) >= 3
        ):
            shot_type = "25d_rapid_breakdown"
        elif can_use_3d and subject in ("vault_finance", "agri_farm_shed", "bank_flow", "machine_gear"):
            shot_type = "3d_cutaway_stage"
        else:
            cycle = ("25d_xray_cutaway", "25d_zoom_loupe", "25d_rapid_breakdown")
            shot_type = cycle[rot_alt % len(cycle)]
            rot_alt += 1

        if idx > 0 and idx < n - 1 and shot_type == planned[-1]["shot_type"]:
            shot_type = "25d_zoom_loupe" if shot_type != "25d_zoom_loupe" else "25d_rapid_breakdown"

        if shot_type == "3d_cutaway_stage":
            used_3d_count += 1

        lottie_req = str(ch.get("lottie_asset") or "").strip() or ("subscribe_cta" if shot_type == "cta_endcard" else "")
        lottie_info = resolve_lottie_asset(lottie_asset=lottie_req or None, prop=prop, job_id=job_id)
        est_dur = float(ch.get("duration") or max(3.5, min(10.0, len(narration.split()) * 0.42)))
        beats = build_scene_beats({**ch, "steps": steps or [heading], "scene": heading}, est_dur, shot_type)

        planned.append(
            {
                **ch,
                "index": idx,
                "scene": heading,
                "marathi_narration": narration,
                "shot_type": shot_type,
                "character": character,
                "prop": prop,
                "cutaway_subject": subject,
                "beats": beats,
                "model_3d_key": model_3d_info.get("model_3d_key", subject) if shot_type == "3d_cutaway_stage" else "",
                "model_3d_path": model_3d_info.get("model_3d_path", "") if shot_type == "3d_cutaway_stage" else "",
                "lottie_path": lottie_info.get("lottie_path", ""),
                "lottie_key": lottie_info.get("lottie_key", ""),
                "lottie_loop": bool(ch.get("lottie_loop", True)),
                "chart_data": chart_data,
                "steps": steps if steps else [heading],
            }
        )

    return planned


def resolve_ugc_config(
    payload: dict,
    data: dict,
    script_data: dict,
    brand_kit: dict | None = None,
) -> dict:
    """Resolve ugc_config from payload/data/script or brand_kit.ugc_clone."""
    cfg: dict = {}
    for src in (script_data, data, payload):
        if isinstance(src, dict) and isinstance(src.get("ugc_config"), dict) and src["ugc_config"]:
            cfg = dict(src["ugc_config"])
            break
    if not cfg:
        bk_raw = (payload.get("brand_kit") if isinstance(payload, dict) else None) or {}
        if isinstance(bk_raw, dict) and isinstance(bk_raw.get("ugc_clone"), dict):
            cfg = dict(bk_raw["ugc_clone"])
        elif isinstance(brand_kit, dict) and isinstance(brand_kit.get("ugc_clone"), dict):
            cfg = dict(brand_kit["ugc_clone"])

    return {
        "primary_avatar": dict(cfg.get("primary_avatar") or {}) if isinstance(cfg.get("primary_avatar"), dict) else {},
        "secondary_avatar": dict(cfg.get("secondary_avatar") or {}) if isinstance(cfg.get("secondary_avatar"), dict) else {},
        "default_layout": str(cfg.get("default_layout") or "smart_mix").strip().lower(),
        "split_ratio": float(cfg.get("split_ratio") or 0.45),
        "max_avatar_seconds": cfg.get("max_avatar_seconds", 20.0),
        "fal_api_key_ref": str(cfg.get("fal_api_key_ref") or "").strip(),
        "fal_api_key": str(cfg.get("fal_api_key") or "").strip(),
    }


def plan_ugc_clone_shots(
    chapters: list[dict],
    theme_name: str,
    ugc_config: dict | None = None,
    job_id: str = "default",
) -> list[dict]:
    """Plan Smart Mix / Duo Banter ugc_clone shots with max_avatar_seconds budget guard."""
    if not chapters:
        return []

    from engine.ugc_clone import clamp_max_avatar_seconds

    cfg = ugc_config if isinstance(ugc_config, dict) else {}
    max_avatar_sec = clamp_max_avatar_seconds(cfg)
    has_secondary = bool(isinstance(cfg.get("secondary_avatar"), dict) and cfg["secondary_avatar"].get("media_url"))
    default_layout = str(cfg.get("default_layout") or "smart_mix").strip().lower()

    n = len(chapters)
    planned: list[dict] = []
    used_avatar_sec = 0.0
    mid_alt = 0
    prev_slot = ""

    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"प्रकरण {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
        combined = f"{heading} {narration}"
        low = combined.lower()
        steps = extract_steps_from_scene(ch)
        chart_data = extract_chart_data(ch)
        character = str(ch.get("character") or select_character(combined, theme_name))
        prop = str(ch.get("prop") or select_prop(combined, theme_name))
        subject = str(ch.get("cutaway_subject") or select_cutaway_subject(combined, prop=prop, theme_name=theme_name))
        speaker_slot = str(ch.get("speaker_slot") or "primary").strip().lower()
        if speaker_slot not in ("primary", "secondary"):
            speaker_slot = "primary"

        est_dur = float(ch.get("duration") or max(3.0, min(9.0, len(narration.split()) * 0.42)))
        is_cta = idx == n - 1 and n > 1
        is_currency_scene = chart_data is not None or any(k in low for k in ("₹", "%", "लाख", "कोटी"))

        explicit_layout = str(ch.get("ugc_layout") or "").strip().lower()
        if explicit_layout in ("ugc_fullscreen", "fullscreen"):
            desired_layout = "fullscreen"
        elif explicit_layout in ("ugc_split_screen", "split_screen", "split"):
            desired_layout = "split_screen"
        elif explicit_layout == "proof_only":
            desired_layout = "proof_only"
        elif default_layout in ("fullscreen", "split_screen", "proof_only"):
            desired_layout = default_layout
        elif idx == 0:
            desired_layout = "fullscreen"
        elif is_cta:
            desired_layout = "fullscreen"
        elif is_currency_scene and chart_data is not None:
            desired_layout = "proof_only"
        elif has_secondary and prev_slot and speaker_slot != prev_slot:
            desired_layout = "fullscreen"
        else:
            desired_layout = "split_screen" if (mid_alt % 2 == 0) else "proof_only"
            mid_alt += 1

        # Enforce max_avatar_seconds budget cap on non-CTA scenes (and CTA if totally exhausted)
        if desired_layout in ("fullscreen", "split_screen"):
            if used_avatar_sec + est_dur > max_avatar_sec and not (idx == 0 and max_avatar_sec > 0):
                desired_layout = "proof_only"
            else:
                used_avatar_sec += est_dur

        if desired_layout == "fullscreen":
            shot_type = "ugc_fullscreen"
        elif desired_layout == "split_screen":
            shot_type = "ugc_split_screen"
        else:
            if is_cta:
                shot_type = "cta_endcard"
            elif chart_data is not None:
                shot_type = "2d_data_chart"
            else:
                shot_type = "25d_xray_cutaway"

        lottie_req = str(ch.get("lottie_asset") or "").strip() or ("subscribe_cta" if is_cta else "")
        lottie_info = resolve_lottie_asset(lottie_asset=lottie_req or None, prop=prop, job_id=job_id)
        beats = build_scene_beats({**ch, "steps": steps or [heading], "scene": heading}, est_dur, shot_type)
        prev_slot = speaker_slot

        planned.append(
            {
                **ch,
                "index": idx,
                "scene": heading,
                "marathi_narration": narration,
                "shot_type": shot_type,
                "ugc_layout": desired_layout,
                "speaker_slot": speaker_slot,
                "product_media_url": str(ch.get("product_media_url") or "").strip(),
                "character": character,
                "prop": prop,
                "cutaway_subject": subject,
                "beats": beats,
                "lottie_path": lottie_info.get("lottie_path", ""),
                "lottie_key": lottie_info.get("lottie_key", ""),
                "lottie_loop": bool(ch.get("lottie_loop", True)),
                "chart_data": chart_data,
                "steps": steps if steps else [heading],
                "avatar_budget_used_sec": round(used_avatar_sec, 2),
            }
        )

    return planned
