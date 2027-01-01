import asyncio
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import requests


SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
DEFAULT_SARVAM_SPEAKER = "kavya"
DEFAULT_SARVAM_MODEL = "bulbul:v3"
V4_SARVAM_MODEL = "bulbul:v4-flash"
MODEL_VALID_VOICES: dict[str, set[str]] = {
    "bulbul:v3": {
        # Male (23)
        "shubh", "aditya", "rahul", "rohan", "amit", "dev", "ratan", "varun",
        "manan", "sumit", "kabir", "aayan", "ashutosh", "advait", "anand",
        "tarun", "sunny", "mani", "gokul", "vijay", "mohit", "rehan", "soham",
        # Female (14)
        "ritu", "priya", "neha", "pooja", "simran", "kavya", "ishita",
        "shreya", "roopa", "tanya", "shruti", "suhani", "kavitha", "rupali",
    },
    "bulbul:v4-flash": {
        "shubh", "ritu", "kavya", "priya", "meera", "amelia", "rohan",
    },
}
CLASSIC_V3_SPEAKERS = MODEL_VALID_VOICES["bulbul:v3"]
LEGACY_VOICE_TO_V3: dict[str, str] = {
    "abhilash": "shubh",
    "anushka": "ritu",
    "manisha": "kavya",
    "vidya": "ritu",
}
DEFAULT_TTS_PROVIDER = "edge_tts"
DEFAULT_EDGE_VOICE = "mr-IN-AarohiNeural"
MAX_SARVAM_CHUNK_CHARS = 480
DEFAULT_SPEAKER_VOICES: dict[str, str] = {"host": "shubh", "expert": "ritu"}

SUPPORTED_EDGE_VOICES: tuple[str, ...] = (
    "en-IN-NeerjaExpressiveNeural",
    "en-IN-NeerjaNeural",
    "en-IN-PrabhatNeural",
    "hi-IN-SwaraNeural",
    "hi-IN-MadhurNeural",
    "mr-IN-AarohiNeural",
    "mr-IN-ManoharNeural",
)
_EDGE_VOICE_ID_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-[A-Za-z]+Neural$")

_EDGE_VOICES: dict[str, dict[str, str]] = {
    "en": {"male": "en-IN-PrabhatNeural", "female": "en-IN-NeerjaNeural"},
    "hi": {"male": "hi-IN-MadhurNeural", "female": "hi-IN-SwaraNeural"},
    "mr": {"male": "mr-IN-ManoharNeural", "female": "mr-IN-AarohiNeural"},
}

_FEMALE_HINT_NAMES = {
    "female", "f", "woman", "ritu", "kavya", "priya", "meera", "pavithra",
    "maitreyi", "diya", "misha", "maya", "arya", "amelia", "anushka",
    "manisha", "vidya", "neerja", "swara", "aarohi", "expert",
}

_LANG_TTS_PROFILES: dict[str, tuple[str, str, str]] = {
    "en": ("en-IN", "shubh", "en-IN-PrabhatNeural"),
    "hi": ("hi-IN", "ritu", "hi-IN-MadhurNeural"),
    "mr": ("mr-IN", "kavya", "mr-IN-AarohiNeural"),
}


_EDGE_DEFAULT_BY_LANG: dict[str, str] = {
    "en": "en-IN-NeerjaExpressiveNeural",
    "hi": "hi-IN-SwaraNeural",
    "mr": "mr-IN-AarohiNeural",
}
_EDGE_FALLBACKS_BY_LANG: dict[str, tuple[str, ...]] = {
    "en": ("en-IN-NeerjaNeural", "en-IN-PrabhatNeural", "en-US-AriaNeural"),
    "hi": ("hi-IN-SwaraNeural", "hi-IN-MadhurNeural"),
    "mr": ("mr-IN-AarohiNeural", "mr-IN-ManoharNeural"),
}


def _collect_tts_sources(payload_or_config: dict[str, Any] | None) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    if not isinstance(payload_or_config, dict):
        return sources
    sources.append(payload_or_config)
    nested_keys = ("script_data", "data", "job_config", "course_meta", "brand_kit")
    cp = payload_or_config.get("client_payload") if isinstance(payload_or_config.get("client_payload"), dict) else None
    if cp:
        sources.append(cp)
        for nested in nested_keys:
            sub = cp.get(nested)
            if isinstance(sub, dict):
                sources.append(sub)
    for nested in nested_keys:
        sub = payload_or_config.get(nested)
        if isinstance(sub, dict):
            sources.append(sub)
    return sources


def is_valid_edge_voice_id(voice_id: str | None) -> bool:
    """Return True if voice_id matches Azure/Edge Neural voice ID pattern."""
    return bool(voice_id and _EDGE_VOICE_ID_RE.match(str(voice_id).strip()))


def _edge_voice_matches_lang(voice_id: str | None, short_lang: str) -> bool:
    if not is_valid_edge_voice_id(voice_id):
        return False
    return str(voice_id).strip().lower().startswith(f"{short_lang}-")


def resolve_tts_provider(payload_or_config: dict[str, Any] | str | None = None) -> str:
    """Normalize TTS provider to 'edge_tts' (default) or 'sarvam' with zero accidental paid calls."""
    if isinstance(payload_or_config, str):
        raw = payload_or_config.strip().lower()
        if raw in ("sarvam", "sarvam_ai"):
            return "sarvam"
        return "edge_tts"

    for src in _collect_tts_sources(payload_or_config):
        for key in ("tts_provider", "ttsProvider", "voice_provider", "voiceProvider"):
            val = str(src.get(key) or "").strip().lower()
            if val in ("sarvam", "sarvam_ai"):
                return "sarvam"
            if val in ("edge-tts", "edge_tts", "edge"):
                return "edge_tts"

    env_val = (os.environ.get("TTS_PROVIDER") or "").strip().lower()
    if env_val in ("sarvam", "sarvam_ai"):
        return "sarvam"
    return "edge_tts"


