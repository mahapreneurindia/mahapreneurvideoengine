"""Multilingual pronunciation rule engine with Unicode-safe word boundaries."""

from __future__ import annotations

import re
from typing import Any

_WORD_CHAR_CLASS = r"[\w\u0900-\u097F]"
_INDIC_SCRIPT_RE = re.compile(r"[\u0900-\u0D7F]")


def normalize_lang_short(language: str | None) -> str:
    low = str(language or "").strip().lower()
    if not low or low == "all":
        return "all"
    if low.startswith("mr"):
        return "mr"
    if low.startswith("hi"):
        return "hi"
    if low.startswith("en"):
        return "en"
    return low.split("-")[0].split("_")[0] or "all"


def normalize_pronunciation_rules(rules: list[Any] | dict[str, Any] | None) -> list[dict[str, Any]]:
    """Normalize canonical rule list or legacy {word: spoken} dict into canonical rule dicts."""
    if not rules:
        return []
    out: list[dict[str, Any]] = []
    if isinstance(rules, dict):
        for k, v in rules.items():
            m = str(k or "").strip()
            s = str(v or "").strip()
            if m and s:
                out.append({
                    "match": m,
                    "say": s,
                    "language": "all",
                    "whole_word": True,
                    "case_sensitive": False,
                })
        return out
    if isinstance(rules, list):
        for item in rules:
            if not isinstance(item, dict):
                continue
            m = str(item.get("match") or item.get("word") or item.get("from") or "").strip()
            s = str(item.get("say") or item.get("spoken") or item.get("to") or "").strip()
            if not m or not s:
                continue
            out.append({
                "match": m,
                "say": s,
                "language": normalize_lang_short(item.get("language") or "all"),
                "whole_word": bool(item.get("whole_word", True)),
                "case_sensitive": bool(item.get("case_sensitive", False)),
            })
    return out


def apply_pronunciation_rules(
    text: str,
    rules: list[Any] | dict[str, Any] | None,
    language: str = "all",
) -> str:
    """Apply pronunciation rules deterministically (longest match first, single-pass, Unicode-safe)."""
    if not text or not rules:
        return text or ""

    norm_rules = normalize_pronunciation_rules(rules)
    if not norm_rules:
        return text

    target_lang = normalize_lang_short(language)
    active: list[dict[str, Any]] = [
        r for r in norm_rules
        if (r["language"] in ("all", target_lang) or target_lang == "all")
        and (target_lang != "en" or not _INDIC_SCRIPT_RE.search(r["say"]))
    ]
    if not active:
        return text

    # Longest match first, case-sensitive rules before case-insensitive on ties
    indexed = sorted(
        enumerate(active),
        key=lambda pair: (-len(pair[1]["match"]), not pair[1]["case_sensitive"], pair[0]),
    )

    group_patterns: list[str] = []
    group_replacements: dict[str, str] = {}
    for g_idx, (_, rule) in enumerate(indexed):
        g_name = f"r_{g_idx}"
        esc = re.escape(rule["match"])
        if rule["whole_word"]:
            pat = rf"(?<!{_WORD_CHAR_CLASS}){esc}(?!{_WORD_CHAR_CLASS})"
        else:
            pat = esc
        if not rule["case_sensitive"]:
            pat = rf"(?i:{pat})"
        group_patterns.append(rf"(?P<{g_name}>{pat})")
        group_replacements[g_name] = rule["say"]

    combined = re.compile("|".join(group_patterns))
    return combined.sub(lambda m: group_replacements[m.lastgroup] if m.lastgroup else m.group(0), text)


def locked_terms_to_pronunciation_rules(
    locked_terms: list[Any] | None,
    target_language: str = "all",
) -> list[dict[str, Any]]:
    """Convert multilang locked_terms [{source, target, do_not_translate, pronunciation_hint}] into TTS-only rules."""
    if not isinstance(locked_terms, list):
        return []
    lang_short = normalize_lang_short(target_language)
    rules: list[dict[str, Any]] = []
    for item in locked_terms:
        if not isinstance(item, dict):
            continue
        hint = str(item.get("pronunciation_hint") or "").strip()
        if not hint:
            continue
        do_not_translate = bool(item.get("do_not_translate", False))
        match_term = str(
            (item.get("source") if do_not_translate else (item.get("target") or item.get("source")))
            or ""
        ).strip()
        if not match_term:
            continue
        rules.append({
            "match": match_term,
            "say": hint,
            "language": lang_short,
            "whole_word": True,
            "case_sensitive": False,
        })
    return rules
