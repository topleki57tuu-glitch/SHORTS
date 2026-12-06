"""
AI Shorts Factory Dashboard.

Run with:
    python -m dashboard.server     # or: python dashboard.py
"""

import asyncio
import json
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, File, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from config import settings
from core.db import db, init_db
from core.logger import logger
from core.models import Task, Video, VideoStatus

BASE = Path(__file__).parent
TEMPLATES = Jinja2Templates(directory=str(BASE / "templates"))

app = FastAPI(title="AI Shorts Factory")

# Static media: serve generated videos/audio/thumbnails read-only.
OUTPUT = settings.PROJECT_ROOT / "output"
OUTPUT.mkdir(exist_ok=True)
app.mount("/media", StaticFiles(directory=str(OUTPUT)), name="media")

ASSETS = settings.PROJECT_ROOT / "assets"
ASSETS.mkdir(exist_ok=True)
app.mount("/assets", StaticFiles(directory=str(ASSETS)), name="assets")


@app.on_event("startup")
def _startup():
    init_db()


# ------------------- helpers -------------------

def _video_dict(v: Video, stats: dict | None = None) -> dict:
    youtube_url = (
        f"https://www.youtube.com/shorts/{v.external_id}" if v.external_id else None
    )
    return {
        "id": v.id,
        "topic": v.topic,
        "format_type": v.format_type,
        "status": v.status.value if hasattr(v.status, "value") else str(v.status),
        "script": v.script,
        "video_path": v.video_path,
        "audio_path": v.audio_path,
        "thumbnail_path": v.thumbnail_path,
        "external_id": v.external_id,
        "platform": v.platform,
        "youtube_url": youtube_url,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "published_at": v.published_at.isoformat() if v.published_at else None,
        "viral_score": v.viral_score,
        "stats": stats or {},
    }


def _task_dict(t: Task) -> dict:
    cfg = {}
    if t.config:
        try:
            cfg = json.loads(t.config)
        except Exception:
            cfg = {"raw": t.config}
    return {
        "id": t.id,
        "task_type": t.task_type,
        "video_id": t.video_id,
        "status": t.status,
        "retry_count": t.retry_count,
        "error_message": t.error_message,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "started_at": t.started_at.isoformat() if t.started_at else None,
        "completed_at": t.completed_at.isoformat() if t.completed_at else None,
        "topic": cfg.get("topic"),
        "title": cfg.get("title"),
    }


def _to_media_url(abs_path: str | None) -> str | None:
    if not abs_path:
        return None
    p = Path(abs_path)
    try:
        rel = p.resolve().relative_to(OUTPUT.resolve())
        return f"/media/{rel.as_posix()}"
    except Exception:
        return None


# ------------------- API -------------------

@app.get("/api/stats")
def api_stats():
    with db.get_session() as session:
        videos = session.query(Video).all()
        tasks = session.query(Task).all()

        by_status = {}
        for v in videos:
            key = v.status.value if hasattr(v.status, "value") else str(v.status)
            by_status[key] = by_status.get(key, 0) + 1

        task_status = {}
        for t in tasks:
            task_status[t.status] = task_status.get(t.status, 0) + 1

        published = [v for v in videos if v.external_id]
        # Pull view counts (best-effort, cached).
        eid_to_stats = {}
        if published:
            try:
                from core.youtube_stats import fetch_stats
                eid_to_stats = fetch_stats([v.external_id for v in published])
            except Exception as e:
                logger.warning(f"stats fetch failed: {e}")

        total_views = sum(s.get("viewCount", 0) for s in eid_to_stats.values())
        total_likes = sum(s.get("likeCount", 0) for s in eid_to_stats.values())
        total_comments = sum(s.get("commentCount", 0) for s in eid_to_stats.values())

        return {
            "videos_total": len(videos),
            "videos_by_status": by_status,
            "tasks_total": len(tasks),
            "tasks_by_status": task_status,
            "published_count": len(published),
            "total_views": total_views,
            "total_likes": total_likes,
            "total_comments": total_comments,
            "ab_variants": settings.AB_VARIANTS,
            "scheduler_interval_min": settings.SCHEDULER_INTERVAL_MINUTES,
            "batch_per_tick": settings.BATCH_PER_TICK,
        }


@app.get("/api/insights")
def api_insights(limit: int = 10):
    """Operator-grade leaderboard: which features actually move retention.

    Aggregates the per-feature performance modules so you can see at a glance:
      - top hook formulas by retention weight (0..1, higher = better)
      - top music tracks by retention
      - top B-roll keywords
      - last `limit` videos with their hook formula + music + retention,
        so you can spot which combinations are punching above weight.

    All readouts are best-effort: a missing module returns `null` rather
    than a 500. Refreshes happen on a 6h cron via `_refresh_topic_performance`.
    """
    out: dict[str, object] = {}

    # --- Hook formula leaderboard ---
    try:
        from core.hook_formulas import FORMULAS
        from core.hook_perf import formula_weights, _load as _hook_load
        weights = formula_weights() or {}
        detail = (_hook_load() or {}).get("detail", {}) or {}
        rows = []
        names = {f["id"]: f["name"] for f in FORMULAS}
        for fid, w in weights.items():
            d = detail.get(fid, {}) if isinstance(detail, dict) else {}
            rows.append({
                "id": fid,
                "name": names.get(fid, fid),
                "weight": round(float(w), 3),
                "videos": int(d.get("videos") or 0) if isinstance(d, dict) else 0,
                "retention_pct": d.get("retention_pct") if isinstance(d, dict) else None,
            })
        rows.sort(key=lambda r: r["weight"], reverse=True)
        out["top_hooks"] = rows[:limit]
    except Exception as e:
        out["top_hooks"] = {"error": str(e)}

    # --- Music track leaderboard ---
    try:
        from core.music_perf import _load as _music_load
        m = _music_load() or {}
        weights = m.get("weights") or {}
        detail = m.get("detail") or {}
        rows = []
        for track, w in weights.items():
            d = detail.get(track) or {}
            rows.append({
                "track": track,
                "weight": round(float(w), 3),
                "retention_pct": d.get("retention_pct"),
                "videos": int(d.get("videos") or 0),
            })
        rows.sort(key=lambda r: r["weight"], reverse=True)
        out["top_music"] = rows[:limit]
    except Exception as e:
        out["top_music"] = {"error": str(e)}

    # --- B-roll keyword leaderboard ---
    try:
        from core.broll_perf import _load as _broll_load
        b = _broll_load() or {}
        weights = b.get("weights") or {}
        detail = b.get("detail") or {}
        rows = []
        for kw, w in weights.items():
            d = detail.get(kw) or {}
            rows.append({
                "keyword": kw,
                "weight": round(float(w), 3),
                "retention_pct": d.get("retention_pct"),
                "videos": int(d.get("videos") or 0),
            })
        rows.sort(key=lambda r: r["weight"], reverse=True)
        out["top_broll_keywords"] = rows[:limit]
    except Exception as e:
        out["top_broll_keywords"] = {"error": str(e)}

    # --- Recent videos with their feature mix ---
    try:
        from core.hook_perf import _load as _hook_load
        from core.music_perf import _load as _music_load
        hook_by_vid = (_hook_load() or {}).get("videos") or {}
        music_by_vid = (_music_load() or {}).get("videos") or {}
        with db.get_session() as session:
            videos = (
                session.query(Video)
                .filter(Video.status == VideoStatus.COMPLETED)
                .order_by(Video.created_at.desc())
                .limit(limit)
                .all()
            )
            rows = []
            for v in videos:
                rows.append({
                    "id": v.id,
                    "topic": (v.topic or "")[:80],
                    "created_at": v.created_at.isoformat() if v.created_at else None,
                    "external_id": v.external_id,
                    "views": v.views,
                    "avg_view_pct": v.avg_view_pct,
                    "ctr": v.ctr,
                    "hook_formula": hook_by_vid.get(str(v.id)),
                    "music_track": music_by_vid.get(str(v.id)),
                    "format_type": v.format_type,
                })
            out["recent_videos"] = rows
    except Exception as e:
        out["recent_videos"] = {"error": str(e)}

    # --- Niche & news state ---
    try:
        from core.niche_filter import get_keywords
        out["niche"] = {
            "keywords": get_keywords(),
            "strict": bool(getattr(settings, "NICHE_STRICT_MODE", True)),
        }
    except Exception as e:
        out["niche"] = {"error": str(e)}

    try:
        from core import news_source
        seen = news_source._load_seen() or {}
        out["news"] = {
            "enabled": bool(getattr(settings, "NEWS_JACKING_ENABLED", True)),
            "seen_total": len(seen.get("items") or {}),
            "max_age_hours": int(getattr(settings, "NEWS_MAX_AGE_HOURS", 24)),
        }
    except Exception as e:
        out["news"] = {"error": str(e)}

    # --- Telegram bot funnel (DM auto-engagement) ---
    try:
        from core.telegram_bot import stats as _tg_stats, deep_link as _tg_deep
        s = _tg_stats()
        out["telegram_bot"] = {
            "deep_link": _tg_deep(getattr(settings, "TELEGRAM_LEAD_MAGNET_KEY", "prompts")),
            "users_total": s["users_total"],
            "starts_total": s["starts_total"],
            "by_source_key": s["by_source_key"],
            "username": getattr(settings, "TELEGRAM_BOT_USERNAME", "") or None,
        }
    except Exception as e:
        out["telegram_bot"] = {"error": str(e)}

    # --- Quality gate stats: passes vs rejections last 7d + top reasons ---
    try:
        from core.quality_gate import stats as _qg_stats
        out["quality_gate"] = _qg_stats(days=7)
    except Exception as e:
        out["quality_gate"] = {"error": str(e)}

    # --- A/B experiments registry (running + concluded knobs) ---
    try:
        from core.experiments import list_status as _exp_status
        out["experiments"] = _exp_status()
    except Exception as e:
        out["experiments"] = {"error": str(e)}

    # --- Retention danger zones (script-gen constraints learned from analytics) ---
    try:
        from core.retention_curve import _load_cache as _rc_cache
        rc = _rc_cache()
        out["retention_dangerzones"] = {
            "enabled": bool(getattr(settings, "RETENTION_AUTOFIX_ENABLED", True)),
            "samples": (rc.get("zones") or {}).get("samples", 0),
            "common_zones": (rc.get("zones") or {}).get("common_zones", []),
            "fetched_at": (rc.get("zones") or {}).get("fetched_at", 0),
        }
    except Exception as e:
        out["retention_dangerzones"] = {"error": str(e)}

    # --- Republish: counts of dud videos turned into v2 ---
    try:
        from core.republish import stats as _rep_stats
        out["republish"] = _rep_stats()
        out["republish"]["enabled"] = bool(getattr(settings, "REPUBLISH_ENABLED", False))
    except Exception as e:
        out["republish"] = {"error": str(e)}

    # --- Trending-audio: which genres are getting boosted right now ---
    try:
        from core.trending_audio import current_signals, _load_cache
        c = _load_cache()
        out["trending_audio"] = {
            "fetched_at": c.get("fetched_at"),
            "region": c.get("region"),
            "signals": current_signals(),
            "sample_titles": (c.get("titles") or [])[:5],
        }
    except Exception as e:
        out["trending_audio"] = {"error": str(e)}

    # --- Affiliate setup status ---
    try:
        from core.affiliate import list_setup
        products = list_setup()
        out["affiliate"] = {
            "enabled": bool(getattr(settings, "AFFILIATE_ENABLED", True)),
            "configured_count": sum(1 for p in products if p.get("configured")),
            "total_products": len(products),
            "products": products,
        }
    except Exception as e:
        out["affiliate"] = {"error": str(e)}

    return out


