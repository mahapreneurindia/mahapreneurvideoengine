"""Word-level Marathi/codemix caption alignment using Sarvam saaras:v4 STT with proportional fallback."""

from __future__ import annotations

import json
import os
import re
import subprocess
import wave
from typing import Any

import requests

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
_KEYTERM_RE = re.compile(
    r"(₹\s*[\d,.\u0966-\u096F]+|\b[A-Z]{2,10}\b|[\d,.\u0966-\u096F]+\s*(?:%|टक्के|लाख|कोटी))",
)
_WHISPER_MODEL: Any = None


def _get_whisper_model() -> Any:
    """Lazy-load and cache faster-whisper small int8 CPU model."""
    global _WHISPER_MODEL
    if _WHISPER_MODEL is None:
        from faster_whisper import WhisperModel

        _WHISPER_MODEL = WhisperModel("small", device="cpu", compute_type="int8")
    return _WHISPER_MODEL


def align_words_to_audio(
    audio_path: str,
    script_text: str,
    language: str = "mr",
) -> list[dict[str, Any]]:
    """Align script_text words to audio via faster-whisper word timestamps (with proportional fallback)."""
    tokens = [t for t in re.split(r"\s+", (script_text or "").strip()) if t]
    if not tokens:
        return []

    dur_sec = _get_audio_duration(audio_path)
    asr_intervals: list[tuple[int, int]] = []
    if audio_path and os.path.isfile(audio_path):
        try:
            lang_short = (language or "mr").split("-")[0].strip().lower() or "mr"
            model = _get_whisper_model()
            segments, _info = model.transcribe(audio_path, language=lang_short, word_timestamps=True)
            for seg in segments:
                for w in (getattr(seg, "words", None) or []):
                    st_ms = max(0, int(round(float(w.start) * 1000.0)))
                    en_ms = max(st_ms + 40, int(round(float(w.end) * 1000.0)))
                    asr_intervals.append((st_ms, en_ms))
        except Exception as exc:
            print(f"[WordAligner] faster-whisper fallback ({exc})", flush=True)

    if asr_intervals:
        n_tok = len(tokens)
        n_asr = len(asr_intervals)
        if n_tok == n_asr:
            return [
                {"word": tok, "start_ms": st, "end_ms": en}
                for tok, (st, en) in zip(tokens, asr_intervals)
            ]
        # Map recognized ASR timeline onto exact script words preserving Devanagari spelling
        first_ms = asr_intervals[0][0]
        last_ms = max(first_ms + 200, asr_intervals[-1][1])
        weights = [max(1, len(t)) for t in tokens]
        total_w = float(sum(weights))
        span_ms = float(last_ms - first_ms)
        cursor = float(first_ms)
        mapped: list[dict[str, Any]] = []
        for tok, w in zip(tokens, weights):
            w_ms = span_ms * (w / total_w)
            st_ms = int(round(cursor))
            en_ms = max(st_ms + 40, int(round(cursor + w_ms)))
            mapped.append({"word": tok, "start_ms": st_ms, "end_ms": en_ms})
            cursor += w_ms
        return mapped

    # Character-weighted proportional fallback
    total_ms = max(1500.0, dur_sec * 1000.0) if dur_sec > 0 else float(len(tokens) * 350)
    weights = [max(1, len(tok)) for tok in tokens]
    total_w = float(sum(weights))
    cursor = 0.0
    fallback: list[dict[str, Any]] = []
    for tok, w in zip(tokens, weights):
        span = total_ms * (w / total_w)
        st_ms = int(round(cursor))
        en_ms = max(st_ms + 40, int(round(cursor + span)))
        fallback.append({"word": tok, "start_ms": st_ms, "end_ms": en_ms})
        cursor += span
    return fallback


def _get_audio_duration(audio_path: str) -> float:
    if not audio_path or not os.path.isfile(audio_path):
        return 0.0
    if audio_path.lower().endswith(".wav"):
        try:
            with wave.open(audio_path, "rb") as wf:
                frames = wf.getnframes()
                rate = wf.getframerate() or 22050
                return frames / float(rate)
        except Exception:
            pass
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                audio_path,
            ],
            text=True,
            timeout=10,
        ).strip()
        return max(0.0, float(out))
    except Exception:
        return 0.0


def extract_keyterms(script_text: str, extra_terms: list[str] | None = None) -> list[str]:
    """Extract up to 50 keyterms (acronyms, rupee figures, brand names) for saaras:v4 biasing."""
    seen: set[str] = set()
    terms: list[str] = []
    for raw in list(extra_terms or []) + _KEYTERM_RE.findall(script_text or ""):
        cleaned = str(raw).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            terms.append(cleaned)
            if len(terms) >= 50:
                break
    return terms


