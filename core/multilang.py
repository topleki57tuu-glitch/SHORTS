"""
Multi-language re-renders of viral videos.

Given a video that has performed well in its source language (e.g. Russian),
we translate the script + metadata, re-synthesize the voice in the target
language, and re-render the video into a new file ready for upload to a
language-specific channel.

This module does NOT auto-upload — separate channels typically need their own
OAuth tokens. Output goes to `output/videos/multilang/<lang>/video_<id>.mp4`
together with a JSON sidecar (`*.meta.json`) containing translated title,
description, hashtags so a publisher script (or human) can upload it later.

Trigger surface:
  - `translate_video(video_id, target_lang)` — async, idempotent
  - `pick_candidates(min_retention=50, min_views=500, limit=5)` — list IDs
  - CLI: `scripts/translate_top.py`
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from config import settings
from core.db import db
from core.llm_service import llm_service
from core.logger import logger
from core.models import Video


SUPPORTED_LANGS: dict[str, dict] = {
    "en": {
        "name": "English",
        "edge_voice": "en-US-AriaNeural",
        "edge_voice_male": "en-US-GuyNeural",
        "gemini_voice": "Aoede",
    },
    "es": {
        "name": "Spanish",
        "edge_voice": "es-ES-ElviraNeural",
        "edge_voice_male": "es-ES-AlvaroNeural",
        "gemini_voice": "Aoede",
    },
}


def _out_dir(lang: str) -> Path:
    p = settings.PROJECT_ROOT / "output" / "videos" / "multilang" / lang
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------- Candidate picking ----------

def pick_candidates(
    *, min_retention: float = 50.0, min_views: int = 500, limit: int = 5
) -> list[int]:
    """IDs of high-performing videos worthy of translation."""
    with db.get_session() as s:
        rows = (
            s.query(Video.id, Video.views, Video.avg_view_pct)
            .filter(Video.video_path.isnot(None))
            .filter(Video.audio_path.isnot(None))
            .filter(Video.script.isnot(None))
            .all()
        )
    scored: list[tuple[int, float]] = []
    for vid, views, ret in rows:
        v = int(views or 0)
        r = float(ret or 0.0)
        if v < min_views or r < min_retention:
            continue
        # Score = retention * log(views) so high retention with modest views
        # also bubbles up.
        from math import log
        scored.append((int(vid), r * log(max(v, 2))))
    scored.sort(key=lambda kv: kv[1], reverse=True)
    return [vid for vid, _ in scored[:limit]]


# ---------- Translation ----------

_TRANSLATE_SYSTEM = (
    "You are a professional YouTube Shorts script translator. Translate the "
    "input from Russian to {lang_name}, preserving:\n"
    "  - Hook punch in the first sentence\n"
    "  - Conversational, energetic tone\n"
    "  - Length within ±15% of the original\n"
    "  - All numbers, names, technical terms\n"
    "Do NOT translate code identifiers. Do NOT add commentary. Output ONLY the "
    "translated script as plain text."
)


async def _translate_script(script: str, lang: str) -> str:
    sys = _TRANSLATE_SYSTEM.format(lang_name=SUPPORTED_LANGS[lang]["name"])
    out = await llm_service.generate(script, sys)
    out = (out or "").strip()
    # Strip accidental markdown fences.
    out = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", out, flags=re.MULTILINE).strip()
    return out


async def _translate_metadata(title: str, description: str, lang: str) -> dict:
    lang_name = SUPPORTED_LANGS[lang]["name"]
    sys = (
        f"Translate YouTube Shorts metadata to {lang_name}. Return JSON only:\n"
        '{"title": "<<=70 chars>>", "description": "<<=400 chars>>", '
        '"hashtags": ["#tag1", "#tag2", ...]}\n'
        "Title: punchy, native-sounding hook (NOT a literal translation).\n"
        "Description: 2-3 short sentences with curiosity gap, then 8-12 niche hashtags.\n"
        "Hashtags must be lowercase, no spaces, relevant to AI/coding niche."
    )
    prompt = f"TITLE: {title}\n\nDESCRIPTION: {description}"
    raw = await llm_service.generate(prompt, sys)
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.MULTILINE)
    m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    try:
        data = json.loads(m.group(0) if m else raw)
    except Exception:
        data = {}
    return {
        "title": (data.get("title") or title)[:90],
        "description": (data.get("description") or description)[:4500],
        "hashtags": [str(h).strip("# ").lower() for h in (data.get("hashtags") or [])][:15],
    }


# ---------- TTS ----------

async def _synthesize(text: str, video_id: int, lang: str) -> str:
    """Synthesize via Edge TTS (Gemini quota is precious; Edge is fine for translations)."""
    import edge_tts

    voice = SUPPORTED_LANGS[lang]["edge_voice"]
    out_path = _out_dir(lang) / f"audio_{video_id}.mp3"
    logger.info(f"multilang TTS: video {video_id} -> {lang} ({voice})")
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out_path))
    # Trim silence for loop-friendly tail.
    try:
        from core.audio_trim import trim_silence
        await asyncio.to_thread(trim_silence, str(out_path))
    except Exception as e:
        logger.debug(f"multilang trim skipped ({e})")
    return str(out_path)


# ---------- Render ----------

async def translate_video(video_id: int, target_lang: str) -> dict | None:
    """Full translate -> TTS -> re-render flow. Idempotent.

    Returns sidecar dict on success, None on failure.
    """
    if target_lang not in SUPPORTED_LANGS:
        logger.warning(f"multilang: unsupported lang {target_lang}")
        return None

    with db.get_session() as s:
        v = s.query(Video).filter(Video.id == video_id).first()
        if not v:
            logger.warning(f"multilang: video {video_id} not found")
            return None
        topic = v.topic
        script = v.script
        # Re-use any cached YT title/description if we have them on the model;
        # otherwise feed topic + first script sentence as a stand-in.
        title_src = topic
        desc_src = (script or "")[:600]

    if not script or len(script) < 30:
        logger.warning(f"multilang: video {video_id} has no script")
        return None

    out_dir = _out_dir(target_lang)
    sidecar_path = out_dir / f"video_{video_id}.meta.json"
    video_out_path = out_dir / f"video_{video_id}.mp4"
    if sidecar_path.exists() and video_out_path.exists():
        logger.info(f"multilang: video {video_id} already translated to {target_lang}")
        try:
            return json.loads(sidecar_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    # 1. Translate script.
    logger.info(f"multilang: translating script for video {video_id} -> {target_lang}")
    new_script = await _translate_script(script, target_lang)
    if not new_script or len(new_script) < 20:
        logger.warning(f"multilang: empty translation for {video_id}")
        return None

    # 2. Translate metadata.
    meta = await _translate_metadata(title_src, desc_src, target_lang)

    # 3. TTS in target language.
    audio_path = await _synthesize(new_script, video_id, target_lang)

    # 4. Re-render video using the same backgrounds we already have on disk.
    #    We re-run the composer with the new audio + script. Backgrounds and
    #    word-timings are recomputed (faster_whisper) inside the composer-friendly
    #    path; but to keep this simple we omit karaoke and just overlay subs.
    try:
        from core.video_composer import video_composer
        # Override output dir for this render so we don't clobber the original.
        original_dir = video_composer.output_dir
        video_composer.output_dir = out_dir
        try:
            video_path = await asyncio.to_thread(
                video_composer.compose,
                audio_path, new_script, video_id,
                None,           # backgrounds: composer falls back to solid color/slideshow
                None,           # words: skip karaoke
                None,           # scene_durations
                "",             # outro_text
                "",             # hook_style
                "",             # format_type
                "",             # outro_label
                "",             # outro_cta
            )
        finally:
            video_composer.output_dir = original_dir
    except Exception as e:
        logger.warning(f"multilang render failed for {video_id}: {e}")
        return None

    sidecar = {
        "video_id": video_id,
        "lang": target_lang,
        "source_topic": topic,
        "translated_title": meta["title"],
        "translated_description": meta["description"],
        "translated_hashtags": meta["hashtags"],
        "translated_script": new_script,
        "audio_path": str(audio_path),
        "video_path": str(video_path),
    }
    sidecar_path.write_text(
        json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info(f"multilang: video {video_id} -> {target_lang} READY at {video_path}")
    return sidecar


async def translate_top(target_lang: str = "en", limit: int = 3) -> list[dict]:
    """Translate top-N viral videos to `target_lang`. Returns sidecars."""
    ids = pick_candidates(limit=limit)
    if not ids:
        logger.info("multilang: no viral candidates yet (need retention >=50% & views >=500)")
        return []
    out: list[dict] = []
    for vid in ids:
        sc = await translate_video(vid, target_lang)
        if sc:
            out.append(sc)
    return out
