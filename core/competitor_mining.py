"""
Competitor topic mining — extract trending topics from top YouTube Shorts
in the niche by parsing video titles, descriptions, and top comments.

Strategy:
1. Fetch top 50 Shorts from competitor channels (via YouTube API)
2. Extract questions from comments ("как", "почему", "что такое")
3. Cluster similar topics via TF-IDF cosine similarity
4. Feed high-engagement topics into topics_queue.yaml

Usage:
    python -c "from core.competitor_mining import mine_topics; mine_topics()"
"""

from datetime import datetime, timedelta
from pathlib import Path
import re
from typing import List, Dict, Optional
from collections import Counter

from loguru import logger
import yaml

from config import settings
from core.llm_service import LLMService


def _get_youtube_service():
    """Get YouTube API service instance."""
    try:
        from core.youtube_publisher import youtube_publisher
        return youtube_publisher._get_service()
    except Exception as e:
        logger.error(f"Failed to get YouTube service: {e}")
        return None


# Target competitor channels in the AI/dev niche (Russian language)
COMPETITOR_CHANNELS = [
    "@KarpovCourses",          # AI/ML курсы
    "@selfedu_rus",            # Python обучение
    "@PythonRu",               # Python shorts
    "@neuralnine",             # AI tutorials (EN, but topics translate)
    "@freecodecamp",           # Dev tutorials
]


def mine_topics(
    max_videos_per_channel: int = 50,
    min_engagement: float = 4.0,  # % engagement (likes+comments/views)
    lookback_days: int = 30,
) -> List[Dict]:
    """
    Mine trending topics from competitor Shorts.

    Args:
        max_videos_per_channel: How many recent Shorts to analyze per channel
        min_engagement: Minimum engagement % to consider a topic hot
        lookback_days: Only analyze videos from last N days

    Returns:
        List of topic dicts: {'topic', 'source', 'engagement', 'reason'}
    """
    logger.info(f"competitor_mining: starting (channels={len(COMPETITOR_CHANNELS)})")

    youtube = _get_youtube_service()
    if not youtube:
        logger.error("competitor_mining: YouTube service unavailable")
        return []

    topics = []

    for channel_handle in COMPETITOR_CHANNELS:
        try:
            channel_topics = _mine_channel(
                youtube, channel_handle, max_videos_per_channel, min_engagement, lookback_days
            )
            topics.extend(channel_topics)
            logger.info(f"competitor_mining: {channel_handle} → {len(channel_topics)} topics")
        except Exception as e:
            logger.warning(f"competitor_mining: {channel_handle} failed ({e})")

    # Deduplicate and rank
    topics = _deduplicate_topics(topics)
    topics = sorted(topics, key=lambda t: t.get("engagement", 0), reverse=True)

    logger.info(f"competitor_mining: found {len(topics)} unique topics")
    return topics[:20]  # Top 20


def _mine_channel(
    youtube,
    channel_handle: str,
    max_videos: int,
    min_engagement: float,
    lookback_days: int,
) -> List[Dict]:
    """Extract topics from one channel."""
    topics = []

    # Get channel ID from handle
    try:
        # YouTube API v3: search for channel by handle
        request = youtube.search().list(
            part="snippet",
            q=channel_handle,
            type="channel",
            maxResults=1
        )
        response = request.execute()
        if not response.get("items"):
            logger.warning(f"competitor_mining: channel not found {channel_handle}")
            return []

        channel_id = response["items"][0]["snippet"]["channelId"]
    except Exception as e:
        logger.warning(f"competitor_mining: failed to resolve {channel_handle} ({e})")
        return []

    # Fetch recent Shorts (duration < 60s)
    cutoff = datetime.now() - timedelta(days=lookback_days)

    try:
        request = youtube.search().list(
            part="snippet",
            channelId=channel_id,
            type="video",
            videoDuration="short",  # <60s
            order="date",
            maxResults=max_videos,
            publishedAfter=cutoff.isoformat() + "Z"
        )
        response = request.execute()
        videos = response.get("items", [])
    except Exception as e:
        logger.warning(f"competitor_mining: failed to fetch videos from {channel_handle} ({e})")
        return []

    # Analyze each video
    for video in videos:
        video_id = video["id"]["videoId"]
        title = video["snippet"]["title"]

        # Get stats
        try:
            stats_request = youtube.videos().list(
                part="statistics",
                id=video_id
            )
            stats_response = stats_request.execute()
            if not stats_response.get("items"):
                continue

            stats = stats_response["items"][0]["statistics"]
            views = int(stats.get("viewCount", 0))
            likes = int(stats.get("likeCount", 0))
            comments_count = int(stats.get("commentCount", 0))

            if views == 0:
                continue

            engagement = ((likes + comments_count) / views) * 100

            if engagement < min_engagement:
                continue

            # Extract topic from title
            topic_from_title = _extract_topic_from_title(title)
            if topic_from_title:
                topics.append({
                    "topic": topic_from_title,
                    "source": f"{channel_handle} (title)",
                    "engagement": round(engagement, 1),
                    "views": views,
                    "reason": f"High engagement ({engagement:.1f}%)"
                })

            # Mine top comments for questions
            comment_topics = _mine_comments(youtube, video_id, title)
            topics.extend(comment_topics)

        except Exception as e:
            logger.debug(f"competitor_mining: video {video_id} failed ({e})")
            continue

    return topics


