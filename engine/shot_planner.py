"""Dynamic 2D Explainer Animation shot planner, character & prop selector."""

import re

_NUMBER_STAT_RE = re.compile(
    r"(₹\s*[\d,.\u0966-\u096F]+|[\d,.\u0966-\u096F]+\s*(?:%|टक्के|लाख|कोटी))",
    re.IGNORECASE,
)


def resolve_render_style(payload: dict, data: dict, script_data: dict) -> str:
    """Resolve render_style ('hybrid' | 'broll' | '2d_animation'), supporting theme=='2d_explainer'."""
    for src in (script_data, data, payload):
        if isinstance(src, dict):
            rs = str(src.get("render_style") or "").strip().lower()
            if rs in ("hybrid", "broll", "2d_animation"):
                return rs
            th = str(src.get("theme") or "").strip().lower()
            if th == "2d_explainer":
                return "2d_animation"
    return "hybrid"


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


def plan_2d_shots(chapters: list[dict], theme_name: str) -> list[dict]:
    """Route chapters dynamically across 2D vector shot archetypes without repeating adjacent types."""
    n = len(chapters)
    planned: list[dict] = []
    story_alt = 0

    for idx, ch in enumerate(chapters):
        heading = str(ch.get("scene") or ch.get("title") or f"प्रकरण {idx + 1}").strip()
        narration = str(ch.get("marathi_narration") or ch.get("narration") or ch.get("script") or "").strip()
        combined = f"{heading} {narration}"
        steps = extract_steps_from_scene(ch)

        if idx == 0:
            shot_type = "2d_character_presenter"
        elif idx == n - 1 and n > 1:
            shot_type = "cta_endcard"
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

        planned.append(
            {
                **ch,
                "index": idx,
                "scene": heading,
                "marathi_narration": narration,
                "shot_type": shot_type,
                "character": character,
                "prop": prop,
                "steps": steps if steps else [heading],
            }
        )

    return planned
