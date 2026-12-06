"""
Runtime admin state (pause flag + feature-flag overrides).

This is the *runtime* configuration channel — separate from `config.py`
which lives in the codebase. The owner toggles things from Telegram
(`/pause 4h`, `/feature persona off`) and the values land here in YAML.
The pipeline / scheduler / generator query this on every tick so changes
take effect within seconds, no restart needed.

Storage (`data/admin_state.yaml`):
  paused_until: <unix_ts> | null
  feature_flags:
    PERSONA_ENABLED: false      # overrides the static value in config.py
    SCRIPT_JUDGE_ENABLED: true
    ...
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = _ROOT / "data" / "admin_state.yaml"
_lock = threading.Lock()


def _load() -> dict:
    if not STATE_PATH.exists():
        return {"paused_until": None, "feature_flags": {}}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("paused_until", None)
        d.setdefault("feature_flags", {})
        return d
    except Exception as e:
        logger.warning(f"admin_state: load failed ({e})")
        return {"paused_until": None, "feature_flags": {}}


def _save(d: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


# --------------- pause ---------------

def is_paused() -> bool:
    """Return True if pipeline should currently NOT pick new work."""
    d = _load()
    until = d.get("paused_until")
    if until is None:
        return False
    try:
        return time.time() < float(until)
    except Exception:
        return False


def pause(hours: float) -> int:
    """Pause for `hours` hours (clamped 0-72). Returns the unix timestamp
    until which the pause is active."""
    hours = max(0.0, min(72.0, float(hours)))
    until = int(time.time() + hours * 3600)
    with _lock:
        d = _load()
        d["paused_until"] = until
        _save(d)
    logger.info(f"admin_state: paused for {hours:.1f}h (until {until})")
    return until


def resume() -> None:
    with _lock:
        d = _load()
        d["paused_until"] = None
        _save(d)
    logger.info("admin_state: resumed")


def paused_until() -> int | None:
    d = _load()
    until = d.get("paused_until")
    try:
        return int(until) if until is not None else None
    except Exception:
        return None


# --------------- feature flag overrides ---------------

def feature_override(name: str) -> bool | None:
    """Return the runtime override for a feature flag, or None if unset.

    Pipeline code should treat None as "no override, use settings value".
    """
    if not name:
        return None
    d = _load()
    flags = d.get("feature_flags") or {}
    if name not in flags:
        return None
    val = flags.get(name)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.lower() in ("1", "true", "on", "yes")
    return None


def set_feature(name: str, value: bool) -> None:
    if not name:
        return
    with _lock:
        d = _load()
        d.setdefault("feature_flags", {})[name] = bool(value)
        _save(d)
    logger.info(f"admin_state: feature '{name}' -> {value}")


def clear_feature(name: str) -> bool:
    if not name:
        return False
    with _lock:
        d = _load()
        flags = d.get("feature_flags") or {}
        if name in flags:
            flags.pop(name)
            d["feature_flags"] = flags
            _save(d)
            return True
    return False


def list_features() -> dict:
    d = _load()
    return dict(d.get("feature_flags") or {})


def is_enabled(setting_name: str, default: bool = True) -> bool:
    """Helper: returns the runtime override if present, otherwise the value
    from `config.settings.<setting_name>`. Use this in pipeline code to make
    a setting toggleable from Telegram without a restart.
    """
    override = feature_override(setting_name)
    if override is not None:
        return override
    try:
        from config import settings
        return bool(getattr(settings, setting_name, default))
    except Exception:
        return default
