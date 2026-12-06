"""
Telegram bot — DM auto-engagement.

Runs a background long-polling loop that watches for `/start` commands
from new users. Each user who clicks the deep-link in a YouTube
description (`https://t.me/<bot>?start=<key>`) opens a private chat with
the bot, which immediately replies with a lead-magnet — content
configured in `data/telegram_lead_magnet.yaml`.

Why this matters: a viewer who watched a Short is "hot traffic" for ~30
seconds. If we route them into a DM with the bot, we capture their
chat_id forever — way more conversion-friendly than a channel
subscription. Later we can broadcast (with consent) directly to that
user list.

Setup (one-time):
  1) BotFather → /newbot → token (already in .env as TELEGRAM_BOT_TOKEN)
  2) BotFather → /mybots → your bot → "Bot Username" (e.g. @aidevbot)
  3) Set in .env:  TELEGRAM_BOT_USERNAME=aidevbot
  4) Start the pipeline. The bot polls every 2-3s for new /start commands.

Storage: `data/telegram_users.yaml` — chat_id, first_seen, source_key.
Used by the dashboard to show conversion funnel.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import requests
import yaml

from config import settings
from core.logger import logger


_API = "https://api.telegram.org/bot{token}/{method}"
USERS_PATH = Path(__file__).resolve().parent.parent / "data" / "telegram_users.yaml"
LEAD_PATH = Path(__file__).resolve().parent.parent / "data" / "telegram_lead_magnet.yaml"
POLL_TIMEOUT = 25  # long-poll seconds; Telegram waits up to this for a new update
_started = False
_started_lock = threading.Lock()


# --------------- user store ---------------

def _load_users() -> dict:
    if not USERS_PATH.exists():
        return {"users": {}, "starts_total": 0}
    try:
        with open(USERS_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("users", {})
        data.setdefault("starts_total", 0)
        return data
    except Exception as e:
        logger.warning(f"telegram_bot: load users failed ({e})")
        return {"users": {}, "starts_total": 0}


def _save_users(data: dict) -> None:
    USERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(USERS_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _record_start(chat_id: int, username: str | None, key: str) -> bool:
    """Persist the new user. Returns True if this is their first /start."""
    data = _load_users()
    is_new = str(chat_id) not in data["users"]
    if is_new:
        data["users"][str(chat_id)] = {
            "username": username or "",
            "first_seen": int(time.time()),
            "source_key": key or "default",
            "subscribed": True,  # opt-in to broadcasts by default
        }
    else:
        # Re-opt-in if they /start again (re-subscribed implicitly).
        data["users"][str(chat_id)]["subscribed"] = True
    data["starts_total"] = int(data.get("starts_total", 0)) + 1
    _save_users(data)
    return is_new


def _set_subscribed(chat_id: int, value: bool) -> None:
    data = _load_users()
    u = data.get("users", {}).get(str(chat_id))
    if not u:
        return
    u["subscribed"] = bool(value)
    _save_users(data)


def stats() -> dict:
    """Snapshot for dashboards: total users, breakdown by source key."""
    data = _load_users()
    by_key: dict[str, int] = {}
    subbed = 0
    for u in data.get("users", {}).values():
        k = u.get("source_key") or "default"
        by_key[k] = by_key.get(k, 0) + 1
        if u.get("subscribed", True):
            subbed += 1
    return {
        "users_total": len(data.get("users", {}) or {}),
        "subscribed_total": subbed,
        "broadcasts_sent": int(data.get("broadcasts_sent", 0) or 0),
        "last_broadcast_ts": data.get("last_broadcast_ts"),
        "starts_total": int(data.get("starts_total", 0) or 0),
        "by_source_key": by_key,
    }


# --------------- lead magnet content ---------------

def _load_magnet() -> dict:
    if not LEAD_PATH.exists():
        return {}
    try:
        with open(LEAD_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as e:
        logger.warning(f"telegram_bot: lead-magnet load failed ({e})")
        return {}


def _messages_for(key: str) -> list[dict]:
    data = _load_magnet()
    msgs = data.get(key)
    if not msgs:
        msgs = data.get("default") or []
    return list(msgs) if isinstance(msgs, list) else []


# --------------- Telegram API ---------------

def _api_call(method: str, params: dict | None = None, timeout: int = 30) -> dict | None:
    token = (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    if not token:
        return None
    url = _API.format(token=token, method=method)

    # Soft pre-throttle: Telegram tolerates ~30 outbound msgs/sec channel-wide
    # and ~1 msg/sec per chat. We acquire a global token here; per-chat rate
    # is enforced where chat_id is available (broadcast helper below).
    try:
        from core.rate_limit import limiter
        limiter.acquire("telegram_global", rate=25, per_seconds=1.0, max_wait_s=10.0)
        chat_id = (params or {}).get("chat_id")
        if chat_id is not None:
            limiter.acquire(
                f"telegram_chat:{chat_id}", rate=1, per_seconds=1.2,
                max_wait_s=8.0,
            )
    except Exception:
        pass

    # Up to 3 attempts with respect for Telegram's `retry_after` on 429.
    last_data: dict | None = None
    for attempt in range(3):
        try:
            r = requests.post(url, json=params or {}, timeout=timeout)
        except requests.exceptions.ConnectionError:
            return None
        except Exception as e:
            logger.debug(f"telegram_bot: {method} failed ({e})")
            return None
        if r.status_code == 429:
            try:
                retry_after = int((r.json() or {}).get("parameters", {})
                                  .get("retry_after", 1))
            except Exception:
                retry_after = 2
            retry_after = min(60, max(1, retry_after))
            logger.warning(
                f"telegram_bot: 429 on {method} — sleeping {retry_after}s "
                f"(attempt {attempt + 1}/3)"
            )
            time.sleep(retry_after)
            continue
        if r.status_code == 409:
            # Another bot instance is polling the same token. Back off hard
            # (60s) instead of hammering the API every 5s, and log only once
            # per minute to stop drowning the pipeline log in 409 noise.
            now = time.time()
            last = getattr(_api_call, "_last_409_log", 0.0)
            if now - last > 60.0:
                logger.warning(
                    f"telegram_bot: 409 Conflict on {method} — another bot "
                    f"instance is active. Sleeping 60s (silenced for 60s)"
                )
                _api_call._last_409_log = now
            time.sleep(60)
            return None
        if r.status_code != 200:
            logger.debug(f"telegram_bot: HTTP {r.status_code} on {method}: {r.text[:160]}")
            return None
        try:
            data = r.json()
        except Exception:
            return None
        last_data = data
        if not data.get("ok"):
            logger.debug(f"telegram_bot: API error on {method}: {data}")
            return None
        return data.get("result")
    logger.warning(f"telegram_bot: gave up on {method} after 3x429")
    return None


def _send_message(
    chat_id: int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: dict | None = None,
    disable_web_page_preview: bool = False,
) -> bool:
    """Send a message, optionally with an inline keyboard.

    ``reply_markup`` is the raw Telegram object (e.g.
    ``{"inline_keyboard": [[{"text": "Ok", "callback_data": "x"}]]}``).
    Helpers in :mod:`core.telegram_admin` build these markups.
    """
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": disable_web_page_preview,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = _api_call("sendMessage", payload, timeout=15)
    return res is not None


def _edit_message_text(
    chat_id: int,
    message_id: int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: dict | None = None,
) -> bool:
    """Edit an existing message in place (used after a callback to refresh
    the keyboard / status text). Silent on failure."""
    payload: dict = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    res = _api_call("editMessageText", payload, timeout=10)
    return res is not None


def _answer_callback_query(
    callback_id: str, text: str = "", show_alert: bool = False
) -> bool:
    """Acknowledge a callback_query so the Telegram spinner stops. The
    optional ``text`` shows as a toast (or modal alert if
    ``show_alert=True``). Always call this — Telegram retries the update
    if you don't, up to ~15s of spinner on the user side."""
    payload = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text[:200]
        payload["show_alert"] = bool(show_alert)
    return _api_call("answerCallbackQuery", payload, timeout=8) is not None


