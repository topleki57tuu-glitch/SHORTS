"""
Auto-replies to YouTube Shorts comments via the Data API.

Flow:
  1. For each published Video in the DB, fetch top-level comments.
  2. For new, non-author, non-spam comments, generate a short reply via LLM.
  3. Store drafts in the DB with status `pending` (moderation) or `posted`.
  4. In AUTOPOST mode, post immediately with rate-limit spacing.
  5. Dashboard exposes CRUD endpoints so the user can approve/edit/reject.

New model: CommentReply (below), created lazily by `init_db`.

Safety:
  * Hard rate-limit: at most REPLIES_PER_HOUR per run.
  * Minimum inter-reply delay if AUTOPOST.
  * Spam heuristics: short junk, URL-only, duplicate text.
  * Toxicity filter (very simple keyword blacklist).
"""

import json
import re
import time
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String, Text

from config import settings
from core.db import db
from core.logger import logger
from core.models import Base, Video, utcnow


# Persistent skip-list for videos that will never accept polling (deleted /
# comments disabled). Without this the bot retries them every 30 min forever
# and burns YT API quota.
_SKIP_PATH = settings.PROJECT_ROOT / "data" / "comments_skip.json"


def _load_skip() -> set[str]:
    try:
        if _SKIP_PATH.exists():
            return set(json.loads(_SKIP_PATH.read_text(encoding="utf-8")) or [])
    except Exception:
        pass
    return set()


def _save_skip(skip: set[str]) -> None:
    try:
        _SKIP_PATH.parent.mkdir(parents=True, exist_ok=True)
        _SKIP_PATH.write_text(
            json.dumps(sorted(skip), ensure_ascii=False), encoding="utf-8"
        )
    except Exception as e:
        logger.debug(f"comments_bot: skip save failed ({e})")


def _mark_skip(video_id: str, reason: str) -> None:
    skip = _load_skip()
    if video_id not in skip:
        skip.add(video_id)
        _save_skip(skip)
        logger.info(f"comments_bot: permanently skipping {video_id} ({reason})")


# ---- Model ----

