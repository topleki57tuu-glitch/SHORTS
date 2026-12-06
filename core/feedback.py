"""
Real-world feedback for LLM judges.

Pulls top-performing published videos (by views) and their retention data,
and formats a compact prompt snippet for A/B judges so they learn from
what actually worked on *this* channel.
"""


from core.db import db
from core.logger import logger
from core.models import Video


def top_title_examples(n: int = 5, min_views: int = 1) -> list[dict]:
    """Return [{title, topic, views, retention_pct}] sorted by views desc."""
    with db.get_session() as session:
        videos = [v for v in session.query(Video).all() if v.external_id]
        if not videos:
            return []

        # Stats (cached)
        try:
            from core.youtube_stats import fetch_stats
            stats = fetch_stats([v.external_id for v in videos])
        except Exception as e:
            logger.debug(f"feedback: youtube_stats unavailable ({e})")
            stats = {}
        try:
            from core.youtube_analytics import fetch_retention
            ret = fetch_retention([v.external_id for v in videos], days=60)
        except Exception as e:
            logger.debug(f"feedback: youtube_analytics unavailable ({e})")
            ret = {}

        rows = []
        for v in videos:
            s = stats.get(v.external_id, {})
            r = ret.get(v.external_id, {})
            views = int(s.get("viewCount", 0))
            if views < min_views:
                continue
            # Prefer the actual YT title (from stats) over the topic.
            title = (s.get("title") or v.topic or "").strip()
            rows.append({
                "title": title[:120],
                "topic": v.topic,
                "views": views,
                "likes": int(s.get("likeCount", 0)),
                "retention_pct": round(float(r.get("avg_view_percentage", 0.0)), 1),
                "avg_view_duration": round(float(r.get("avg_view_duration", 0.0)), 1),
            })
        rows.sort(key=lambda x: (x["views"], x["retention_pct"]), reverse=True)
        return rows[:n]


def format_judge_feedback(n: int = 5) -> str:
    """Return a string block suitable for appending to a judge system prompt.

    Empty string if nothing useful yet (cold start).
    """
    try:
        ex = top_title_examples(n=n)
    except Exception as e:
        logger.warning(f"feedback fetch failed: {e}")
        return ""
    if not ex:
        return ""
    lines = ["\n\nРеальные метрики твоих прошлых Shorts (выше = лучше):"]
    for e in ex:
        retention = f"{e['retention_pct']}%" if e["retention_pct"] else "n/a"
        lines.append(
            f"- «{e['title']}» — {e['views']} просмотров, удержание {retention}"
        )
    lines.append(
        "Учитывай этот паттерн: выбирай варианты, которые по стилю и структуре "
        "ближе к лучшим из этого списка."
    )
    return "\n".join(lines)