def resolve_edge_prosody(
    scene_role: str = "",
    chapter_idx: int = 0,
    total_chapters: int = 1,
    text: str = "",
    enabled: bool = True,
) -> tuple[str, str]:
    """Return beat-aware (rate, pitch) prosody tuple for edge_tts.Communicate()."""
    if not enabled:
        return ("+0%", "+0Hz")
    role_low = str(scene_role or "").strip().lower()
    txt_clean = str(text or "").strip()

    if chapter_idx == 0 or re.search(r"\b(hook|intro|opener|opening)\b", role_low):
        return ("+4%", "+2Hz")
    if (
        (total_chapters > 1 and chapter_idx == total_chapters - 1)
        or re.search(r"\b(takeaway|summary|action|outro|closing|next)\b", role_low)
        or txt_clean.endswith("?")
    ):
        return ("-2%", "+2Hz")
    if re.search(r"\b(case|example|story|scenario|build|check|checklist|step|apply|practice|audit)\b", role_low):
        return ("+1%", "+1Hz")
    return ("-4%", "-1Hz")


def resolve_edge_voice(
    language: str = "en",
    voice_gender: str | None = None,
    speaker: str | None = None,
    edge_voice: str | None = None,
    payload_or_config: dict[str, Any] | None = None,
) -> str:
    """Resolve Indian edge-tts neural voice with per-language edge_voices map & strict locale guard."""
    short = (language or "en").split("-")[0].strip().lower()
    if short not in _EDGE_VOICES:
        short = "en"

    saw_mismatch = False
    # 1. Explicit edge_voice argument
    if edge_voice and is_valid_edge_voice_id(edge_voice):
        if _edge_voice_matches_lang(edge_voice, short):
            return str(edge_voice).strip()
        saw_mismatch = True

    # 2. Explicit speaker argument (if Azure/Edge neural voice ID)
    if speaker and is_valid_edge_voice_id(speaker):
        if _edge_voice_matches_lang(speaker, short):
            return str(speaker).strip()
        saw_mismatch = True

    # 3. Config/payload lookup: edge_voice/edgeVoice -> edge_voices[lang]/edgeVoices[lang] -> voice_id/voiceId
    if isinstance(payload_or_config, dict):
        sources = _collect_tts_sources(payload_or_config)
        for src in sources:
            for key in ("edge_voice", "edgeVoice"):
                cand = src.get(key)
                if cand and is_valid_edge_voice_id(cand):
                    if _edge_voice_matches_lang(cand, short):
                        return str(cand).strip()
                    saw_mismatch = True
        for src in sources:
            for map_key in ("edge_voices", "edgeVoices"):
                vmap = src.get(map_key)
                if isinstance(vmap, dict):
                    cand = vmap.get(short) or vmap.get(str(language or "").strip().lower())
                    if cand and is_valid_edge_voice_id(cand):
                        if _edge_voice_matches_lang(cand, short):
                            return str(cand).strip()
                        saw_mismatch = True
        for src in sources:
            for key in ("voice_id", "voiceId"):
                cand = src.get(key)
                if cand and is_valid_edge_voice_id(cand):
                    if _edge_voice_matches_lang(cand, short):
                        return str(cand).strip()
                    saw_mismatch = True

    if saw_mismatch:
        return _EDGE_DEFAULT_BY_LANG[short]

    g = (voice_gender or "").strip().lower()
    if g not in ("male", "female"):
        sp = (speaker or "").strip().lower()
        if sp in _FEMALE_HINT_NAMES or "female" in sp or ("neural" in sp and any(fn in sp for fn in ("neerja", "swara", "aarohi"))):
            g = "female"
        elif sp:
            g = "male"
        else:
            return _EDGE_DEFAULT_BY_LANG[short]
    return _EDGE_VOICES[short][g]

sarvam_quota_exhausted: bool = False
LAST_SARVAM_REASON: str = "none"
LAST_RULES_TOTAL: int = 0
LAST_TENANT_RULES_TOTAL: int = 0
LAST_RULES_SKIPPED: int = 0
PINNED_EDGE_VOICE: str | None = None
LAST_EDGE_VOICE_USED: str = ""


def reset_edge_voice_lock() -> None:
    """Reset sticky per-job edge-tts fallback voice state at job start."""
    global PINNED_EDGE_VOICE, LAST_EDGE_VOICE_USED
    PINNED_EDGE_VOICE = None
    LAST_EDGE_VOICE_USED = ""


def get_pinned_edge_voice() -> str | None:
    """Return the pinned fallback edge-tts voice for the current job, if switched."""
    return PINNED_EDGE_VOICE


def get_last_edge_voice_used() -> str:
    """Return the edge-tts voice that succeeded on the most recent synthesis call."""
    return LAST_EDGE_VOICE_USED


def is_sarvam_quota_exhausted() -> bool:
    """Return True if any Sarvam TTS/STT call returned HTTP 402 in this job."""
    return bool(sarvam_quota_exhausted)


def mark_sarvam_quota_exhausted(reason: str = "") -> None:
    """Trip the per-job Sarvam 402 circuit breaker once and record telemetry fallback."""
    global sarvam_quota_exhausted
    if not sarvam_quota_exhausted:
        sarvam_quota_exhausted = True
        print(f"[SarvamCircuitBreaker] HTTP 402 quota exhausted ({reason}); switching remaining TTS/STT to edge-tts.", flush=True)
    try:
        from engine.telemetry import add_fallback
        add_fallback("sarvam_quota_exhausted_edge_tts_fallback")
    except Exception:
        pass


def resolve_sarvam_language_and_voice(
    language: str | None = None,
    speaker: str | None = None,
) -> tuple[str, str, str]:
    """Map EN/HI/MR or BCP-47 tag to (target_language_code, default_speaker, edge_voice)."""
    low = (language or "mr-IN").strip().lower()
    if low in ("en", "en-in", "english"):
        code, def_sp, edge_v = _LANG_TTS_PROFILES["en"]
    elif low in ("hi", "hi-in", "hindi"):
        code, def_sp, edge_v = _LANG_TTS_PROFILES["hi"]
    else:
        code, def_sp, edge_v = _LANG_TTS_PROFILES["mr"]
    sp = (speaker or "").strip() or def_sp
    return code, sp, edge_v


def resolve_scene_speaker(
    scene_speaker: str | None = None,
    speaker_voices: dict | None = None,
    fallback_speaker: str | None = None,
) -> tuple[str, str]:
    """Map scene speaker role ('host' | 'expert') or explicit name to (role, sarvam_speaker)."""
    raw = str(scene_speaker or "").strip()
    role_key = raw.lower()
    voices = dict(DEFAULT_SPEAKER_VOICES)
    if isinstance(speaker_voices, dict):
        for k, v in speaker_voices.items():
            if str(k).strip() and str(v or "").strip():
                voices[str(k).strip().lower()] = str(v).strip()
    if role_key in ("host", "expert"):
        return role_key, voices.get(role_key, DEFAULT_SPEAKER_VOICES[role_key])
    if raw:
        return "", raw
    return "host" if isinstance(speaker_voices, dict) and speaker_voices else "", (
        fallback_speaker or os.environ.get("SARVAM_SPEAKER") or DEFAULT_SARVAM_SPEAKER
    )