class CommentReply(Base):
    """Tracks fetched comments and our replies to them."""
    __tablename__ = "comment_replies"

    id = Column(Integer, primary_key=True, autoincrement=True)
    video_id = Column(Integer, nullable=False)              # our internal Video.id
    external_video_id = Column(String(64), nullable=False)  # YouTube video id
    comment_id = Column(String(128), nullable=False, unique=True)
    author = Column(String(255), nullable=True)
    original_text = Column(Text, nullable=True)
    reply_text = Column(Text, nullable=True)
    reply_id = Column(String(128), nullable=True)           # YouTube id of the posted reply
    # pending | approved | posted | rejected | skipped
    status = Column(String(32), default="pending", nullable=False)
    reason = Column(String(128), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    posted_at = Column(DateTime, nullable=True)


# ---- Config & heuristics ----

REPLIES_PER_HOUR = 12
AUTOPOST = False      # start in moderation mode; user flips via .env COMMENTS_AUTOPOST=true
MIN_POST_GAP_SEC = 45
MAX_COMMENT_LEN = 500
MIN_COMMENT_LEN = 4

# Very conservative toxicity filter. Extend as needed.
_TOXIC_RE = re.compile(
    r"\b(оскорб|идиот|тупо[йея]|ненавиж|мрази|уро[дв]|бред|дебил|подонок|пидо|нацис|fuck|shit)\w*",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://|www\.|t\.me/|@[A-Za-z0-9_]{4,}")


def _is_spammy(text: str) -> str | None:
    t = (text or "").strip()
    if len(t) < MIN_COMMENT_LEN:
        return "too short"
    if len(t) > MAX_COMMENT_LEN:
        return "too long"
    if _URL_RE.search(t):
        return "contains links"
    if _TOXIC_RE.search(t):
        return "toxic"
    # Emoji / punctuation-only
    if not re.search(r"[A-Za-zА-Яа-яЁё0-9]", t):
        return "no words"
    return None


REPLY_SYSTEM_RU = (
    "Ты отвечаешь на комментарий под русскоязычным YouTube Shorts. "
    "Стиль: энергичный, дружелюбный, по теме, без воды, без самохвальства. "
    "Не упоминай, что ты бот/ИИ. Длина: 1–2 коротких предложения, до 160 символов. "
    "Если комментарий — вопрос, отвечай по сути. Если эмоция — отзеркаль дружелюбно. "
    "Возвращай ТОЛЬКО текст ответа, без кавычек и префиксов."
)


async def _generate_reply(video_topic: str, comment_text: str) -> str | None:
    """LLM-generated reply. Returns None on failure."""
    from core.llm_service import llm_service
    prompt = (
        f"Тема ролика: {video_topic}\n"
        f"Комментарий зрителя: {comment_text}\n\n"
        "Напиши короткий ответ автора канала:"
    )
    try:
        raw = await llm_service.generate(prompt, REPLY_SYSTEM_RU)
        text = (raw or "").strip().strip('"\'')
        # Strip accidental leading labels
        text = re.sub(r"^(Ответ|Reply|A|A:)\s*[:—-]?\s*", "", text, flags=re.IGNORECASE)
        if not text or len(text) < 3:
            return None
        return text[:200]
    except Exception as e:
        logger.warning(f"comment reply LLM failed: {e}")
        return None


# ---- YouTube API helpers ----

def _yt_service():
    from core.youtube_publisher import youtube_publisher
    return youtube_publisher._get_service()


_COMMENTS_BREAKER_KEY = "youtube_comments"
_COMMENTS_LAST_WARN: dict[str, float] = {}
_COMMENTS_RATE_S = 300

# Reply-post path uses its own breaker key. We deliberately don't share
# the fetch breaker — a write outage (4xx on insert) doesn't necessarily
# imply read is broken, and vice-versa. Rate-limit window matches fetch
# so the log volume budget is symmetric.
_REPLIES_BREAKER_KEY = "youtube_comments_post"
_REPLIES_LAST_WARN: dict[str, float] = {}
_REPLIES_RATE_S = 300


def _fetch_comments(external_video_id: str, max_results: int = 50) -> list[dict]:
    # Skip the call entirely while the YT comments API is in cooldown —
    # otherwise a single network outage spams us with 100+ identical
    # WARNING lines (observed: 110 in a 24h window pre-fix).
    from core.circuit_breaker import breaker
    if breaker.is_open(_COMMENTS_BREAKER_KEY):
        logger.debug(f"comments: circuit open, skipping fetch for {external_video_id}")
        return []

    svc = _yt_service()
    out = []
    try:
        resp = svc.commentThreads().list(
            part="snippet",
            videoId=external_video_id,
            maxResults=max_results,
            order="time",
            textFormat="plainText",
        ).execute()
        for item in resp.get("items", []):
            snip = item["snippet"]["topLevelComment"]["snippet"]
            out.append({
                "comment_id": item["snippet"]["topLevelComment"]["id"],
                "author": snip.get("authorDisplayName", ""),
                "text": snip.get("textDisplay", ""),
                "is_channel": snip.get("authorChannelId", {}).get("value") == snip.get("videoOwnerChannelId", ""),
            })
        breaker.record_success(_COMMENTS_BREAKER_KEY)
    except Exception as e:
        msg = str(e)
        # Permanent failures: stop polling forever (was wasting YT API quota
        # every 30 minutes on the same dead IDs). These don't trip the
        # breaker — they're per-video, not provider-wide.
        if "videoNotFound" in msg or "video could not be found" in msg.lower():
            _mark_skip(external_video_id, "videoNotFound")
        elif "commentsDisabled" in msg or "disabled comments" in msg.lower():
            _mark_skip(external_video_id, "commentsDisabled")
        else:
            # Provider-wide failure (timeout, SSL, 5xx). Record into the
            # breaker, then rate-limit the WARNING by error-class so the
            # log doesn't drown in repeats.
            breaker.record_failure(_COMMENTS_BREAKER_KEY)
            err_key = type(e).__name__
            now = time.time()
            if now - _COMMENTS_LAST_WARN.get(err_key, 0.0) >= _COMMENTS_RATE_S:
                _COMMENTS_LAST_WARN[err_key] = now
                logger.warning(f"Comments fetch failed for {external_video_id}: {e}")
            else:
                logger.debug(f"Comments fetch failed for {external_video_id}: {e} [rate-limited]")
    return out


def _post_reply(parent_comment_id: str, text: str) -> str | None:
    """Post a reply to a YouTube comment.

    Mirrors the failure-handling discipline of ``_fetch_comments``:

      1. Brand-safety gate. The reply text is LLM-generated, so a single
         glitchy completion can produce slurs / NSFW / political content
         under our own video. We re-use the same ``brand_safe`` rules
         that gate the script pipeline — one source of truth. Unsafe
         replies are dropped (logged, not posted) so they can't trigger
         a Community Guideline strike on the channel.
      2. Short-circuit through a per-purpose circuit breaker so a single
         write outage doesn't keep racking up identical 4xx/5xx attempts
         every scheduler tick.
      3. Rate-limit the WARNING line by error class so a 30-minute
         provider hiccup logs ~6 lines, not 600.
      4. On success, reset the breaker so the next outage starts with a
         clean trip-count.

    Returns the comment id on success, ``None`` on any failure (matches
    the previous contract — ``run_once`` increments ``failed`` when
    None comes back).
    """
    # Brand-safety check runs FIRST — before the circuit breaker, before
    # the API call. Even if YouTube is down, we still log the unsafe
    # draft locally so the operator can grep the logs to see what the
    # LLM tried to post.
    try:
        from core.brand_safe import check_or_block
        safe, report = check_or_block(text, label=f"reply→{parent_comment_id}")
        if not safe:
            logger.warning(
                f"comments: DROPPED unsafe reply to {parent_comment_id} "
                f"(score={report.get('score')}, "
                f"categories={report.get('matched_categories')}); "
                f"text preview: {text[:80]!r}"
            )
            return None
    except Exception as e:
        # Fail-open: if brand_safe itself crashes, don't block legitimate
        # replies. The script-side gate in pipeline.py will still have
        # vetted the content the channel publishes; a bad reply is
        # downstream-recoverable (delete the comment) but missing every
        # reply for hours due to a brand_safe bug isn't.
        logger.warning(f"comments: brand_safe check skipped ({e})")

    from core.circuit_breaker import breaker
    if breaker.is_open(_REPLIES_BREAKER_KEY):
        logger.debug(
            f"comments: reply circuit open, skipping post to {parent_comment_id}"
        )
        return None

    svc = _yt_service()
    try:
        resp = svc.comments().insert(
            part="snippet",
            body={"snippet": {"parentId": parent_comment_id, "textOriginal": text}},
        ).execute()
        breaker.record_success(_REPLIES_BREAKER_KEY)
        return resp.get("id")
    except Exception as e:
        breaker.record_failure(_REPLIES_BREAKER_KEY)
        err_key = type(e).__name__
        now = time.time()
        if now - _REPLIES_LAST_WARN.get(err_key, 0.0) >= _REPLIES_RATE_S:
            _REPLIES_LAST_WARN[err_key] = now
            logger.warning(f"Reply post failed for {parent_comment_id}: {e}")
        else:
            logger.debug(
                f"Reply post failed for {parent_comment_id}: {e} [rate-limited]"
            )
        return None


# ---- Main loop step ----

def ensure_table():
    """Create comment_replies table if missing."""
    Base.metadata.create_all(bind=db.engine, tables=[CommentReply.__table__])


async def run_once(
    autopost: bool | None = None,
    *,
    published_within_hours: int | None = None,
) -> dict:
    """Fetch new comments, draft replies, optionally post. Returns summary.

    `published_within_hours`: if set, restrict polling to videos published
    in that window (fast-poll mode for the viral window — see CC).
    """
    ensure_table()
    autopost = AUTOPOST if autopost is None else autopost

    skip = _load_skip()
    with db.get_session() as session:
        # Materialize primitives inside the session so we can use them after close.
        q = session.query(Video)
        if published_within_hours and published_within_hours > 0:
            from datetime import timedelta
            cutoff = utcnow() - timedelta(hours=int(published_within_hours))
            q = q.filter(Video.published_at.isnot(None)).filter(
                Video.published_at >= cutoff
            )
        videos = [
            {"id": v.id, "external_id": v.external_id, "topic": v.topic or ""}
            for v in q.all()
            if v.external_id and v.external_id not in skip
        ]
        existing = {c.comment_id for c in session.query(CommentReply).all()}

    new_count = drafted = posted = skipped = 0
    last_post_ts = 0.0

    for v in videos:
        comments = _fetch_comments(v["external_id"], max_results=30)
        for c in comments:
            if c["comment_id"] in existing:
                continue
            new_count += 1
            reason = _is_spammy(c["text"])
            if reason or c["is_channel"]:
                status = "skipped"
                reason = reason or "author own comment"
                reply_text = None
                skipped += 1
            else:
                reply_text = await _generate_reply(v["topic"], c["text"])
                if not reply_text:
                    status = "skipped"
                    reason = "llm failed"
                    skipped += 1
                else:
                    status = "pending"
                    drafted += 1

            reply_id = None
            posted_at = None
            # Autopost path
            if autopost and status == "pending" and posted < REPLIES_PER_HOUR:
                gap = time.time() - last_post_ts
                if gap < MIN_POST_GAP_SEC:
                    time.sleep(MIN_POST_GAP_SEC - gap)
                reply_id = _post_reply(c["comment_id"], reply_text)
                if reply_id:
                    status = "posted"
                    posted_at = datetime.now(timezone.utc)
                    last_post_ts = time.time()
                    posted += 1

            with db.get_session() as session:
                session.add(CommentReply(
                    video_id=v["id"],
                    external_video_id=v["external_id"],
                    comment_id=c["comment_id"],
                    author=c["author"],
                    original_text=c["text"][:2000],
                    reply_text=reply_text,
                    reply_id=reply_id,
                    status=status,
                    reason=reason,
                    posted_at=posted_at,
                ))

    summary = {
        "new_fetched": new_count,
        "drafted": drafted,
        "posted": posted,
        "skipped": skipped,
        "autopost": autopost,
    }
    logger.info(f"comments_bot: {summary}")
    return summary


async def approve_and_post(reply_id: int) -> str | None:
    """Post a pending/approved reply by our DB id."""
    with db.get_session() as session:
        row = session.query(CommentReply).get(reply_id)
        if not row:
            raise ValueError("reply not found")
        if row.status not in ("pending", "approved"):
            raise ValueError(f"invalid status: {row.status}")
        comment_id = row.comment_id
        text = row.reply_text
    posted = _post_reply(comment_id, text)
    with db.get_session() as session:
        row = session.query(CommentReply).get(reply_id)
        if posted:
            row.reply_id = posted
            row.status = "posted"
            row.posted_at = datetime.now(timezone.utc)
        else:
            row.status = "approved"
            row.reason = "post failed"
    return posted
