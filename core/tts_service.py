"""
TTS Service for AI Shorts Factory.
Default: Google Gemini (AI Studio). Fallback: edge-tts.
Output: WAV file in output/audio/.

Supports dialog mode: if the script contains [A]: ... [B]: ... markers,
each segment is synthesized with a distinct voice and concatenated.
"""

import base64
import json
import re
import subprocess
import tempfile
import wave
from pathlib import Path
from config import settings
from core.logger import logger
from core.audio_post import normalize_voice


def _group_chars_to_words(
    characters: list[str],
    starts: list[float],
    ends: list[float],
    speed: float = 1.0,
    source_text: str | None = None,
) -> list[dict]:
    """Convert ElevenLabs character-level alignment to word-level timings.

    Whitespace characters delimit words. Each word's ``start`` is the
    first non-space char's start; ``end`` is the last non-space char's
    end. ``speed`` scales the timeline (when we replay the audio at a
    higher framerate, all timings shrink by 1/speed).

    ``source_text`` (optional) is the ORIGINAL pre-SSML script. When
    provided, we drop digit-only tokens that don't appear in the source
    — that's a bulletproof catch for ElevenLabs's SSML-leak bug where
    ``<break time="250ms"/>`` gets partially eaten and leaves the digits
    "25" floating as a phantom spoken word with no script ancestor.
    """
    if not (len(characters) == len(starts) == len(ends)):
        raise ValueError("character/start/end arrays must have equal length")

    words: list[dict] = []
    buf: list[str] = []
    buf_start: float | None = None
    buf_end: float | None = None
    inv = 1.0 / float(speed) if speed else 1.0
    # Belt-and-braces guard: if an SSML tag like <break time="500ms"/>
    # leaks into the character alignment, swallow every char between
    # `<` and `>` so it doesn't end up as a fake "<break" word in the
    # karaoke layer. Normal text rarely contains a literal `<` so this
    # is safe.
    #
    # Real-world failure observed on video_97: EL returned alignment
    # for the TAIL of a tag (e.g. `0ms"/>`) WITHOUT the opening `<`,
    # because the leading characters were swallowed by the model as
    # an actual pause. The state machine alone can't recover from this
    # — see the post-grouping sanitiser below.
    in_tag = False

    for ch, s, e in zip(characters, starts, ends):
        if ch == "<":
            in_tag = True
            # Flush the in-progress word before we drop the tag so we
            # don't glue the preceding token to whatever comes after.
            if buf:
                words.append({
                    "word": "".join(buf),
                    "start": float(buf_start) * inv,
                    "end": float(buf_end) * inv,
                })
                buf, buf_start, buf_end = [], None, None
            continue
        if in_tag:
            if ch == ">":
                in_tag = False
            continue
        if ch.isspace() or ch in ("\n", "\r", "\t"):
            if buf:
                words.append({
                    "word": "".join(buf),
                    "start": float(buf_start) * inv,
                    "end": float(buf_end) * inv,
                })
                buf, buf_start, buf_end = [], None, None
            continue
        # Opportunistic recovery: a stray `>` while NOT in_tag almost
        # always means the matching `<` was lost upstream. Treat it as
        # an end-of-tag marker and discard the current buffer (which
        # holds the rest of the tag fragment, e.g. `0ms"/`).
        if ch == ">" and buf and ("/" in buf or '"' in buf):
            buf, buf_start, buf_end = [], None, None
            continue
        if buf_start is None:
            buf_start = s
        buf_end = e
        buf.append(ch)
    if buf:
        words.append({
            "word": "".join(buf),
            "start": float(buf_start) * inv,
            "end": float(buf_end) * inv,
        })
    # Final sanitiser: drop any word that still looks like an SSML
    # fragment (contains `<`, `>`, `/>` or matches a tag-attribute
    # leftover like `500ms"`). This is the last line of defence
    # against alignment glitches we haven't yet characterised.
    _TAG_LIKE = re.compile(r'[<>]|/>|^\d+ms"|"\s*/?\s*>?$')
    words = [w for w in words if not _TAG_LIKE.search(w.get("word", ""))]

    # Source-text whitelist: if a digit-only word doesn't appear ANYWHERE
    # in the original script, it can't be legitimate — it must be SSML
    # residue. Observed on video_100: ``<break time="250ms"/>`` lost its
    # tail to my regex above, but the leading "25" survived as a fake
    # spoken word ("Согласен или нет? 25 Аргументируй..."). Restricting
    # this to *digit-only* tokens avoids dropping real Russian/English
    # words that EL might have re-tokenised slightly.
    if source_text:
        digit_only = re.compile(r"^\d+$")
        src_digits = set(re.findall(r"\d+", source_text))
        before = len(words)
        words = [
            w for w in words
            if not (digit_only.match(str(w.get("word", "")))
                    and str(w.get("word", "")) not in src_digits)
        ]
        if len(words) != before:
            logger.debug(
                f"_group_chars_to_words: dropped {before - len(words)} digit-only "
                f"phantom word(s) absent from source script"
            )
    return words


