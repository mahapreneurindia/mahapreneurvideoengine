"""Dynamic broadcast visual themes and smart auto-selection."""

THEMES: dict[str, dict] = {
    "govt_scheme": {
        "name": "govt_scheme",
        "bg_top": (11, 31, 58),       # Deep Navy #0B1F3A
        "bg_bottom": (7, 20, 40),
        "accent": (245, 158, 11),     # Saffron-Gold #F59E0B
        "text": (255, 255, 255),
        "card_bg": (15, 39, 72),
        "card_border": (245, 158, 11, 185),
        "grid_rgba": (245, 158, 11, 20),
        "path_rgba": (245, 158, 11, 120),
        "header_pill": "शासकीय योजना अपडेट",
        "stat_bg": (245, 158, 11),
        "stat_fg": (11, 31, 58),
    },
    "agri_fresh": {
        "name": "agri_fresh",
        "bg_top": (15, 61, 46),       # Deep Emerald #0F3D2E
        "bg_bottom": (9, 38, 28),
        "accent": (34, 197, 94),      # Leaf Green #22C55E
        "text": (254, 252, 232),      # Warm Cream #FEFCE8
        "card_bg": (18, 72, 54),
        "card_border": (34, 197, 94, 185),
        "grid_rgba": (254, 252, 232, 18),
        "path_rgba": (34, 197, 94, 120),
        "header_pill": "कृषी व ग्रामीण विकास",
        "stat_bg": (34, 197, 94),
        "stat_fg": (9, 38, 28),
    },
    "business_pro": {
        "name": "business_pro",
        "bg_top": (17, 24, 39),       # Charcoal #111827
        "bg_bottom": (9, 13, 22),
        "accent": (20, 184, 166),     # Electric Teal #14B8A6
        "text": (248, 250, 252),
        "card_bg": (24, 33, 52),
        "card_border": (20, 184, 166, 180),
        "grid_rgba": (20, 184, 166, 18),
        "path_rgba": (245, 158, 11, 120),
        "header_pill": "व्यवसाय व उद्योग मार्गदर्शन",
        "stat_bg": (245, 158, 11),    # Amber stat highlights
        "stat_fg": (17, 24, 39),
    },
    "breaking_news": {
        "name": "breaking_news",
        "bg_top": (15, 23, 42),       # Dark Slate #0F172A
        "bg_bottom": (7, 10, 19),
        "accent": (220, 38, 38),      # Alert Crimson #DC2626
        "text": (250, 204, 21),       # High-contrast Yellow #FACC15
        "card_bg": (24, 32, 54),
        "card_border": (220, 38, 38, 200),
        "grid_rgba": (250, 204, 21, 18),
        "path_rgba": (220, 38, 38, 130),
        "header_pill": "ब्रेकिंग अपडेट",
        "stat_bg": (250, 204, 21),
        "stat_fg": (15, 23, 42),
    },
}

# Backward-compatible aliases
THEMES["Documentary"] = {**THEMES["govt_scheme"], "name": "Documentary"}
THEMES["Product Ad"] = {**THEMES["business_pro"], "name": "Product Ad"}

BROADCAST_THEME_KEYS = ("govt_scheme", "agri_fresh", "business_pro", "breaking_news")


def select_theme(
    explicit_theme: str | None = None,
    title: str = "",
    brand_name: str = "",
    chapters: list[dict] | None = None,
) -> tuple[str, dict]:
    """Select one of the 4 broadcast themes explicitly or via smart keyword matching."""
    if explicit_theme:
        cleaned = str(explicit_theme).strip()
        if cleaned in THEMES:
            return cleaned, dict(THEMES[cleaned])
        lower_c = cleaned.lower().replace(" ", "_")
        if lower_c in THEMES:
            return lower_c, dict(THEMES[lower_c])

    blob_parts = [title or "", brand_name or ""]
    if chapters:
        for ch in chapters[:4]:
            if isinstance(ch, dict):
                blob_parts.append(str(ch.get("scene") or ""))
                blob_parts.append(str(ch.get("marathi_narration") or ""))
    blob = " ".join(blob_parts).lower()

    if any(k in blob for k in ("breaking", "urgent", "alert", "ब्रेकिंग", "ताज्या", "महत्त्वाची बातमी")):
        return "breaking_news", dict(THEMES["breaking_news"])
    if any(k in blob for k in ("pmegp", "gr ", "gr#", "yojana", "scheme", "योजना", "शासन", "अनुदान", "सबसिडी")):
        return "govt_scheme", dict(THEMES["govt_scheme"])
    if any(k in blob for k in ("nizerna", "farm", "dairy", "agri", "milk", "cow", "गोशाळा", "शेतकरी", "दूध", "फार्म", "शेती")):
        return "agri_fresh", dict(THEMES["agri_fresh"])
    if any(k in blob for k in ("loan", "business", "udyog", "startup", "कर्ज", "व्यवसाय", "उद्योग", "प्रकल्प")):
        return "business_pro", dict(THEMES["business_pro"])

    return "business_pro", dict(THEMES["business_pro"])
