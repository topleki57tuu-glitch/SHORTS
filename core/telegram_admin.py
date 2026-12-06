"""
Telegram bot admin commands — owner-only control panel.

Lets you run the channel from your phone. The owner is whoever's chat_id
matches `settings.TELEGRAM_OWNER_CHAT_ID`. Non-owner users hitting these
commands get the regular `/help` response instead — they can't even see
the admin command list.

Commands:
  /queue [N]            — list next N fresh queued topics (default 5)
  /pause [hours]        — pause pipeline for N hours (default 4)
  /resume               — clear an active pause
  /topic <text>         — append a topic to topics_queue.yaml
  /republish <video_id> — force repackage + re-upload the dud
  /feature <name> <on|off> — runtime override of a settings flag
  /features             — list active overrides
  /stats                — quick channel stats (last 7 days)
  /music_update          — import new tracks from assets/music_incoming
  /admin_help           — list owner commands
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core import admin_state
from core.logger import logger


def is_owner(chat_id: int) -> bool:
    """True if `chat_id` matches the configured owner. False if not configured
    (defensive — when no owner is set, NO ONE has admin powers)."""
    raw = getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "")
    if not raw:
        return False
    try:
        return int(str(raw).strip()) == int(chat_id)
    except Exception:
        return False


# --------------- helpers ---------------

def _send(
    chat_id: int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: dict | None = None,
) -> None:
    """Thin wrapper around the bot's sender so admin replies share the
    same throttle/error path as the rest of the bot."""
    try:
        from core.telegram_bot import _send_message
        _send_message(chat_id, text, parse_mode=parse_mode,
                      reply_markup=reply_markup)
    except Exception as e:
        logger.warning(f"telegram_admin: send failed ({e})")


def _edit(
    chat_id: int,
    message_id: int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: dict | None = None,
) -> None:
    """Edit an existing inline-keyboard message in place. Silent on
    failure so a stale message_id doesn't crash the dispatcher."""
    try:
        from core.telegram_bot import _edit_message_text
        _edit_message_text(chat_id, message_id, text,
                           parse_mode=parse_mode, reply_markup=reply_markup)
    except Exception as e:
        logger.debug(f"telegram_admin: edit failed ({e})")


# --------------- inline keyboard builders ---------------
#
# Telegram caps callback_data at 64 bytes. We use a colon-prefixed
# action scheme: ``ns:action[:arg1[:arg2]]``. Namespaces:
#   adm  — admin help / nav
#   pa   — pause/resume
#   q    — queue actions
#   st   — stats refresh
#   dg   — digest
#   feat — feature toggles
#   an   — anomaly actions

def _kb_admin_help() -> dict:
    """Main admin nav keyboard. Two rows of common actions."""
    return {"inline_keyboard": [
        [
            {"text": "📋 Очередь", "callback_data": "q:list:5"},
            {"text": "📊 Stats", "callback_data": "st:7"},
        ],
        [
            {"text": "📰 Дайджест", "callback_data": "dg:now"},
            {"text": "🎛 Features", "callback_data": "feat:list"},
        ],
        [
            {"text": "⏸ Пауза 4ч", "callback_data": "pa:set:4"},
            {"text": "▶️ Resume", "callback_data": "pa:resume"},
        ],
    ]}


def _kb_stats(period_days: int = 7) -> dict:
    """Stats period switcher."""
    def _cell(d: int, label: str) -> dict:
        marker = "•" if d == period_days else ""
        return {"text": f"{marker}{label}".strip(), "callback_data": f"st:{d}"}
    return {"inline_keyboard": [
        [_cell(1, "1д"), _cell(7, "7д"), _cell(30, "30д")],
        [{"text": "🔄 Обновить", "callback_data": f"st:{period_days}"},
         {"text": "↩️ Меню", "callback_data": "adm:help"}],
    ]}


def _kb_pause_active(remaining_h: float) -> dict:
    """Keyboard shown when pipeline is paused."""
    return {"inline_keyboard": [
        [
            {"text": "+1ч", "callback_data": "pa:add:1"},
            {"text": "+4ч", "callback_data": "pa:add:4"},
            {"text": "+12ч", "callback_data": "pa:add:12"},
        ],
        [
            {"text": "▶️ Снять паузу", "callback_data": "pa:resume"},
            {"text": "📊 Stats", "callback_data": "st:7"},
        ],
    ]}