@app.get("/api/insights/timeseries")
def api_insights_timeseries(days: int = 14):
    """Daily aggregates over the last `days`: published count + avg retention.

    Useful to eyeball whether the recent batch of growth features (sept-oct
    onwards) actually moved retention vs the historical baseline.
    """
    days = max(1, min(90, days))
    from datetime import datetime, timedelta, timezone
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    # Pre-bucket so we can write into it during the session.
    buckets: dict[str, dict] = {}
    for d_off in range(days):
        day = (cutoff + timedelta(days=d_off)).date().isoformat()
        buckets[day] = {"published": 0, "ret_sum": 0.0, "ret_n": 0,
                        "views_sum": 0, "ctr_sum": 0.0, "ctr_n": 0}

    # All attribute access must stay inside the session — Video instances
    # become Detached afterwards and SQLAlchemy raises on lazy reads.
    with db.get_session() as session:
        videos = (
            session.query(Video)
            .filter(Video.published_at.isnot(None))
            .filter(Video.published_at >= cutoff.replace(tzinfo=None))
            .all()
        )
        for v in videos:
            if not v.published_at:
                continue
            day = v.published_at.date().isoformat()
            if day not in buckets:
                continue
            b = buckets[day]
            b["published"] += 1
            if v.avg_view_pct is not None:
                b["ret_sum"] += float(v.avg_view_pct)
                b["ret_n"] += 1
            if v.views is not None:
                b["views_sum"] += int(v.views)
            if v.ctr is not None:
                b["ctr_sum"] += float(v.ctr)
                b["ctr_n"] += 1

    series = []
    for day in sorted(buckets.keys()):
        b = buckets[day]
        series.append({
            "day": day,
            "published": b["published"],
            "avg_retention_pct": round(b["ret_sum"] / b["ret_n"], 1) if b["ret_n"] else None,
            "total_views": b["views_sum"] or None,
            "avg_ctr": round(b["ctr_sum"] / b["ctr_n"], 2) if b["ctr_n"] else None,
        })
    return {"days": days, "series": series}


@app.get("/api/health")
def api_health():
    """Operational health snapshot: ops use this to know if the pipeline is OK.

    Returns counts + ages, never raises. A missing component is reported as
    `null` rather than 500 — the endpoint must remain reachable for ops even
    when subsystems are degraded.
    """
    import os
    from datetime import datetime, timezone

    out: dict = {"ok": True, "components": {}}
    now = datetime.now(timezone.utc)

    # 1) Pending task queue depth + last completed render age.
    try:
        with db.get_session() as session:
            pending = session.query(Task).filter(Task.status == "pending").count()
            running = session.query(Task).filter(Task.status == "running").count()
            failed_24h = (
                session.query(Task)
                .filter(Task.status == "failed")
                .filter(Task.created_at >= now - timedelta(days=1))
                .count()
            )
            last_video = (
                session.query(Video)
                .filter(Video.status == VideoStatus.COMPLETED)
                .order_by(Video.created_at.desc())
                .first()
            )
            last_render_age_min = None
            if last_video and last_video.created_at:
                # Treat naive timestamps as UTC.
                ts = last_video.created_at
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                last_render_age_min = int((now - ts).total_seconds() / 60)
            out["components"]["pipeline"] = {
                "pending_tasks": pending,
                "running_tasks": running,
                "failed_last_24h": failed_24h,
                "last_render_age_min": last_render_age_min,
            }
    except Exception as e:
        out["components"]["pipeline"] = {"error": str(e)}
        out["ok"] = False

    # 2) Circuit breaker state (Pexels/Pixabay/YT etc).
    try:
        from core.circuit_breaker import breaker
        out["components"]["circuit_breakers"] = breaker.status()
    except Exception as e:
        out["components"]["circuit_breakers"] = {"error": str(e)}

    # 3) Disk usage of output/ (warn if > 5GB).
    try:
        total = 0
        for root, _dirs, files in os.walk(str(OUTPUT)):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except Exception:
                    pass
        mb = total / 1_048_576
        out["components"]["disk"] = {
            "output_mb": round(mb, 1),
            "warn": mb > 5000,
        }
        if mb > 5000:
            out["ok"] = False
    except Exception as e:
        out["components"]["disk"] = {"error": str(e)}

    # 4) Critical assets present.
    try:
        music_count = len(list((settings.PROJECT_ROOT / "assets/music").glob("*.mp3")))
        sfx_count = len(list((settings.PROJECT_ROOT / "assets/sfx").glob("*.mp3")))
        out["components"]["assets"] = {
            "music_tracks": music_count,
            "sfx_clips": sfx_count,
            "warn": music_count < 3,
        }
        if music_count < 3:
            out["ok"] = False
    except Exception as e:
        out["components"]["assets"] = {"error": str(e)}

    # 5) Watchdog process heartbeat: stdout.log mtime.
    try:
        log = settings.PROJECT_ROOT / "logs" / "ai_shorts_factory.log"
        if log.exists():
            age = int((now.timestamp() - log.stat().st_mtime) / 60)
            out["components"]["heartbeat"] = {
                "log_age_min": age,
                "warn": age > 30,
            }
            if age > 30:
                out["ok"] = False
        else:
            out["components"]["heartbeat"] = {"warn": True, "log_age_min": None}
    except Exception as e:
        out["components"]["heartbeat"] = {"error": str(e)}

    out["timestamp"] = now.isoformat()
    return out


@app.get("/api/self-healing")
def api_self_healing():
    """Consolidated view of the self-healing subsystems.

    Bundles the four post-2026-05 recovery loops into one JSON
    payload the operator (or any uptime monitor) can poll:

      * ``qa``               — last N postcompose_qa reports (per video)
      * ``heartbeat``        — file age + path, watchdog incident counts
      * ``config_diff``      — what changed between last two cohorts
      * ``regression_guard`` — current retention verdict
      * ``bandits``          — top weights per registered bandit

    Every section is wrapped in its own try/except: a degraded
    subsystem must never take down the rest of the panel.
    """
    import json
    import time
    from pathlib import Path

    out: dict = {}

    # ---- 1) post-compose QA history ----
    try:
        qa_dir = settings.PROJECT_ROOT / "data" / "postcompose_qa"
        recent: list[dict] = []
        if qa_dir.exists():
            files = sorted(qa_dir.glob("*.json"),
                            key=lambda p: p.stat().st_mtime, reverse=True)
            for p in files[:15]:
                try:
                    hist = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(hist, list) or not hist:
                    continue
                last = hist[-1]
                recent.append({
                    "video_id": p.stem,
                    "ts": last.get("ts"),
                    "action": last.get("action"),
                    "audio_duration_s": last.get("audio_duration_s"),
                    "video_duration_s": last.get("video_duration_s"),
                    "karaoke_coverage": last.get("karaoke_coverage"),
                    "anomalies": [a.get("kind") for a in
                                   (last.get("anomalies") or [])],
                })
        out["qa"] = {"recent": recent}
    except Exception as e:
        out["qa"] = {"error": str(e)}

    # ---- 2) heartbeat + watchdog ----
    try:
        from core.heartbeat import heartbeat_path
        hb_path = heartbeat_path()
        hb_info: dict = {"path": str(hb_path)}
        if hb_path.exists():
            age = int(time.time() - hb_path.stat().st_mtime)
            hb_info["age_s"] = age
            hb_info["stale"] = age > 300
        else:
            hb_info["age_s"] = None
            hb_info["stale"] = True

        wd_log = settings.PROJECT_ROOT / "logs" / "watchdog.log"
        kills_60m = kills_24h = 0
        if wd_log.exists():
            from datetime import datetime as _dt, timedelta as _td
            now_dt = _dt.now()
            for line in wd_log.read_text(encoding="utf-8",
                                          errors="ignore").splitlines():
                if "UNHEALTHY" not in line:
                    continue
                try:
                    ts_str, _ = line.split(" | ", 1)
                    ts = _dt.strptime(ts_str.strip(), "%Y-%m-%d %H:%M:%S")
                except Exception:
                    continue
                if ts >= now_dt - _td(days=1):
                    kills_24h += 1
                if ts >= now_dt - _td(minutes=60):
                    kills_60m += 1
        hb_info["watchdog_kills_60m"] = kills_60m
        hb_info["watchdog_kills_24h"] = kills_24h
        out["heartbeat"] = hb_info
    except Exception as e:
        out["heartbeat"] = {"error": str(e)}

    # ---- 3) config diff ----
    try:
        from core import config_journal
        diff = config_journal.diff_last_two()
        if diff:
            out["config_diff"] = {
                "previous_hash": diff["prev"],
                "current_hash":  diff["curr"],
                "changed_keys":  diff["changed"],
            }
        else:
            out["config_diff"] = {"changed_keys": [],
                                   "note": "no prior cohort yet"}
    except Exception as e:
        out["config_diff"] = {"error": str(e)}

    # ---- 4) regression guard ----
    try:
        from core import regression_guard as rg
        report = rg.evaluate()
        out["regression_guard"] = {
            "ok": report.ok,
            "detail": report.detail,
            "drop_ratio": round(report.drop_ratio, 3),
            "current": ({"hash": report.current.hash,
                         "mean_retention": round(report.current.mean, 1),
                         "n_videos": len(report.current.measured)}
                        if report.current else None),
            "previous": ({"hash": report.previous.hash,
                          "mean_retention": round(report.previous.mean, 1),
                          "n_videos": len(report.previous.measured)}
                         if report.previous else None),
            "changed_keys": report.changed_keys,
        }
    except Exception as e:
        out["regression_guard"] = {"error": str(e)}

    # ---- 5) bandits — load weights without forcing a refresh ----
    try:
        import importlib
        from core import bandit_feedback as bf
        bandits_summary: dict[str, list] = {}
        for mod_path, label in bf._BANDITS:
            try:
                mod = importlib.import_module(mod_path)
            except Exception:
                bandits_summary[label] = []
                continue
            # Each module exposes a YAML log readable via _load / _load_log
            # OR a public *_weights() accessor. Try the public accessors
            # first to avoid touching privates.
            weights: dict[str, float] | None = None
            for fn_name in ("cta_weights", "weights_now", "current_weights",
                            "get_weights"):
                fn = getattr(mod, fn_name, None)
                if callable(fn):
                    try:
                        w = fn()
                        if isinstance(w, dict):
                            weights = {str(k): float(v) for k, v in w.items()}
                            break
                    except Exception:
                        continue
            if weights is None:
                # Fall back to YAML log peek — every bandit stores weights
                # under "weights" in its log file.
                for loader_name in ("_load", "_load_log", "_load_perf"):
                    loader = getattr(mod, loader_name, None)
                    if callable(loader):
                        try:
                            d = loader() or {}
                            if isinstance(d, dict):
                                w = d.get("weights") or {}
                                if isinstance(w, dict):
                                    weights = {str(k): float(v)
                                                for k, v in w.items()}
                                    break
                        except Exception:
                            continue
            if not weights:
                bandits_summary[label] = []
                continue
            top = sorted(weights.items(),
                          key=lambda kv: -kv[1])[:3]
            bandits_summary[label] = [{"variant": k, "weight": round(v, 3)}
                                       for k, v in top]
        out["bandits"] = bandits_summary
    except Exception as e:
        out["bandits"] = {"error": str(e)}

    # ---- 6) VLM auto-calibrated thresholds per bucket ----
    try:
        from core import vlm_calibrator
        out["vlm_calibration"] = vlm_calibrator.stats()
    except Exception as e:
        out["vlm_calibration"] = {"error": str(e)}

    # ---- 7) Meta-bandit allocator (per-bandit exploration epsilon) ----
    try:
        from core import meta_bandit
        out["meta_bandit"] = meta_bandit.snapshot()
    except Exception as e:
        out["meta_bandit"] = {"error": str(e)}

    # ---- 8) Profit ranker — top + unprofitable keywords ----
    # Surfaces what the topic generator is auto-favoring/skipping.
    # Cold-start (no revenue data) reports zeros gracefully.
    try:
        from core import profit_ranker
        out["profit_ranker"] = profit_ranker.stats()
    except Exception as e:
        out["profit_ranker"] = {"error": str(e)}

    # ---- 9) Affiliate setup status — operator hint board ----
    # Lists every product in data/affiliate.yaml and whether it has
    # a real ref URL set. Tells the operator at a glance which
    # programs they still need to sign up for. Cold-start safe.
    try:
        from core import affiliate
        items = affiliate.list_setup()
        configured = [p for p in items if p.get("configured")]
        todo = [p for p in items if not p.get("configured")]
        out["affiliate_status"] = {
            "configured_count": len(configured),
            "todo_count": len(todo),
            "configured": configured,
            "todo": todo,
            # Operator nudge — reminds you what action gives the
            # next-highest revenue lift.
            "next_action": (
                "Affiliate fully configured — focus on content."
                if not todo
                else f"Sign up + paste ref URL for {todo[0].get('name', '?')} "
                     f"(see {todo[0].get('signup_url', '')})"
            ),
        }
    except Exception as e:
        out["affiliate_status"] = {"error": str(e)}

    return out