def _handle_start(chat_id: int, username: str | None, arg: str) -> None:
    key = (arg or "").strip().lower() or "default"
    is_new = _record_start(chat_id, username, key)
    msgs = _messages_for(key)
    if not msgs:
        return
    for m in msgs:
        text = (m.get("text") or "").strip()
        if not text:
            continue
        _send_message(chat_id, text, parse_mode=m.get("parse_mode", "HTML"))
    logger.info(
        f"telegram_bot: handled /start key={key!r} chat={chat_id} "
        f"username={username!r} new={is_new}"
    )


# --------------- command handlers ---------------

def _handle_channel_join(chat_id: int, username: str | None) -> None:
    """A user joined our Telegram channel — try to DM them a welcome.

    Telegram restriction: bots CAN'T initiate DMs to users who haven't
    started a chat with the bot first. So this only works when the user
    previously hit /start (i.e. is in our `users.yaml`). For users who
    join the channel without ever talking to the bot, the DM silently
    fails — that's expected. For analytics, we still record the join.
    """
    data = _load_users()
    joins = data.setdefault("channel_joins", [])
    joins.append({
        "chat_id": chat_id,
        "username": username or "",
        "ts": int(time.time()),
    })
    # Cap log size — only keep the most recent 500 joins.
    if len(joins) > 500:
        data["channel_joins"] = joins[-500:]
    _save_users(data)
    logger.info(f"telegram_bot: channel join chat={chat_id} username={username!r}")

    # Try the welcome DM. Will fail gracefully if user hasn't /start'ed.
    msgs = _messages_for("welcome") or _messages_for("default")
    sent_any = False
    for m in msgs:
        text = (m.get("text") or "").strip()
        if not text:
            continue
        if _send_message(chat_id, text, parse_mode=m.get("parse_mode", "HTML")):
            sent_any = True
        else:
            break  # first failure — stop wasting attempts
    if sent_any:
        logger.info(f"telegram_bot: welcome DM delivered to {chat_id}")
    else:
        logger.debug(
            f"telegram_bot: welcome DM to {chat_id} skipped "
            "(user never /start'ed bot — Telegram restriction)"
        )