def _kb_anomaly() -> dict:
    """Action buttons attached to anomaly alerts."""
    return {"inline_keyboard": [
        [
            {"text": "⏸ Пауза 4ч", "callback_data": "pa:set:4"},
            {"text": "📊 Stats", "callback_data": "st:1"},
        ],
        [
            {"text": "📰 Полный дайджест", "callback_data": "dg:now"},
            {"text": "🎛 Features", "callback_data": "feat:list"},
        ],
    ]}


def _kb_digest_footer() -> dict:
    """Compact footer keyboard for the daily digest message."""
    return {"inline_keyboard": [
        [
            {"text": "📋 Очередь", "callback_data": "q:list:5"},
            {"text": "📊 7д", "callback_data": "st:7"},
            {"text": "🎛 Features", "callback_data": "feat:list"},
        ],
    ]}


def _admin_help() -> str:
    return (
        "<b>👑 Admin commands</b>\n\n"
        "/queue [N] — следующие N тем (по умолчанию 5)\n"
        "/pause [hours] — пауза пайплайна (часы, default 4)\n"
        "/resume — снять паузу\n"
        "/topic &lt;text&gt; — добавить тему в очередь\n"
        "/republish &lt;video_id&gt; — переупаковать дуд\n"
        "/feature &lt;name&gt; &lt;on|off&gt; — runtime override\n"
        "/features — список активных override-ов\n"
        "/stats — сводка по каналу за 7 дней\n"
        "/digest — собрать и прислать дневной ops-дайджест\n"
        "/music_update — обновить фоновую музыку из assets/music_incoming\n"
        "/admin_help — это меню"
    )


# --------------- /queue ---------------

def cmd_queue(chat_id: int, arg: str) -> None:
    try:
        from core.topic_queue import topic_queue
        from core.db import db
        from core.models import Video
        try:
            n = int(arg.strip()) if arg.strip() else 5
        except Exception:
            n = 5
        n = max(1, min(20, n))
        topics = topic_queue._load()
        with db.get_session() as s:
            used = {v.topic for v in s.query(Video.topic).all() if v.topic}
        fresh = [t for t in topics if t.get("topic") and t["topic"] not in used]
        if not fresh:
            _send(chat_id, "📭 Очередь пуста (или все темы уже использованы).")
            return
        lines = [f"<b>📋 Очередь (next {min(n, len(fresh))} fresh / {len(fresh)} total):</b>"]
        for i, t in enumerate(fresh[:n], 1):
            tag = t.get("format_type") or "?"
            lines.append(f"  {i}. <i>[{tag}]</i> {t['topic'][:90]}")
        _send(chat_id, "\n".join(lines))
    except Exception as e:
        _send(chat_id, f"Ошибка: {e}")


# --------------- /pause /resume ---------------