@app.get("/api/videos")
def api_videos(limit: int = 50, status: str | None = None):
    with db.get_session() as session:
        q = session.query(Video).order_by(Video.created_at.desc())
        if status:
            try:
                q = q.filter(Video.status == VideoStatus(status))
            except ValueError:
                pass
        items = q.limit(limit).all()

        eids = [v.external_id for v in items if v.external_id]
        eid_to_stats = {}
        if eids:
            try:
                from core.youtube_stats import fetch_stats
                eid_to_stats = fetch_stats(eids)
            except Exception:
                pass

        out = []
        for v in items:
            d = _video_dict(v, eid_to_stats.get(v.external_id) if v.external_id else None)
            d["video_url"] = _to_media_url(v.video_path)
            d["audio_url"] = _to_media_url(v.audio_path)
            d["thumb_url"] = _to_media_url(v.thumbnail_path)
            out.append(d)
        return {"videos": out}


@app.get("/api/tasks")
def api_tasks(limit: int = 50, status: str | None = None):
    with db.get_session() as session:
        q = session.query(Task).order_by(Task.created_at.desc())
        if status:
            q = q.filter(Task.status == status)
        items = q.limit(limit).all()
        return {"tasks": [_task_dict(t) for t in items]}


class CreateTaskBody(BaseModel):
    topic: str
    format_type: str = "educational"
    hook_style: str = "curiosity"
    content_type: str = "fact"
    cta_type: str = "follow"
    privacy: str = "private"
    auto_publish: bool = True


@app.post("/api/tasks")
def api_create_task(body: CreateTaskBody):
    config = body.model_dump()
    if not config["topic"].strip():
        raise HTTPException(400, "topic is required")
    with db.get_session() as session:
        t = Task(task_type="generate", status="pending", config=json.dumps(config))
        session.add(t)
        session.commit()
        session.refresh(t)
        logger.info(f"Dashboard: queued generate task {t.id} for '{config['topic']}'")
        return {"id": t.id, "status": t.status}


@app.post("/api/tasks/{task_id}/retry")
def api_retry_task(task_id: int):
    with db.get_session() as session:
        t = session.query(Task).get(task_id)
        if not t:
            raise HTTPException(404, "task not found")
        t.status = "pending"
        t.retry_count = 0
        t.error_message = None
        session.commit()
        return {"id": t.id, "status": t.status}


# ─── Phase C: operator-driven video management ───────────────────────────
#
# Three endpoints that let the operator intervene on individual jobs from
# the dashboard without dropping into the DB shell:
#
#   POST /api/tasks/{id}/cancel        — abort a queued/failed task
#   PUT  /api/videos/{id}/script       — edit the script in place
#   POST /api/videos/{id}/rerender     — re-queue a video for regen
#
# Why this matters: with autonomous generation, one bad LLM output can
# burn TTS + render budget on a video the operator already knows is dud.
# Catching it here saves ~$0.30 per skipped render.

@app.post("/api/tasks/{task_id}/cancel")
def api_cancel_task(task_id: int):
    """Mark a task as cancelled so the pipeline ignores it.

    Only ``pending`` and ``failed`` tasks can be cancelled — ``in_progress``
    tasks are mid-execution and we have no in-band signal to interrupt
    them. The pipeline's task picker filters by ``status == 'pending'``
    (see ``Pipeline.process_tasks``), so any other status — including
    our new ``cancelled`` — is effectively a no-op for the scheduler.
    """
    with db.get_session() as session:
        t = session.query(Task).get(task_id)
        if not t:
            raise HTTPException(404, "task not found")
        if t.status not in ("pending", "failed"):
            raise HTTPException(
                409,
                f"cannot cancel task in status '{t.status}' "
                f"(only 'pending' or 'failed' are cancellable)"
            )
        t.status = "cancelled"
        t.error_message = (t.error_message or "") + " | cancelled by operator"
        session.commit()
        logger.info(f"Dashboard: cancelled task {t.id} (was {t.task_type})")
        return {"id": t.id, "status": t.status}


class EditScriptBody(BaseModel):
    script: str


@app.put("/api/videos/{video_id}/script")
def api_edit_script(video_id: int, body: EditScriptBody):
    """Replace ``video.script`` with operator-provided text.

    Does NOT trigger regeneration — the operator typically pairs this
    with a follow-up POST to ``/rerender`` with ``fresh_audio=true`` so
    the new script gets a fresh TTS and a new MP4. Splitting the two
    actions lets them preview the edit before spending TTS budget.
    """
    new_script = (body.script or "").strip()
    # 20 chars is the minimum that yields a sensible Short hook + body.
    # Below this we'd hit downstream "script too short" guards anyway.
    if len(new_script) < 20:
        raise HTTPException(400, "script too short (minimum 20 chars)")
    if len(new_script) > 8000:
        raise HTTPException(400, "script too long (maximum 8000 chars)")
    with db.get_session() as session:
        v = session.query(Video).get(video_id)
        if not v:
            raise HTTPException(404, "video not found")
        old_len = len(v.script or "")
        v.script = new_script
        session.commit()
        logger.info(
            f"Dashboard: edited script for video {v.id} "
            f"({old_len} → {len(new_script)} chars)"
        )
        return {"id": v.id, "script_length": len(new_script)}


class RerenderBody(BaseModel):
    # Each flag clears one stage's artifact, forcing the pipeline's
    # checkpoint-resume path to regenerate it. Operator can mix-and-match
    # to control how much budget they spend on the re-do.
    fresh_script: bool = False   # nuke video.script  → triggers LLM regen
    fresh_audio: bool = False    # nuke video.audio_path → triggers TTS regen
    fresh_video: bool = False    # nuke video.video_path → triggers compose() regen


@app.post("/api/videos/{video_id}/rerender")
def api_rerender_video(video_id: int, body: RerenderBody):
    """Re-queue a video for regeneration by clearing chosen artifacts and
    creating a fresh ``generate`` task that ``pipeline.generate_full``'s
    checkpoint-resume path will pick up.

    The pipeline already knows how to resume mid-render — see the
    "Checkpoint resume" block in ``core/pipeline.py`` (~line 231): it
    inspects ``video.script``, ``video.audio_path``, ``video.video_path``
    and only regenerates the stages whose artifact is missing. We
    leverage that here by nulling out the artifacts the operator wants
    redone.

    If a previous ``generate`` task exists for this video, we re-use its
    ``config`` JSON so format_type / hook_style / privacy stay
    consistent. Otherwise we synthesise a minimal config from the Video
    row's columns.
    """
    if not (body.fresh_script or body.fresh_audio or body.fresh_video):
        raise HTTPException(
            400,
            "set at least one of fresh_script, fresh_audio, fresh_video"
        )
    with db.get_session() as session:
        v = session.query(Video).get(video_id)
        if not v:
            raise HTTPException(404, "video not found")

        cleared = []
        if body.fresh_script:
            v.script = None
            cleared.append("script")
        if body.fresh_audio:
            v.audio_path = None
            cleared.append("audio")
        # Regenerating audio invalidates the existing MP4 (audio track
        # would no longer sync), so force a video regen too. The
        # operator gets the same flag toggle but we widen the action.
        if body.fresh_video or body.fresh_audio:
            v.video_path = None
            if "video" not in cleared:
                cleared.append("video")

        # Reset back to PENDING so the dashboard reflects the in-flight
        # state. (Pipeline will move it to GENERATING when it picks up.)
        v.status = VideoStatus.PENDING

        # Reuse latest generate-task config for consistency. If none
        # exists (shouldn't happen for a video that has a script, but be
        # defensive), build a minimal config from the Video row.
        prev_task = (
            session.query(Task)
            .filter(Task.task_type == "generate", Task.video_id == v.id)
            .order_by(Task.id.desc())
            .first()
        )
        if prev_task and prev_task.config:
            config_json = prev_task.config
        else:
            config_json = json.dumps({
                "topic": v.topic,
                "format_type": v.format_type,
                "hook_style": v.hook_style or "curiosity",
                "content_type": v.content_type or "fact",
                "cta_type": v.cta_type or "follow",
                "privacy": "private",
                "auto_publish": False,
            })

        t = Task(
            task_type="generate",
            status="pending",
            video_id=v.id,
            config=config_json,
        )
        session.add(t)
        session.commit()
        session.refresh(t)

        logger.info(
            f"Dashboard: rerender video {v.id} via task {t.id} "
            f"(cleared: {','.join(cleared) or 'none'})"
        )
        return {
            "task_id": t.id,
            "video_id": v.id,
            "status": "queued",
            "cleared": cleared,
        }