def words_sidecar_path(audio_path: str | Path) -> Path:
    """Sidecar JSON path co-located with the audio WAV.

    ``output/audio/video_42.wav -> output/audio/video_42.words.json``.
    Used by ``transcriber.transcribe_words`` to skip Whisper when the
    TTS provider already gave us authoritative word timings.
    """
    p = Path(audio_path)
    return p.with_suffix(".words.json")


# Matches "[A]:", "[B]:", "[a]:" etc. at the start of a line OR mid-text.
_DIALOG_MARKER = re.compile(r"\[([AaBb])\]\s*:?\s*", re.MULTILINE)


def _eleven_keys() -> list[str]:
    """Parse ``ELEVENLABS_API_KEY`` into a list (CSV-aware).

    Both ``,`` and ``;`` are accepted as separators so users can paste
    keys without thinking about format. Empty entries are stripped.
    """
    raw = settings.ELEVENLABS_API_KEY or ""
    return [k.strip() for k in raw.replace(";", ",").split(",") if k.strip()]


def _is_eleven_quota_error(exc: Exception) -> bool:
    """True if an ElevenLabs error indicates we should try the next key.

    Covers: 401 (bad key), 402 (payment required), 403 (forbidden),
    429 (rate limit / quota), and string heuristics for SDK versions
    that wrap the HTTP error without exposing ``status_code``.
    """
    code = (
        getattr(exc, "status_code", None)
        or getattr(getattr(exc, "response", None), "status_code", None)
    )
    if code in (401, 402, 403, 429):
        return True
    msg = str(exc).lower()
    return any(
        kw in msg
        for kw in ("quota", "credit", "rate limit", "exceeded", "unauthorized", "invalid api key")
    )