def cmd_pause(chat_id: int, arg: str) -> None:
    try:
        hours = float(arg.strip()) if arg.strip() else 4.0
    except Exception:
        hours = 4.0
    until = admin_state.pause(hours)
    when = datetime.fromtimestamp(until, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _send(
        chat_id,
        f"⏸ Пайплайн на паузе до <b>{when}</b> ({hours:.1f}ч).",
        reply_markup=_kb_pause_active(hours),
    )


def cmd_resume(chat_id: int, arg: str) -> None:
    admin_state.resume()
    _send(
        chat_id,
        "▶️ Пайплайн возобновлён.",
        reply_markup=_kb_admin_help(),
    )


# --------------- /topic ---------------

def cmd_topic(chat_id: int, arg: str) -> None:
    text = (arg or "").strip()
    if not text:
        _send(chat_id, "Использование: <code>/topic Текст темы</code>")
        return
    try:
        path = Path(settings.PROMPTS_DIR) / "topics_queue.yaml"
        if path.exists():
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        else:
            data = {}
        data.setdefault("topics", [])
        # Insert at TOP so the next pipeline tick picks it up.
        data["topics"].insert(0, {
            "topic": text[:200],
            "format_type": "educational",
            "hook_style": "curiosity",
            "content_type": "fact",
            "cta_type": "follow",
            "_added_via": "telegram_admin",
            "_added_at": int(time.time()),
        })
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
        _send(chat_id, f"✅ В очередь добавлена тема:\n<i>{text[:200]}</i>")
    except Exception as e:
        _send(chat_id, f"Не получилось добавить ({e})")


# --------------- /republish ---------------

def cmd_republish(chat_id: int, arg: str) -> None:
    try:
        vid_id = int(arg.strip())
    except Exception:
        _send(chat_id, "Использование: <code>/republish 42</code>")
        return
    try:
        import asyncio
        from core.republish import republish_one
        loop = asyncio.new_event_loop()
        try:
            new_id = loop.run_until_complete(republish_one(vid_id))
        finally:
            loop.close()
        if new_id:
            _send(chat_id, f"✅ Republished #{vid_id} → новый external_id: <code>{new_id}</code>")
        else:
            _send(chat_id, f"⚠️ Republish #{vid_id} не выполнен (см. логи).")
    except Exception as e:
        _send(chat_id, f"Ошибка: {e}")


# --------------- /feature ---------------

_FEATURE_ALIASES = {
    "persona": "PERSONA_ENABLED",
    "research": "RESEARCH_ENABLED",
    "auditor": "SCRIPT_JUDGE_ENABLED",
    "story_arc": "STORY_ARC_PROBABILITY",  # numeric — but admin only flips bool
    "stop_scroll": "STOP_SCROLL_ENABLED",
    "auto_comment": "AUTO_COMMENT_ENABLED",
    "republish": "REPUBLISH_ENABLED",
    "news": "NEWS_JACKING_ENABLED",
    "trending_audio": "TRENDING_AUDIO_ENABLED",
    "counter_narrative": "COUNTER_NARRATIVE_ENABLED",
}


def cmd_feature(chat_id: int, arg: str) -> None:
    parts = (arg or "").strip().split()
    if len(parts) < 2:
        aliases = ", ".join(sorted(_FEATURE_ALIASES))
        _send(
            chat_id,
            f"Использование: <code>/feature &lt;name&gt; &lt;on|off|reset&gt;</code>\n"
            f"Алиасы: {aliases}",
        )
        return
    name_raw, val_raw = parts[0], parts[1].lower()
    name = _FEATURE_ALIASES.get(name_raw.lower(), name_raw)
    if val_raw in ("reset", "default", "auto"):
        cleared = admin_state.clear_feature(name)
        msg = f"♻️ Override <b>{name}</b> снят" if cleared else f"ℹ️ Override <b>{name}</b> и так не был установлен"
        _send(chat_id, msg)
        return
    on = val_raw in ("on", "true", "1", "yes", "y", "включить")
    off = val_raw in ("off", "false", "0", "no", "n", "выключить")
    if not (on or off):
        _send(chat_id, "Значение должно быть on/off/reset")
        return
    admin_state.set_feature(name, on)
    state_emoji = "✅" if on else "🚫"
    _send(chat_id, f"{state_emoji} <b>{name}</b> = {on} (runtime override)")


def cmd_features(chat_id: int, arg: str) -> None:
    flags = admin_state.list_features()
    if not flags:
        _send(chat_id, "Нет активных runtime override-ов.")
        return
    lines = ["<b>🎛 Active overrides:</b>"]
    for k, v in flags.items():
        emoji = "✅" if v else "🚫"
        lines.append(f"  {emoji} <code>{k}</code> = {v}")
    _send(chat_id, "\n".join(lines))


# --------------- /stats ---------------

def cmd_stats(chat_id: int, arg: str) -> None:
    try:
        from core.db import db
        from core.models import Video, VideoStatus
        import datetime as _dt
        cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=7)
        with db.get_session() as s:
            total = s.query(Video).filter(Video.created_at >= cutoff).count()
            published = (
                s.query(Video)
                .filter(Video.created_at >= cutoff)
                .filter(Video.status == VideoStatus.PUBLISHED)
                .count()
            )
            failed = (
                s.query(Video)
                .filter(Video.created_at >= cutoff)
                .filter(Video.status == VideoStatus.FAILED)
                .count()
            )
            views_rows = (
                s.query(Video.views, Video.avg_view_pct)
                .filter(Video.published_at >= cutoff)
                .filter(Video.views.isnot(None))
                .all()
            )
        if views_rows:
            views_total = sum(int(r[0] or 0) for r in views_rows)
            ret_vals = [float(r[1] or 0) for r in views_rows if r[1]]
            ret_mean = (sum(ret_vals) / len(ret_vals)) if ret_vals else 0.0
        else:
            views_total = 0
            ret_mean = 0.0
        paused = "⏸ paused" if admin_state.is_paused() else "▶️ running"
        lines = [
            "<b>📊 Stats (last 7 days)</b>",
            f"  Status: {paused}",
            f"  Created: {total}  Published: {published}  Failed: {failed}",
            f"  Total views: {views_total}",
            f"  Avg retention: {ret_mean:.1f}%",
        ]
        _send(chat_id, "\n".join(lines), reply_markup=_kb_stats(7))
    except Exception as e:
        _send(chat_id, f"Ошибка: {e}")