@app.post("/api/videos/{video_id}/abort")
def api_abort_video_render(video_id: int):
    import subprocess
    from core.models import Task, Video, VideoStatus
    
    with db.get_session() as session:
        v = session.query(Video).get(video_id)
        if not v:
            raise HTTPException(404, "video not found")
            
        # 1. Update video status to FAILED
        v.status = VideoStatus.FAILED
        
        # 2. Find any active/pending/in_progress tasks for this video and mark them as failed
        tasks = (
            session.query(Task)
            .filter(Task.video_id == video_id)
            .filter(Task.status.in_(["pending", "in_progress"]))
            .all()
        )
        for t in tasks:
            t.status = "failed"
            t.error_message = "Принудительно прервано оператором из дашборда"
            
        session.commit()
        
    # 3. Terminate active rendering processes (main.py, ffmpeg)
    try:
        cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'main\\.py') or $_.Name -eq 'ffmpeg.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"]
        subprocess.run(cmd, check=True)
    except Exception as e:
        logger.warning(f"Error terminating processes during abort of video {video_id}: {e}")
        
    # 4. Remove stale lock file so watchdog can restart fresh immediately
    lock_file = settings.PROJECT_ROOT / "logs" / "main.lock"
    if lock_file.exists():
        try:
            lock_file.unlink()
        except Exception:
            pass
            
    logger.info(f"Dashboard: Aborted rendering for video {video_id} and cleaned up processes.")
    return {"success": True, "message": f"Rendering for video {video_id} has been forcefully aborted."}


@app.get("/api/videos/{video_id}")
def api_video_detail(video_id: int):
    with db.get_session() as session:
        v = session.query(Video).get(video_id)
        if not v:
            raise HTTPException(404, "video not found")
        stats = {}
        analytics = {}
        if v.external_id:
            try:
                from core.youtube_stats import fetch_stats
                stats = fetch_stats([v.external_id]).get(v.external_id, {})
            except Exception:
                pass
            try:
                from core.youtube_analytics import fetch_retention
                analytics = fetch_retention([v.external_id], days=60).get(v.external_id, {})
            except Exception:
                pass
        d = _video_dict(v, stats)
        d["video_url"] = _to_media_url(v.video_path)
        d["audio_url"] = _to_media_url(v.audio_path)
        d["thumb_url"] = _to_media_url(v.thumbnail_path)
        d["analytics"] = analytics

        # Narrative beats (structural breakdown from the script).
        beats = []
        try:
            from core.scene_align import split_beats
            beats = split_beats(v.script or "", target_n=6)[:6]
        except Exception:
            pass
        d["beats"] = beats

        # Publish task config (original title, A/B variants if the generator emitted them).
        d["publish"] = None
        publish_task = (
            session.query(Task)
            .filter(Task.task_type == "publish", Task.video_id == v.id)
            .order_by(Task.id.desc())
            .first()
        )
        if publish_task and publish_task.config:
            try:
                d["publish"] = json.loads(publish_task.config)
            except Exception:
                pass
        return d


# ------------------- Video timeline (waveform + effects) -------------------

@app.get("/api/videos/{video_id}/timeline")
def api_video_timeline(video_id: int):
    """Structured timeline for the audio waveform + effects overlay UI.

    Returns audio URL, total duration, narrative beats (with aligned
    timestamps), scene cut boundaries, caption segments (from the word
    timing sidecar produced by TTS), music track name, SFX counts, and
    — when YouTube Analytics has accumulated samples — a per-elapsed
    retention curve. Each section is wrapped in try/except so missing
    artifacts (e.g. video predates ``render_report``) don't 500 the
    whole panel.
    """
    import json as _json
    from pathlib import Path as _P

    with db.get_session() as session:
        v = session.query(Video).get(video_id)
        if not v:
            raise HTTPException(404, "video not found")
        # Materialise every field we need BEFORE leaving the session.
        # ORM lazy reads after a closed session raise DetachedInstanceError.
        external_id = v.external_id
        script = v.script or ""
        audio_path = v.audio_path
        audio_url = _to_media_url(audio_path)
        render_report_json = v.render_report

    out: dict = {
        "video_id": video_id,
        "audio_url": audio_url,
        "duration_s": None,
        "scenes": [],
        "beats": [],
        "captions": [],
        "music": None,
        "sfx": None,
        "retention_curve": None,
        "retention_curve_available": False,
        "warnings": [],
    }

    # Parse render_report — best-effort. Provides music_track, scene
    # counts, sfx counts, and (when newer) per-scene durations.
    report: dict = {}
    if render_report_json:
        try:
            report = _json.loads(render_report_json)
        except Exception as e:
            out["warnings"].append(f"render_report parse: {e}")
    out["music"] = {
        "track": report.get("music_track"),
        "ducking_ok": report.get("music_ducking_ok"),
    } if report else None
    out["sfx"] = {
        "numeric": int(report.get("sfx_numeric_count") or 0),
        "cut": int(report.get("sfx_cut_count") or 0),
        "overlay": int(report.get("sfx_overlay_count") or 0),
    } if report else None
    out["scene_count_reported"] = int(report.get("scene_count") or 0) if report else 0

    # Audio duration + word-timing sidecar → captions + beat alignment.
    duration_s: float | None = None
    words: list[dict] = []
    if audio_path:
        ap = _P(audio_path)
        sidecar = ap.with_suffix(".words.json")
        if sidecar.exists():
            try:
                words = _json.loads(sidecar.read_text(encoding="utf-8")).get("words") or []
                if words:
                    last_end = float(words[-1].get("end") or 0.0)
                    if last_end > 0:
                        duration_s = last_end
            except Exception as e:
                out["warnings"].append(f"words sidecar: {e}")
        if duration_s is None and ap.exists():
            # Fall back to ffprobe — slower (~200ms) but accurate.
            try:
                from core.postcompose_qa import _ffprobe_duration
                d = _ffprobe_duration(ap)
                if d:
                    duration_s = float(d)
            except Exception as e:
                out["warnings"].append(f"ffprobe: {e}")
    if duration_s is None and report.get("duration_s"):
        try:
            duration_s = float(report["duration_s"])
        except Exception:
            pass
    out["duration_s"] = duration_s

    # Beats — semantic structural sections of the script, aligned to the
    # audio via the word timings.
    beat_labels = ["HOOK", "CONTEXT", "BEAT 1", "TWIST", "BEAT 2", "LOOP", "OUTRO"]
    try:
        from core.scene_align import split_beats, align_beats
        raw_beats = split_beats(script, target_n=6)
        if raw_beats and duration_s:
            ranges = align_beats(raw_beats, words, float(duration_s))
            for i, (s, e) in enumerate(ranges):
                out["beats"].append({
                    "index": i,
                    "label": beat_labels[i] if i < len(beat_labels) else f"BEAT {i+1}",
                    "start": round(float(s), 3),
                    "end": round(float(e), 3),
                    "text": (raw_beats[i] if i < len(raw_beats) else "")[:240],
                })
    except Exception as e:
        out["warnings"].append(f"beat align: {e}")

    # Scenes — current pipeline renders one background per beat (with
    # potential beat-sync nudges). Without the per-scene durations
    # persisted in render_report we use beat ranges as scene proxies.
    # When `scene_durations` (list[float]) IS present in the report we
    # use the actual values for sub-second accuracy.
    if report.get("scene_durations"):
        try:
            durs = [float(x) for x in report["scene_durations"]]
            acc = 0.0
            for i, d in enumerate(durs):
                out["scenes"].append({
                    "index": i,
                    "start": round(acc, 3),
                    "end": round(acc + d, 3),
                })
                acc += d
        except Exception as e:
            out["warnings"].append(f"scene_durations: {e}")
    if not out["scenes"] and out["beats"]:
        # Fallback: scenes == beats. Visually identical when no beat-sync
        # shift happened (most cases).
        out["scenes"] = [
            {"index": b["index"], "start": b["start"], "end": b["end"]}
            for b in out["beats"]
        ]

    # Captions — group consecutive words into ~3-word chunks so the UI
    # doesn't render hundreds of tiny segments.
    if words:
        chunk: list[dict] = []
        for w in words:
            try:
                ws = float(w.get("start") or 0.0)
                we = float(w.get("end") or ws)
                wt = str(w.get("word") or "").strip()
            except Exception:
                continue
            if not wt:
                continue
            chunk.append({"start": ws, "end": we, "word": wt})
            # Flush every 3 words OR when a word ends a sentence.
            ends_sentence = wt.endswith((".", "!", "?", "—"))
            if len(chunk) >= 3 or ends_sentence:
                out["captions"].append({
                    "start": round(chunk[0]["start"], 3),
                    "end": round(chunk[-1]["end"], 3),
                    "text": " ".join(c["word"] for c in chunk),
                })
                chunk = []
        if chunk:
            out["captions"].append({
                "start": round(chunk[0]["start"], 3),
                "end": round(chunk[-1]["end"], 3),
                "text": " ".join(c["word"] for c in chunk),
            })

    # Retention curve — only meaningful for published videos that have
    # accumulated YT Analytics samples (~24h+ after publish).
    if external_id:
        try:
            from core.youtube_analytics import fetch_retention_curve
            curve = fetch_retention_curve(external_id)
            if curve:
                out["retention_curve"] = curve
                out["retention_curve_available"] = True
        except Exception as e:
            out["warnings"].append(f"retention curve: {e}")

    return out


# ------------------- Topic performance -------------------