def _group_words_into_phrases(
    words: list[dict[str, Any]],
    words_per_phrase: int = 4,
    caption_style: str = "lower_third",
) -> list[dict[str, Any]]:
    """Group timed word tokens into 3-5 word phrases (or 1-3 word / <=18 char center_pop chunks)."""
    if not words:
        return []
    phrases: list[dict[str, Any]] = []
    n = len(words)
    i = 0

    if caption_style == "center_pop":
        while i < n:
            chunk = [words[i]]
            char_len = len(str(words[i]["text"]))
            i += 1
            while i < n and len(chunk) < 3:
                nxt = str(words[i]["text"])
                if char_len + 1 + len(nxt) > 18:
                    break
                chunk.append(words[i])
                char_len += 1 + len(nxt)
                i += 1
            phrases.append(
                {
                    "start": round(float(chunk[0]["start"]), 3),
                    "end": round(float(chunk[-1]["end"]), 3),
                    "text": " ".join(str(w["text"]) for w in chunk).strip(),
                    "words": [
                        {
                            "text": str(w["text"]),
                            "start": round(float(w["start"]), 3),
                            "end": round(float(w["end"]), 3),
                        }
                        for w in chunk
                    ],
                }
            )
        return phrases

    while i < n:
        remaining = n - i
        if remaining <= 5:
            chunk = words[i:n]
            i = n
        else:
            chunk = words[i : i + words_per_phrase]
            i += words_per_phrase
        phrases.append(
            {
                "start": round(float(chunk[0]["start"]), 3),
                "end": round(float(chunk[-1]["end"]), 3),
                "text": " ".join(str(w["text"]) for w in chunk).strip(),
                "words": [
                    {
                        "text": str(w["text"]),
                        "start": round(float(w["start"]), 3),
                        "end": round(float(w["end"]), 3),
                    }
                    for w in chunk
                ],
            }
        )
    return phrases


def _proportional_fallback(
    script_text: str,
    duration: float,
    caption_style: str = "lower_third",
) -> list[dict[str, Any]]:
    """Deterministic proportional word-timing fallback when STT is unavailable."""
    tokens = [t for t in re.split(r"\s+", (script_text or "").strip()) if t]
    if not tokens:
        return []
    total_dur = max(1.5, float(duration or 4.0))
    weights = [max(1, len(tok)) for tok in tokens]
    total_w = float(sum(weights))
    cursor = 0.0
    timed_words: list[dict[str, Any]] = []
    for tok, w in zip(tokens, weights):
        span = total_dur * (w / total_w)
        timed_words.append(
            {
                "text": tok,
                "start": round(cursor, 3),
                "end": round(cursor + span, 3),
            }
        )
        cursor += span
    return _group_words_into_phrases(timed_words, words_per_phrase=4, caption_style=caption_style)


