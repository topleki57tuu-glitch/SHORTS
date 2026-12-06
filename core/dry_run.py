"""Dry-run mode for the publish path.

When ``DRY_RUN_PUBLISH`` is True, the YouTube upload step is replaced
with a no-op that:

  - Copies the final video to ``output/dryrun/video_<id>.mp4`` so the
    operator can preview it locally.
  - Returns a synthetic external_id of shape ``DRYRUN-<unix_ts>`` so
    downstream DB writes don't crash on NULL.
  - Logs a clear DRYRUN line at INFO level for log-grep observability.

Scope is **deliberately narrow** — only YouTube upload is gated. All
other steps (TTS, video compose, brand-safe check, fact-check, etc.)
run normally because:

  1. They have to run for the dry-run to be useful — you can't preview
     a video that wasn't rendered.
  2. They're idempotent and cheap to repeat — TTS regenerates from
     scratch, compose re-renders from inputs. Only the YT upload is
     a one-way door.
  3. Gating them adds N branches across the codebase that would all
     drift over time. Keeping the surface area to one file (this one)
     makes the abstraction durable.

If you ever need to gate something else (e.g. paid LLM calls during
expensive experiments), follow the same pattern: `if is_dry_run():
return mock_value`, log a DRYRUN line, done.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
DRYRUN_OUTPUT_DIR = _ROOT / "output" / "dryrun"


def is_dry_run() -> bool:
    """Single source of truth for dry-run state. Reads ``settings`` each
    call (no caching) so a runtime ``settings.DRY_RUN_PUBLISH = True``
    toggle from the CLI / dashboard takes effect immediately, without
    a pipeline restart."""
    return bool(getattr(settings, "DRY_RUN_PUBLISH", False))


def mock_upload(video_path: str, *, title: str = "") -> str:
    """Replacement for ``youtube_publisher.upload`` in dry-run mode.

    Returns a synthetic external_id with shape ``DRYRUN-<ts>``. The
    operator can grep for it in the DB to find dry-run records:

        SELECT id, topic, external_id FROM videos
        WHERE external_id LIKE 'DRYRUN-%';

    We deliberately use a prefix the real YT video-id space cannot
    produce (real IDs are 11 url-safe-base64 chars, never contain a
    dash followed by digits at the start).
    """
    DRYRUN_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    src = Path(video_path)
    if src.exists():
        try:
            # Preserve the original filename so it stays traceable to
            # the source video_NN.mp4. If the dest already exists
            # (re-run of the same video in dry-run), overwrite — the
            # previous mock copy is irrelevant.
            dst = DRYRUN_OUTPUT_DIR / src.name
            if dst.exists():
                dst.unlink()
            shutil.copy2(src, dst)
            logger.info(f"DRYRUN: copied {src.name} -> {dst}")
        except Exception as e:
            logger.warning(f"DRYRUN: could not copy {src} ({e})")
    else:
        logger.warning(f"DRYRUN: source video missing: {src}")

    mock_id = f"DRYRUN-{int(time.time())}"
    logger.info(
        f"DRYRUN: skipping YouTube upload (title={title!r}); "
        f"returning mock external_id={mock_id}"
    )
    return mock_id


def status_summary() -> dict:
    """For ``scripts/dry_run.py status`` and dashboard widgets."""
    return {
        "enabled": is_dry_run(),
        "output_dir": str(DRYRUN_OUTPUT_DIR),
        "preview_files": sorted(p.name for p in DRYRUN_OUTPUT_DIR.glob("*.mp4"))
        if DRYRUN_OUTPUT_DIR.exists() else [],
    }