@app.get("/api/topic-performance")
def api_topic_performance():
    from core.topic_performance import get_snapshot
    return get_snapshot()


@app.post("/api/topic-performance/refresh")
def api_topic_performance_refresh():
    from core.topic_performance import refresh_banlist
    return refresh_banlist()


class BanBody(BaseModel):
    keyword: str


@app.post("/api/topic-performance/ban")
def api_topic_ban(body: BanBody):
    """Manually ban a keyword (prefixed with '!' to survive auto-refresh)."""
    from core.topic_performance import _load_banlist, _save_banlist
    data = _load_banlist()
    kw = body.keyword.strip().lower()
    if not kw:
        raise HTTPException(400, "empty keyword")
    marker = f"!{kw}"
    if marker not in data["banned"]:
        data["banned"].append(marker)
        _save_banlist(data)
    return data


@app.post("/api/topic-performance/unban")
def api_topic_unban(body: BanBody):
    from core.topic_performance import _load_banlist, _save_banlist
    data = _load_banlist()
    kw = body.keyword.strip().lower()
    data["banned"] = [k for k in data["banned"] if k.lstrip("!") != kw]
    _save_banlist(data)
    return data


# ------------------- Comments bot -------------------

@app.get("/api/comments")
def api_comments_list(status: str | None = None, limit: int = 100):
    """List drafted/posted comment replies."""
    from core.comments_bot import CommentReply, ensure_table
    ensure_table()
    with db.get_session() as session:
        q = session.query(CommentReply).order_by(CommentReply.created_at.desc())
        if status:
            q = q.filter(CommentReply.status == status)
        rows = q.limit(limit).all()
        return {
            "items": [
                {
                    "id": r.id,
                    "video_id": r.video_id,
                    "external_video_id": r.external_video_id,
                    "youtube_url": f"https://www.youtube.com/shorts/{r.external_video_id}",
                    "comment_id": r.comment_id,
                    "author": r.author,
                    "original_text": r.original_text,
                    "reply_text": r.reply_text,
                    "reply_id": r.reply_id,
                    "status": r.status,
                    "reason": r.reason,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "posted_at": r.posted_at.isoformat() if r.posted_at else None,
                }
                for r in rows
            ]
        }


class CommentEditBody(BaseModel):
    reply_text: str | None = None


@app.post("/api/comments/{reply_id}/edit")
def api_comment_edit(reply_id: int, body: CommentEditBody):
    from core.comments_bot import CommentReply
    with db.get_session() as session:
        row = session.query(CommentReply).get(reply_id)
        if not row:
            raise HTTPException(404, "not found")
        if body.reply_text is not None:
            row.reply_text = body.reply_text.strip()
        return {"id": row.id, "reply_text": row.reply_text}


@app.post("/api/comments/{reply_id}/approve")
async def api_comment_approve(reply_id: int):
    from core.comments_bot import approve_and_post
    try:
        posted = await approve_and_post(reply_id)
        return {"id": reply_id, "posted": bool(posted), "reply_id": posted}
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/comments/{reply_id}/reject")
def api_comment_reject(reply_id: int):
    from core.comments_bot import CommentReply
    with db.get_session() as session:
        row = session.query(CommentReply).get(reply_id)
        if not row:
            raise HTTPException(404, "not found")
        row.status = "rejected"
    return {"id": reply_id, "status": "rejected"}


@app.post("/api/comments/poll")
async def api_comments_poll():
    from core.comments_bot import run_once
    autopost = bool(getattr(settings, "COMMENTS_AUTOPOST", False))
    return await run_once(autopost=autopost)


# ------------------- Weekly reports -------------------

@app.get("/api/reports")
def api_reports_list():
    from core.weekly_report import list_reports
    return {"items": list_reports()}


@app.get("/api/reports/{name}")
def api_reports_read(name: str):
    from core.weekly_report import read_report
    try:
        return {"name": name, "markdown": read_report(name)}
    except FileNotFoundError:
        raise HTTPException(404, "not found")


@app.post("/api/reports/generate")
async def api_reports_generate():
    from core.weekly_report import build_report
    path = await build_report()
    if not path:
        raise HTTPException(400, "no published videos in the window")
    return {"name": path.name}


# ------------------- Series -------------------

@app.get("/api/series")
def api_series():
    from core.series import snapshot
    return snapshot()


class SeriesPlanBody(BaseModel):
    theme: str
    n: int = 7


@app.post("/api/series/plan")
async def api_series_plan(body: SeriesPlanBody):
    from core.series import plan_series, snapshot
    sid = await plan_series(body.theme, n=body.n)
    if not sid:
        raise HTTPException(500, "planning failed")
    return {"series_id": sid, **snapshot()}


class SeriesActivateBody(BaseModel):
    series_id: str | None = None


@app.post("/api/series/activate")
def api_series_activate(body: SeriesActivateBody):
    from core.series import set_active
    return set_active(body.series_id)


# ------------------- CSV export -------------------