_MARATHI_LATIN_MAP: dict[str, str] = {
    "agro": "ॲग्रो",
    "cmegp": "सीएमईजीपी",
    "pmegp": "पीएमईजीपी",
    "dpr": "डीपीआर",
    "msme": "एमएसएमई",
    "udyam": "उद्यम",
    "pan": "पॅन",
    "aadhaar": "आधार",
    "aadhar": "आधार",
    "online": "ऑनलाइन",
    "portal": "पोर्टल",
    "bank": "बँक",
    "loan": "लोन",
    "subsidy": "सबसिडी",
    "mahapreneur": "महाप्रेन्युअर",
    "nizerna": "निझर्ना",
    "gst": "जीएसटी",
    "kyc": "केवायसी",
    "emi": "ईएमआय",
    "roi": "आरओआय",
}
_MARATHI_LATIN_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in _MARATHI_LATIN_MAP) + r")\b",
    re.IGNORECASE,
)

_HINDI_ACRONYM_MAP: dict[str, str] = {
    "cmegp": "सीएमईजीपी",
    "pmegp": "पीएमईजीपी",
    "dpr": "डीपीआर",
    "gst": "जीएसटी",
    "msme": "एमएसएमई",
    "roi": "आरओआय",
    "kyc": "केवायसी",
    "emi": "ईएमआई",
    "pan": "पैन",
    "aadhaar": "आधार",
    "aadhar": "आधार",
    "udyam": "उद्यम",
    "agro": "एग्रो",
}
_HINDI_ACRONYM_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in _HINDI_ACRONYM_MAP) + r")\b",
    re.IGNORECASE,
)


_PHONETIC_DICT_PATH = Path(__file__).resolve().parent.parent / "engine" / "phonetic_dict.json"
_PHONETIC_DICT_CACHE: dict | None = None


def _load_phonetic_dict() -> dict:
    """Load and cache engine/phonetic_dict.json."""
    global _PHONETIC_DICT_CACHE
    if _PHONETIC_DICT_CACHE is None:
        try:
            _PHONETIC_DICT_CACHE = json.loads(_PHONETIC_DICT_PATH.read_text(encoding="utf-8"))
        except Exception:
            _PHONETIC_DICT_CACHE = {}
    return _PHONETIC_DICT_CACHE


def transliterate_marathi_text(text: str) -> str:
    """Transliterate common English/Latin brand and scheme words into Devanagari for Marathi."""
    if not text:
        return ""
    return _MARATHI_LATIN_RE.sub(lambda m: _MARATHI_LATIN_MAP.get(m.group(1).lower(), m.group(0)), text)


_INDIC_SCRIPT_RE = re.compile(r"[\u0900-\u0D7F]")


def _apply_word_map(text: str, mapping: dict[str, str], *, skip_indic: bool = False, is_tenant: bool = False) -> str:
    """Apply longest-first, word-boundary-safe replacements for ASCII and Unicode tokens."""
    global LAST_RULES_TOTAL, LAST_TENANT_RULES_TOTAL, LAST_RULES_SKIPPED
    if not mapping:
        return text
    out = text
    skipped = 0
    total_non_empty = 0
    for src in sorted(mapping.keys(), key=len, reverse=True):
        raw_dst = mapping[src]
        if raw_dst is None:
            continue
        dst = str(raw_dst)
        if not src or not dst.strip():
            continue
        total_non_empty += 1
        if skip_indic and _INDIC_SCRIPT_RE.search(dst):
            skipped += 1
            continue
        if re.fullmatch(r"[A-Za-z0-9_.-]+", src):
            out = re.sub(rf"\b{re.escape(src)}\b", dst, out, flags=re.IGNORECASE)
        else:
            out = out.replace(src, dst)
    if is_tenant:
        LAST_TENANT_RULES_TOTAL += total_non_empty
    else:
        LAST_RULES_TOTAL += total_non_empty
    if skipped > 0:
        LAST_RULES_SKIPPED += skipped
        print(f"[TTS-RuleSkipped] lang=en skipped_non_latin={skipped}", flush=True)
    return out


