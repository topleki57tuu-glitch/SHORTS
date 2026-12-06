"""
Health monitor with Telegram alerts.

Runs the same health checks as `dashboard.api_health` (pipeline freshness,
circuit breakers, disk usage, asset presence, log-heartbeat) plus a few
operational metrics that don't fit there (quality_gate rejection rate,
youtube quota proximity), and DMs the configured owner whenever a NEW
problem appears or a tripped condition resolves.

Alerts are throttled by a "fingerprint" of active issues so we don't spam
the owner every 5 minutes with the same problem; only state TRANSITIONS
trigger a message. State persists in `data/health_state.yaml`.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = _ROOT / "data" / "health_state.yaml"
_lock = threading.Lock()

# Thresholds — keep aligned with dashboard.api_health.
DISK_WARN_MB = 5000           # output/ size
LOG_STALE_MIN = 30            # log-file mtime staleness (slow signal)
HEARTBEAT_STALE_S = 300       # 5min — fast liveness signal from logs/heartbeat.txt
RENDER_STALE_MIN = 360        # 6h since last completed render
FAILED_TASKS_24H_MAX = 5
QG_REJECT_RATE_MAX = 0.5      # >50% rejection rate over last N checks
QG_REJECT_WINDOW_DAYS = 1
YT_QUOTA_DAILY_LIMIT = 10_000
YT_QUOTA_WARN_PCT = 0.8
MIN_REPEAT_ALERT_S = 6 * 3600  # re-alert on the SAME issue at most every 6h
WATCHDOG_INCIDENTS_24H_MAX = 3  # watchdog kill+respawn cycles in last 24h
WATCHDOG_INCIDENTS_60M_MAX = 2  # same, tighter recent window


# --------------- state ---------------

def _load_state() -> dict:
    if not STATE_PATH.exists():
        return {"active": {}, "last_alert_ts": 0}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("active", {})
        d.setdefault("last_alert_ts", 0)
        return d
    except Exception as e:
        logger.warning(f"health_alert: state load failed ({e})")
        return {"active": {}, "last_alert_ts": 0}


def _save_state(d: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


# --------------- checks ---------------

def _check_pipeline(now: datetime) -> dict:
    """Pipeline freshness + queue depth."""
    try:
        from core.db import db
        from core.models import Task, Video, VideoStatus
        with db.get_session() as s:
            failed_24h = (
                s.query(Task)
                .filter(Task.status == "failed")
                .filter(Task.created_at >= now - timedelta(days=1))
                .count()
            )
            last_video = (
                s.query(Video)
                .filter(Video.status == VideoStatus.COMPLETED)
                .order_by(Video.created_at.desc())
                .first()
            )
            last_age_min = None
            if last_video and last_video.created_at:
                ts = last_video.created_at
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                last_age_min = int((now - ts).total_seconds() / 60)
        out: dict = {"failed_24h": failed_24h, "last_render_age_min": last_age_min}
        issues: list[str] = []
        if failed_24h > FAILED_TASKS_24H_MAX:
            issues.append(
                f"failed_tasks: {failed_24h} task(s) failed in last 24h "
                f"(limit {FAILED_TASKS_24H_MAX})"
            )
        if last_age_min is not None and last_age_min > RENDER_STALE_MIN:
            issues.append(
                f"stale_pipeline: last render {last_age_min}min ago "
                f"(limit {RENDER_STALE_MIN})"
            )
        out["issues"] = issues
        return out
    except Exception as e:
        return {"error": str(e), "issues": []}


def _check_breakers() -> list[str]:
    try:
        from core.circuit_breaker import breaker
        st = breaker.status()
    except Exception:
        return []
    return [f"breaker_{k}_open: {k} circuit open"
            for k, v in st.items() if v.get("open")]


def _check_disk() -> tuple[float, list[str]]:
    issues: list[str] = []
    try:
        import os
        out = settings.PROJECT_ROOT / "output"
        total = 0
        for root, _dirs, files in os.walk(str(out)):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except Exception:
                    pass
        mb = total / 1_048_576
        if mb > DISK_WARN_MB:
            issues.append(f"disk_full: output/ uses {mb:.0f}MB (limit {DISK_WARN_MB})")
        return mb, issues
    except Exception as e:
        return 0.0, [f"disk_probe_error: {e}"]


def _check_log_heartbeat(now: datetime) -> list[str]:
    try:
        log = settings.PROJECT_ROOT / "logs" / "ai_shorts_factory.log"
        if not log.exists():
            return ["log_missing: logs/ai_shorts_factory.log not found"]
        age_min = int((now.timestamp() - log.stat().st_mtime) / 60)
        if age_min > LOG_STALE_MIN:
            return [f"log_stale: log idle for {age_min}min (limit {LOG_STALE_MIN})"]
    except Exception as e:
        return [f"log_probe_error: {e}"]
    return []


def _check_process_heartbeat(now: datetime) -> list[str]:
    """Tight liveness probe via ``logs/heartbeat.txt``.

    The pipeline daemon writes this file every 30s from a dedicated
    background thread (see ``core.heartbeat``). If it goes stale while
    the log is still moving, the main loop is hung but worker tasks
    are still scribbling — a more sensitive failure signal than
    ``_check_log_heartbeat`` alone.
    """
    try:
        from core.heartbeat import heartbeat_path
        p = heartbeat_path()
        if not p.exists():
            return ["heartbeat_missing: logs/heartbeat.txt not written yet"]
        age_s = int(now.timestamp() - p.stat().st_mtime)
        if age_s > HEARTBEAT_STALE_S:
            return [
                f"heartbeat_stale: pipeline heartbeat {age_s}s old "
                f"(limit {HEARTBEAT_STALE_S}s) — main loop likely hung"
            ]
    except Exception as e:
        return [f"heartbeat_probe_error: {e}"]
    return []


def _check_watchdog_incidents(now: datetime) -> list[str]:
    """Count recent ``Pipeline UNHEALTHY ... killing`` lines in watchdog.log.

    Watchdog auto-recovers a hung pipeline by killing + respawning. One
    incident in 24h is normal (e.g. a flaky upload). Several within an
    hour signals a deeper rot — we surface that to the operator.
    """
    try:
        log = settings.PROJECT_ROOT / "logs" / "watchdog.log"
        if not log.exists():
            return []
        cutoff_24h = now - timedelta(days=1)
        cutoff_60m = now - timedelta(minutes=60)
        count_24h = 0
        count_60m = 0
        # File is small (one line per kill / spawn / sleep). Read all.
        # Format: ``YYYY-MM-DD HH:MM:SS | Pipeline UNHEALTHY ...``.
        for line in log.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "UNHEALTHY" not in line:
                continue
            try:
                ts_str, _ = line.split(" | ", 1)
                ts = datetime.strptime(ts_str.strip(), "%Y-%m-%d %H:%M:%S")
                ts = ts.replace(tzinfo=timezone.utc)
            except Exception:
                continue
            if ts >= cutoff_24h:
                count_24h += 1
            if ts >= cutoff_60m:
                count_60m += 1
        out: list[str] = []
        if count_60m > WATCHDOG_INCIDENTS_60M_MAX:
            out.append(
                f"watchdog_thrashing: {count_60m} kill+respawn cycles in "
                f"last 60min (limit {WATCHDOG_INCIDENTS_60M_MAX}) — "
                f"pipeline keeps hanging shortly after start"
            )
        elif count_24h > WATCHDOG_INCIDENTS_24H_MAX:
            out.append(
                f"watchdog_busy: {count_24h} kill+respawn cycles in last "
                f"24h (limit {WATCHDOG_INCIDENTS_24H_MAX})"
            )
        return out
    except Exception as e:
        return [f"watchdog_probe_error: {e}"]


def _check_qg_rejection_rate() -> list[str]:
    """High share of recent QG rejections suggests a render regression."""
    try:
        from core.quality_gate import stats as qg_stats
        s = qg_stats(days=QG_REJECT_WINDOW_DAYS)
        rej = int(s.get("rejections_window") or 0)
        passes = int(s.get("passes_total") or 0)
        # We only have lifetime passes vs windowed rejections, so compare
        # against lifetime denominator scaled — good enough heuristic.
        denom = passes + rej
        if denom < 5:
            return []
        rate = rej / max(denom, 1)
        if rate >= QG_REJECT_RATE_MAX:
            return [
                f"qg_rejects: {rej}/{denom} videos rejected by quality_gate "
                f"in last {QG_REJECT_WINDOW_DAYS}d ({rate:.0%})"
            ]
    except Exception as e:
        return [f"qg_probe_error: {e}"]
    return []


def _check_yt_quota() -> list[str]:
    try:
        from core.cost_tracker import summary
        s = summary(days=1)
        units = int(s.get("youtube_quota_units") or 0)
        if units >= YT_QUOTA_DAILY_LIMIT * YT_QUOTA_WARN_PCT:
            return [
                f"yt_quota: today's YouTube quota at "
                f"{units}/{YT_QUOTA_DAILY_LIMIT} "
                f"({units / YT_QUOTA_DAILY_LIMIT:.0%})"
            ]
    except Exception:
        pass
    return []


# --------------- main check ---------------

def check() -> dict:
    """Aggregate all probes. Returns {issues, metrics, ts}."""
    now = datetime.now(timezone.utc)
    pipe = _check_pipeline(now)
    breakers = _check_breakers()
    disk_mb, disk_issues = _check_disk()
    log_issues = _check_log_heartbeat(now)
    hb_issues = _check_process_heartbeat(now)
    wd_issues = _check_watchdog_incidents(now)
    qg_issues = _check_qg_rejection_rate()
    yt_issues = _check_yt_quota()

    issues = (
        list(pipe.get("issues") or [])
        + breakers + disk_issues + log_issues + hb_issues + wd_issues
        + qg_issues + yt_issues
    )
    return {
        "ts": int(now.timestamp()),
        "issues": issues,
        "metrics": {
            "failed_24h": pipe.get("failed_24h"),
            "last_render_age_min": pipe.get("last_render_age_min"),
            "output_mb": round(disk_mb, 1),
        },
    }


def _send_alert(text: str) -> bool:
    """DM the owner via Telegram. No-op if not configured."""
    chat_raw = (getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "") or "").strip()
    if not chat_raw:
        return False
    try:
        chat_id = int(chat_raw)
    except (TypeError, ValueError):
        return False
    try:
        from core.telegram_bot import _send_message
        return bool(_send_message(chat_id, text, parse_mode="HTML"))
    except Exception as e:
        logger.warning(f"health_alert: Telegram send failed ({e})")
        return False


def run_once() -> dict:
    """Probe + diff against last state + send alerts on transitions."""
    result = check()
    issues = result["issues"]

    with _lock:
        state = _load_state()
        active_prev: dict[str, int] = dict(state.get("active") or {})

    # Build current keyed map: each issue starts with `<key>:`.
    active_now: dict[str, int] = {}
    for line in issues:
        key = line.split(":", 1)[0].strip()
        active_now[key] = int(time.time())

    new_keys = [k for k in active_now if k not in active_prev]
    cleared_keys = [k for k in active_prev if k not in active_now]
    # Allow re-alerting if the SAME issue persists past MIN_REPEAT_ALERT_S.
    repeat_keys = [
        k for k, ts in active_now.items()
        if k in active_prev and ts - int(active_prev[k]) >= MIN_REPEAT_ALERT_S
    ]

    sent = False
    if new_keys or cleared_keys or repeat_keys:
        msg_parts: list[str] = []
        if new_keys:
            new_lines = [ln for ln in issues if ln.split(":", 1)[0].strip() in new_keys]
            msg_parts.append(
                "🚨 <b>New issues</b>\n" + "\n".join(f"• {ln}" for ln in new_lines)
            )
        if repeat_keys:
            rep_lines = [ln for ln in issues if ln.split(":", 1)[0].strip() in repeat_keys]
            msg_parts.append(
                "⚠️ <b>Still failing</b>\n" + "\n".join(f"• {ln}" for ln in rep_lines)
            )
        if cleared_keys:
            msg_parts.append(
                "✅ <b>Cleared</b>\n" + "\n".join(f"• {k}" for k in cleared_keys)
            )
        text = "\n\n".join(msg_parts)
        sent = _send_alert(text) if text else False

    # Persist updated state. For repeating keys, refresh ts to "now" so
    # MIN_REPEAT_ALERT_S resets.
    next_active: dict[str, int] = {}
    for k, ts in active_now.items():
        if k in repeat_keys or k in new_keys:
            next_active[k] = ts
        else:
            next_active[k] = int(active_prev.get(k, ts))

    with _lock:
        state["active"] = next_active
        state["last_check_ts"] = int(time.time())
        if sent:
            state["last_alert_ts"] = int(time.time())
        _save_state(state)

    return {
        "issues": issues,
        "new_issues": new_keys,
        "cleared_issues": cleared_keys,
        "repeated_issues": repeat_keys,
        "alert_sent": sent,
    }