def _help_text() -> str:
    return (
        "<b>Команды бота:</b>\n\n"
        "/promts — получить промпт-пак\n"
        "/latest — последний YouTube Short\n"
        "/channel — наш Telegram-канал\n"
        "/stop — отписаться от уведомлений о новых видео\n"
        "/help — показать это меню"
    )


def _latest_youtube_url() -> str | None:
    """Pull the most recently published video from the DB."""
    try:
        from core.db import db
        from core.models import Video, VideoStatus
        with db.get_session() as session:
            v = (
                session.query(Video)
                .filter(Video.status == VideoStatus.PUBLISHED)
                .filter(Video.external_id.isnot(None))
                .order_by(Video.published_at.desc())
                .first()
            )
            if v and v.external_id:
                return f"https://youtube.com/shorts/{v.external_id}"
    except Exception as e:
        logger.debug(f"telegram_bot: latest fetch failed ({e})")
    return None


def _handle_command(chat_id: int, username: str | None, cmd: str, arg: str) -> None:
    """Dispatch /command messages to handlers. /start handled separately."""
    cmd = cmd.lower().lstrip("/")
    # Owner-only admin commands take priority — they short-circuit before
    # any user-facing command. Non-owner attempts at admin commands fall
    # through to the regular handler (which then says "unknown → /help").
    try:
        from core.telegram_admin import try_handle_admin
        if try_handle_admin(chat_id, cmd, arg):
            return
    except Exception as e:
        logger.debug(f"telegram_bot: admin dispatch skipped ({e})")
    if cmd in ("help",):
        _send_message(chat_id, _help_text())
        return
    if cmd in ("promts", "prompts"):
        for m in _messages_for("prompts"):
            text = (m.get("text") or "").strip()
            if text:
                _send_message(chat_id, text, parse_mode=m.get("parse_mode", "HTML"))
        return
    if cmd in ("channel",):
        url = (getattr(settings, "TELEGRAM_CHANNEL_URL", "") or "").strip() \
              or "https://t.me/aidevshorts"
        _send_message(chat_id, f"📢 Канал: {url}")
        return
    if cmd in ("latest", "video"):
        url = _latest_youtube_url()
        if url:
            _send_message(chat_id, f"🎬 Последний Short:\n{url}")
        else:
            _send_message(chat_id, "Пока нет опубликованных Shorts. Скоро будут!")
        return
    if cmd in ("stop", "unsubscribe"):
        _set_subscribed(chat_id, False)
        _send_message(
            chat_id,
            "🔕 Отписан от уведомлений о новых видео. "
            "Чтобы вернуться — нажми /start"
        )
        logger.info(f"telegram_bot: {chat_id} unsubscribed")
        return
    # Unknown command — fall back to help.
    _send_message(chat_id, _help_text())