def normalize_text_for_tts(
    text: str,
    language: str = "mr",
    custom_overrides: list[Any] | dict[str, str] | None = None,
    brand_name: str = "",
    brand_pronunciation: str = "",
) -> str:
    """Normalize symbols, acronyms, and vocabulary via phonetic_dict.json + per-tenant overrides (TTS-only)."""
    if not text:
        return ""
    lang = (language or "mr").split("-")[0].strip().lower()
    is_english = lang == "en"
    pdict = _load_phonetic_dict()
    lang_cfg = pdict.get(lang) if isinstance(pdict.get(lang), dict) else {}

    out = text
    # 0. Clause pause normalization (protect time like 10:30, keep em-dash/colon/semicolon breath pauses)
    out = re.sub(r"(?<!\d)\s*[:;]\s*(?!\d)", ", ", out)
    out = out.replace("—", ", ").replace("--", ", ")
    out = re.sub(r"\s*,\s*,+", ", ", out)
    out = re.sub(r"\s+,", ",", out)
    # 0b. Normalize financial/academic year ranges (e.g. "2011-12" -> "2011 to 12") so TTS never speaks "dash"
    out = re.sub(
        r"\b((?:19|20)\d{2})\s*[-–—]\s*(\d{2}|\d{4})\b",
        r"\1 to \2" if is_english else r"\1 \2",
        out,
    )
    # 1. Symbols & units (strictly before digits for Rs./₹ so 'understanding'/'first'/'numbers' are never corrupted)
    if lang == "mr":
        out = re.sub(r"\s*%", " टक्के", out)
        out = re.sub(r"(?i)\bRs\.?\s*(?=\d)", "रुपये ", out)
        out = re.sub(r"₹\s*(?=\d)", "रुपये ", out)
        out = re.sub(r"(?<=[^\W\d_])\s*/\s*(?=[^\W\d_])", " किंवा ", out)
    elif lang == "hi":
        out = re.sub(r"\s*%", " प्रतिशत", out)
        out = re.sub(r"(?i)\bRs\.?\s*(?=\d)", "रुपये ", out)
        out = re.sub(r"₹\s*(?=\d)", "रुपये ", out)
        out = re.sub(r"(?<=[^\W\d_])\s*/\s*(?=[^\W\d_])", " या ", out)
    else:
        out = re.sub(r"(?i)\bRs\.?\s*(?=\d)", "Rupees ", out)
        out = re.sub(r"₹\s*(?=\d)", "Rupees ", out)
        out = re.sub(r"(\d+(?:\.\d+)?)\s*kcal\b", r"\1 kilocalories", out, flags=re.IGNORECASE)
        out = re.sub(r"\bkcal\b", "kilocalories", out, flags=re.IGNORECASE)
        out = re.sub(r"(\d+(?:\.\d+)?)\s*mg\b", r"\1 milligrams", out, flags=re.IGNORECASE)
        out = re.sub(r"(\d+(?:\.\d+)?)\s*kg\b", r"\1 kilograms", out, flags=re.IGNORECASE)
        out = re.sub(r"(\d+(?:\.\d+)?)\s*g\b", r"\1 grams", out, flags=re.IGNORECASE)
        out = re.sub(r"(\d+(?:\.\d+)?)\s*°\s*C\b", r"\1 degrees Celsius", out, flags=re.IGNORECASE)
        out = re.sub(r"\s*%", " percent", out)
        out = re.sub(r"\bpH\b", "P H", out)
        out = re.sub(r"\bSOP\b", "S O P", out)
        out = re.sub(r"\bFSSAI\b", "F S S A I", out)
        # Pronounce letter "A" as "Ay" in Vit/Grade/Class/Type contexts (leaves normal article "a" untouched)
        out = re.sub(r"\b(Vitamins?|Grade|Class|Type)\s+A\b", r"\1 Ay", out)
        # Context-gated English homographs (strictly narrow; leaves '30 minute timer' and 'lead pipe' untouched)
        out = re.sub(
            r"\bminute\s+(?=(?:[a-z]+\s+)?(?:crystals?|particles?|traces?|amounts?|details?|cracks?|pores?|bubbles?|fragments?|quantities|fractions?|changes?|errors?|differences?|gaps?|drops?|specks?|scales?|organisms?|defects?|droplets?)\b)",
            "my newt ",
            out,
            flags=re.IGNORECASE,
        )
        out = re.sub(
            r"\b(can|will|may|could|would|might|should|to)\s+lead(?=\s+(?:to|a|an|the|into|in|your|our|their)\b)",
            r"\1 leed",
            out,
            flags=re.IGNORECASE,
        )

    # 2. Per-tenant custom overrides take highest precedence over default dictionary
    if custom_overrides:
        try:
            from engine.pronunciation import apply_pronunciation_rules
            out = apply_pronunciation_rules(out, custom_overrides, language=language)
        except Exception:
            if isinstance(custom_overrides, dict):
                out = _apply_word_map(out, custom_overrides, skip_indic=is_english, is_tenant=True)

    # 2b. Optional brand_pronunciation or automatic CamelCase spacing (skip Indic overrides on English voices)
    b_name = str(brand_name or "").strip()
    b_pron = str(brand_pronunciation or "").strip()
    if b_pron.lower() in ("none", "null") or (is_english and _INDIC_SCRIPT_RE.search(b_pron)):
        b_pron = ""
    if b_name:
        has_custom = (
            isinstance(custom_overrides, dict)
            and any(
                str(k or "").strip().lower() == b_name.lower()
                and str(v or "").strip()
                and (not is_english or not _INDIC_SCRIPT_RE.search(str(v)))
                for k, v in custom_overrides.items()
            )
        ) or (
            isinstance(custom_overrides, list)
            and any(
                isinstance(r, dict)
                and str(r.get("match") or "").strip().lower() == b_name.lower()
                and str(r.get("say") or r.get("spoken") or r.get("to") or "").strip()
                and (not is_english or not _INDIC_SCRIPT_RE.search(str(r.get("say") or r.get("spoken") or r.get("to") or "")))
                for r in custom_overrides
            )
        )
        if b_pron:
            out = re.sub(rf"\b{re.escape(b_name)}\b", b_pron, out, flags=re.IGNORECASE)
        elif not has_custom and re.search(r"[a-z][A-Z]", b_name):
            spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", b_name)
            out = re.sub(rf"\b{re.escape(b_name)}\b", spaced, out)

    # 3. Language dictionary acronyms & vocabulary fixes
    acronyms = lang_cfg.get("acronyms") if isinstance(lang_cfg.get("acronyms"), dict) else {}
    vocab = lang_cfg.get("vocab") if isinstance(lang_cfg.get("vocab"), dict) else {}
    out = _apply_word_map(out, acronyms, skip_indic=is_english)
    out = _apply_word_map(out, vocab, skip_indic=is_english)

    return re.sub(r"\s+", " ", out).strip()


def _split_tts_chunks(text: str, max_chars: int = MAX_SARVAM_CHUNK_CHARS) -> list[str]:
    """Sentence/clause-aware chunking strictly <= max_chars (default 480 for Sarvam bulbul:v3 <= 500 cap)."""
    raw = (text or "").strip()
    if not raw:
        return []
    cleaned = re.sub(r"\s+", " ", raw).strip()
    if len(cleaned) <= max_chars:
        return [cleaned]

    # Protect decimals (71.7, 2.5) and common abbreviations before sentence splitting
    paragraphs = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n+", raw) if p.strip()]
    units: list[str] = []
    for para in paragraphs:
        if len(para) <= max_chars:
            units.append(para)
        else:
            prot = re.sub(r"(?<=\d)\.(?=\d)", "\x00", para)
            prot = re.sub(
                r"\b(e\.g|i\.e|Dr|Mr|Mrs|Ms|Prof|vs|No|Rs|U\.S|U\.K|etc)\.",
                lambda m: m.group(0).replace(".", "\x00"),
                prot,
                flags=re.IGNORECASE,
            )
            sents = [s.replace("\x00", ".").strip() for s in re.split(r"(?<=[।.!?])\s+", prot) if s.strip()]
            for s in sents:
                if len(s) <= max_chars:
                    units.append(s)
                else:
                    # Split overly long sentences at clause/comma boundaries first
                    clauses = [c.strip() for c in re.split(r"(?<=[,;:])\s+", s) if c.strip()]
                    units.extend(clauses)

    chunks: list[str] = []
    buf = ""
    for unit in units:
        if len(unit) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            sub = ""
            for w in unit.split(" "):
                if len(sub) + len(w) + 1 <= max_chars:
                    sub = f"{sub} {w}".strip()
                else:
                    if sub:
                        chunks.append(sub)
                    sub = w
            if sub:
                buf = sub
            continue

        if len(buf) + len(unit) + 1 <= max_chars:
            buf = f"{buf} {unit}".strip()
        else:
            if buf:
                chunks.append(buf)
            buf = unit
    if buf:
        chunks.append(buf)
    assert " ".join(chunks) == cleaned, f"TTS chunking mismatch: {len(' '.join(chunks))} != {len(cleaned)}"
    return chunks


