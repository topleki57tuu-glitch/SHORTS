"""
Weekly post-publish analysis report.

Once a week the scheduler runs `build_report()` which:
  1. Pulls all videos published in the last `DAYS` days with views/retention.
  2. Produces:
     - Winners: top 3 by retention, top 3 by views.
     - Losers:  bottom 3 by retention (if >= MIN_VIEWS).
     - Numeric aggregate (median views, median retention, etc).
  3. Asks the LLM for 3 concrete recommendations.
  4. Saves Markdown to `data/weekly_reports/YYYY-MM-DD.md`.
"""

import datetime as _dt
import json
import re
import statistics
from pathlib import Path

from core.db import db
from core.llm_service import llm_service
from core.logger import logger
from core.models import Video


REPORTS_DIR = Path(__file__).resolve().parent.parent / "data" / "weekly_reports"
DAYS = 7
MIN_VIEWS_FOR_LOSER = 5


SYSTEM_RU = (
    "Ты — продюсер русскоязычных YouTube Shorts. "
    "Тебе дают сухую сводку за неделю: победители/проигравшие/медианы. "
    "Верни ТОЛЬКО JSON со структурой: "
    '{"insights": ["что сработало 1","что сработало 2"], '
    '"mistakes": ["ошибка 1","ошибка 2"], '
    '"recommendations": ["что сделать на следующей неделе 1", "...2", "...3"]}. '
    "Пиши конкретно: темы, хуки, числа, а не общие фразы."
)


def _collect() -> dict:
    """Gather numbers for the last DAYS days."""
    since = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) - _dt.timedelta(days=DAYS)
    with db.get_session() as session:
        vids = [
            {
                "id": v.id,
                "external_id": v.external_id,
                "topic": v.topic or "",
                "published_at": v.published_at,
            }
            for v in session.query(Video).all()
            if v.external_id and v.published_at and v.published_at >= since
        ]

    eids = [v["external_id"] for v in vids]
    stats = {}
    analytics = {}
    if eids:
        try:
            from core.youtube_stats import fetch_stats
            stats = fetch_stats(eids, force=True)
        except Exception as e:
            logger.debug(f"weekly_report: youtube_stats unavailable ({e})")
        try:
            from core.youtube_analytics import fetch_retention
            analytics = fetch_retention(eids, days=DAYS + 7, force=True)
        except Exception as e:
            logger.debug(f"weekly_report: youtube_analytics unavailable ({e})")

    rows = []
    for v in vids:
        s = stats.get(v["external_id"], {})
        a = analytics.get(v["external_id"], {})
        rows.append({
            **v,
            "views": int(s.get("viewCount", 0) or 0),
            "likes": int(s.get("likeCount", 0) or 0),
            "comments": int(s.get("commentCount", 0) or 0),
            "retention_pct": float(a.get("avg_view_percentage", 0.0) or 0.0),
            "avg_view_duration": float(a.get("avg_view_duration", 0.0) or 0.0),
        })
    return {"rows": rows, "days": DAYS, "since": since.isoformat()}


def _aggregate(rows: list) -> dict:
    if not rows:
        return {}
    views = [r["views"] for r in rows]
    rets = [r["retention_pct"] for r in rows if r["retention_pct"] > 0]
    return {
        "count": len(rows),
        "total_views": sum(views),
        "median_views": int(statistics.median(views)) if views else 0,
        "median_retention": round(statistics.median(rets), 1) if rets else 0.0,
    }


def _rank(rows: list) -> dict:
    top_ret = sorted(
        [r for r in rows if r["retention_pct"] > 0],
        key=lambda r: r["retention_pct"], reverse=True,
    )[:3]
    top_views = sorted(rows, key=lambda r: r["views"], reverse=True)[:3]
    bottom_ret = [r for r in rows if r["views"] >= MIN_VIEWS_FOR_LOSER and r["retention_pct"] > 0]
    bottom_ret = sorted(bottom_ret, key=lambda r: r["retention_pct"])[:3]
    return {"top_retention": top_ret, "top_views": top_views, "bottom_retention": bottom_ret}