def _stats_text(period_days: int) -> str:
    """Build the stats summary string for an arbitrary period.

    Used both by ``/stats`` (with default 7) and by the inline-keyboard
    period switcher (``st:1`` / ``st:7`` / ``st:30``). Pure text — the
    keyboard is attached by the caller.
    """
    from core.db import db
    from core.models import Video, VideoStatus
    import datetime as _dt
    period_days = max(1, min(90, int(period_days)))
    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=period_days)
    with db.get_session() as s:
        total = s.query(Video).filter(Video.created_at >= cutoff).count()
        published = (
            s.query(Video)
            .filter(Video.created_at >= cutoff)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .count()
        )
        failed = (
            s.query(Video)
            .filter(Video.created_at >= cutoff)
            .filter(Video.status == VideoStatus.FAILED)
            .count()
        )
        views_rows = (
            s.query(Video.views, Video.avg_view_pct)
            .filter(Video.published_at >= cutoff)
            .filter(Video.views.isnot(None))
            .all()
        )
    if views_rows:
        views_total = sum(int(r[0] or 0) for r in views_rows)
        ret_vals = [float(r[1] or 0) for r in views_rows if r[1]]
        ret_mean = (sum(ret_vals) / len(ret_vals)) if ret_vals else 0.0
    else:
        views_total = 0
        ret_mean = 0.0
    paused = "⏸ paused" if admin_state.is_paused() else "▶️ running"
    label = {1: "24ч", 7: "7д", 30: "30д"}.get(period_days, f"{period_days}д")
    return (
        f"<b>📊 Stats (last {label})</b>\n"
        f"  Status: {paused}\n"
        f"  Created: {total}  Published: {published}  Failed: {failed}\n"
        f"  Total views: {views_total}\n"
        f"  Avg retention: {ret_mean:.1f}%"
    )


# --------------- /digest ---------------

def cmd_digest(chat_id: int, arg: str) -> None:
    """Build today's ops digest and DM it (force-rebuild).

    The digest is normally sent by the daily scheduler at ~09:00 local.
    This command forces an on-demand build for the operator.
    """
    try:
        from core import ops_dashboard
        sent = ops_dashboard.send_to_owner(force=True)
        if not sent:
            _send(chat_id, "📰 Дайджест собран, но отправка отключена / нет владельца.")
    except Exception as e:
        _send(chat_id, f"Ошибка дайджеста: {e}")


# --------------- /music_update ---------------

