"""
Multi-channel orchestrator (HF).

Lets a single instance manage multiple YouTube channels by stacking
per-channel config overlays on top of the global `config.settings`. A
channel profile is a dict in `data/channels.yaml`:

```yaml
channels:
  - id: aidev
    name: AI Dev Shorts
    youtube_token_file: tokens/aidev.json
    overrides:
      CONTENT_LANGUAGE: ru
      NICHE_KEYWORDS: ["AI", "GPT", "Python"]
      YOUTUBE_CHANNEL_HANDLE: "@aidev"
  - id: cookhacks
    name: Cook Hacks
    youtube_token_file: tokens/cookhacks.json
    overrides:
      CONTENT_LANGUAGE: en
      NICHE_KEYWORDS: ["cooking", "kitchen", "recipe"]
```

Use `with channel_context("aidev"): ...` to scope a block of pipeline
work to that profile. All `getattr(settings, X, default)` reads inside
that context see the overlay values; outside it, the global config is
unchanged. Thread-safe via `contextvars`.

The orchestrator does NOT spawn separate processes — keeps state shared
(cost tracker, anomaly detector, scheduler). Designed for 2-5 channels
on one box. Beyond that, run separate instances.
"""
from __future__ import annotations

import contextlib
import contextvars
from pathlib import Path
from typing import Any

import yaml

from config import settings
from core.logger import logger


CHANNELS_PATH = Path("data/channels.yaml")
_current_channel: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_mc_current_channel", default=None,
)
_overrides_stack: contextvars.ContextVar[list[dict]] = contextvars.ContextVar(
    "_mc_override_stack", default=[],
)


def load_channels() -> list[dict]:
    if not CHANNELS_PATH.exists():
        return []
    try:
        data = yaml.safe_load(CHANNELS_PATH.read_text(encoding="utf-8")) or {}
        out = data.get("channels") or []
        return [c for c in out if c.get("id")]
    except Exception as e:
        logger.warning(f"multi_channel: load failed ({e})")
        return []


def get_channel(channel_id: str) -> dict | None:
    for c in load_channels():
        if c.get("id") == channel_id:
            return c
    return None


def current_channel_id() -> str | None:
    try:
        return _current_channel.get()
    except LookupError:
        return None


def overlay() -> dict:
    """Return the merged overlay for the current context (top of stack)."""
    stack = _overrides_stack.get()
    return stack[-1] if stack else {}


def get_setting(name: str, default: Any = None) -> Any:
    """Drop-in for `getattr(settings, name, default)` that respects overlays."""
    ov = overlay()
    if name in ov:
        return ov[name]
    return getattr(settings, name, default)


@contextlib.contextmanager
def channel_context(channel_id: str):
    """Push a channel's overrides onto the stack for the duration of the with."""
    ch = get_channel(channel_id)
    if not ch:
        raise KeyError(f"multi_channel: unknown channel id {channel_id!r}")
    ov = dict(ch.get("overrides") or {})
    stack = list(_overrides_stack.get())
    stack.append(ov)
    tok_stack = _overrides_stack.set(stack)
    tok_ch = _current_channel.set(channel_id)
    logger.debug(f"multi_channel: entered context {channel_id} ({len(ov)} overrides)")
    try:
        yield ch
    finally:
        _overrides_stack.reset(tok_stack)
        _current_channel.reset(tok_ch)


def enabled() -> bool:
    return getattr(settings, "MULTI_CHANNEL_ENABLED", False) and bool(load_channels())


def list_channel_ids() -> list[str]:
    return [c["id"] for c in load_channels()]


__all__ = [
    "load_channels", "get_channel", "current_channel_id", "channel_context",
    "get_setting", "enabled", "list_channel_ids",
]