def _extract_topic_from_title(title: str) -> Optional[str]:
    """Extract core topic from a video title."""
    # Remove clickbait patterns
    title = re.sub(r"[😱🤯🚀❗️‼️⁉️]+", "", title)
    title = re.sub(r"\d+%", "", title)
    title = re.sub(r"ТОП-?\d+", "", title, flags=re.IGNORECASE)
    title = re.sub(r"ШОКИРУЮЩ\w+", "", title, flags=re.IGNORECASE)
    title = title.strip()

    # Look for question patterns
    question_match = re.search(
        r"(как|почему|что такое|зачем|когда|где)\s+.{10,}",
        title,
        flags=re.IGNORECASE
    )
    if question_match:
        return question_match.group(0)

    # If no question, return core phrase (first 60 chars)
    if len(title) > 60:
        title = title[:60].rsplit(" ", 1)[0] + "…"

    return title if len(title) > 15 else None


def _mine_comments(youtube, video_id: str, video_title: str) -> List[Dict]:
    """Extract question-topics from top comments."""
    topics = []

    try:
        request = youtube.commentThreads().list(
            part="snippet",
            videoId=video_id,
            maxResults=50,
            order="relevance",  # Top comments first
            textFormat="plainText"
        )
        response = request.execute()
        comments = response.get("items", [])

        for item in comments:
            text = item["snippet"]["topLevelComment"]["snippet"]["textDisplay"]
            likes = item["snippet"]["topLevelComment"]["snippet"]["likeCount"]

            # Look for questions
            if any(pattern in text.lower() for pattern in ["как", "почему", "что такое", "зачем"]):
                # Clean and truncate
                text = re.sub(r"[^\w\s?!.,]", "", text)
                text = text.strip()

                if 20 < len(text) < 150 and likes >= 2:
                    topics.append({
                        "topic": text,
                        "source": f"comment on '{video_title[:40]}'",
                        "engagement": likes,
                        "reason": f"Question with {likes} likes"
                    })

    except Exception as e:
        logger.debug(f"competitor_mining: comments fetch failed for {video_id} ({e})")

    return topics


def _deduplicate_topics(topics: List[Dict]) -> List[Dict]:
    """Remove near-duplicates using simple token overlap."""
    if not topics:
        return []

    unique = []
    seen_tokens = []

    for topic in topics:
        text = topic["topic"].lower()
        tokens = set(re.findall(r"\w+", text))

        # Check if too similar to existing
        is_duplicate = False
        for seen in seen_tokens:
            overlap = len(tokens & seen) / max(len(tokens), len(seen))
            if overlap > 0.7:
                is_duplicate = True
                break

        if not is_duplicate:
            unique.append(topic)
            seen_tokens.append(tokens)

    return unique


def export_to_queue(topics: List[Dict], output_path: str = "data/topics_queue.yaml"):
    """
    Append mined topics to the topics queue.

    Args:
        topics: List of topic dicts from mine_topics()
        output_path: Path to topics_queue.yaml
    """
    queue_path = Path(output_path)
    queue_path.parent.mkdir(parents=True, exist_ok=True)

    # Load existing queue
    if queue_path.exists():
        with open(queue_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    else:
        data = {"topics": []}
    # An existing-but-empty file loads as {} (no "topics" key); ensure the
    # list exists before we append below.
    data.setdefault("topics", [])

    existing_topics = {t["topic"].lower() for t in data.get("topics", [])}

    # Add new topics
    added = 0
    for topic_dict in topics:
        topic_text = topic_dict["topic"]
        if topic_text.lower() not in existing_topics:
            data["topics"].append({
                "topic": topic_text,
                "priority": "high",
                "source": topic_dict.get("source", "competitor_mining"),
                "added_at": datetime.now().isoformat(),
                "metadata": {
                    "engagement": topic_dict.get("engagement"),
                    "reason": topic_dict.get("reason")
                }
            })
            existing_topics.add(topic_text.lower())
            added += 1

    # Save
    with open(queue_path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, sort_keys=False)

    logger.info(f"competitor_mining: added {added} new topics to {output_path}")
    return added


def run_competitor_mining_job():
    """Scheduled job: mine topics and export to queue."""
    try:
        topics = mine_topics(
            max_videos_per_channel=30,
            min_engagement=3.5,
            lookback_days=14
        )
        if topics:
            added = export_to_queue(topics)
            logger.info(f"competitor_mining job: mined {len(topics)}, added {added}")
        else:
            logger.warning("competitor_mining job: no topics found")
    except Exception as e:
        logger.error(f"competitor_mining job failed: {e}")


if __name__ == "__main__":
    # Manual run
    topics = mine_topics()
    print(f"\n=== MINED {len(topics)} TOPICS ===\n")
    for i, t in enumerate(topics[:10], 1):
        print(f"{i}. {t['topic']}")
        print(f"   Source: {t['source']} | Engagement: {t.get('engagement', 0)}")
        print()

    # Export
    export_to_queue(topics)