def _is_owner(chat_id: int | None) -> bool:
    """Best-effort owner check (avoids hard import cycle on bot startup)."""
    raw = (getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "") or "").strip()
    if not (raw and chat_id):
        return False
    try:
        return int(raw) == int(chat_id)
    except Exception:
        return False


def setup_commands_menu() -> bool:
    """Configure the bot's command menu via Telegram setMyCommands.

    Idempotent: safe to call on every startup. The menu shows up as a
    "/" pop-up in any chat with the bot. Returns True on success.
    """
    cmds = [
        {"command": "promts", "description": "Получить промпт-пак"},
        {"command": "latest", "description": "Последний YouTube Short"},
        {"command": "channel", "description": "Наш Telegram-канал"},
        {"command": "stop", "description": "Отписаться от уведомлений"},
        {"command": "help", "description": "Список команд"},
    ]
    res = _api_call("setMyCommands", {"commands": cmds}, timeout=10)
    if res is True or res is not None:
        logger.info("telegram_bot: command menu registered")
        return True
    return False


# --------------- broadcast (push notifications) ---------------

def broadcast_new_video(youtube_id: str, title: str) -> dict:
    """DM all opt-in users with a link to the freshly published Short.

    This drives the first 10-50 views in the first hour — by far the most
    important algorithmic signal for YouTube Shorts. Bot DMs are ~95%
    open-rate vs ~10% for channel posts.

    Throttles to ~25 messages/sec (Telegram's documented limit is 30).
    Errors per-user (e.g. user blocked the bot) are logged at DEBUG and
    the user gets auto-unsubscribed so we don't keep retrying them.

    Returns: {"sent": N, "failed": M, "skipped": K}.
    """
    if not (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip():
        return {"sent": 0, "failed": 0, "skipped": 0, "error": "no_token"}
    if not bool(getattr(settings, "TELEGRAM_BROADCAST_ENABLED", True)):
        return {"sent": 0, "failed": 0, "skipped": 0, "error": "disabled"}

    url = f"https://youtube.com/shorts/{youtube_id}"
    text = (
        f"🆕 <b>Новый Short!</b>\n\n"
        f"{title}\n\n"
        f"▶️ {url}\n\n"
        f"<i>Если уведомления не нужны — /stop</i>"
    )

    data = _load_users()
    users = data.get("users", {}) or {}
    sent = failed = skipped = 0

    for chat_id_str, u in list(users.items()):
        if not u.get("subscribed", True):
            skipped += 1
            continue
        try:
            chat_id = int(chat_id_str)
        except (TypeError, ValueError):
            skipped += 1
            continue
        ok = _send_message(chat_id, text, parse_mode="HTML")
        if ok:
            sent += 1
        else:
            failed += 1
            # Common failure: user blocked the bot. Auto-unsubscribe so
            # we don't keep hammering on next broadcast.
            u["subscribed"] = False
        time.sleep(0.04)  # ~25 msg/sec, comfortably under Telegram's 30

    data["broadcasts_sent"] = int(data.get("broadcasts_sent", 0) or 0) + 1
    data["last_broadcast_ts"] = int(time.time())
    _save_users(data)
    logger.info(
        f"telegram_bot: broadcast '{title[:50]}' "
        f"-> sent={sent} failed={failed} skipped={skipped}"
    )
    return {"sent": sent, "failed": failed, "skipped": skipped}


# --------------- long-poll loop ---------------

def _poll_loop():
    """Long-poll Telegram for `/start` updates and reply with the lead magnet."""
    last_offset = 0
    backoff = 2
    while True:
        if not (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip():
            time.sleep(60)
            continue
        res = _api_call("getUpdates", {
            "timeout": POLL_TIMEOUT,
            "offset": last_offset,
            # `chat_member` lets us see when users join/leave the channel
            # (requires bot to be admin AND `allowed_updates` to include it).
            # `callback_query` is needed for inline-button clicks from the
            # admin panel keyboards (queue/pause/stats actions).
            "allowed_updates": ["message", "chat_member", "callback_query"],
        }, timeout=POLL_TIMEOUT + 10)
        if res is None:
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
            continue
        backoff = 2
        for upd in res:
            try:
                last_offset = max(last_offset, int(upd.get("update_id", 0)) + 1)

                # 1) chat_member: someone joined/left our channel.
                cm = upd.get("chat_member")
                if cm:
                    new = (cm.get("new_chat_member") or {})
                    old = (cm.get("old_chat_member") or {})
                    new_status = new.get("status")
                    old_status = old.get("status")
                    # Treat transition into 'member' as a join.
                    if new_status == "member" and old_status in ("left", "kicked", None):
                        user = new.get("user") or {}
                        uid = user.get("id")
                        if uid:
                            _handle_channel_join(int(uid), user.get("username"))
                    continue

                # 2) callback_query: inline-button click from admin
                # keyboards. Always answer first (clears the spinner),
                # then dispatch to the admin handler. Owner-gated inside.
                cq = upd.get("callback_query")
                if cq:
                    cq_id = cq.get("id")
                    data = (cq.get("data") or "").strip()
                    cq_msg = cq.get("message") or {}
                    cq_chat = cq_msg.get("chat") or {}
                    cq_chat_id = int(cq_chat.get("id") or 0)
                    cq_msg_id = int(cq_msg.get("message_id") or 0)
                    try:
                        from core.telegram_admin import try_handle_callback
                        toast = try_handle_callback(
                            cq_chat_id, cq_msg_id, data,
                        )
                    except Exception as e:
                        logger.warning(f"telegram_bot: cb dispatch failed ({e})")
                        toast = None
                    if cq_id:
                        _answer_callback_query(cq_id, toast or "")
                    continue

                # 3) message-based commands.
                msg = upd.get("message") or {}
                text = (msg.get("text") or "").strip()
                if not text.startswith("/"):
                    continue
                # Strip bot mention suffix (`/start@MyBot` -> `/start`).
                parts = text.split(maxsplit=1)
                cmd = parts[0].split("@")[0]
                arg = parts[1].strip() if len(parts) > 1 else ""
                chat = msg.get("chat") or {}
                chat_id = int(chat.get("id"))
                username = chat.get("username")
                if cmd == "/start":
                    _handle_start(chat_id, username, arg)
                else:
                    _handle_command(chat_id, username, cmd, arg)
            except Exception as e:
                logger.debug(f"telegram_bot: update handle failed ({e})")


def start_background() -> bool:
    """Spin the polling loop in a daemon thread. Idempotent.

    Returns True if started in this call, False if already running or
    bot not configured.
    """
    global _started
    with _started_lock:
        if _started:
            return False
        if not (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip():
            return False
        if not bool(getattr(settings, "TELEGRAM_BOT_DM_ENABLED", True)):
            return False
        # Register command menu (idempotent — Telegram caches it server-side).
        try:
            setup_commands_menu()
        except Exception as e:
            logger.debug(f"telegram_bot: setMyCommands failed ({e})")
        t = threading.Thread(target=_poll_loop, daemon=True, name="telegram-bot")
        t.start()
        _started = True
        logger.info("telegram_bot: long-poll thread started (DM auto-engagement)")
        return True


# --------------- deep-link helpers ---------------

def deep_link(key: str = "prompts") -> str:
    """Return https://t.me/<botname>?start=<key>, or empty string when the
    bot username isn't configured. Used by metadata_generator to swap the
    plain channel link for a richer deep link that triggers /start."""
    uname = (getattr(settings, "TELEGRAM_BOT_USERNAME", "") or "").lstrip("@").strip()
    if not uname:
        return ""
    return f"https://t.me/{uname}?start={key}"
