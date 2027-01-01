"""Offline unit tests for TTS provider resolution, beat-aware Edge TTS prosody, and expressive voices."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import tts_sarvam  # noqa: E402
from course_engine import tts_engine as course_tts  # noqa: E402


class TestTtsProviderAndProsody(unittest.TestCase):
    def tearDown(self) -> None:
        tts_sarvam.reset_edge_voice_lock()

    def test_resolve_tts_provider_defaults_to_edge_tts(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TTS_PROVIDER", None)
            self.assertEqual(tts_sarvam.resolve_tts_provider(None), "edge_tts")
            self.assertEqual(tts_sarvam.resolve_tts_provider({}), "edge_tts")
            self.assertEqual(tts_sarvam.resolve_tts_provider("unknown"), "edge_tts")
            self.assertEqual(tts_sarvam.resolve_tts_provider("edge-tts"), "edge_tts")
            self.assertEqual(tts_sarvam.resolve_tts_provider("edge_tts"), "edge_tts")
            self.assertEqual(tts_sarvam.resolve_tts_provider({"script_data": {"ttsProvider": "edge-tts"}}), "edge_tts")
            self.assertEqual(tts_sarvam.resolve_tts_provider("sarvam"), "sarvam")
            self.assertEqual(tts_sarvam.resolve_tts_provider({"voice_provider": "sarvam_ai"}), "sarvam")

    def test_resolve_edge_prosody_distinct_beat_curves(self) -> None:
        self.assertEqual(tts_sarvam.resolve_edge_prosody("Hook", 0, 5, "Welcome", enabled=False), ("+0%", "+0Hz"))
        self.assertEqual(tts_sarvam.resolve_edge_prosody("Opening Hook", 0, 5, "Start here."), ("+4%", "+2Hz"))
        self.assertEqual(tts_sarvam.resolve_edge_prosody("Core Specs", 2, 5, "Threshold is 4.6."), ("-4%", "-1Hz"))
        self.assertEqual(tts_sarvam.resolve_edge_prosody("Practical Case Example", 1, 5, "A team tested this."), ("+1%", "+1Hz"))
        self.assertEqual(tts_sarvam.resolve_edge_prosody("Key Takeaway", 4, 5, "Verify every run."), ("-2%", "+2Hz"))
        self.assertEqual(tts_sarvam.resolve_edge_prosody("Check", 2, 5, "Why does this matter?"), ("-2%", "+2Hz"))

    def test_expressive_voice_and_communicate_prosody_kwargs_zero_sarvam_http(self) -> None:
        self.assertIn("en-IN-NeerjaExpressiveNeural", tts_sarvam.SUPPORTED_EDGE_VOICES)
        self.assertEqual(
            tts_sarvam.resolve_edge_voice(language="en-IN", edge_voice="en-IN-NeerjaExpressiveNeural"),
            "en-IN-NeerjaExpressiveNeural",
        )
        self.assertEqual(
            tts_sarvam.resolve_edge_voice(language="hi-IN", edge_voice="hi-IN-SwaraNeural"),
            "hi-IN-SwaraNeural",
        )
        self.assertEqual(
            tts_sarvam.resolve_edge_voice(language="mr-IN", edge_voice="mr-IN-AarohiNeural"),
            "mr-IN-AarohiNeural",
        )

        calls: list[dict] = []

        class _SpyComm:
            def __init__(self, text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> None:
                calls.append({"text": text, "voice": voice, "rate": rate, "pitch": pitch})

            async def stream(self):
                yield {"type": "audio", "data": b"ID3fake"}

        def _fake_run(cmd, *args, **kwargs):
            out_p = cmd[-1]
            if isinstance(out_p, str) and out_p.endswith(".wav"):
                with open(out_p, "wb") as f:
                    f.write(b"RIFFfake")
            return MagicMock(returncode=0)

        fake_edge = MagicMock(Communicate=_SpyComm)
        with tempfile.TemporaryDirectory() as td, \
             patch.dict(sys.modules, {"edge_tts": fake_edge}), \
             patch("tts_sarvam.subprocess.run", side_effect=_fake_run), \
             patch("tts_sarvam._wav_rms_amplitude", return_value=200.0), \
             patch("tts_sarvam._probe_wav_duration", return_value=1.0), \
             patch("tts_sarvam.requests.post") as mock_sarvam_post, \
             patch.object(course_tts.requests, "post") as mock_course_post:
            out1 = os.path.join(td, "ch0.wav")
            tts_sarvam.synthesize_marathi_tts(
                "Welcome to the lesson.",
                out1,
                api_key="fake-key",
                lang_code="en-IN",
                tts_provider="edge_tts",
                edge_voice="en-IN-NeerjaExpressiveNeural",
                scene_role="Opening Hook",
                chapter_idx=0,
                total_chapters=4,
            )
            mock_sarvam_post.assert_not_called()
            self.assertEqual(calls[-1]["voice"], "en-IN-NeerjaExpressiveNeural")
            self.assertEqual(calls[-1]["rate"], "+4%")
            self.assertEqual(calls[-1]["pitch"], "+2Hz")

            # course_engine/tts_engine.py: strict zero-Sarvam-HTTP guarantee + prosody kwargs
            out2 = os.path.join(td, "c_mid.wav")
            course_tts.synthesize_chapter_audio(
                "Maintain reading above 4.6.",
                out2,
                language="en-IN",
                voice_provider="edge_tts",
                sarvam_api_key="fake-key",
                edge_voice="en-IN-NeerjaExpressiveNeural",
                scene_role="Core Specification",
                chapter_idx=2,
                total_chapters=4,
            )
            mock_course_post.assert_not_called()
            self.assertEqual(calls[-1]["voice"], "en-IN-NeerjaExpressiveNeural")
            self.assertEqual(calls[-1]["rate"], "-4%")
            self.assertEqual(calls[-1]["pitch"], "-1Hz")

            # >480-char chunking preserved on edge_tts
            long_txt = (
                "Verify calibrated sensor readings at 71.7°C for 2.5 minutes before proceeding. "
                "Record every batch timestamp clearly inside the standard operating ledger. "
            ) * 5
            calls.clear()
            with patch("tts_sarvam._concat_wav_parts") as mock_concat:
                self.assertTrue(
                    tts_sarvam._synthesize_edge_tts(
                        long_txt,
                        os.path.join(td, "long.wav"),
                        voice="en-IN-NeerjaExpressiveNeural",
                        rate="+1%",
                        pitch="+1Hz",
                    )
                )
                self.assertGreaterEqual(len(calls), 2)
                self.assertTrue(all(len(c["text"]) <= 480 and c["rate"] == "+1%" and c["pitch"] == "+1Hz" for c in calls))
                mock_concat.assert_called_once()

    def test_per_language_edge_voices_map_locale_guard_and_course_meta(self) -> None:
        vmap = {
            "en": "en-IN-PrabhatNeural",
            "hi": "hi-IN-MadhurNeural",
            "mr": "mr-IN-ManoharNeural",
        }
        payload = {"edge_voices": vmap}
        self.assertEqual(tts_sarvam.resolve_edge_voice(language="en-IN", payload_or_config=payload), "en-IN-PrabhatNeural")
        self.assertEqual(tts_sarvam.resolve_edge_voice(language="hi-IN", payload_or_config=payload), "hi-IN-MadhurNeural")
        self.assertEqual(tts_sarvam.resolve_edge_voice(language="mr-IN", payload_or_config=payload), "mr-IN-ManoharNeural")

        # Cross-language mismatch guard blocks English voice on Marathi & vice versa
        self.assertEqual(
            tts_sarvam.resolve_edge_voice(language="mr-IN", edge_voice="en-IN-PrabhatNeural"),
            "mr-IN-AarohiNeural",
        )
        self.assertEqual(
            tts_sarvam.resolve_edge_voice(language="en-IN", edge_voice="mr-IN-ManoharNeural"),
            "en-IN-NeerjaExpressiveNeural",
        )
        self.assertEqual(
            tts_sarvam.resolve_edge_voice(language="hi-IN", edge_voice="en-IN-NeerjaNeural"),
            "hi-IN-SwaraNeural",
        )

        # Same-language fallback ordering keeps tenant voice first
        mr_fbs = tts_sarvam._edge_fallback_voices_for("mr-IN-ManoharNeural", lang="mr")
        self.assertEqual(mr_fbs[0], "mr-IN-ManoharNeural")
        self.assertTrue(all(v.startswith("mr-") for v in mr_fbs))
        hi_fbs = tts_sarvam._edge_fallback_voices_for("hi-IN-MadhurNeural", lang="hi")
        self.assertEqual(hi_fbs[0], "hi-IN-MadhurNeural")
        self.assertTrue(all(v.startswith("hi-") for v in hi_fbs))
        en_fbs = tts_sarvam._edge_fallback_voices_for("en-IN-PrabhatNeural", lang="en")
        self.assertEqual(en_fbs[0], "en-IN-PrabhatNeural")
        self.assertTrue(all(v.startswith("en-") for v in en_fbs))

        # course_meta.tts_provider and course_meta.edge_voice honored
        cm_payload = {"course_meta": {"tts_provider": "edge-tts", "edge_voice": "hi-IN-MadhurNeural"}}
        self.assertEqual(tts_sarvam.resolve_tts_provider(cm_payload), "edge_tts")
        self.assertEqual(tts_sarvam.resolve_edge_voice(language="hi-IN", payload_or_config=cm_payload), "hi-IN-MadhurNeural")

    def test_sarvam_gating_37_speakers_practical_prosody_and_mode_logs(self) -> None:
        import io
        from contextlib import redirect_stdout

        # 1. All 37 official bulbul:v3 speakers accepted without remapping
        v3 = tts_sarvam.MODEL_VALID_VOICES["bulbul:v3"]
        self.assertEqual(len(v3), 37)
        for sp in ("advait", "anand", "kabir", "neha", "ritu", "shubh", "priya", "ishita", "ratan", "ashutosh"):
            model, chosen = tts_sarvam.resolve_tts_model_and_speaker("bulbul:v3", sp, "en-IN")
            self.assertEqual(model, "bulbul:v3")
            self.assertEqual(chosen, sp)

        # 2. Practical/checklist slide gets upbeat (+1%, +1Hz) instead of heavy-theory (-4%, -1Hz)
        self.assertEqual(
            tts_sarvam.resolve_edge_prosody(
                scene_role="Build Your Six-Factor Check Sheet",
                chapter_idx=4,
                total_chapters=6,
            ),
            ("+1%", "+1Hz"),
        )

        # 3. edge_tts primary emits zero [SarvamTTS] log and logs mode=primary + rate=/pitch=
        class _DummyComm:
            def __init__(self, text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> None:
                pass

            async def stream(self):
                yield {"type": "audio", "data": b"ID3ok"}

        def _fake_run(cmd, *args, **kwargs):
            out_p = cmd[-1]
            if isinstance(out_p, str) and out_p.endswith(".wav"):
                with open(out_p, "wb") as f:
                    f.write(b"RIFFok")
            return MagicMock(returncode=0)

        fake_edge = MagicMock(Communicate=_DummyComm)
        with tempfile.TemporaryDirectory() as td, \
             patch.dict(sys.modules, {"edge_tts": fake_edge}), \
             patch("tts_sarvam.subprocess.run", side_effect=_fake_run), \
             patch("tts_sarvam._wav_rms_amplitude", return_value=200.0), \
             patch("tts_sarvam._probe_wav_duration", return_value=1.0):
            buf_p = io.StringIO()
            with redirect_stdout(buf_p):
                tts_sarvam.synthesize_marathi_tts(
                    "Start with clear controls.",
                    os.path.join(td, "p.wav"),
                    lang_code="en-IN",
                    speaker="totally_unknown_sarvam_name",
                    tts_provider="edge_tts",
                    scene_role="Opening Hook",
                    chapter_idx=0,
                    total_chapters=3,
                )
            out_p = buf_p.getvalue()
            self.assertNotIn("[SarvamTTS]", out_p)
            self.assertIn("mode=primary", out_p)
            self.assertIn("rate=+4%", out_p)
            self.assertIn("pitch=+2Hz", out_p)

            # 4. sarvam fallback emits mode=fallback
            buf_f = io.StringIO()
            with redirect_stdout(buf_f), patch("tts_sarvam.requests.post", side_effect=RuntimeError("offline")):
                tts_sarvam.synthesize_marathi_tts(
                    "Check threshold 4.6.",
                    os.path.join(td, "f.wav"),
                    api_key="fake-key",
                    lang_code="en-IN",
                    speaker="advait",
                    tts_provider="sarvam",
                    scene_role="Core Specification",
                    chapter_idx=1,
                    total_chapters=3,
                )
            out_f = buf_f.getvalue()
            self.assertIn("mode=fallback", out_f)
            self.assertNotIn("invalid for bulbul:v3", out_f)


if __name__ == "__main__":
    unittest.main()
