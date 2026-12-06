"""
Reply Shorts: queue a counter-take video that responds to a viral competitor Short.

Why: When YouTube sees your Short is topically related to a viral one, it shows
yours to people who watched the original. Easiest "steal traffic" play in the book.

Usage:
    # Just a URL — title is fetched via YT Data API (uses existing OAuth):
    python scripts/reply_to.py https://youtube.com/shorts/dQw4w9WgXcQ

    # With your own angle (LLM follows your direction):
    python scripts/reply_to.py https://youtube.com/shorts/dQw4w9WgXcQ ^
        --angle "автор путает RAG и fine-tuning, объясни разницу"

    # Override the title manually if YT API fails:
    python scripts/reply_to.py https://youtube.com/shorts/XXX ^
        --title "Промпт-инжиниринг мёртв" ^
        --angle "докажи обратное на конкретном примере"
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.logger import logger
from core.models import Task


_YT_ID_PATTERNS = [
    r"(?:shorts/|v=|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})",
]


def extract_video_id(url: str) -> str | None:
    for p in _YT_ID_PATTERNS:
        m = re.search(p, url)
        if m:
            return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        return url  # raw id
    return None


def fetch_title(video_id: str) -> str | None:
    """Use existing YouTube creds to fetch the original video's title."""
    try:
        from core.youtube_publisher import youtube_publisher
        svc = youtube_publisher._get_service()
        resp = svc.videos().list(part="snippet", id=video_id).execute()
        items = resp.get("items") or []
        if not items:
            return None
        return items[0]["snippet"].get("title")
    except Exception as e:
        logger.warning(f"reply_to: title fetch failed ({e})")
        return None


def queue_reply(
    original_title: str,
    original_url: str,
    angle: str | None = None,
    format_type: str = "educational",
) -> int:
    """Insert a generate task with a Reply-style topic. Returns task id."""
    if angle:
        topic = (
            f"Реакция на ролик «{original_title}»: {angle}. "
            "Сделай 30-секундный Short-ответ: первые 3 сек — крючок-несогласие или развитие, "
            "потом конкретные аргументы/факты, в конце — приглашение посмотреть оригинал и подписаться."
        )
    else:
        topic = (
            f"Развёрнутая реакция-дополнение на популярный Short «{original_title}». "
            "Дай зрителю что-то, чего нет в оригинале: пример, цифру, контекст. "
            "30 секунд, начни с провокационного вопроса или 'на самом деле…'."
        )

    cfg = {
        "topic": topic,
        "format_type": format_type,
        "hook_style": "shocking",
        "content_type": "fact",
        "cta_type": "follow",
        "reply_to_url": original_url,
    }
    with db.get_session() as s:
        t = Task(task_type="generate", status="pending", config=json.dumps(cfg, ensure_ascii=False))
        s.add(t)
        s.commit()
        return t.id


def main():
    p = argparse.ArgumentParser(
        description="Queue a Reply Short that responds to another YouTube Short.",
    )
    p.add_argument("url", help="YouTube Short URL or 11-char video id")
    p.add_argument("--angle", help="Optional: your take (LLM uses it as direction)")
    p.add_argument("--title", help="Override original title if API fails")
    p.add_argument("--format", default="educational",
                   choices=["educational", "tutorial", "entertainment"],
                   help="Format of the generated reply video")
    args = p.parse_args()

    vid = extract_video_id(args.url)
    if not vid:
        print(f"❌ Could not extract YouTube id from: {args.url}")
        sys.exit(1)

    print(f"  original id: {vid}")
    title = args.title or fetch_title(vid)
    if not title:
        print("❌ Could not fetch original title. Pass it explicitly with --title \"...\"")
        sys.exit(1)
    print(f"  original title: {title}")
    if args.angle:
        print(f"  your angle:     {args.angle}")

    task_id = queue_reply(title, f"https://youtube.com/shorts/{vid}", args.angle, args.format)
    print(f"\n✅ Queued generate task id={task_id}.")
    print("   Pipeline will pick it up on the next tick (~30s).")
    print("   Watch it via: python scripts/tasks_status.py")


if __name__ == "__main__":
    main()
