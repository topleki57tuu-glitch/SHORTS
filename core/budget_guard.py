"""
Budget guard with daily / monthly spend caps (HH).

Reads from `core.cost_tracker.summary()` and decides whether to allow
new pipeline tasks to consume paid APIs. Three escalating gates:

  - **soft cap** (default 80% of daily budget): warning logged; no block.
  - **hard cap** (100% of daily budget): `is_allowed()` returns False —
    pipeline.generate_full early-exits with `BudgetExceeded` exception,
    task status → "failed" with classified 'permanent' to skip retries.
  - **monthly cap**: same hard-stop logic against rolling 30-day spend.

Resets at 00:00 UTC daily (no separate state — the limit is "spend in
last 24h").

This is **fail-closed**: if cost_tracker is unavailable, we ASSUME the
budget is fine (otherwise a stuck logger would halt the whole channel).
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


LOG_PATH = Path("data/budget_guard_log.yaml")


class BudgetExceeded(RuntimeError):
    """Raised by pipeline when budget gates trip."""


def _caps() -> tuple[float, float, float]:
    """Return (daily_cap_usd, monthly_cap_usd, soft_frac)."""
    daily = float(getattr(settings, "BUDGET_DAILY_USD", 5.0) or 0.0)
    monthly = float(getattr(settings, "BUDGET_MONTHLY_USD", 100.0) or 0.0)
    soft = float(getattr(settings, "BUDGET_SOFT_CAP_FRAC", 0.80))
    return daily, monthly, max(0.1, min(0.99, soft))


def _current_spend() -> tuple[float, float]:
    """Return (24h spend, 30d spend) — fail-open to (0.0, 0.0) on errors."""
    try:
        from core import cost_tracker
        s24 = float(cost_tracker.summary(days=1).get("total_usd", 0.0))
        s30 = float(cost_tracker.summary(days=30).get("total_usd", 0.0))
        return s24, s30
    except Exception as e:
        logger.debug(f"budget_guard: cost_tracker unavailable ({e})")
        return 0.0, 0.0


def _record(state: str, info: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    log = {}
    if LOG_PATH.exists():
        try:
            log = yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {}
        except Exception:
            log = {}
    runs = log.setdefault("events", [])
    runs.append({
        "at": datetime.now(timezone.utc).isoformat(),
        "state": state,
        **info,
    })
    log["events"] = runs[-200:]
    LOG_PATH.write_text(yaml.safe_dump(log, allow_unicode=True), encoding="utf-8")


def status() -> dict:
    """Snapshot — used by ops_dashboard."""
    daily_cap, monthly_cap, soft = _caps()
    s24, s30 = _current_spend()
    return {
        "spend_24h_usd": round(s24, 4),
        "spend_30d_usd": round(s30, 4),
        "daily_cap_usd": daily_cap,
        "monthly_cap_usd": monthly_cap,
        "soft_frac": soft,
        "soft_breached": daily_cap > 0 and s24 >= daily_cap * soft,
        "hard_breached": daily_cap > 0 and s24 >= daily_cap,
        "monthly_breached": monthly_cap > 0 and s30 >= monthly_cap,
    }


def is_allowed() -> bool:
    """Return False if either hard daily cap or monthly cap is breached."""
    if not getattr(settings, "BUDGET_GUARD_ENABLED", True):
        return True
    st = status()
    if st["hard_breached"] or st["monthly_breached"]:
        return False
    return True


def check_or_raise() -> None:
    """Convenience: raise BudgetExceeded if not allowed."""
    if not getattr(settings, "BUDGET_GUARD_ENABLED", True):
        return
    st = status()
    if st["soft_breached"] and not st.get("_soft_logged"):
        logger.warning(
            f"budget_guard: SOFT cap breached — 24h spend "
            f"${st['spend_24h_usd']:.2f} / cap ${st['daily_cap_usd']:.2f}"
        )
        _record("soft", st)
    if st["hard_breached"]:
        _record("hard", st)
        raise BudgetExceeded(
            f"budget_guard: DAILY cap exceeded "
            f"(${st['spend_24h_usd']:.2f} / ${st['daily_cap_usd']:.2f})"
        )
    if st["monthly_breached"]:
        _record("monthly", st)
        raise BudgetExceeded(
            f"budget_guard: MONTHLY cap exceeded "
            f"(${st['spend_30d_usd']:.2f} / ${st['monthly_cap_usd']:.2f})"
        )


__all__ = ["BudgetExceeded", "is_allowed", "check_or_raise", "status"]
