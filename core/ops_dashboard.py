"""
Daily ops digest (HE).

Aggregates the most actionable channel-level metrics into a single
Markdown brief, posted to the operator's Telegram once per day:

  - **Publishing**: tasks today (started/succeeded/failed), pipeline
    throughput, last successful publish.
  - **Performance**: top-3 videos by views in last 24h, mean retention.
  - **Money**: 24h spend (cost_tracker), 7d burn, $/1k views, revenue
    snapshot from `revenue_tracker.top_earners(days=7)`.
  - **Health**: open circuit breakers, anomaly alerts (last 24h),
    sponsor-slot count, niche-pivot flags.

Idempotent per day — won't repost the same digest. Saved to
`data/ops_dashboard/YYYY-MM-DD.md`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

import yaml

from config import settings
from core.db import db
from core.models import Task, Video, VideoStatus
from core.logger import logger


OUT_DIR = Path("data/ops_dashboard")


def _today_iso() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def already_built(day: str | None = None) -> bool:
    day = day or _today_iso()
    return (OUT_DIR / f"{day}.md").exists()


def _publishing_section() -> dict:
    """Fast 24h publishing summary.

    All ORM attribute access must happen INSIDE the ``with`` block.
    Touching ``t.status`` after the session closed triggered
    ``Instance <Task> is not bound to a Session; attribute refresh
    operation cannot proceed`` once a day in production logs. The fix:
    materialise everything to primitives before leaving the session.
    """
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    with db.get_session() as s:
        statuses = [
            str(t.status).lower()
            for t in s.query(Task).filter(Task.created_at >= since).all()
        ]
        last_pub = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .order_by(Video.published_at.desc())
            .first()
        )
        last_pub_external_id = getattr(last_pub, "external_id", None)
        last_pub_topic = getattr(last_pub, "topic", None)
    started = sum(1 for st in statuses if st in ("running", "completed", "failed"))
    succeeded = sum(1 for st in statuses if st == "completed")
    failed = sum(1 for st in statuses if st == "failed")
    return {
        "tasks_total": len(statuses),
        "tasks_started": started,
        "tasks_succeeded": succeeded,
        "tasks_failed": failed,
        "last_publish_id": last_pub_external_id,
        "last_publish_topic": last_pub_topic,
    }


def _performance_section() -> dict:
    """24h retention/views summary. Same detached-instance discipline as
    ``_publishing_section`` — materialise primitives before the session
    closes."""
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.published_at >= since)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .all()
        )
        flat = [
            {
                "external_id": v.external_id,
                "topic": v.topic,
                "views": int(v.views or 0),
                "retention": float(v.avg_view_pct)
                if v.avg_view_pct is not None else None,
            }
            for v in rows
        ]
    flat.sort(key=lambda r: r["views"], reverse=True)
    top3 = [
        {"id": r["external_id"], "topic": r["topic"],
         "views": r["views"], "retention": r["retention"]}
        for r in flat[:3]
    ]
    retentions = [r["retention"] for r in flat if r["retention"] is not None]
    return {
        "videos_24h": len(flat),
        "top3": top3,
        "mean_retention": round(mean(retentions), 2) if retentions else None,
    }


def _money_section() -> dict:
    out: dict = {}
    try:
        from core import cost_tracker
        s24 = cost_tracker.summary(days=1)
        s7 = cost_tracker.summary(days=7)
        out["spend_24h_usd"] = s24.get("total_usd", 0.0)
        out["spend_7d_usd"] = s7.get("total_usd", 0.0)
        out["avg_per_video_usd"] = s7.get("avg_usd_per_video", 0.0)
        try:
            out["per_1k_views_usd"] = cost_tracker.cost_per_1k_views().get(
                "per_1k_views_usd", 0.0,
            )
        except Exception:
            out["per_1k_views_usd"] = 0.0
    except Exception as e:
        logger.debug(f"ops_dashboard: cost_tracker unavailable ({e})")
    try:
        from core import revenue_tracker
        top = revenue_tracker.top_earners(n=3, days=7)
        out["top_earners_7d"] = [
            {"id": r.get("video_id"), "rev": r.get("estimatedRevenue")}
            for r in top
        ]
    except Exception:
        pass
    return out


def _health_section() -> dict:
    out: dict = {"breakers": {}, "anomalies": [], "sponsor_ready": 0,
                 "niche_flags": []}
    try:
        from core.circuit_breaker import breaker
        out["breakers"] = {
            k: v for k, v in breaker.status().items() if v.get("open")
        }
    except Exception:
        pass
    try:
        from core import anomaly_detector
        log = anomaly_detector._load_log()
        # Last run alerts within 24h.
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        out["anomalies"] = [
            item for run in (log.get("alerts") or [])
            if run.get("at", "") >= since for item in (run.get("items") or [])
        ]
    except Exception:
        pass
    try:
        from core import sponsor_slot
        out["sponsor_ready"] = len(sponsor_slot.list_ready(limit=50))
    except Exception:
        pass
    try:
        log_path = Path("data/niche_pivot_log.yaml")
        if log_path.exists():
            data = yaml.safe_load(log_path.read_text(encoding="utf-8")) or {}
            out["niche_flags"] = [f["niche"] for f in (data.get("flags") or [])]
    except Exception:
        pass
    return out


def _render_md(p: dict, perf: dict, money: dict, health: dict) -> str:
    lines = [f"# Ops Digest — {_today_iso()}", ""]
    # Publishing.
    lines.append("## Publishing (24h)")
    lines.append(
        f"- **Tasks**: {p['tasks_total']} total | "
        f"✅ {p['tasks_succeeded']} ❌ {p['tasks_failed']}"
    )
    if p.get("last_publish_id"):
        lines.append(
            f"- **Last publish**: `{p['last_publish_id']}` — "
            f"_{p.get('last_publish_topic') or '?'}_"
        )
    # Performance.
    lines.append("")
    lines.append("## Performance (24h)")
    lines.append(f"- **Videos published**: {perf['videos_24h']}")
    if perf["mean_retention"] is not None:
        lines.append(f"- **Mean retention**: {perf['mean_retention']}%")
    for i, v in enumerate(perf["top3"], 1):
        lines.append(
            f"  {i}. `{v['id']}` views={v['views']} retention={v['retention']}% — "
            f"_{(v['topic'] or '')[:60]}_"
        )
    # Money.
    lines.append("")
    lines.append("## Money")
    if money:
        lines.append(f"- **Spend 24h**: ${money.get('spend_24h_usd', 0):.2f}")
        lines.append(f"- **Spend 7d**: ${money.get('spend_7d_usd', 0):.2f}")
        lines.append(f"- **Avg / video**: ${money.get('avg_per_video_usd', 0):.4f}")
        lines.append(f"- **$ / 1k views**: ${money.get('per_1k_views_usd', 0):.4f}")
        for r in money.get("top_earners_7d", []) or []:
            lines.append(f"  - earner `{r.get('id')}`: ${r.get('rev', 0):.2f}")
    # Health.
    lines.append("")
    lines.append("## Health")
    lines.append(f"- **Sponsor-ready videos**: {health['sponsor_ready']}")
    if health["breakers"]:
        lines.append(f"- **🚨 Open circuit breakers**: {list(health['breakers'])}")
    if health["anomalies"]:
        for a in health["anomalies"]:
            lines.append(
                f"- **⚠️ Anomaly** {a.get('metric')}: today={a.get('today')} "
                f"baseline={a.get('baseline_mean')} z={a.get('z_score')}"
            )
    if health["niche_flags"]:
        lines.append(f"- **📉 Declining niches**: {health['niche_flags']}")
    return "\n".join(lines)


def build(*, day: str | None = None, force: bool = False) -> Path | None:
    """Build the digest. Returns the output path or None if already built."""
    if not getattr(settings, "OPS_DASHBOARD_ENABLED", True):
        return None
    day = day or _today_iso()
    out_path = OUT_DIR / f"{day}.md"
    if out_path.exists() and not force:
        return None
    p = _publishing_section()
    perf = _performance_section()
    money = _money_section()
    health = _health_section()
    md = _render_md(p, perf, money, health)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    logger.info(f"ops_dashboard: wrote {out_path}")
    return out_path


# --------------- Telegram delivery ---------------

def _render_html_brief(p: dict, perf: dict, money: dict, health: dict) -> str:
    """Compact Telegram-friendly HTML brief.

    Telegram message limit is 4096 chars; the markdown digest is verbose
    (full topics, all earners) and easily overflows when there's a lot
    of activity, so we render a tighter HTML version specifically for
    the DM delivery. Top-3 videos truncated, money rounded to 2 dp,
    health surfaced as a single line.
    """
    out: list[str] = []
    out.append(f"<b>📰 Ops Digest — {_today_iso()}</b>")
    out.append("")
    # Publishing.
    out.append(
        f"<b>Publishing 24h:</b> {p['tasks_total']} tasks "
        f"(✅ {p['tasks_succeeded']} ❌ {p['tasks_failed']})"
    )
    if p.get("last_publish_id"):
        topic = (p.get("last_publish_topic") or "")[:60]
        out.append(
            f"  Last: <code>{p['last_publish_id']}</code> — <i>{topic}</i>"
        )
    # Performance.
    out.append("")
    out.append(f"<b>Performance 24h:</b> {perf['videos_24h']} videos")
    if perf["mean_retention"] is not None:
        out.append(f"  Avg retention: <b>{perf['mean_retention']}%</b>")
    for i, v in enumerate(perf["top3"], 1):
        topic = (v["topic"] or "")[:50]
        ret = f"{v['retention']}%" if v["retention"] is not None else "—"
        out.append(
            f"  {i}. <code>{v['id']}</code> "
            f"{v['views']}v / {ret} — <i>{topic}</i>"
        )
    # Money (compact).
    if money:
        out.append("")
        out.append(
            f"<b>Money:</b> 24h ${money.get('spend_24h_usd', 0):.2f} | "
            f"7d ${money.get('spend_7d_usd', 0):.2f} | "
            f"$/1k views ${money.get('per_1k_views_usd', 0):.3f}"
        )
    # Health — only show non-trivial signals.
    health_lines: list[str] = []
    if health.get("breakers"):
        breakers = list(health["breakers"])
        health_lines.append(f"🚨 Open breakers: <b>{breakers}</b>")
    if health.get("anomalies"):
        for a in health["anomalies"]:
            health_lines.append(
                f"⚠️ {a.get('metric')}: today={a.get('today')} "
                f"baseline={a.get('baseline_mean')} z={a.get('z_score')}"
            )
    if health.get("niche_flags"):
        health_lines.append(f"📉 Declining niches: {health['niche_flags']}")
    if health.get("sponsor_ready"):
        health_lines.append(f"💰 Sponsor-ready: {health['sponsor_ready']}")
    if health_lines:
        out.append("")
        out.append("<b>Health:</b>")
        for line in health_lines:
            out.append(f"  {line}")
    text = "\n".join(out)
    # Hard cap at Telegram's 4096-char limit, leaving headroom.
    if len(text) > 3800:
        text = text[:3800] + "\n…(truncated)"
    return text


def send_to_owner(*, force: bool = False) -> bool:
    """Build the digest (if not built today) and DM the owner via Telegram.

    Returns True if a message was successfully sent. Silently returns
    False when ``TELEGRAM_OWNER_CHAT_ID`` isn't configured or the bot
    token is missing — the file-based digest is still produced.

    ``force=True`` rebuilds + resends even if today's file already
    existed (used by the on-demand ``/digest`` admin command).
    """
    owner_raw = getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "") or ""
    token = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or ""
    if not (owner_raw and token):
        # Still build the file digest — it's the operator's only record
        # if they later wire up Telegram.
        try:
            build(force=force)
        except Exception as e:
            logger.debug(f"ops_dashboard.send_to_owner: build failed ({e})")
        return False

    try:
        owner_id = int(str(owner_raw).strip())
    except Exception:
        logger.warning(
            f"ops_dashboard: TELEGRAM_OWNER_CHAT_ID is not numeric ({owner_raw!r})"
        )
        return False

    # Always recompute sections so the DM is fresh — `force` only
    # controls whether the file gets re-written.
    p = _publishing_section()
    perf = _performance_section()
    money = _money_section()
    health = _health_section()

    # Persist the markdown file (idempotent unless force).
    try:
        build(force=force)
    except Exception as e:
        logger.debug(f"ops_dashboard.send_to_owner: file build failed ({e})")

    text = _render_html_brief(p, perf, money, health)
    try:
        from core.telegram_admin import _kb_digest_footer
        from core.telegram_bot import _send_message
        ok = _send_message(
            owner_id, text, parse_mode="HTML",
            reply_markup=_kb_digest_footer(),
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.warning(f"ops_dashboard: telegram send failed ({e})")
        return False
    if ok:
        logger.info(f"ops_dashboard: digest DM'd to owner {owner_id}")
    return bool(ok)


__all__ = ["build", "already_built", "send_to_owner"]
