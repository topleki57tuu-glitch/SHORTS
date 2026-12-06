"""
Word-level transcription via faster-whisper (local, free).
Returns list of dicts: [{"word": str, "start": float, "end": float}].

If the TTS provider already emitted authoritative word timings as a
sidecar JSON (``video_<id>.words.json``), we use those instead of
running Whisper — this avoids ASR errors that previously caused the
karaoke layer to display the wrong text for ~80% of words on Russian
content. ElevenLabs's ``convert_with_timestamps`` is currently the only
producer of these sidecars; Gemini and edge-tts still go through
Whisper.
"""

import json
from pathlib import Path

from config import settings
from core.logger import logger


_model = None


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        size = settings.WHISPER_MODEL  # tiny | base | small | medium
        logger.info(f"Whisper: loading model '{size}' (first run downloads ~150MB)")
        _model = WhisperModel(size, device="cpu", compute_type="int8")
    return _model


def _try_load_sidecar(audio_path: str) -> list[dict] | None:
    """Return word timings from ``video_<id>.words.json`` next to audio, if any.

    The sidecar is written by ``core.tts_service`` when the TTS provider
    supplies authoritative timings (currently ElevenLabs). Each word dict
    has the same ``{"word", "start", "end"}`` shape Whisper produces.
    """
    p = Path(audio_path).with_suffix(".words.json")
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        words = data.get("words")
        if not words:
            return None
        # Trust the sidecar but defensively coerce types so a bad writer
        # can't break downstream code expecting floats.
        out = []
        for w in words:
            txt = (w.get("word") or "").strip()
            if not txt:
                continue
            out.append({
                "word": txt,
                "start": float(w["start"]),
                "end": float(w["end"]),
            })
        if out:
            logger.info(
                f"transcriber: using {len(out)} word timings from sidecar "
                f"{p.name} (source={data.get('source', '?')}, "
                f"speed={data.get('speed', '?')}); skipping Whisper"
            )
            return out
    except Exception as e:
        logger.warning(f"transcriber: sidecar {p.name} unreadable ({e}); using Whisper")
    return None


def transcribe_words(audio_path: str, language: str = None) -> list[dict]:
    """Run whisper with word timestamps. Returns sorted list.

    Fast-path: if a sidecar JSON co-exists with the audio (TTS provider
    supplied native timings), return those directly. Otherwise fall
    back to Whisper.
    """
    sidecar = _try_load_sidecar(audio_path)
    if sidecar is not None:
        return sidecar
    model = _get_model()
    lang = language or settings.CONTENT_LANGUAGE
    logger.info(f"Whisper: transcribing {audio_path} (lang={lang})")
    segments, _info = model.transcribe(
        audio_path,
        language=lang,
        word_timestamps=True,
        vad_filter=False,
    )
    words = []
    for seg in segments:
        if not seg.words:
            continue
        for w in seg.words:
            txt = (w.word or "").strip()
            if txt:
                words.append({"word": txt, "start": float(w.start), "end": float(w.end)})
    logger.info(f"Whisper: extracted {len(words)} words")
    return words