def _probe_wav_duration(path: str) -> float:
    """Measure WAV duration via ffprobe."""
    if not path or not os.path.isfile(path):
        return 0.0
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", path],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return max(0.0, float(out))
    except Exception:
        return 0.0

_JSON_TECH_KEYS_RE = re.compile(
    r'\b(?:video_title|marathi_narration|narration|wiki_image_search|map_location|custom_image_url|chapters|branding|theme|scene|null)\b',
    re.IGNORECASE,
)


def sanitize_tts_text(text: str) -> str:
    """Strip accidental markdown fences, JSON braces/brackets, invisible chars, and technical keys."""
    if not text:
        return ""
    cleaned = re.sub(r"[\u200B-\u200F\uFEFF]", "", text)
    cleaned = re.sub(r"```(?:json)?", " ", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace("```", " ")
    # Convert spaced prose em/en-dashes to commas while keeping numeric ranges (6–10) untouched
    cleaned = re.sub(r"\s+[—–]\s+", ", ", cleaned)
    cleaned = re.sub(r"(?<!\d)[—–](?!\d)", " ", cleaned)
    cleaned = re.sub(r"[{}\[\]\"]", " ", cleaned)
    cleaned = _JSON_TECH_KEYS_RE.sub(" ", cleaned)
    # Preserve natural ',', ';', ':' pauses and clock times (10:30); collapse repeated punctuation only
    cleaned = re.sub(r",{2,}", ",", cleaned)
    cleaned = re.sub(r":{2,}", ":", cleaned)
    cleaned = re.sub(r";{2,}", ";", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _wav_rms_amplitude(path: str) -> float:
    """Compute RMS amplitude (16-bit PCM scale) via stdlib wave+struct (Python 3.13 safe)."""
    import math
    import struct
    import wave

    if not path or not os.path.isfile(path):
        return 0.0
    try:
        with wave.open(path, "rb") as wf:
            n_frames = wf.getnframes()
            if n_frames <= 0 or wf.getsampwidth() != 2:
                return 0.0
            # Sample up to ~2 seconds evenly for speed
            raw = wf.readframes(min(n_frames, 44100))
        count = len(raw) // 2
        if count <= 0:
            return 0.0
        samples = struct.unpack(f"<{count}h", raw[: count * 2])
        sq = sum(s * s for s in samples)
        return math.sqrt(sq / float(count))
    except Exception:
        return -1.0


def _edge_fallback_voices_for(primary_voice: str, lang: str | None = None) -> list[str]:
    v = str(primary_voice or DEFAULT_EDGE_VOICE).strip()
    if lang:
        short = str(lang).split("-")[0].strip().lower()
    elif "-" in v:
        short = v.split("-")[0].strip().lower()
    else:
        short = "en"
    if short not in _EDGE_FALLBACKS_BY_LANG:
        short = "en"
    cands = [v] if _edge_voice_matches_lang(v, short) else [_EDGE_DEFAULT_BY_LANG[short]]
    for fb in _EDGE_FALLBACKS_BY_LANG[short]:
        if fb.lower() != cands[0].lower() and fb.lower() not in [c.lower() for c in cands]:
            cands.append(fb)
    return cands


def _create_silence_wav(output_path: str, seconds: int = 3) -> str:
    """Generate a fallback silent WAV file."""
    subprocess.run(
        [
            "ffmpeg", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono",
            "-t", str(seconds), "-y", output_path,
        ],
        check=True,
    )
    return output_path


def _concat_wav_parts(chunk_paths: list[str], output_path: str) -> None:
    """Concatenate multiple WAV chunk files into output_path with 0.03s acrossfade."""
    if len(chunk_paths) == 1:
        if os.path.abspath(chunk_paths[0]) != os.path.abspath(output_path):
            subprocess.run(
                ["ffmpeg", "-i", chunk_paths[0], "-ar", "22050", "-ac", "1", "-c:a", "pcm_s16le", "-y", output_path],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        return
    if len(chunk_paths) <= 12:
        try:
            af_cmd = ["ffmpeg", "-y"]
            for cp in chunk_paths:
                af_cmd.extend(["-i", cp])
            filters = [f"[{i}:a]aresample=22050[a{i}]" for i in range(len(chunk_paths))]
            prev = "a0"
            for i in range(1, len(chunk_paths)):
                out_lbl = "aout" if i == len(chunk_paths) - 1 else f"ax{i}"
                filters.append(f"[{prev}][a{i}]acrossfade=d=0.03:c1=tri:c2=tri[{out_lbl}]")
                prev = out_lbl
            af_cmd.extend(["-filter_complex", ";".join(filters), "-map", f"[{prev}]", "-ar", "22050", "-ac", "1", "-c:a", "pcm_s16le", output_path])
            subprocess.run(af_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except Exception:
            pass
    list_file = f"{output_path}.parts.txt"
    with open(list_file, "w", encoding="utf-8") as lf:
        for cp in chunk_paths:
            lf.write(f"file '{os.path.abspath(cp)}'\n")
    try:
        subprocess.run(
            ["ffmpeg", "-f", "concat", "-safe", "0", "-i", list_file, "-ar", "22050", "-ac", "1", "-c:a", "pcm_s16le", "-y", output_path],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        if os.path.isfile(list_file):
            try:
                os.remove(list_file)
            except OSError:
                pass


def _synthesize_edge_tts(
    text: str,
    output_path: str,
    voice: str = DEFAULT_EDGE_VOICE,
    *,
    label: str = "audio",
    brand_name: str = "",
    rate: str = "+0%",
    pitch: str = "+0Hz",
    is_fallback: bool = False,
) -> bool:
    """Synthesize speech via edge-tts (<=480-char chunks when >500 chars) with rate/pitch prosody."""
    try:
        import edge_tts
    except ImportError:
        print("edge-tts package not installed; skipping edge-tts fallback.")
        return False

    global PINNED_EDGE_VOICE, LAST_EDGE_VOICE_USED
    words_json_path = f"{output_path}.words.json"
    final_text = str(text or "").strip()
    b_clean = str(brand_name or "").strip()
    if b_clean:
        b_spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", b_clean)
        has_brand = (
            b_clean.lower() in final_text.lower()
            or b_spaced.lower() in final_text.lower()
        )
    else:
        has_brand = False
    has_non_latin = bool(_INDIC_SCRIPT_RE.search(final_text))
    print(
        f"[TTS-Final] target={label} provider=edge-tts final_len={len(final_text)} "
        f"has_brand={has_brand} has_non_latin={has_non_latin}",
        flush=True,
    )
    import time

    chunks = (
        _split_tts_chunks(final_text, MAX_SARVAM_CHUNK_CHARS)
        if len(final_text) > 500
        else [final_text]
    )
    if not chunks:
        chunks = [final_text]

    primary_voice = str(voice or DEFAULT_EDGE_VOICE).strip()
    raw_cands = _edge_fallback_voices_for(primary_voice)
    if PINNED_EDGE_VOICE:
        voices_to_try = [PINNED_EDGE_VOICE] + [
            v for v in raw_cands if v.lower() != PINNED_EDGE_VOICE.lower() and v.lower() != primary_voice.lower()
        ]
    else:
        voices_to_try = raw_cands

    last_err = ""
    for cand_voice in voices_to_try:
        for attempt in range(1, 4):
            all_word_events: list[dict[str, Any]] = []
            part_wavs: list[str] = []
            chunk_offset_s = 0.0
            cand_ok = True
            try:
                for c_idx, chunk_txt in enumerate(chunks):
                    mp3_path = f"{output_path}.edge.{c_idx}.mp3"
                    part_wav = output_path if len(chunks) == 1 else f"{output_path}.edge_part{c_idx}.wav"
                    chunk_events: list[dict[str, Any]] = []
                    try:
                        async def _run(txt: str = chunk_txt, v: str = cand_voice, mp3_p: str = mp3_path, evs: list[dict[str, Any]] = chunk_events, r_val: str = rate, p_val: str = pitch) -> None:
                            try:
                                communicate = edge_tts.Communicate(txt, v, rate=r_val, pitch=p_val)
                            except TypeError:
                                communicate = edge_tts.Communicate(txt, v)
                            with open(mp3_p, "wb") as mp3_fh:
                                async for chunk in communicate.stream():
                                    ctype = chunk.get("type")
                                    if ctype == "audio":
                                        mp3_fh.write(chunk["data"])
                                    elif ctype == "WordBoundary":
                                        st_s = float(chunk.get("offset") or 0) / 10_000_000.0
                                        dur_s = float(chunk.get("duration") or 0) / 10_000_000.0
                                        wtxt = str(chunk.get("text") or "").strip()
                                        if wtxt:
                                            evs.append({
                                                "text": wtxt,
                                                "start": round(st_s, 3),
                                                "end": round(max(st_s + 0.04, st_s + dur_s), 3),
                                            })

                        asyncio.run(_run())
                        if not os.path.isfile(mp3_path) or os.path.getsize(mp3_path) <= 0:
                            last_err = "empty_audio_bytes"
                            print(
                                f"[TTS-Retry] target={label} voice={cand_voice} attempt={attempt}/3 chars={len(chunk_txt)} reason={last_err}",
                                flush=True,
                            )
                            cand_ok = False
                            break

                        subprocess.run(
                            ["ffmpeg", "-i", mp3_path, "-ar", "22050", "-ac", "1", "-y", part_wav],
                            check=True,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        rms = _wav_rms_amplitude(part_wav)
                        if rms >= 0.0 and rms < 15.0 and len(chunk_txt) >= 12:
                            last_err = f"near_silent_rms_{rms:.1f}"
                            print(
                                f"[TTS-Retry] target={label} voice={cand_voice} attempt={attempt}/3 chars={len(chunk_txt)} reason={last_err}",
                                flush=True,
                            )
                            cand_ok = False
                            break

                        for ev in chunk_events:
                            all_word_events.append({
                                "text": ev["text"],
                                "start": round(chunk_offset_s + float(ev["start"]), 3),
                                "end": round(chunk_offset_s + float(ev["end"]), 3),
                            })
                        part_wavs.append(part_wav)
                        if len(chunks) > 1:
                            chunk_offset_s += max(0.0, _probe_wav_duration(part_wav) - 0.03)
                    finally:
                        if os.path.isfile(mp3_path):
                            try:
                                os.remove(mp3_path)
                            except OSError:
                                pass

                if not cand_ok:
                    if attempt < 3:
                        time.sleep(0.8 * attempt)
                    continue

                if len(part_wavs) > 1:
                    _concat_wav_parts(part_wavs, output_path)
                if all_word_events:
                    try:
                        with open(words_json_path, "w", encoding="utf-8") as wf:
                            json.dump(all_word_events, wf, ensure_ascii=False)
                    except Exception:
                        pass
                LAST_EDGE_VOICE_USED = cand_voice
                if cand_voice.lower() != primary_voice.lower() and not PINNED_EDGE_VOICE:
                    PINNED_EDGE_VOICE = cand_voice
                mode_label = "fallback" if is_fallback else "primary"
                print(
                    f"Generated edge-tts audio ({cand_voice}, mode={mode_label}, rate={rate}, pitch={pitch}, words={len(all_word_events)}, chunks={len(chunks)}) -> {output_path}",
                    flush=True,
                )
                return True
            except Exception as exc:
                last_err = f"{type(exc).__name__}:{exc}"
                print(
                    f"[TTS-Retry] target={label} voice={cand_voice} attempt={attempt}/3 chars={len(final_text)} error={last_err}",
                    flush=True,
                )
                if attempt < 3:
                    time.sleep(0.8 * attempt)
            finally:
                for pw in part_wavs:
                    if pw != output_path and os.path.isfile(pw):
                        try:
                            os.remove(pw)
                        except OSError:
                            pass
    print(
        f"[TTS-Error] target={label} voice={voice} chars={len(final_text)} error={last_err or 'all_attempts_failed'}",
        flush=True,
    )
    return False


def resolve_ugc_speaker(
    speaker_slot: str = "primary",
    explicit_speaker: str | None = None,
    ugc_config: dict | None = None,
    default_speaker: str | None = None,
) -> str:
    """Resolve primary vs secondary Sarvam voice speaker for ugc_clone duo banter."""
    if explicit_speaker and str(explicit_speaker).strip():
        return str(explicit_speaker).strip()

    cfg = ugc_config if isinstance(ugc_config, dict) else {}
    primary_av = cfg.get("primary_avatar") if isinstance(cfg.get("primary_avatar"), dict) else {}
    secondary_av = cfg.get("secondary_avatar") if isinstance(cfg.get("secondary_avatar"), dict) else {}

    primary_voice = (
        str(primary_av.get("voice_speaker") or default_speaker or os.environ.get("SARVAM_SPEAKER") or DEFAULT_SARVAM_SPEAKER).strip()
        or DEFAULT_SARVAM_SPEAKER
    )
    if str(speaker_slot or "primary").strip().lower() == "secondary":
        sec_voice = str(secondary_av.get("voice_speaker") or "").strip()
        if sec_voice:
            return sec_voice
        return "kavya" if primary_voice.lower() == "shubh" else "shubh"
    return primary_voice


def resolve_tts_model_and_speaker(
    tts_model: str | None = None,
    speaker: str | None = None,
    lang_code: str = "mr-IN",
) -> tuple[str, str]:
    """Resolve Sarvam TTS model (bulbul:v3 default) & validate voice ID against MODEL_VALID_VOICES."""
    raw_model = (
        (tts_model or os.environ.get("SARVAM_TTS_MODEL") or os.environ.get("SARVAM_MODEL") or DEFAULT_SARVAM_MODEL).strip()
    ) or DEFAULT_SARVAM_MODEL
    chosen = (
        (speaker or os.environ.get("SARVAM_SPEAKER") or DEFAULT_SARVAM_SPEAKER).strip()
        or DEFAULT_SARVAM_SPEAKER
    ).lower()

    if raw_model == DEFAULT_SARVAM_MODEL and chosen in LEGACY_VOICE_TO_V3:
        chosen = LEGACY_VOICE_TO_V3[chosen]
        try:
            from engine.telemetry import add_fallback
            add_fallback("sarvam_voice_normalized")
        except Exception:
            pass

    valid_set = MODEL_VALID_VOICES.get(raw_model)
    if valid_set and chosen not in valid_set:
        safe_lang_fallback = "ritu" if "hi" in (lang_code or "").lower() else "shubh"
        print(f"[SarvamTTS] Voice {chosen!r} invalid for {raw_model}; mapping safely to {safe_lang_fallback!r}")
        chosen = safe_lang_fallback
        try:
            from engine.telemetry import add_fallback
            add_fallback("sarvam_voice_normalized")
        except Exception:
            pass
    return raw_model, chosen


def _request_sarvam_chunks(
    chunks: list[str],
    output_path: str,
    key: str,
    lang_code: str,
    speaker: str,
    model: str,
    label: str,
) -> bool:
    headers = {"api-subscription-key": key, "Content-Type": "application/json"}
    chunk_paths: list[str] = []
    for idx, chunk in enumerate(chunks):
        chunk_path = output_path if len(chunks) == 1 else f"{output_path}.part{idx}.wav"
        payload = {
            "inputs": [chunk],
            "target_language_code": lang_code,
            "speaker": speaker,
            "pitch": 0,
            "pace": 0.96,
            "loudness": 1.5,
            "speech_sample_rate": 22050,
            "enable_preprocessing": True,
            "model": model,
        }
        print(
            f"Requesting Sarvam TTS for {label} part {idx + 1}/{len(chunks)} "
            f"(model={model}, speaker={speaker}, chars={len(chunk)})..."
        )
        try:
            from engine.telemetry import inc_usage, telemetry_stage
        except Exception:
            inc_usage = None
            telemetry_stage = None
        try:
            if inc_usage is not None:
                inc_usage("sarvam_chars", len(chunk))
            if telemetry_stage is not None:
                with telemetry_stage("tts_ms"):
                    response = requests.post(SARVAM_TTS_URL, json=payload, headers=headers, timeout=30)
            else:
                response = requests.post(SARVAM_TTS_URL, json=payload, headers=headers, timeout=30)
            print(f"Sarvam TTS {label} HTTP status: {response.status_code}")
            if response.status_code == 200:
                audios = response.json().get("audios") or []
                if audios:
                    with open(chunk_path, "wb") as fh:
                        fh.write(base64.b64decode(audios[0]))
                    chunk_paths.append(chunk_path)
                    continue
                print(f"Sarvam API 200 response missing 'audios': {response.text}")
            elif response.status_code == 402 or "insufficient_quota_error" in response.text:
                global LAST_SARVAM_REASON
                LAST_SARVAM_REASON = "http_402"
                mark_sarvam_quota_exhausted(f"TTS HTTP {response.status_code}")
            else:
                print(f"Sarvam API error ({response.status_code}) for {label}: {response.text}")
        except Exception as exc:
            print(f"Sarvam TTS request failed for {label}: {exc}")
        return False

    if chunk_paths:
        if len(chunk_paths) > 1:
            _concat_wav_parts(chunk_paths, output_path)
        dur = _probe_wav_duration(output_path)
        print(f"Generated Sarvam TTS for {label} ({model}/{speaker}, chunks={len(chunk_paths)}, dur={dur:.2f}s) -> {output_path}")
        return True
    return False


def synthesize_marathi_tts(
    text: str,
    output_path: str,
    api_key: str | None = None,
    lang_code: str = "mr-IN",
    label: str = "audio",
    tts_model: str | None = None,
    speaker: str | None = None,
    speaker_slot: str = "primary",
    ugc_config: dict | None = None,
    pronunciation_overrides: dict[str, str] | None = None,
    tts_provider: str | None = None,
    voice_gender: str | None = None,
    brand_name: str = "",
    brand_pronunciation: str = "",
    edge_voice: str | None = None,
    scene_role: str = "",
    chapter_idx: int = 0,
    total_chapters: int = 1,
    edge_prosody_enabled: bool = True,
) -> str:
    """Generate WAV audio via primary edge_tts (Rs 0) or opt-in Sarvam AI with 402 circuit breaker."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    target_lang, lang_default_speaker, _ = resolve_sarvam_language_and_voice(
        language=lang_code,
        speaker=speaker,
    )
    edge_fallback_voice = resolve_edge_voice(
        language=target_lang,
        voice_gender=voice_gender,
        speaker=speaker,
        edge_voice=edge_voice,
    )
    cleaned_input = sanitize_tts_text(text or "")
    cleaned_input = normalize_text_for_tts(
        cleaned_input,
        language=target_lang,
        custom_overrides=pronunciation_overrides,
        brand_name=brand_name,
        brand_pronunciation=brand_pronunciation,
    )
    if not cleaned_input:
        print(f"WARNING: Empty narration for {label}; using 3s fallback silence.")
        return _create_silence_wav(output_path, seconds=3)
    text = cleaned_input

    provider = resolve_tts_provider(tts_provider)
    is_budget_degraded = (os.environ.get("BUDGET_DEGRADED") or "").strip().lower() in ("1", "true", "yes")
    if is_budget_degraded:
        provider = "edge_tts"
    prosody_rate, prosody_pitch = resolve_edge_prosody(
        scene_role=scene_role or label,
        chapter_idx=chapter_idx,
        total_chapters=total_chapters,
        text=text,
        enabled=edge_prosody_enabled,
    )
    key = (api_key if api_key is not None else os.environ.get("SARVAM_API_KEY", "")).strip()
    global LAST_SARVAM_REASON
    _used_edge_fallback = False
    if provider == "sarvam":
        _used_edge_fallback = True
        effective_speaker = (
            resolve_ugc_speaker(speaker_slot=speaker_slot, explicit_speaker=speaker, ugc_config=ugc_config, default_speaker=lang_default_speaker)
            if (ugc_config is not None or str(speaker_slot).lower() == "secondary")
            else lang_default_speaker
        )
        model, resolved_speaker = resolve_tts_model_and_speaker(
            tts_model=tts_model, speaker=effective_speaker, lang_code=target_lang
        )
        if key and not is_sarvam_quota_exhausted():
            chunks = _split_tts_chunks(text.strip(), MAX_SARVAM_CHUNK_CHARS)

            if _request_sarvam_chunks(chunks, output_path, key, target_lang, resolved_speaker, model, label):
                LAST_SARVAM_REASON = "ok"
                try:
                    from engine.telemetry import set_tts_provider
                    set_tts_provider("sarvam")
                except Exception:
                    pass
                return output_path

            # Graceful fallback to bulbul:v3 with classic speaker if v4-flash failed (unless 402 tripped)
            if model != DEFAULT_SARVAM_MODEL and not is_sarvam_quota_exhausted():
                fb_speaker = resolved_speaker if resolved_speaker.lower() in CLASSIC_V3_SPEAKERS else "shubh"
                print(f"Falling back from {model} to {DEFAULT_SARVAM_MODEL} (speaker={fb_speaker}) for {label}...")
                if _request_sarvam_chunks(chunks, output_path, key, target_lang, fb_speaker, DEFAULT_SARVAM_MODEL, label):
                    LAST_SARVAM_REASON = "ok_v3_fallback"
                    try:
                        from engine.telemetry import set_tts_provider
                        set_tts_provider("sarvam")
                    except Exception:
                        pass
                    return output_path
            if LAST_SARVAM_REASON in ("none", "ok"):
                LAST_SARVAM_REASON = "quota_exhausted" if is_sarvam_quota_exhausted() else "sarvam_failed"
            print(f"[TTS] Sarvam synthesis failed for {label} [reason={LAST_SARVAM_REASON}]; falling back to edge-tts.", flush=True)
        elif is_sarvam_quota_exhausted():
            LAST_SARVAM_REASON = "quota_exhausted"
            print(f"[SarvamCircuitBreaker] Skipping opt-in Sarvam TTS for {label} [reason=quota_exhausted]; using edge-tts directly.")
        else:
            LAST_SARVAM_REASON = "missing_key"
            print(f"WARNING: SARVAM_API_KEY is missing for opt-in Sarvam {label} [reason=missing_key]; using edge-tts.")
    else:
        LAST_SARVAM_REASON = "budget_degraded" if is_budget_degraded else "provider_edge_tts"
        reason = "budget_degraded=True" if is_budget_degraded else f"tts_provider={provider}"
        print(f"[TTS] Skipping Sarvam for {label} ({reason}); using edge-tts.", flush=True)

    try:
        from engine.telemetry import telemetry_stage
        _tts_ctx = telemetry_stage("tts_ms")
    except Exception:
        from contextlib import nullcontext
        _tts_ctx = nullcontext()
    with _tts_ctx:
        if _synthesize_edge_tts(
            text.strip(),
            output_path,
            voice=edge_fallback_voice,
            label=label,
            brand_name=brand_name,
            rate=prosody_rate,
            pitch=prosody_pitch,
            is_fallback=_used_edge_fallback,
        ):
            try:
                from engine.telemetry import set_tts_provider
                set_tts_provider("edge-tts")
            except Exception:
                pass
            return output_path

    print(f"WARNING: All TTS providers failed for {label}; using 3s fallback silence.")
    return _create_silence_wav(output_path, seconds=3)


def tighten_wav_silence(wav_path: str, out_path: str | None = None) -> str:
    """Apply gentle FFmpeg silenceremove for zack_explainer pacing without clipping syllables."""
    if not wav_path or not os.path.isfile(wav_path):
        return wav_path
    target = out_path or f"{wav_path}.tight.wav"
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                wav_path,
                "-af",
                "silenceremove=stop_periods=-1:stop_duration=0.22:stop_threshold=-42dB",
                target,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if os.path.isfile(target) and os.path.getsize(target) > 1024:
            if out_path is None:
                os.replace(target, wav_path)
                return wav_path
            return target
    except Exception as exc:
        print(f"Silence tightening skipped ({exc})")
    return wav_path


def generate_audio(text: str, output_path: str, lang_code: str = "mr-IN") -> str:
    """CLI-compatible wrapper for generating Marathi TTS audio."""
    return synthesize_marathi_tts(text, output_path, lang_code=lang_code, label="cli")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python3 tts_sarvam.py <text> <output_path> [lang_code]")
        sys.exit(1)

    text_input = sys.argv[1]
    out_file = sys.argv[2]
    lang = sys.argv[3] if len(sys.argv) > 3 else "mr-IN"
    generate_audio(text_input, out_file, lang)
