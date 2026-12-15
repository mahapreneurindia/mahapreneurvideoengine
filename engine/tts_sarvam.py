"""Engine wrapper for Sarvam TTS (bulbul:v4-flash + bulbul:v3 fallback)."""

from __future__ import annotations

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from tts_sarvam import (  # noqa: E402
    CLASSIC_V3_SPEAKERS,
    DEFAULT_SARVAM_MODEL,
    DEFAULT_SARVAM_SPEAKER,
    DEFAULT_SPEAKER_VOICES,
    LEGACY_VOICE_TO_V3,
    MODEL_VALID_VOICES,
    V4_SARVAM_MODEL,
    generate_audio,
    normalize_text_for_tts,
    resolve_scene_speaker,
    resolve_tts_model_and_speaker,
    resolve_ugc_speaker,
    sanitize_tts_text,
    synthesize_marathi_tts,
    tighten_wav_silence,
)

__all__ = [
    "CLASSIC_V3_SPEAKERS",
    "DEFAULT_SARVAM_MODEL",
    "DEFAULT_SARVAM_SPEAKER",
    "DEFAULT_SPEAKER_VOICES",
    "LEGACY_VOICE_TO_V3",
    "MODEL_VALID_VOICES",
    "V4_SARVAM_MODEL",
    "generate_audio",
    "normalize_text_for_tts",
    "resolve_scene_speaker",
    "resolve_tts_model_and_speaker",
    "resolve_ugc_speaker",
    "sanitize_tts_text",
    "synthesize_marathi_tts",
    "tighten_wav_silence",
]