def align_scene_words(
    audio_path: str,
    script_text: str,
    keyterms: list[str] | None = None,
    duration_hint: float | None = None,
    caption_style: str = "lower_third",
    language: str = "mr",
) -> list[dict[str, Any]]:
    """Return timed 3-5 word caption phrases via Sarvam saaras:v4 (or proportional fallback)."""
    dur = float(duration_hint) if duration_hint and duration_hint > 0 else _get_audio_duration(audio_path)

    # Free, instant WordBoundary timestamps from edge-tts when available
    if audio_path:
        wb_path = f"{audio_path}.words.json"
        if os.path.isfile(wb_path):
            try:
                with open(wb_path, "r", encoding="utf-8") as wf:
                    wb_words = json.load(wf)
                if isinstance(wb_words, list) and wb_words:
                    return _group_words_into_phrases(wb_words, words_per_phrase=5, caption_style=caption_style)
            except Exception:
                pass

    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    try:
        from tts_sarvam import is_sarvam_quota_exhausted, mark_sarvam_quota_exhausted
    except Exception:
        is_sarvam_quota_exhausted = lambda: False
        mark_sarvam_quota_exhausted = lambda _r="": None

    if api_key and not is_sarvam_quota_exhausted() and audio_path and os.path.isfile(audio_path) and 0.1 < dur < 29.5:
        terms = extract_keyterms(script_text, extra_terms=keyterms)
        try:
            headers = {"api-subscription-key": api_key}
            data: list[tuple[str, str]] = [
                ("model", "saaras:v4"),
                ("mode", "codemix"),
                ("timestamp_granularity", "word"),
                ("with_timestamps", "true"),
            ]
            clean_terms = [str(k).strip() for k in terms[:50] if str(k).strip()]
            if clean_terms:
                data.append(("keyterms", json.dumps(clean_terms, ensure_ascii=False)))

            mime = "audio/wav" if audio_path.lower().endswith(".wav") else "audio/mpeg"
            with open(audio_path, "rb") as af:
                resp = requests.post(
                    SARVAM_STT_URL,
                    headers=headers,
                    data=data,
                    files={"file": (os.path.basename(audio_path), af, mime)},
                    timeout=20,
                )
            if resp.status_code == 200:
                body = resp.json()
                raw_words = body.get("words") or (body.get("timestamps") or {}).get("words") or []
                parsed: list[dict[str, Any]] = []
                if isinstance(raw_words, list) and raw_words:
                    for rw in raw_words:
                        if isinstance(rw, dict):
                            txt = str(rw.get("text") or rw.get("word") or "").strip()
                            st = rw.get("start") if rw.get("start") is not None else rw.get("start_time")
                            en = rw.get("end") if rw.get("end") is not None else rw.get("end_time")
                            if txt and st is not None and en is not None:
                                parsed.append({"text": txt, "start": float(st), "end": float(en)})
                elif isinstance(body.get("timestamps"), dict):
                    ts = body["timestamps"]
                    w_list = ts.get("words") or []
                    s_list = ts.get("start_time_seconds") or []
                    e_list = ts.get("end_time_seconds") or []
                    for txt, st, en in zip(w_list, s_list, e_list):
                        if str(txt).strip():
                            parsed.append({"text": str(txt).strip(), "start": float(st), "end": float(en)})

                if parsed:
                    return _group_words_into_phrases(parsed, words_per_phrase=5, caption_style=caption_style)
            elif resp.status_code == 402 or "insufficient_quota_error" in resp.text:
                mark_sarvam_quota_exhausted(f"STT HTTP {resp.status_code}")
            else:
                print(f"Sarvam saaras:v4 STT fallback (HTTP {resp.status_code}): {resp.text[:160]}")
        except Exception as exc:
            print(f"Sarvam saaras:v4 STT fallback ({exc})")

    if audio_path and os.path.isfile(audio_path):
        aligned = align_words_to_audio(audio_path, script_text, language=language)
        if aligned:
            sec_words = [
                {"text": w["word"], "start": round(w["start_ms"] / 1000.0, 3), "end": round(w["end_ms"] / 1000.0, 3)}
                for w in aligned
            ]
            return _group_words_into_phrases(sec_words, words_per_phrase=5, caption_style=caption_style)

    return _proportional_fallback(script_text, dur, caption_style=caption_style)


def _format_srt_timestamp(ms: int) -> str:
    """Format milliseconds as standard SRT timestamp HH:MM:SS,mmm."""
    clamped = max(0, int(ms))
    hours, rem = divmod(clamped, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def export_words_to_srt(
    aligned_words: list[dict[str, Any]],
    out_srt_path: str,
    max_words_per_cue: int = 7,
) -> str:
    """Group millisecond-aligned words into standard UTF-8 .srt cues and write to out_srt_path."""
    norm_words: list[dict[str, Any]] = []
    for w in aligned_words or []:
        if not isinstance(w, dict):
            continue
        txt = str(w.get("word") or w.get("text") or "").strip()
        if not txt:
            continue
        st_ms = int(w["start_ms"]) if w.get("start_ms") is not None else int(round(float(w.get("start") or 0.0) * 1000.0))
        en_ms = int(w["end_ms"]) if w.get("end_ms") is not None else int(round(float(w.get("end") or 0.0) * 1000.0))
        en_ms = max(st_ms + 40, en_ms)
        norm_words.append({"word": txt, "start_ms": max(0, st_ms), "end_ms": en_ms})

    cues: list[str] = []
    step = max(1, int(max_words_per_cue))
    for cue_idx, i in enumerate(range(0, len(norm_words), step), start=1):
        chunk = norm_words[i : i + step]
        st_str = _format_srt_timestamp(chunk[0]["start_ms"])
        en_str = _format_srt_timestamp(chunk[-1]["end_ms"])
        line = " ".join(c["word"] for c in chunk)
        cues.append(f"{cue_idx}\n{st_str} --> {en_str}\n{line}\n")

    srt_content = "\n".join(cues).strip() + ("\n" if cues else "")
    if out_srt_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_srt_path)), exist_ok=True)
        with open(out_srt_path, "w", encoding="utf-8") as sf:
            sf.write(srt_content)
    return srt_content