def _mp3_to_pcm(mp3_bytes: bytes, sample_rate: int = 22050) -> bytes:
    """Decode MP3 bytes to raw signed-16 little-endian mono PCM via ffmpeg.

    ElevenLabs Free tier only emits MP3 (``pcm_*`` formats are gated
    behind Tier 1+). Writing MP3 bytes verbatim into a ``wave``-stamped
    file produced a WAV header that lied about the duration and
    desynchronised everything downstream that read timings from the
    WAV (Whisper word timestamps → karaoke). This helper does an
    honest decode so the resulting WAV duration matches the audio.
    """
    if not mp3_bytes:
        raise RuntimeError("ElevenLabs returned empty audio stream")
    # Resolve ffmpeg the same way the rest of the pipeline does
    # (imageio_ffmpeg bundles a binary so we don't depend on a system PATH).
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        ffmpeg_bin = get_ffmpeg_exe()
    except Exception:
        import shutil
        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
    # ffmpeg over stdin -> stdout, no temp files. ``-f s16le`` emits raw
    # PCM (no WAV header — the caller wraps it via ``wave.open``).
    proc = subprocess.run(
        [
            ffmpeg_bin, "-loglevel", "error", "-y",
            "-i", "pipe:0",
            "-f", "s16le", "-acodec", "pcm_s16le",
            "-ac", "1", "-ar", str(sample_rate),
            "pipe:1",
        ],
        input=mp3_bytes,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", errors="replace")[:500]
        raise RuntimeError(
            f"ffmpeg MP3->PCM decode failed (rc={proc.returncode}): {err}"
        )
    return proc.stdout


def _parse_dialog(text: str) -> list[tuple[str, str]]:
    """
    Split tagged script into [(speaker, chunk), ...].

    Examples:
        "[A] Hello there\n[B] Hi"  -> [("A","Hello there"), ("B","Hi")]
        "Plain text"               -> []  (no markers → caller falls back to single voice)
    """
    if not _DIALOG_MARKER.search(text):
        return []

    segments: list[tuple[str, str]] = []
    last_speaker: str | None = None
    last_pos = 0
    for m in _DIALOG_MARKER.finditer(text):
        if last_speaker is not None:
            chunk = text[last_pos:m.start()].strip()
            if chunk:
                segments.append((last_speaker, chunk))
        last_speaker = m.group(1).upper()
        last_pos = m.end()
    # Tail after the last marker.
    if last_speaker is not None:
        tail = text[last_pos:].strip()
        if tail:
            segments.append((last_speaker, tail))
    return segments


class TTSService:
    """Text-to-speech via Google Gemini AI Studio."""

    def __init__(self):
        self.output_dir = settings.PROJECT_ROOT / "output" / "audio"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        # Sticky pointer into the ElevenLabs key pool. We start each new
        # synth from the last key that worked, so once #1 is exhausted we
        # don't keep paying its 401 RTT on every video — we go straight
        # to #2. Reset to 0 on service restart (keys may have refilled).
        self._eleven_key_idx: int = 0

    async def synthesize(self, text: str, video_id: int) -> str:
        import asyncio
        provider = (settings.TTS_PROVIDER or "gemini").lower()
        if text.startswith("[MOCK RESPONSE]"):
            text = "Это тестовый сценарий для проверки пайплайна."
        # Cost tracking — record char count BEFORE TTS so a synth crash still
        # accounts for the API attempt.
        try:
            from core.cost_tracker import track_tts
            track_tts(chars=len(text or ""), provider=provider, video_id=video_id)
        except Exception:
            pass

        # Inject emotional prosody directive — Gemini ONLY. The directive
        # is plain English ("Say this in an energetic tone: ..."), which
        # Gemini understands as a system instruction. ElevenLabs is a pure
        # TTS engine and would literally read the instruction aloud at the
        # start of every video AND bill ~140 chars of free-tier quota for
        # nothing. Edge-TTS also ignores it but the marker survives in the
        # output, so we keep it raw for non-Gemini providers.
        if provider == "gemini" and getattr(settings, "TTS_PROSODY_ENABLED", True):
            try:
                from core.prosody import add_prosody
                styled_text = add_prosody(text)
            except Exception as e:
                logger.warning(f"prosody inject failed ({e}); using raw text")
                styled_text = text
        else:
            styled_text = text

        if provider == "gemini":
            try:
                path = await asyncio.to_thread(self._gemini, styled_text, video_id)
            except Exception as e:
                logger.warning(f"TTS(Gemini) failed ({type(e).__name__}: {e}); falling back to edge-tts")
                # edge-tts doesn't understand prosody headers -> strip them.
                path = await self._edge(text, video_id)
        elif provider == "elevenlabs":
            try:
                # Pass raw `text` (no prosody) — ElevenLabs uses VoiceSettings
                # for expressivity instead. styled_text == text in this branch.
                path = await asyncio.to_thread(self._elevenlabs, text, video_id)
            except Exception as e:
                logger.warning(f"TTS(ElevenLabs) failed ({type(e).__name__}: {e}); falling back to edge-tts")
                path = await self._edge(text, video_id)
        else:
            path = await self._edge(text, video_id)
        return await asyncio.to_thread(normalize_voice, path)

    # --- Gemini (sync, blocking call wrapped by pipeline via to_thread if needed) ---
    def _gemini(self, text: str, video_id: int) -> str:
        import random
        from google import genai
        from google.genai import types

        if not settings.GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY not set in .env")

        out_path = self.output_dir / f"video_{video_id}.wav"
        client = genai.Client(api_key=settings.GEMINI_API_KEY)

        # Speed shift via framerate (pitch+tempo together; ~5% unnoticeable).
        speed = max(0.5, min(2.0, float(settings.AUDIO_SPEED)))
        framerate = int(24000 * speed)

        # ---- Dialog mode: synthesize each [A]/[B] segment with its voice ----
        segments = _parse_dialog(text) if getattr(settings, "DIALOG_TTS_ENABLED", True) else []
        if segments:
            voice_a = settings.DIALOG_VOICE_A
            voice_b = settings.DIALOG_VOICE_B
            logger.info(
                f"TTS(Gemini): dialog mode for video {video_id} — "
                f"{len(segments)} segments, voices A={voice_a} / B={voice_b}"
            )
            pcm_chunks: list[bytes] = []
            for i, (speaker, chunk) in enumerate(segments):
                vname = voice_a if speaker == "A" else voice_b
                logger.info(f"  seg {i+1}/{len(segments)} [{speaker}] {len(chunk)} chars (voice={vname})")
                pcm_chunks.append(self._gemini_synth(client, types, chunk, vname))
            pcm = b"".join(pcm_chunks)
        else:
            # Genre-aware voice pick: query video metadata so calm voices go
            # to educational/historical and dramatic ones to mystery/horror.
            # Falls back to uniform random when metadata is missing.
            fmt, hook = "", ""
            try:
                from core.db import db as _db
                from core.models import Video
                with _db.get_session() as _s:
                    v = _s.query(Video).filter_by(id=video_id).first()
                    if v:
                        fmt = v.format_type or ""
                        hook = v.hook_style or ""
            except Exception as e:
                logger.debug(f"voice_picker metadata lookup failed: {e}")
            try:
                from core.voice_picker import pick_voice
                voice = pick_voice(format_type=fmt, hook_style=hook)
            except Exception as e:
                logger.debug(f"voice_picker failed ({e}); using uniform random")
                voice = (
                    random.choice(settings.GEMINI_VOICE_POOL)
                    if settings.VOICE_ROTATE and settings.GEMINI_VOICE_POOL
                    else settings.GEMINI_VOICE
                )
            logger.info(
                f"TTS(Gemini): synthesizing video {video_id} "
                f"({len(text)} chars, voice={voice}, fmt={fmt or '?'}, hook={hook or '?'})"
            )
            pcm = self._gemini_synth(client, types, text, voice)

        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(framerate)
            wf.writeframes(pcm)

        logger.info(f"TTS(Gemini): saved to {out_path} (speed={speed}x)")
        return str(out_path)

    def _gemini_synth(self, client, types, text: str, voice: str) -> bytes:
        """One Gemini TTS call → raw PCM bytes (24kHz mono s16le)."""
        from core.net_resilience import with_retry
        
        def _call():
            response = client.models.generate_content(
                model=settings.GEMINI_TTS_MODEL,
                contents=text,
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(
                        voice_config=types.VoiceConfig(
                            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                voice_name=voice
                            )
                        )
                    ),
                ),
            )
            return response.candidates[0].content.parts[0].inline_data.data

        return with_retry(_call, label=f"gemini_synth_{voice}")

    # --- ElevenLabs (sync, blocking) ---
    def _elevenlabs(self, text: str, video_id: int) -> str:
        """ElevenLabs TTS with multi-key failover.

        ``ELEVENLABS_API_KEY`` may contain one or many keys (CSV). We try
        them starting from ``self._eleven_key_idx`` (sticky — last winner)
        and advance on quota/auth errors (401/402/403/429). On success we
        update the sticky pointer so the next video starts on the same
        working key without re-burning RTT on dead ones.

        If all keys fail, we raise so ``synthesize()`` can fall back to
        edge-tts. Dialog and single-voice modes are both retried atomically
        — a partial failure mid-segment restarts the whole text on the
        next key (simpler than per-segment continuation, and only wastes
        a few hundred chars in the rare quota-mid-script case).
        """
        from elevenlabs.client import ElevenLabs

        keys = _eleven_keys()
        if not keys:
            raise RuntimeError("ELEVENLABS_API_KEY not set in .env")

        out_path = self.output_dir / f"video_{video_id}.wav"
        # ElevenLabs PCM output is 22050 Hz s16le mono. Speed shift via
        # framerate (same trick as Gemini path; ~5% is unnoticeable).
        speed = max(0.5, min(2.0, float(settings.AUDIO_SPEED)))
        framerate = int(22050 * speed)

        segments = _parse_dialog(text) if getattr(settings, "DIALOG_TTS_ENABLED", True) else []
        is_dialog = bool(segments)
        if is_dialog:
            voice_a = settings.ELEVENLABS_DIALOG_VOICE_A
            voice_b = settings.ELEVENLABS_DIALOG_VOICE_B
        else:
            voice_id = settings.ELEVENLABS_VOICE

        last_err: Exception | None = None
        # Try every key starting from sticky pointer; ring-buffer style.
        for attempt in range(len(keys)):
            idx = (self._eleven_key_idx + attempt) % len(keys)
            key = keys[idx]
            key_label = f"#{idx + 1}/{len(keys)} ({key[:8]}…)"
            try:
                client = ElevenLabs(api_key=key)
                if is_dialog:
                    logger.info(
                        f"TTS(ElevenLabs): dialog mode for video {video_id} — "
                        f"{len(segments)} segments, key={key_label}, "
                        f"voices A={voice_a[:8]}… / B={voice_b[:8]}…"
                    )
                    pcm_chunks: list[bytes] = []
                    # For dialog mode, each segment has its own alignment.
                    # We concatenate audio and offset each segment's char
                    # times by the running cumulative duration so the
                    # final word timeline matches the concatenated WAV.
                    char_buf: list[str] = []
                    start_buf: list[float] = []
                    end_buf: list[float] = []
                    cum_secs = 0.0
                    seg_alignments_ok = True
                    for i, (speaker, chunk) in enumerate(segments):
                        vid = voice_a if speaker == "A" else voice_b
                        logger.info(
                            f"  seg {i+1}/{len(segments)} [{speaker}] "
                            f"{len(chunk)} chars (voice={vid[:8]}…)"
                        )
                        seg_pcm, seg_align = self._eleven_synth(client, chunk, vid)
                        pcm_chunks.append(seg_pcm)
                        # Native timing arrays come at 22050 Hz mono; the
                        # WAV is written at the *speed-adjusted* framerate,
                        # so audio plays back faster but seg_align times
                        # are still in native seconds. We accumulate in
                        # native seconds and scale once at the end.
                        seg_native_secs = len(seg_pcm) / 2 / 22050  # s16 mono
                        if seg_align is None:
                            seg_alignments_ok = False
                        else:
                            char_buf.extend(seg_align["characters"])
                            start_buf.extend(t + cum_secs for t in seg_align["character_start_times_seconds"])
                            end_buf.extend(t + cum_secs for t in seg_align["character_end_times_seconds"])
                            # Insert a synthetic space between segments so
                            # the word-grouper doesn't merge end of A with
                            # start of B.
                            char_buf.append(" ")
                            start_buf.append(cum_secs + seg_native_secs)
                            end_buf.append(cum_secs + seg_native_secs)
                        cum_secs += seg_native_secs
                    pcm = b"".join(pcm_chunks)
                    final_alignment = (
                        {"characters": char_buf,
                         "character_start_times_seconds": start_buf,
                         "character_end_times_seconds": end_buf}
                        if seg_alignments_ok and char_buf else None
                    )
                else:
                    logger.info(
                        f"TTS(ElevenLabs): synthesizing video {video_id} "
                        f"({len(text)} chars, key={key_label}, "
                        f"voice={voice_id[:8]}…, model={settings.ELEVENLABS_MODEL})"
                    )
                    pcm, final_alignment = self._eleven_synth(client, text, voice_id)

                # Success — pin the sticky pointer to this key.
                self._eleven_key_idx = idx
                with wave.open(str(out_path), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(framerate)
                    wf.writeframes(pcm)

                # Emit word-level sidecar so the pipeline can skip Whisper.
                # The audio plays back at framerate=22050*speed (faster),
                # so all native char times shrink by 1/speed on the
                # *played* timeline. _group_chars_to_words handles that.
                if final_alignment is not None:
                    try:
                        words = _group_chars_to_words(
                            final_alignment["characters"],
                            final_alignment["character_start_times_seconds"],
                            final_alignment["character_end_times_seconds"],
                            speed=speed,
                            # Pass the ORIGINAL (pre-SSML) script so the
                            # whitelist filter can drop EL's phantom digit
                            # tokens like "25" leaked from <break time="250ms"/>.
                            source_text=text,
                        )
                        # Coverage validator: EL has been observed (video 119,
                        # May 2026) to return full audio but truncated
                        # alignment — only the first ~5s of a 36s WAV had
                        # word timings, breaking karaoke + all word-driven
                        # overlays for the rest of the video. Detect that
                        # here and refuse to write a sidecar: the pipeline
                        # then falls back to Whisper which aligns the full
                        # audio reliably. Threshold 0.70 leaves headroom for
                        # legitimate trailing silence (the WAV often has
                        # ~1s tail after the last spoken word).
                        played_secs = (len(pcm) / 2 / 22050) / speed
                        last_end = float(words[-1]["end"]) if words else 0.0
                        coverage = (last_end / played_secs) if played_secs > 0 else 0.0
                        if coverage < 0.70:
                            logger.warning(
                                f"TTS(ElevenLabs): alignment covers only "
                                f"{coverage*100:.0f}% of audio "
                                f"({last_end:.1f}s of {played_secs:.1f}s, "
                                f"{len(words)} words) — likely an EL API "
                                f"truncation bug; skipping sidecar so "
                                f"transcriber falls back to Whisper for "
                                f"full-length word timings"
                            )
                        else:
                            sidecar = words_sidecar_path(out_path)
                            sidecar.write_text(
                                json.dumps(
                                    {"source": "elevenlabs", "speed": speed, "words": words},
                                    ensure_ascii=False,
                                ),
                                encoding="utf-8",
                            )
                            logger.info(
                                f"TTS(ElevenLabs): wrote {len(words)} word timings "
                                f"to {sidecar.name} (coverage={coverage*100:.0f}%)"
                            )
                    except Exception as e:
                        logger.warning(
                            f"TTS(ElevenLabs): could not emit word sidecar ({e}); "
                            f"pipeline will fall back to Whisper"
                        )
                logger.info(
                    f"TTS(ElevenLabs): saved to {out_path} (speed={speed}x, key={key_label})"
                )
                return str(out_path)

            except Exception as e:
                last_err = e
                if _is_eleven_quota_error(e):
                    logger.warning(
                        f"TTS(ElevenLabs): key {key_label} exhausted/unauthorized "
                        f"({type(e).__name__}: {e}); trying next key"
                    )
                    continue
                # Non-quota errors (network, 5xx, malformed response) —
                # also worth retrying on a different key, but log louder
                # so a real bug doesn't get silently masked.
                logger.error(
                    f"TTS(ElevenLabs): unexpected error on key {key_label} "
                    f"({type(e).__name__}: {e}); trying next key"
                )
                continue

        # All keys burnt — surface the last error so the caller can fall
        # back to edge-tts (see synthesize() dispatch).
        raise RuntimeError(
            f"All {len(keys)} ElevenLabs keys failed; last error: {last_err}"
        ) from last_err

    def _eleven_synth(self, client, text: str, voice_id: str) -> tuple[bytes, dict | None]:
        """One ElevenLabs call → (PCM bytes, character alignment or None).

        Uses ``convert_with_timestamps`` so we get character-level timings
        in the same response as the audio. This lets us skip Whisper
        entirely for ElevenLabs voices — eliminating Russian-ASR noise
        that previously caused 80%+ of words on screen to display the
        wrong text. Timings are returned in *native* (un-sped-up) seconds
        so the caller can scale them by 1/speed if needed.

        Returns ``alignment = None`` if the SDK call falls back (older
        SDK versions or quota-aware retries). The pipeline gracefully
        degrades to Whisper in that case.
        """
        from elevenlabs import VoiceSettings

        voice_settings = VoiceSettings(
            stability=float(settings.ELEVENLABS_STABILITY),
            similarity_boost=float(settings.ELEVENLABS_SIMILARITY_BOOST),
            style=float(settings.ELEVENLABS_STYLE),
            use_speaker_boost=True,
        )
        # Optionally inject SSML <break .../> tags for more human pacing.
        # ElevenLabs's multilingual model honours these natively; the tag
        # itself is consumed by the TTS engine and is NOT supposed to
        # appear in the character alignment response. ``_group_chars_to_words``
        # also strips any leaked tags defensively as belt-and-braces.
        send_text = text
        if getattr(settings, "ELEVENLABS_SSML_BREAKS_ENABLED", False):
            try:
                from core.ssml_breaks import inject_breaks
                send_text = inject_breaks(text, lang=settings.CONTENT_LANGUAGE)
            except Exception as e:
                logger.debug(f"TTS(ElevenLabs): SSML inject skipped ({e})")

        try:
            resp = client.text_to_speech.convert_with_timestamps(
                voice_id=voice_id,
                model_id=settings.ELEVENLABS_MODEL,
                text=send_text,
                # mp3_44100_128 is universally available across all
                # ElevenLabs plans (including Free); pcm_* requires Tier 1+.
                output_format="mp3_44100_128",
                voice_settings=voice_settings,
            )
            mp3_bytes = base64.b64decode(resp.audio_base_64)
            alignment = None
            # Prefer normalized_alignment (chars match what was actually
            # spoken after text-normalisation, e.g. "70%" -> "семьдесят
            # процентов"). Fall back to raw alignment if missing.
            for src in (resp.normalized_alignment, resp.alignment):
                if src is None:
                    continue
                alignment = {
                    "characters": list(src.characters),
                    "character_start_times_seconds": [float(x) for x in src.character_start_times_seconds],
                    "character_end_times_seconds": [float(x) for x in src.character_end_times_seconds],
                }
                break
        except Exception as e:
            # Fall back to plain `convert` so the audio still ships even
            # if the timestamps endpoint is unavailable (very old SDKs).
            logger.warning(
                f"TTS(ElevenLabs): convert_with_timestamps failed ({type(e).__name__}: {e}); "
                f"falling back to plain convert (no native timings)"
            )
            stream = client.text_to_speech.convert(
                voice_id=voice_id,
                model_id=settings.ELEVENLABS_MODEL,
                text=text,
                output_format="mp3_44100_128",
                voice_settings=voice_settings,
            )
            mp3_bytes = b"".join(stream) if hasattr(stream, "__iter__") else bytes(stream)
            alignment = None

        pcm = _mp3_to_pcm(mp3_bytes, sample_rate=22050)
        return pcm, alignment

    # --- Edge fallback ---
    async def _edge(self, text: str, video_id: int) -> str:
        import edge_tts

        # Edge TTS doesn't support multi-voice; strip dialog markers so they're
        # not read out loud as "left bracket A right bracket".
        clean_text = _DIALOG_MARKER.sub("", text)
        voice = "ru-RU-SvetlanaNeural" if settings.CONTENT_LANGUAGE == "ru" else "en-US-AriaNeural"
        out_path = self.output_dir / f"video_{video_id}.mp3"
        logger.info(f"TTS(edge): synthesizing video {video_id} (voice={voice})")
        communicate = edge_tts.Communicate(clean_text, voice)
        await communicate.save(str(out_path))
        logger.info(f"TTS(edge): saved to {out_path}")
        return str(out_path)


tts_service = TTSService()
