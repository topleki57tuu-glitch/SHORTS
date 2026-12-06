"""
Config journal — per-video snapshot of the **retention-affecting**
settings used for that render, so a regression guard can later
correlate retention swings with config changes.

Why a journal and not a column on ``Video``?
-------------------------------------------
* Settings drift constantly during development; we don't want to
  alter the schema each time we add one.
* The journal is append-only and stored as JSONL alongside the DB
  so it survives DB resets / migrations and is trivial to inspect
  with ``Get-Content`` / ``cat``.

What gets snapshotted
---------------------
A whitelisted subset of ``config.settings`` — only flags that
*plausibly* move retention. Adding a key here is cheap; tracking
unrelated knobs (DB pool size, paths, etc.) is noise. Anything
not in :data:`TRACKED_KEYS` is ignored.

Each entry hashes the snapshot itself with SHA-1, so two videos
sharing the same config trivially deduplicate by hash. Hash also
groups videos for ``regression_guard``'s ratio comparisons.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Iterable

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
JOURNAL_PATH = _ROOT / "data" / "config_journal.jsonl"


# ─── Whitelist ──────────────────────────────────────────────────────────────
#
# Keep this list short and meaningful. Each addition shifts the hash
# space, which retroactively partitions historical entries — accept
# that on purpose so old entries don't poison new comparisons.

TRACKED_KEYS: tuple[str, ...] = (
    # Hook / opener
    "STOP_SCROLL_ENABLED",
    "STOP_SCROLL_DURATION_S",
    "VISUAL_HOOK_POOL_ENABLED",
    "HOOK_DUEL_ENABLED",
    "HOOK_DUEL_N",
    "HOOK_JUDGE_ENABLED",
    "HOOK_LENGTH_EPSILON",
    # Karaoke / subtitles
    "KARAOKE_SUBTITLES",
    "TRANSCRIPT_ALIGN_ENABLED",
    # Mid-roll structure
    "MID_HOOK_ENABLED",
    "MID_CLIFFHANGER_ENABLED",
    "CLIFFHANGER_ENABLED",
    "REVEAL_DELAY_ENABLED",
    # Loop / outro
    "LOOP_ENDING_ENABLED",
    "BRAND_STAMP_ENABLED",
    "REPLAY_BAIT_ENABLED",
    "CHANNEL_LOOP_ENABLED",
    # Visual punch
    "PATTERN_INTERRUPT_ENABLED",
    "DYNAMIC_ZOOM_ENABLED",
    "DYNAMIC_ZOOM_FACTOR",
    "SPEED_RAMP_ENABLED",
    "VIGNETTE_GLOW_ENABLED",
    "NEON_GLOW_ENABLED",
    "AUDIO_WAVEFORM_ENABLED",
    "SPLIT_SCREEN_SATISFYING_ENABLED",
    # Overlays driven by script
    "QUIZ_CARDS_ENABLED",
    "QUIZ_INJECT_ENABLED",
    "QUIZ_INJECT_PROBABILITY",
    "QUESTION_STING_ENABLED",
    "DOODLE_ENABLED",
    "TEXT_REVEAL_ENABLED",
    "WORD_BURST_ENABLED",
    "KEYWORD_CUTAWAY_ENABLED",
    # Audio / TTS
    "TTS_PROVIDER",
    "AUDIO_SPEED",
    "MUSIC_DUCKING_ENABLED",
    # CTA / bandits
    "CTA_OPTIMIZER_ENABLED",
    "VIRAL_TEMPLATES_ENABLED",
    "COMMENT_BAIT_ENABLED",
    # Encoder
    "VIDEO_ENCODER",
)


# ─── Snapshot ────────────────────────────────────────────────────────────────

def snapshot_settings(settings_obj: Any | None = None) -> dict[str, Any]:
    """Pluck the tracked keys off ``settings`` (defaults to ``config.settings``).

    Returns ``{key: value}`` with values coerced to JSON-friendly types
    (bool/int/float/str). Missing keys are skipped — a setting that
    didn't exist when the video rendered shouldn't be in its hash.
    """
    if settings_obj is None:
        from config import settings as settings_obj
    out: dict[str, Any] = {}
    for k in TRACKED_KEYS:
        if not hasattr(settings_obj, k):
            continue
        v = getattr(settings_obj, k)
        if isinstance(v, (bool, int, float, str)) or v is None:
            out[k] = v
        else:
            out[k] = repr(v)
    return out


def hash_snapshot(snap: dict[str, Any]) -> str:
    """Stable short SHA-1 over the snapshot dict (sorted-keys JSON)."""
    payload = json.dumps(snap, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


# ─── Persist ────────────────────────────────────────────────────────────────

def record(video_id: int, settings_obj: Any | None = None) -> str:
    """Append a journal entry for ``video_id`` and return its config hash.

    Best-effort — never raises. Caller in the pipeline should treat a
    failure here as "we lost one observation" rather than "abort".
    """
    try:
        snap = snapshot_settings(settings_obj)
        h = hash_snapshot(snap)
        JOURNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {"ts": int(time.time()), "video_id": int(video_id),
             "hash": h, "snapshot": snap},
            ensure_ascii=False,
        )
        with JOURNAL_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return h
    except Exception as e:
        logger.debug(f"config_journal: record failed ({e})")
        return ""


# ─── Read ───────────────────────────────────────────────────────────────────

def iter_entries(path: Path | None = None) -> Iterable[dict]:
    """Yield each journal entry in chronological order."""
    p = path or JOURNAL_PATH
    if not p.exists():
        return
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except Exception:
                continue
    except Exception as e:
        logger.warning(f"config_journal: read failed ({e})")


def video_to_hash(path: Path | None = None) -> dict[int, str]:
    """Return the most-recent config hash recorded for each video_id."""
    out: dict[int, str] = {}
    for e in iter_entries(path):
        try:
            out[int(e["video_id"])] = str(e["hash"])
        except Exception:
            continue
    return out


def diff_last_two(path: Path | None = None) -> dict | None:
    """Return ``{"prev": str, "curr": str, "changed": [keys...]}`` for the
    two most recent DISTINCT hashes; None if the journal has fewer than
    two distinct entries.

    Useful for the dashboard / startup banner ("config changed since
    last render: TRANSCRIPT_ALIGN_ENABLED, NEON_GLOW_ENABLED").
    """
    entries = list(iter_entries(path))
    if not entries:
        return None
    # Walk backwards, collect last-seen-of-hash snapshots.
    seen: list[dict] = []
    seen_hashes: set[str] = set()
    for e in reversed(entries):
        h = str(e.get("hash") or "")
        if h and h not in seen_hashes:
            seen_hashes.add(h)
            seen.append(e)
        if len(seen) >= 2:
            break
    if len(seen) < 2:
        return None
    curr, prev = seen[0], seen[1]
    a, b = prev.get("snapshot") or {}, curr.get("snapshot") or {}
    changed = sorted({k for k in set(a) | set(b) if a.get(k) != b.get(k)})
    return {
        "prev": prev["hash"], "curr": curr["hash"],
        "changed": changed,
        "prev_snapshot": a, "curr_snapshot": b,
    }