@app.get("/api/export/csv")
def api_export_csv(status: str | None = None):
    """Stream all videos with metrics as CSV for offline analysis."""
    import csv
    import io

    with db.get_session() as session:
        q = session.query(Video).order_by(Video.created_at.desc())
        if status:
            try:
                q = q.filter(Video.status == VideoStatus(status))
            except ValueError:
                pass
        videos = q.all()

        eids = [v.external_id for v in videos if v.external_id]
        stats = {}
        analytics = {}
        if eids:
            try:
                from core.youtube_stats import fetch_stats
                stats = fetch_stats(eids)
            except Exception:
                pass
            try:
                from core.youtube_analytics import fetch_retention
                analytics = fetch_retention(eids, days=90)
            except Exception:
                pass

        rows_list = []
        for v in videos:
            s = stats.get(v.external_id, {}) if v.external_id else {}
            a = analytics.get(v.external_id, {}) if v.external_id else {}
            rows_list.append({
                "id": v.id,
                "topic": v.topic or "",
                "yt_title": s.get("title", ""),
                "status": v.status.value if hasattr(v.status, "value") else str(v.status),
                "format_type": v.format_type or "",
                "hook_style": v.hook_style or "",
                "content_type": v.content_type or "",
                "created_at": v.created_at.isoformat() if v.created_at else "",
                "published_at": v.published_at.isoformat() if v.published_at else "",
                "external_id": v.external_id or "",
                "youtube_url": f"https://www.youtube.com/shorts/{v.external_id}" if v.external_id else "",
                "views": s.get("viewCount", 0),
                "likes": s.get("likeCount", 0),
                "comments": s.get("commentCount", 0),
                "retention_pct": round(float(a.get("avg_view_percentage", 0.0)), 2),
                "avg_view_duration_sec": round(float(a.get("avg_view_duration", 0.0)), 2),
                "subscribers_gained": a.get("subscribers_gained", 0),
                "video_path": v.video_path or "",
                "thumbnail_path": v.thumbnail_path or "",
            })

    buf = io.StringIO()
    # UTF-8 BOM so Excel opens Cyrillic correctly.
    buf.write("\ufeff")
    if rows_list:
        writer = csv.DictWriter(buf, fieldnames=list(rows_list[0].keys()))
        writer.writeheader()
        writer.writerows(rows_list)
    csv_bytes = buf.getvalue().encode("utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    fname = f"ai_shorts_metrics_{stamp}.csv"
    return StreamingResponse(
        iter([csv_bytes]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ------------------- Analytics: time-series, top, trends -------------------

@app.get("/api/timeseries")
def api_timeseries(days: int = 14):
    """Daily buckets: videos created, videos published, total views (on published day)."""
    days = max(1, min(90, days))
    today = datetime.now(timezone.utc).date()
    keys = [(today - timedelta(days=i)) for i in range(days - 1, -1, -1)]
    created = OrderedDict((k.isoformat(), 0) for k in keys)
    published = OrderedDict((k.isoformat(), 0) for k in keys)
    views = OrderedDict((k.isoformat(), 0) for k in keys)

    with db.get_session() as session:
        videos = session.query(Video).all()
        eid_to_date = {}
        for v in videos:
            if v.created_at and v.created_at.date().isoformat() in created:
                created[v.created_at.date().isoformat()] += 1
            if v.published_at and v.published_at.date().isoformat() in published:
                published[v.published_at.date().isoformat()] += 1
                if v.external_id:
                    eid_to_date[v.external_id] = v.published_at.date().isoformat()

        if eid_to_date:
            try:
                from core.youtube_stats import fetch_stats
                stats = fetch_stats(list(eid_to_date.keys()))
                for eid, day in eid_to_date.items():
                    if day in views:
                        views[day] += stats.get(eid, {}).get("viewCount", 0)
            except Exception as e:
                logger.warning(f"timeseries stats failed: {e}")

    return {
        "labels": list(created.keys()),
        "created": list(created.values()),
        "published": list(published.values()),
        "views": list(views.values()),
    }


@app.get("/api/top")
def api_top(limit: int = 10):
    """Top published videos by view count, enriched with retention if available."""
    with db.get_session() as session:
        videos = [v for v in session.query(Video).all() if v.external_id]
        if not videos:
            return {"videos": []}
        try:
            from core.youtube_stats import fetch_stats
            stats = fetch_stats([v.external_id for v in videos])
        except Exception:
            stats = {}
        try:
            from core.youtube_analytics import fetch_retention
            ret = fetch_retention([v.external_id for v in videos], days=60)
        except Exception:
            ret = {}
        rows = []
        for v in videos:
            s = stats.get(v.external_id, {})
            r = ret.get(v.external_id, {})
            rows.append({
                "id": v.id,
                "topic": v.topic,
                "external_id": v.external_id,
                "youtube_url": f"https://www.youtube.com/shorts/{v.external_id}",
                "viewCount": s.get("viewCount", 0),
                "likeCount": s.get("likeCount", 0),
                "commentCount": s.get("commentCount", 0),
                "retention_pct": round(float(r.get("avg_view_percentage", 0.0)), 1),
                "avg_view_duration": round(float(r.get("avg_view_duration", 0.0)), 1),
                "published_at": v.published_at.isoformat() if v.published_at else None,
            })
        rows.sort(key=lambda r: r["viewCount"], reverse=True)
        return {"videos": rows[:limit]}


@app.get("/api/analytics")
def api_analytics(days: int = 30):
    """Per-video retention + views from YouTube Analytics API."""
    with db.get_session() as session:
        eids = [v.external_id for v in session.query(Video).all() if v.external_id]
    if not eids:
        return {"items": [], "has_scope": False}
    try:
        from core.youtube_analytics import fetch_retention, _has_analytics_scope
        data = fetch_retention(eids, days=days)
        return {
            "items": [{"external_id": k, **v} for k, v in data.items()],
            "has_scope": _has_analytics_scope(),
            "days": days,
        }
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/growth")
def api_growth(days: int = 60):
    """
    Growth analytics: per-video sub-rate + hook-formula leaderboard.
    Shows what's actually turning viewers into subscribers.
    """
    from core.hook_perf import formula_weights, _load as hook_load
    with db.get_session() as session:
        rows = [
            {"id": v.id, "external_id": v.external_id, "topic": v.topic or ""}
            for v in session.query(Video).order_by(Video.id.desc()).all()
            if v.external_id
        ]
    if not rows:
        return {
            "per_video": [], "by_formula": [],
            "totals": {"subs_gained": 0, "views": 0, "sub_rate_pct": 0.0},
            "has_scope": False,
        }

    eids = [r["external_id"] for r in rows]
    try:
        from core.youtube_analytics import fetch_retention, _has_analytics_scope
        data = fetch_retention(eids, days=days)
        has_scope = _has_analytics_scope()
    except Exception:
        data = {}
        has_scope = False

    hook_data = hook_load()
    videos_formula = (hook_data.get("videos") or {})
    detail = (hook_data.get("detail") or {})

    per_video = []
    tot_subs = tot_views = 0
    for r in rows:
        a = data.get(r["external_id"], {})
        views = int(a.get("views", 0) or 0)
        subs = int(a.get("subscribers_gained", 0) or 0)
        ret = float(a.get("avg_view_percentage", 0.0) or 0.0)
        rate = (subs / views * 100.0) if views > 0 else 0.0
        per_video.append({
            "id": r["id"],
            "external_id": r["external_id"],
            "topic": r["topic"][:80],
            "views": views,
            "subs_gained": subs,
            "sub_rate_pct": round(rate, 2),
            "retention_pct": round(ret, 1),
            "hook_formula": videos_formula.get(str(r["id"])),
        })
        tot_subs += subs
        tot_views += views
    per_video.sort(key=lambda x: x["sub_rate_pct"], reverse=True)

    # Formula leaderboard from the refreshed weights.
    weights = formula_weights()
    by_formula = []
    for fid, score in sorted(weights.items(), key=lambda x: x[1], reverse=True):
        d = detail.get(fid, {})
        by_formula.append({
            "formula_id": fid,
            "score": score,
            "retention_pct": d.get("retention_pct"),
            "sub_rate_pct": d.get("sub_rate_pct"),
            "n_samples": d.get("n_samples", 0),
        })

    totals_rate = (tot_subs / tot_views * 100.0) if tot_views > 0 else 0.0
    return {
        "per_video": per_video,
        "by_formula": by_formula,
        "totals": {
            "subs_gained": tot_subs,
            "views": tot_views,
            "sub_rate_pct": round(totals_rate, 2),
            "videos": len(per_video),
        },
        "has_scope": has_scope,
        "days": days,
    }


@app.post("/api/growth/refresh")
def api_growth_refresh():
    """Force recompute of hook_perf weights from latest analytics."""
    from core.hook_perf import refresh_weights
    try:
        w = refresh_weights()
        return {"ok": True, "weights": w}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/trends")
async def api_trends():
    """Return mixed trending titles + top cached YouTube Shorts."""
    try:
        from core.trends_source import collect_trending
        titles = await asyncio.to_thread(collect_trending)
    except Exception as e:
        logger.warning(f"collect_trending failed: {e}")
        titles = []
    return {"trends": titles[:30]}


@app.post("/api/tasks/from-trend")
async def api_task_from_trend():
    """Pick best trending topic via LLM and queue a generate task."""
    from core.trends_source import pick_trending_topic
    cfg = await pick_trending_topic()
    if not cfg:
        raise HTTPException(503, "no trends available")
    cfg.setdefault("auto_publish", True)
    cfg.setdefault("privacy", "unlisted")
    with db.get_session() as session:
        t = Task(task_type="generate", status="pending", config=json.dumps(cfg))
        session.add(t)
        session.commit()
        task_id = t.id
    logger.info(f"Dashboard: trend task {task_id} -> '{cfg.get('topic')}'")
    return {"id": task_id, "topic": cfg.get("topic"), "config": cfg}


# ------------------- Download Logs -------------------

@app.get("/api/logs/download")
def api_download_logs():
    from fastapi.responses import FileResponse
    log_path = settings.PROJECT_ROOT / "logs" / "ai_shorts_factory.log"
    if not log_path.exists():
        raise HTTPException(404, "Log file not found")
    return FileResponse(
        path=str(log_path),
        filename="ai_shorts_factory.log",
        media_type="text/plain"
    )


# ------------------- Live logs (SSE) -------------------

@app.get("/api/logs/stream")
async def api_logs_stream(request: Request):
    log_path = settings.PROJECT_ROOT / "logs" / "ai_shorts_factory.log"

    async def event_gen():
        # Send last 80 lines immediately, then tail.
        tail_lines: list = []
        try:
            if log_path.exists():
                with open(log_path, encoding="utf-8", errors="replace") as f:
                    tail_lines = f.readlines()[-80:]
        except Exception:
            tail_lines = []
        for line in tail_lines:
            yield f"data: {json.dumps(line.rstrip())}\n\n"

        pos = log_path.stat().st_size if log_path.exists() else 0
        while True:
            if await request.is_disconnected():
                break
            try:
                if log_path.exists():
                    sz = log_path.stat().st_size
                    if sz < pos:  # rotated
                        pos = 0
                    if sz > pos:
                        with open(log_path, encoding="utf-8", errors="replace") as f:
                            f.seek(pos)
                            chunk = f.read()
                            pos = f.tell()
                        for line in chunk.splitlines():
                            if line.strip():
                                yield f"data: {json.dumps(line)}\n\n"
                yield ": keepalive\n\n"
            except Exception as e:
                yield f"data: {json.dumps('[log stream error] ' + str(e))}\n\n"
            await asyncio.sleep(1.5)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


# ------------------- Monetization -------------------

@app.get("/api/monetization")
def api_monetization():
    """Affiliate setup status + Telegram + earnings hints."""
    try:
        from core.affiliate import list_setup
        products = list_setup()
    except Exception as e:
        products = []
        logger.warning(f"affiliate list_setup failed: {e}")

    tg_url = (getattr(settings, "TELEGRAM_CHANNEL_URL", "") or "").strip()
    return {
        "telegram": {
            "configured": bool(tg_url),
            "url": tg_url,
            "pitch": getattr(settings, "TELEGRAM_LEAD_MAGNET_RU", ""),
        },
        "affiliate_enabled": getattr(settings, "AFFILIATE_ENABLED", True),
        "products": products,
        "smart_publish": {
            "enabled": getattr(settings, "SMART_PUBLISH_ENABLED", True),
            "tz": getattr(settings, "PUBLISH_TIMEZONE", "UTC"),
            "windows": getattr(settings, "PUBLISH_PEAK_WINDOWS", ""),
        },
    }


# ------------------- Cost & operations -------------------

@app.get("/api/cost")
def api_cost(days: int = 7):
    """Per-video / per-kind cost summary + daily burn series."""
    try:
        from core.cost_tracker import summary, daily_burn, cost_per_1k_views
        return {
            "summary": summary(days=days),
            "daily": daily_burn(days=max(days, 14)),
            "per_1k_views": cost_per_1k_views(),
        }
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/cta")
def api_cta():
    """Dynamic CTA bandit weights + per-id pick history sample."""
    try:
        from core.cta_optimizer import _load, cta_weights, CTAS
        d = _load()
        return {
            "weights": cta_weights(),
            "detail": d.get("detail") or {},
            "videos": len(d.get("videos") or {}),
            "bank": [{"id": c["id"], "goal": c["goal"], "text": c["text"]}
                     for c in CTAS],
        }
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/hook-duel")
def api_hook_duel(limit: int = 50):
    """Recent hook-duel decisions: which formula won and by what margin."""
    try:
        from core.hook_duel import _load_log
        d = _load_log()
        duels = list(d.get("duels") or [])[-limit:]
        # Add winner score + spread for quick scanning.
        for x in duels:
            cands = x.get("candidates") or []
            if cands:
                scores = [float(c.get("score") or 0.0) for c in cands]
                x["best_score"] = max(scores) if scores else 0.0
                x["score_spread"] = (max(scores) - min(scores)) if scores else 0.0
        return {"duels": duels}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/auto-remix")
def api_auto_remix():
    """Pending remix queue + log of past remixes."""
    try:
        from core.auto_remix import _load_queue, _load_log, queue_size
        return {
            "queue": (_load_queue().get("items") or []),
            "queue_size": queue_size(),
            "history": (_load_log().get("remixed") or {}),
        }
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/backups")
def api_backups():
    try:
        from core.backup import list_snapshots
        return {"snapshots": list_snapshots()}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/backups/run")
def api_backups_run():
    try:
        from core.backup import run_backup
        return run_backup()
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/health/alerts")
def api_health_alerts():
    """Active health-issue map and last-check ts."""
    try:
        from core.health_alert import _load_state, check
        state = _load_state()
        snapshot = check()
        return {
            "active": state.get("active") or {},
            "last_check_ts": state.get("last_check_ts"),
            "last_alert_ts": state.get("last_alert_ts"),
            "current": snapshot,
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ------------------- Pipeline Control -------------------

@app.get("/api/pipeline/status")
def api_pipeline_status():
    import subprocess
    watchdog_running = False
    pipeline_running = False
    
    try:
        # Check watchdog.ps1 running in powershell
        cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | Where-Object { $_.CommandLine -match 'watchdog\\.ps1' } | Select-Object -ExpandProperty ProcessId"]
        out = subprocess.check_output(cmd, text=True).strip()
        watchdog_running = bool(out)
    except Exception as e:
        logger.debug(f"Failed to check watchdog: {e}")
        
    try:
        # Check main.py running in python
        cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'main\\.py' } | Select-Object -ExpandProperty ProcessId"]
        out = subprocess.check_output(cmd, text=True).strip()
        pipeline_running = bool(out)
    except Exception as e:
        logger.debug(f"Failed to check pipeline: {e}")
        
    return {
        "watchdog_running": watchdog_running,
        "pipeline_running": pipeline_running,
        "status": "running" if (watchdog_running or pipeline_running) else "stopped"
    }


@app.post("/api/pipeline/start")
def api_pipeline_start():
    import subprocess
    try:
        # Check if already running first
        status = api_pipeline_status()
        if status["watchdog_running"]:
            return {"success": True, "message": "Pipeline already running"}
            
        cmd = ["powershell", "-NoProfile", "-Command", "Start-Process powershell -ArgumentList '-ExecutionPolicy', 'Bypass', '-File', 'scripts\\watchdog.ps1' -WindowStyle Hidden"]
        subprocess.run(cmd, check=True)
        return {"success": True, "message": "Pipeline started successfully"}
    except Exception as e:
        raise HTTPException(500, f"Failed to start pipeline: {e}")


@app.post("/api/pipeline/stop")
def api_pipeline_stop():
    import subprocess
    try:
        cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'watchdog\\.ps1' -or ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'main\\.py') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"]
        subprocess.run(cmd, check=True)
        return {"success": True, "message": "Pipeline stopped successfully"}
    except Exception as e:
        raise HTTPException(500, f"Failed to stop pipeline: {e}")


@app.post("/api/pipeline/recover")
def api_pipeline_recover():
    import subprocess
    import os
    from core.models import Task
    
    logs = []
    
    # 1. Stop pipeline & watchdog processes
    logs.append("Остановка активных процессов...")
    try:
        cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'watchdog\\.ps1' -or ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'main\\.py') or $_.Name -eq 'ffmpeg.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"]
        subprocess.run(cmd, check=True)
        logs.append("Процессы успешно остановлены.")
    except Exception as e:
        logs.append(f"Замечание при остановке процессов: {e}")
        
    # 2. Release lock files
    logs.append("Сброс файлов блокировок...")
    lock_file = settings.PROJECT_ROOT / "logs" / "main.lock"
    if lock_file.exists():
        try:
            lock_file.unlink()
            logs.append(f"Удален файл блокировки {lock_file.name}.")
        except Exception as e:
            logs.append(f"Не удалось удалить {lock_file.name}: {e}")
    else:
        logs.append("Активных файлов блокировки не найдено.")

    # 3. Clean up partial files
    logs.append("Очистка временных файлов рендеринга...")
    video_dir = settings.PROJECT_ROOT / "output" / "videos"
    cleaned_count = 0
    if video_dir.exists():
        for f in video_dir.glob("*.partial.mp4"):
            try:
                f.unlink()
                cleaned_count += 1
            except Exception as e:
                logs.append(f"Не удалось удалить временный файл {f.name}: {e}")
    logs.append(f"Удалено временных файлов рендеринга: {cleaned_count}.")

    # 4. Reset stuck in-progress tasks back to pending
    logs.append("Сброс зависших задач в базе данных...")
    try:
        with db.get_session() as session:
            stuck_tasks = session.query(Task).filter(Task.status == "in_progress").all()
            for t in stuck_tasks:
                t.status = "pending"
                t.error_message = "Сброшено автоматическим восстановлением (вызван Self-Heal в UI)"
            session.commit()
            logs.append(f"Сброшено зависших задач: {len(stuck_tasks)}.")
    except Exception as e:
        logs.append(f"Ошибка сброса задач в БД: {e}")

    # 5. Restart the watchdog to bring it back to life
    logs.append("Перезапуск диспетчера (watchdog)...")
    try:
        cmd = ["powershell", "-NoProfile", "-Command", "Start-Process powershell -ArgumentList '-ExecutionPolicy', 'Bypass', '-File', 'scripts\\watchdog.ps1' -WindowStyle Hidden"]
        subprocess.run(cmd, check=True)
        logs.append("Диспетчер (watchdog) успешно запущен.")
    except Exception as e:
        logs.append(f"Не удалось запустить watchdog: {e}")

    return {
        "success": True,
        "logs": logs
    }


# ------------------- Settings Management -------------------

SETTINGS_METADATA = [
    {
        "key": "DRY_RUN_PUBLISH",
        "label": "Режим Dry-Run (Тест)",
        "description": "Когда включен, видео не публикуются на YouTube по-настоящему, а записываются как DRYRUN в базу данных и сохраняются локально в output/dryrun/.",
        "type": "bool",
        "group": "Основные",
    },
    {
        "key": "YOUTUBE_PRIVACY_DEFAULT",
        "label": "Приватность публикации по умолчанию",
        "description": "Статус видимости видео на YouTube по умолчанию при авто-публикации.",
        "type": "select",
        "options": ["public", "private", "unlisted"],
        "group": "Основные",
    },
    {
        "key": "NICHE_STRICT_MODE",
        "label": "Строгая фильтрация тем под нишу",
        "description": "Темы, не проходящие фильтр ключевых слов вашей ниши, будут автоматически отклоняться во избежание оффтопа.",
        "type": "bool",
        "group": "Основные",
    },
    {
        "key": "NEWS_JACKING_ENABLED",
        "label": "Новостной джекинг",
        "description": "Разрешить автоматическую генерацию контента на основе свежих новостей и трендов.",
        "type": "bool",
        "group": "Основные",
    },
    {
        "key": "VLM_JUDGE_ENABLED",
        "label": "ИИ-цензор качества видео (VLM)",
        "description": "Включает проверку собранных видео нейросетью (GPT-4 Vision) на соответствие видеоряда сценарию.",
        "type": "bool",
        "group": "Качество (QA)",
    },
    {
        "key": "VLM_JUDGE_BLOCK_THRESHOLD",
        "label": "Порог блокировки ИИ-цензором",
        "description": "Оценки соответствия ниже этого значения блокируют публикацию ролика и отправляют его на пересборку (рекомендуется: 0.35 - 0.45).",
        "type": "float",
        "group": "Качество (QA)",
    },
    {
        "key": "TTS_PROVIDER",
        "label": "Голосовой движок (TTS)",
        "description": "Технология озвучивания текстов. Gemini - стандартная, ElevenLabs - премиальная, Edge - быстрая и бесплатная.",
        "type": "select",
        "options": ["gemini", "elevenlabs", "edge"],
        "group": "Озвучка",
    },
    {
        "key": "DIALOG_TTS_ENABLED",
        "label": "Диалоги (Подкаст-режим)",
        "description": "Автоматически делить подходящие сценарии на двух дикторов (Голос А и Голот Б) для большей динамики.",
        "type": "bool",
        "group": "Озвучка",
    },
    {
        "key": "AUDIO_SPEED",
        "label": "Ускорение озвучки",
        "description": "Коэффициент скорости воспроизведения аудиодорожки (например, 1.05 — легкое ускорение для динамичности).",
        "type": "float",
        "group": "Озвучка",
    },
    {
        "key": "VIDEO_TARGET_DURATION_S",
        "label": "Целевая длительность видео (сек)",
        "description": "Хронометраж озвучки. 30 секунд — золотой стандарт удержания на YouTube Shorts.",
        "type": "float",
        "group": "Видеоряд",
    },
    {
        "key": "KARAOKE_SUBTITLES",
        "label": "Караоке-субтитры",
        "description": "Динамические субтитры с эффектной подсветкой произносимого слова.",
        "type": "bool",
        "group": "Видеоряд",
    },
    {
        "key": "WHISPER_MODEL",
        "label": "Модель Whisper для субтитров",
        "description": "Размер ИИ-модели для распознавания таймингов слов. Более крупные точнее, но требуют больше видеопамяти.",
        "type": "select",
        "options": ["tiny", "base", "small", "medium"],
        "group": "Видеоряд",
    },
    {
        "key": "BATCH_PER_TICK",
        "label": "Размер батча генерации",
        "description": "Количество видеороликов, создаваемых планировщиком за один цикл (тик).",
        "type": "int",
        "group": "Планировщик",
    },
    {
        "key": "AB_VARIANTS",
        "label": "Количество вариантов A/B тестов",
        "description": "Количество вариантов заголовков/сценариев, генерируемых нейросетью для выбора лучшего.",
        "type": "int",
        "group": "Планировщик",
    },
    {
        "key": "TOPIC_SOURCE",
        "label": "Источник идей и тем",
        "description": "mixed (смешанный), queue (строго из очереди topics_queue.yaml), trends (парсер трендов Reddit/HN).",
        "type": "select",
        "options": ["mixed", "queue", "trends"],
        "group": "Планировщик",
    },
]

@app.get("/api/settings")
def api_get_settings():
    result = []
    for meta in SETTINGS_METADATA:
        key = meta["key"]
        val = getattr(settings, key, None)
        result.append({
            **meta,
            "value": val
        })
    return result


class SettingsUpdateBody(BaseModel):
    updates: dict[str, str]


@app.post("/api/settings")
def api_update_settings(body: SettingsUpdateBody):
    import subprocess
    env_path = settings.PROJECT_ROOT / ".env"
    
    # 1. Update in-memory settings for FastAPI process
    for key, val in body.updates.items():
        if hasattr(settings, key):
            orig_val = getattr(settings, key)
            orig_type = type(orig_val) if orig_val is not None else str
            try:
                if orig_type is bool:
                    typed_val = val.lower() in ("true", "1", "yes", "on")
                elif orig_type is float:
                    typed_val = float(val)
                elif orig_type is int:
                    typed_val = int(val)
                else:
                    typed_val = str(val)
                setattr(settings, key, typed_val)
            except Exception as e:
                raise HTTPException(400, f"Невалидный формат для {key}: {e}")

    # 2. Write to .env file preserving structure
    lines = []
    keys_updated = set()
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    k, _ = stripped.split("=", 1)
                    k = k.strip()
                    if k in body.updates:
                        lines.append(f"{k}={body.updates[k]}\n")
                        keys_updated.add(k)
                    else:
                        lines.append(line)
                else:
                    lines.append(line)
    
    for k, val in body.updates.items():
        if k not in keys_updated:
            lines.append(f"{k}={val}\n")
            
    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
        
    # 3. Soft-restart the pipeline by stopping it
    try:
        cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'watchdog\\.ps1' or ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'main\\.py') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"]
        subprocess.run(cmd, check=True)
    except Exception as e:
        logger.warning(f"Settings update process stop warning: {e}")
        
    try:
        cmd = ["powershell", "-NoProfile", "-Command", "Start-Process powershell -ArgumentList '-ExecutionPolicy', 'Bypass', '-File', 'scripts\\watchdog.ps1' -WindowStyle Hidden"]
        subprocess.run(cmd, check=True)
    except Exception as e:
        logger.warning(f"Settings update watchdog restart warning: {e}")

    logger.info("Dashboard: Settings updated successfully and pipeline soft-restarted.")
    return {"success": True, "message": "Настройки успешно сохранены. Пайплайн перезапущен."}