async def _ask_llm(rows: list, agg: dict, ranks: dict) -> dict:
    def brief(r):
        return f"«{r['topic'][:80]}» — {r['views']} просмотров, retention {r['retention_pct']:.1f}%"

    summary = (
        f"За {DAYS} дней опубликовано {agg.get('count', 0)} видео. "
        f"Медиана просмотров: {agg.get('median_views', 0)}, "
        f"медиана удержания: {agg.get('median_retention', 0)}%.\n\n"
        f"ТОП retention:\n" + "\n".join("- " + brief(r) for r in ranks["top_retention"]) +
        "\n\nТОП просмотры:\n" + "\n".join("- " + brief(r) for r in ranks["top_views"]) +
        "\n\nХудшие retention (при >=5 просмотрах):\n" +
        ("\n".join("- " + brief(r) for r in ranks["bottom_retention"]) or "— нет")
    )
    try:
        raw = await llm_service.generate(summary, SYSTEM_RU)
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        return json.loads(m.group(0) if m else raw)
    except Exception as e:
        logger.warning(f"weekly llm summary failed: {e}")
        return {"insights": [], "mistakes": [], "recommendations": []}


def _render_md(agg: dict, ranks: dict, llm: dict) -> str:
    def li(r):
        return (f"- **{r['topic'][:100]}** — {r['views']} просмотров · "
                f"{r['retention_pct']:.1f}% · "
                f"[ссылка](https://www.youtube.com/shorts/{r['external_id']})")

    def _bullets(items, empty):
        return [f"- {x}" for x in items] if items else [empty]

    lines = [
        f"# Weekly Report — {_dt.datetime.now(_dt.timezone.utc):%Y-%m-%d}",
        "",
        f"За {DAYS} дней: **{agg.get('count', 0)}** видео · "
        f"просмотров всего **{agg.get('total_views', 0)}** · "
        f"медиана просмотров **{agg.get('median_views', 0)}** · "
        f"медиана retention **{agg.get('median_retention', 0)}%**.",
        "",
        "## 🏆 Топ retention",
        *([li(r) for r in ranks.get("top_retention", [])] or ["— нет данных —"]),
        "",
        "## 👁 Топ просмотры",
        *([li(r) for r in ranks.get("top_views", [])] or ["— нет данных —"]),
        "",
        "## 👎 Слабое удержание",
        *([li(r) for r in ranks.get("bottom_retention", [])] or ["— нет подходящих случаев —"]),
        "",
        "## 💡 Что сработало",
        *_bullets(llm.get("insights", []), "— LLM не дал выводов —"),
        "",
        "## ⚠️ Ошибки",
        *_bullets(llm.get("mistakes", []), "— —"),
        "",
        "## 🎯 Рекомендации на следующую неделю",
        *_bullets(llm.get("recommendations", []), "— —"),
        "",
    ]
    return "\n".join(lines)


async def build_report() -> Path | None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    data = _collect()
    rows = data["rows"]
    if not rows:
        logger.info("weekly report: no published videos in the window")
        return None
    agg = _aggregate(rows)
    ranks = _rank(rows)
    llm = await _ask_llm(rows, agg, ranks)
    md = _render_md(agg, ranks, llm)
    fname = REPORTS_DIR / f"{_dt.datetime.now(_dt.timezone.utc):%Y-%m-%d}.md"
    fname.write_text(md, encoding="utf-8")
    logger.info(f"weekly report saved: {fname.name}")
    return fname


def list_reports() -> list:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(REPORTS_DIR.glob("*.md"), reverse=True)
    return [{"name": f.name, "size": f.stat().st_size,
             "mtime": _dt.datetime.fromtimestamp(f.stat().st_mtime).isoformat()} for f in files]


def read_report(name: str) -> str:
    p = REPORTS_DIR / name
    if not p.exists() or p.parent != REPORTS_DIR:
        raise FileNotFoundError(name)
    return p.read_text(encoding="utf-8")
