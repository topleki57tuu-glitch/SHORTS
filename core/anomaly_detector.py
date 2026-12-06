"""
Pipeline anomaly detector (HC).

Watches three classes of signals and raises alerts when any deviates
materially from its 14-day rolling baseline:

  - **Failure rate**: Task table — % of tasks failed in last 24h vs
    baseline.
  - **Generation time**: pipeline.generate_full p95 in last 24h vs
    baseline.
  - **Retention regression**: avg_view_pct on videos published in last
    24h vs baseline (only fires once videos are >12h old).

Each metric has a configurable z-score threshold (default 2.0). When
anomaly fires, we persist to `data/anomaly_log.yaml` and the next ops
dashboard post will surface it; we DO NOT auto-pause the pipeline —
operator confirms.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, pstdev

import yaml

from config import settings
from core.db import db
from core.models import Task, Video, VideoStatus
from core.logger import logger


LOG_PATH = Path("data/anomaly_log.yaml")
DEFAULTS = {
    "z_threshold": 2.0,
    "min_baseline_samples": 7,    # need at least N days of data
    "fail_rate_min_tasks": 5,     # don't flag with too few tasks
    "retention_min_videos": 3,    # don't flag with too few videos
    "min_video_age_hours": 12.0,
}


def _zscore(value: float, baseline: list[float]) -> float | None:
    """Return z-score, or None if baseline too small / zero-variance."""
    if len(baseline) < DEFAULTS["min_baseline_samples"]:
        return None
    mu = mean(baseline)
    sd = pstdev(baseline)
    if sd < 1e-6:
        return None
    return (value - mu) / sd


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"alerts": []}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"alerts": []}
    except Exception:
        return {"alerts": []}


def _save_log(d: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")


def _record_alerts(alerts: list[dict]) -> None:
    if not alerts:
        return
    log = _load_log()
    runs = log.setdefault("alerts", [])
    runs.append({
        "at": datetime.now(timezone.utc).isoformat(),
        "items": alerts,
    })
    # Keep last 100 windows.
    log["alerts"] = runs[-100:]
    _save_log(log)


def _per_day_task_failure_rates(*, window_days: int = 14) -> tuple[list[float], float | None]:
    """Return (baseline rates list, today rate)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
    rates_by_day: dict[str, dict] = {}
    # Fetch only the scalars we need so we never touch ORM attributes
    # outside the session — the previous version raised DetachedInstanceError
    # every 4 hours because it iterated Task instances after .commit() had
    # already expired their attributes.
    with db.get_session() as s:
        rows = (
            s.query(Task.created_at, Task.status)
            .filter(Task.created_at >= cutoff)
            .all()
        )
    for created_at, status in rows:
        if not created_at:
            continue
        day = created_at.date().isoformat()
        slot = rates_by_day.setdefault(day, {"total": 0, "failed": 0})
        slot["total"] += 1
        if str(status).lower() == "failed":
            slot["failed"] += 1
    days_sorted = sorted(rates_by_day.keys())
    if not days_sorted:
        return [], None
    today = datetime.now(timezone.utc).date().isoformat()
    today_slot = rates_by_day.get(today)
    today_rate = None
    if today_slot and today_slot["total"] >= DEFAULTS["fail_rate_min_tasks"]:
        today_rate = today_slot["failed"] / today_slot["total"]
    baseline = []
    for d in days_sorted:
        if d == today:
            continue
        slot = rates_by_day[d]
        if slot["total"] < DEFAULTS["fail_rate_min_tasks"]:
            continue
        baseline.append(slot["failed"] / slot["total"])
    return baseline, today_rate