# ------------------- Asset Manager -------------------

@app.get("/api/assets")
def api_get_assets():
    import os
    assets_dir = settings.PROJECT_ROOT / "assets"
    groups = {
        "music": [],
        "sfx": [],
        "satisfying_broll": []
    }
    
    for folder in groups.keys():
        f_path = assets_dir / folder
        if f_path.exists():
            for entry in f_path.iterdir():
                if entry.is_file() and not entry.name.startswith("."):
                    stat = entry.stat()
                    groups[folder].append({
                        "name": entry.name,
                        "size": stat.st_size,
                        "url": f"/assets/{folder}/{entry.name}",
                        "last_modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
                    })
            # Sort by last modified desc (newest first)
            groups[folder].sort(key=lambda x: x["last_modified"], reverse=True)
            
    return groups


@app.post("/api/assets/upload")
async def api_upload_asset(folder: str, file: UploadFile = File(...)):
    if folder not in ["music", "sfx", "satisfying_broll"]:
        raise HTTPException(400, "Invalid folder name")
        
    ext = Path(file.filename).suffix.lower()
    if folder == "music" and ext not in [".mp3", ".wav", ".m4a", ".ogg"]:
        raise HTTPException(400, "Invalid music file format. Use .mp3, .wav, .m4a or .ogg")
    elif folder == "sfx" and ext not in [".mp3", ".wav", ".m4a", ".ogg"]:
        raise HTTPException(400, "Invalid SFX file format. Use .mp3, .wav, .m4a or .ogg")
    elif folder == "satisfying_broll" and ext not in [".mp4", ".mov", ".mkv"]:
        raise HTTPException(400, "Invalid video file format. Use .mp4, .mov or .mkv")
        
    dest_dir = settings.PROJECT_ROOT / "assets" / folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    
    # Safe filename
    safe_name = "".join(c for c in file.filename if c.isalnum() or c in "._-").strip()
    if not safe_name:
        safe_name = f"uploaded_file{ext}"
        
    dest_path = dest_dir / safe_name
    
    try:
        with open(dest_path, "wb") as buffer:
            shutil = __import__("shutil")
            shutil.copyfileobj(file.file, buffer)
    except Exception as e:
        raise HTTPException(500, f"Failed to save uploaded file: {e}")
        
    logger.info(f"Dashboard: Uploaded asset {safe_name} to assets/{folder}/")
    return {"success": True, "message": f"Файл {safe_name} успешно загружен в медиатеку."}


