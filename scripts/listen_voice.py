"""Preview ElevenLabs voice by synthesizing a short test phrase.

Usage:
    python scripts/listen_voice.py
    python scripts/listen_voice.py --voice=<ID>
    python scripts/listen_voice.py --dialog    # preview dialog voice A+B

Writes `voice_preview.mp3` to project root.
"""
from __future__ import annotations

import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings
from elevenlabs.client import ElevenLabs
from elevenlabs import VoiceSettings


def main() -> int:
    voice_id = settings.ELEVENLABS_VOICE  # default from config
    text = "Привет! Это тест голоса для AI Shorts Factory."
    dialog = False

    for a in sys.argv:
        if a.startswith("--voice="):
            voice_id = a.split("=", 1)[1]
        elif a == "--dialog":
            dialog = True

    # Get first API key
    keys = [k.strip() for k in settings.ELEVENLABS_API_KEY.split(",") if k.strip()]
    if not keys:
        print("ERR: ELEVENLABS_API_KEY not set in .env")
        return 1
    key = keys[0]

    client = ElevenLabs(api_key=key)
    voice_settings = VoiceSettings(
        stability=float(settings.ELEVENLABS_STABILITY),
        similarity_boost=float(settings.ELEVENLABS_SIMILARITY_BOOST),
        style=float(settings.ELEVENLABS_STYLE),
        use_speaker_boost=True,
    )

    if dialog:
        # Preview dialog: two voices alternating
        voice_a = settings.ELEVENLABS_DIALOG_VOICE_A
        voice_b = settings.ELEVENLABS_DIALOG_VOICE_B
        text_a = "А: Привет! Это голос А."
        text_b = "Б: А это голос Б. Диалог звучит так."
        print(f"Dialog preview:\n  Voice A: {voice_a}\n  Voice B: {voice_b}")

        resp_a = client.text_to_speech.convert_with_timestamps(
            voice_id=voice_a,
            model_id=settings.ELEVENLABS_MODEL,
            text=text_a,
            output_format="mp3_44100_128",
            voice_settings=voice_settings,
        )
        resp_b = client.text_to_speech.convert_with_timestamps(
            voice_id=voice_b,
            model_id=settings.ELEVENLABS_MODEL,
            text=text_b,
            output_format="mp3_44100_128",
            voice_settings=voice_settings,
        )
        audio_a = base64.b64decode(resp_a.audio_base_64)
        audio_b = base64.b64decode(resp_b.audio_base_64)
        # Concatenate (simple byte append for MP3)
        combined = audio_a + audio_b
        out = Path("voice_preview_dialog.mp3")
        out.write_bytes(combined)
        print(f"Wrote {out} ({out.stat().st_size // 1024} KB)")
    else:
        # Single voice preview
        print(f"Voice preview: {voice_id}")
        resp = client.text_to_speech.convert_with_timestamps(
            voice_id=voice_id,
            model_id=settings.ELEVENLABS_MODEL,
            text=text,
            output_format="mp3_44100_128",
            voice_settings=voice_settings,
        )
        audio = base64.b64decode(resp.audio_base_64)
        out = Path("voice_preview.mp3")
        out.write_bytes(audio)
        print(f"Wrote {out} ({out.stat().st_size // 1024} KB)")

    print(f"\nOpen {out.name} in your media player to listen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