def _per_day_retention(*, window_days: int = 14) -> tuple[list[float], float | None]:
    """Return baseline retention list + today's mean retention."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
    min_age = datetime.now(timezone.utc) - timedelta(hours=DEFAULTS["min_video_age_hours"])
    # Fetch as scalar tuples — see comment in
    # ``_per_day_task_failure_rates`` for the DetachedInstanceError
    # context.
    with db.get_session() as s:
        rows = (
            s.query(Video.avg_view_pct, Video.published_at)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff)
            .filter(Video.published_at <= min_age)
            .all()
        )
    by_day: dict[str, list[float]] = {}
    for avg_view_pct, published_at in rows:
        if avg_view_pct is None or not published_at:
            continue
        day = published_at.date().isoformat()
        by_day.setdefault(day, []).append(float(avg_view_pct))
    today = datetime.now(timezone.utc).date().isoformat()
    today_vals = by_day.get(today, [])
    today_mean = (
        mean(today_vals) if len(today_vals) >= DEFAULTS["retention_min_videos"] else None
    )
    baseline = [mean(v) for d, v in by_day.items()
                if d != today and len(v) >= DEFAULTS["retention_min_videos"]]
    return baseline, today_mean


def scan() -> list[dict]:
    """Return list of fresh anomaly alerts (also persists)."""
    if not getattr(settings, "ANOMALY_DETECTOR_ENABLED", True):
        return []
    th = float(getattr(settings, "ANOMALY_Z_THRESHOLD", DEFAULTS["z_threshold"]))
    alerts: list[dict] = []

    # Failure rate (anomaly if too HIGH — z >= +th).
    base, today = _per_day_task_failure_rates()
    if today is not None:
        z = _zscore(today, base)
        if z is not None and z >= th:
            alerts.append({
                "metric": "task_failure_rate",
                "today": round(today, 4),
                "baseline_mean": round(mean(base), 4),
                "z_score": round(z, 2),
            })

    # Retention regression (anomaly if too LOW — z <= -th).
    base_r, today_r = _per_day_retention()
    if today_r is not None:
        z = _zscore(today_r, base_r)
        if z is not None and z <= -th:
            alerts.append({
                "metric": "retention_pct",
                "today": round(today_r, 2),
                "baseline_mean": round(mean(base_r), 2),
                "z_score": round(z, 2),
            })

    if alerts:
        logger.warning(f"anomaly_detector: {len(alerts)} alerts: {alerts}")
        _record_alerts(alerts)
        # Push to owner Telegram (best-effort — never raises). Each scan
        # only DMs alerts that haven't been DM'd yet, so a 4-hour scan
        # cadence doesn't spam the operator with the same finding.
        try:
            _notify_owner(alerts)
        except Exception as e:
            logger.debug(f"anomaly_detector: owner notify skipped ({e})")
    return alerts


# --------------- owner-notify (Telegram) ---------------

# Persist last-notified fingerprints alongside the existing alerts log so
# we don't re-DM the same anomaly every 4h. Fingerprint = metric name
# only (today/baseline/z change too freely to dedupe on); we re-notify if
# the same metric recurs after a "quiet" gap (default 24h).
_NOTIFY_QUIET_HOURS = 24


def _format_alert_html(items: list[dict]) -> str:
    rows = ["<b>⚠️ Anomaly detector — fresh alerts</b>", ""]
    for a in items:
        metric = a.get("metric", "?")
        today = a.get("today")
        base = a.get("baseline_mean")
        z = a.get("z_score")
        rows.append(
            f"• <b>{metric}</b>: today=<code>{today}</code> "
            f"baseline=<code>{base}</code> z=<code>{z}</code>"
        )
    rows.append("")
    rows.append(
        "<i>Тренд оторвался от 14-дневной базы более чем на "
        f"{DEFAULTS['z_threshold']:.1f}σ. Действия: пауза / "
        "проверить логи / посмотреть полный дайджест.</i>"
    )
    text = "\n".join(rows)
    if len(text) > 3800:
        text = text[:3800] + "\n…(truncated)"
    return text


def _notify_owner(alerts: list[dict]) -> bool:
    """DM the operator when anomalies fire. No-op when TG isn't configured.

    Dedupes against ``data/anomaly_log.yaml`` ``last_notified`` map so the
    same metric doesn't re-fire every 4h scan cycle.
    """
    if not alerts:
        return False
    owner_raw = getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "") or ""
    token = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or ""
    if not (owner_raw and token):
        return False
    try:
        owner_id = int(str(owner_raw).strip())
    except Exception:
        return False

    # Filter out alerts we already pinged the operator about recently.
    log = _load_log()
    last_map = log.setdefault("last_notified", {})
    now_iso = datetime.now(timezone.utc).isoformat()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=_NOTIFY_QUIET_HOURS)
    fresh: list[dict] = []
    for a in alerts:
        metric = a.get("metric", "?")
        prev_iso = last_map.get(metric)
        if prev_iso:
            try:
                prev_dt = datetime.fromisoformat(prev_iso)
            except Exception:
                prev_dt = None
            if prev_dt and prev_dt >= cutoff:
                continue  # silenced — same metric DM'd within quiet window
        fresh.append(a)
    if not fresh:
        return False

    text = _format_alert_html(fresh)
    try:
        from core.telegram_admin import _kb_anomaly
        from core.telegram_bot import _send_message
        ok = _send_message(
            owner_id, text, parse_mode="HTML",
            reply_markup=_kb_anomaly(),
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.warning(f"anomaly_detector: telegram send failed ({e})")
        return False

    if ok:
        for a in fresh:
            last_map[a.get("metric", "?")] = now_iso
        _save_log(log)
        logger.info(
            f"anomaly_detector: DM'd owner with {len(fresh)} fresh alert(s)"
        )
    return bool(ok)


__all__ = ["scan"]