def cmd_music_update(chat_id: int, arg: str) -> None:
    try:
        dry = (arg or "").strip().lower() in ("dry", "dry-run", "--dry-run", "preview")
        from core.music_update import INCOMING, update_music
        _send(
            chat_id,
            "🎵 Обновляю музыку"
            + (" (preview)" if dry else "")
            + f"...\nПапка для новых треков: <code>{INCOMING}</code>",
        )
        result = update_music(apply=not dry)
        text = result.summary_text()
        # Telegram HTML mode: escape angle brackets from paths / tool text.
        text = (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        _send(chat_id, f"<pre>{text[:3500]}</pre>")
    except Exception as e:
        _send(chat_id, f"Ошибка music_update: {e}")


# --------------- dispatch ---------------

_HANDLERS = {
    "queue": cmd_queue,
    "pause": cmd_pause,
    "resume": cmd_resume,
    "topic": cmd_topic,
    "republish": cmd_republish,
    "feature": cmd_feature,
    "features": cmd_features,
    "stats": cmd_stats,
    "digest": cmd_digest,
    "music_update": cmd_music_update,
    "admin_help": lambda chat_id, arg: _send(
        chat_id, _admin_help(), reply_markup=_kb_admin_help(),
    ),
}


def try_handle_admin(chat_id: int, cmd: str, arg: str) -> bool:
    """Return True if the command was an admin command + the caller is the
    owner. Caller (telegram_bot._handle_command) should short-circuit on True.
    """
    cmd = cmd.lower().lstrip("/")
    if cmd not in _HANDLERS:
        return False
    if not is_owner(chat_id):
        # Defensive: pretend we don't know this command for non-owners.
        return False
    try:
        _HANDLERS[cmd](chat_id, arg or "")
    except Exception as e:
        logger.warning(f"telegram_admin: handler '{cmd}' crashed ({e})")
        _send(chat_id, f"⚠️ Команда упала: {e}")
    return True


# --------------- callback_query dispatch ---------------

def _cb_pause(chat_id: int, msg_id: int, action: str, arg: str) -> str:
    """Handle pa:* callbacks. Returns toast text shown to the user."""
    if action == "set":
        try:
            hours = float(arg) if arg else 4.0
        except Exception:
            hours = 4.0
        until = admin_state.pause(hours)
        when = datetime.fromtimestamp(until, tz=timezone.utc).strftime("%H:%M UTC")
        _edit(
            chat_id, msg_id,
            f"⏸ Пайплайн на паузе до <b>{when}</b> ({hours:.1f}ч).",
            reply_markup=_kb_pause_active(hours),
        )
        return f"Пауза {hours:.0f}ч"
    if action == "add":
        try:
            extra = float(arg) if arg else 1.0
        except Exception:
            extra = 1.0
        # Read current remaining (until - now), add extra, re-pause for the sum.
        until_ts = admin_state.paused_until() or 0
        remaining_s = max(0, int(until_ts - time.time()))
        new_h = (remaining_s / 3600.0) + extra
        until = admin_state.pause(new_h)
        when = datetime.fromtimestamp(until, tz=timezone.utc).strftime("%H:%M UTC")
        _edit(
            chat_id, msg_id,
            f"⏸ Пауза продлена до <b>{when}</b> ({new_h:.1f}ч).",
            reply_markup=_kb_pause_active(new_h),
        )
        return f"+{extra:.0f}ч"
    if action == "resume":
        admin_state.resume()
        _edit(
            chat_id, msg_id,
            "▶️ Пайплайн возобновлён.",
            reply_markup=_kb_admin_help(),
        )
        return "Resumed"
    return "?"


def _cb_stats(chat_id: int, msg_id: int, period_arg: str) -> str:
    try:
        period = int(period_arg) if period_arg else 7
    except Exception:
        period = 7
    try:
        text = _stats_text(period)
    except Exception as e:
        text = f"Ошибка stats: {e}"
    _edit(chat_id, msg_id, text, reply_markup=_kb_stats(period))
    return f"{period}д"


def _cb_queue(chat_id: int, msg_id: int, action: str, arg: str) -> str:
    if action == "list":
        try:
            n = int(arg) if arg else 5
        except Exception:
            n = 5
        # Reuse cmd_queue's logic by sending a fresh message — keeps the
        # original digest/help message intact above.
        cmd_queue(chat_id, str(n))
        return "Queue"
    return "?"


def _cb_digest(chat_id: int, msg_id: int, action: str) -> str:
    if action == "now":
        try:
            from core import ops_dashboard
            ops_dashboard.send_to_owner(force=True)
            return "Дайджест отправлен"
        except Exception as e:
            _send(chat_id, f"Ошибка дайджеста: {e}")
            return "Ошибка"
    return "?"


def _cb_features(chat_id: int, msg_id: int) -> str:
    cmd_features(chat_id, "")
    return "Features"


def _cb_admin(chat_id: int, msg_id: int, action: str) -> str:
    if action == "help":
        _edit(chat_id, msg_id, _admin_help(), reply_markup=_kb_admin_help())
        return "Меню"
    return "?"


def try_handle_callback(chat_id: int, msg_id: int, data: str) -> str:
    """Dispatch ``callback_data`` from inline keyboards. Returns a short
    toast string for the user (shown by Telegram for ~1s on top of chat).

    Owner-gated: non-owner callbacks are silently ignored with a toast.
    """
    if not data:
        return ""
    if not is_owner(chat_id):
        return "⛔️ Только для владельца"
    try:
        parts = data.split(":")
        ns = parts[0]
        action = parts[1] if len(parts) > 1 else ""
        arg = parts[2] if len(parts) > 2 else ""
        if ns == "pa":
            return _cb_pause(chat_id, msg_id, action, arg)
        if ns == "st":
            # st:<period_days> — period is in `action` slot.
            return _cb_stats(chat_id, msg_id, action)
        if ns == "q":
            return _cb_queue(chat_id, msg_id, action, arg)
        if ns == "dg":
            return _cb_digest(chat_id, msg_id, action)
        if ns == "feat":
            if action == "list":
                return _cb_features(chat_id, msg_id)
        if ns == "adm":
            return _cb_admin(chat_id, msg_id, action)
    except Exception as e:
        logger.warning(f"telegram_admin: callback '{data}' crashed ({e})")
        return "Ошибка"
    return ""