@app.delete("/api/assets/{folder}/{filename}")
def api_delete_asset(folder: str, filename: str):
    if folder not in ["music", "sfx", "satisfying_broll"]:
        raise HTTPException(400, "Invalid folder name")
        
    # Prevent directory traversal attacks
    safe_name = Path(filename).name
    target_path = settings.PROJECT_ROOT / "assets" / folder / safe_name
    
    if not target_path.exists():
        raise HTTPException(404, "File not found")
        
    try:
        target_path.unlink()
    except Exception as e:
        raise HTTPException(500, f"Failed to delete file: {e}")
        
    logger.info(f"Dashboard: Deleted asset assets/{folder}/{safe_name}")
    return {"success": True, "message": f"Файл {safe_name} успешно удален из медиатеки."}


# ------------------- Script & Prompt Lab -------------------

class SavePromptBody(BaseModel):
    file_type: str  # "generator", "topics", "viral_templates"
    content: str

class GenerateTestBody(BaseModel):
    topic: str
    format_type: str = "educational"
    hook_style: str = "curiosity"
    content_type: str = "fact"
    cta_type: str = "follow"


@app.get("/api/prompts")
def api_get_prompts():
    gen_path = settings.PROMPTS_DIR / "generator.yaml"
    topics_path = settings.PROMPTS_DIR / "topics.yaml"
    viral_path = settings.PROJECT_ROOT / "data" / "viral_templates.yaml"
    
    res = {
        "generator": "",
        "topics": "",
        "viral_templates": ""
    }
    
    try:
        if gen_path.exists():
            with open(gen_path, "r", encoding="utf-8") as f:
                res["generator"] = f.read()
        if topics_path.exists():
            with open(topics_path, "r", encoding="utf-8") as f:
                res["topics"] = f.read()
        if viral_path.exists():
            with open(viral_path, "r", encoding="utf-8") as f:
                res["viral_templates"] = f.read()
    except Exception as e:
        raise HTTPException(500, f"Failed to read prompt files: {e}")
        
    return res


@app.post("/api/prompts/save")
def api_save_prompt(body: SavePromptBody):
    import yaml
    
    try:
        yaml.safe_load(body.content)
    except Exception as e:
        raise HTTPException(400, f"Невалидный синтаксис YAML: {e}")
        
    if body.file_type == "generator":
        target_path = settings.PROMPTS_DIR / "generator.yaml"
    elif body.file_type == "topics":
        target_path = settings.PROMPTS_DIR / "topics.yaml"
    elif body.file_type == "viral_templates":
        target_path = settings.PROJECT_ROOT / "data" / "viral_templates.yaml"
    else:
        raise HTTPException(400, "Invalid file_type")
        
    try:
        with open(target_path, "w", encoding="utf-8") as f:
            f.write(body.content)
    except Exception as e:
        raise HTTPException(500, f"Failed to write prompt file: {e}")
        
    from core.prompt_loader import prompt_loader
    if body.file_type == "generator":
        prompt_loader._generator_prompts = None
    elif body.file_type == "topics":
        prompt_loader._topic_prompts = None
        
    logger.info(f"Dashboard: Updated prompt file {body.file_type}.yaml")
    return {"success": True, "message": f"Промпт {body.file_type} успешно сохранен!"}


@app.post("/api/prompts/generate-test")
async def api_generate_test(body: GenerateTestBody):
    from core.generator import ScenarioGenerator
    import time
    
    if not body.topic.strip():
        raise HTTPException(400, "Тема сценария не может быть пустой")
        
    generator = ScenarioGenerator()
    start_time = time.time()
    
    try:
        script = await generator.generate_scenario(
            topic=body.topic,
            format_type=body.format_type,
            hook_style=body.hook_style,
            content_type=body.content_type,
            cta_type=body.cta_type
        )
        duration = time.time() - start_time
        
        words = len([w for w in script.split() if w.strip()])
        est_duration = round(words / 120 * 60)
        
        viral_id = getattr(generator, "last_viral_template_id", None)
        formula_id = getattr(generator, "last_formula_id", None)
        cta_id = getattr(generator, "last_cta_id", None)
        
        return {
            "success": True,
            "script": script,
            "words": words,
            "estimated_duration_s": est_duration,
            "generation_time_s": round(duration, 2),
            "viral_template_id": viral_id,
            "hook_formula_id": formula_id,
            "cta_id": cta_id
        }
    except Exception as e:
        logger.opt(exception=True).error(f"Dashboard prompt test failed: {e}")
        return {"success": False, "message": str(e)}


# ------------------- AI Branding & Image Generator -------------------

class GenerateBrandingBody(BaseModel):
    style: str
    description: str
    aspect_ratio: str = "1:1"


@app.post("/api/branding/generate")
def api_generate_branding(body: GenerateBrandingBody):
    import time
    from pathlib import Path
    
    branding_dir = settings.PROJECT_ROOT / "assets" / "branding"
    branding_dir.mkdir(parents=True, exist_ok=True)
    
    # Curated style formulas from awesome-nano-banana-pro-prompts
    styles = {
        "cyberpunk": "{description}, cyberpunk style, highly detailed neon-lit cityscape background, purple and cyan color palette, futuristic tech atmosphere, 8k resolution, cinematic lighting",
        "isometric_3d": "{description}, cute chibi style 3D render, blender 3d model, soft clay texture, isometric angle, pastel color palette, soft studio lighting, game asset style",
        "photo": "{description}, professional photography, cinematic portrait shot, dramatic Rembrandt lighting, high-contrast, shallow depth of field, captured on 35mm film lens, extremely realistic textures",
        "ghibli": "{description}, vintage anime style illustration, hand-drawn, aesthetic Studio Ghibli art style, soft watercolor textures, warm golden hour lighting, peaceful retro atmosphere",
        "minimalist": "{description}, modern flat illustration, vector style art, minimalist layout, bold color palette, clean geometric shapes",
        "thumbnail": "{description}, dynamic eye-catching YouTube thumbnail art, bold vivid colors, high contrast, dramatic background lighting, extreme close-up, viral composition, hyper-detailed"
    }
    
    prompt_tpl = styles.get(body.style, "{description}")
    applied_prompt = prompt_tpl.replace("{description}", body.description)
    
    aspect = body.aspect_ratio
    if aspect not in ["1:1", "16:9", "9:16"]:
        aspect = "1:1"
        
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        raise HTTPException(500, "google-genai library not installed.")
        
    api_key = (getattr(settings, "GEMINI_API_KEY", "") or "").strip()
    if not api_key:
        raise HTTPException(400, "GEMINI_API_KEY не установлен в настройках панели")
        
    filename = f"brand_{int(time.time())}.jpg"
    out_path = branding_dir / filename
    
    client = genai.Client(api_key=api_key)
    
    # 1) Try Imagen 4 first
    try:
        resp = client.models.generate_images(
            model="imagen-4.0-generate-001",
            prompt=applied_prompt,
            config=types.GenerateImagesConfig(
                number_of_images=1,
                aspect_ratio=aspect,
                person_generation="dont_allow",
            ),
        )
        if resp.generated_images:
            resp.generated_images[0].image.save(str(out_path))
            logger.info(f"Dashboard AI Branding: Generated image via Imagen-4 -> {filename}")
            return {
                "success": True,
                "image_url": f"/assets/branding/{filename}",
                "prompt": applied_prompt,
                "model": "imagen-4.0-generate-001"
            }
    except Exception as e:
        logger.warning(f"Imagen 4 branding failed: {e}")
        
    # 2) Fallback: gemini-2.5-flash-image
    try:
        resp = client.models.generate_content(
            model="gemini-2.5-flash-image",
            contents=applied_prompt,
        )
        for part in resp.candidates[0].content.parts:
            data = getattr(getattr(part, "inline_data", None), "data", None)
            if data:
                out_path.write_bytes(data)
                logger.info(f"Dashboard AI Branding: Generated image via Gemini-2.5 -> {filename}")
                return {
                    "success": True,
                    "image_url": f"/assets/branding/{filename}",
                    "prompt": applied_prompt,
                    "model": "gemini-2.5-flash-image"
                }
    except Exception as e:
        logger.error(f"Fallback gemini branding failed: {e}")
        raise HTTPException(500, f"Ошибка генерации изображения: {e}")
        
    raise HTTPException(500, "Не удалось сгенерировать изображение")


# ------------------- Pages -------------------

@app.get("/", response_class=HTMLResponse)
def page_index(request: Request):
    return TEMPLATES.TemplateResponse(request=request, name="index.html", context={})


@app.get("/video/{video_id}", response_class=HTMLResponse)
def page_video(request: Request, video_id: int):
    return TEMPLATES.TemplateResponse(
        request=request, name="video.html", context={"video_id": video_id}
    )


def main():
    import uvicorn
    uvicorn.run(
        "dashboard.server:app",
        host="127.0.0.1",
        port=8765,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
