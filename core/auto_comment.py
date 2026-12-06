"""
Auto-pinned first comment.

After publishing, generate a short engagement-CTA comment via the LLM and post
it as the channel owner. YouTube Data API does NOT expose comment-pinning, but
creator comments are visually highlighted and given a "Creator" badge anyway.
We log a hint so the user can pin it manually with one click in Studio.

Thread seeder: after the top-level CTA is up we schedule a SELF-REPLY a few
minutes later. The thread shows up with "1 reply" → social-proof that nudges
viewers to chime in. Replies are also cheap signal to the YT algorithm.
"""

from __future__ import annotations
import asyncio
import re

from core.llm_service import llm_service
from core.logger import logger


SYSTEM_PROMPT = (
    "Ты ведёшь канал про ИИ и программирование. Напиши ОДИН короткий комментарий "
    "от лица автора под собственным шортом, чтобы спровоцировать максимум ОТВЕТОВ.\n"
    "ОБЯЗАТЕЛЬНО: комментарий ДОЛЖЕН заканчиваться вопросом — без вопроса не вернуть. "
    "Вопросы ловят алгоритм YouTube гораздо лучше утверждений.\n"
    "Используй ОДИН из приёмов (выбери лучший под тему):\n"
    "  • Полярный вопрос: «Большинство девов делают X. Вы согласны или есть лучше?»\n"
    "  • Открытый вопрос: «А вы как решаете X? Напишите свой подход 👇»\n"
    "  • Самоидентификация: «Кто из вас попадал в эту ловушку?»\n"
    "  • Прямой вызов: «Назовите ОДНУ вещь, которая бесит вас в X — соберём топ?»\n"
    "  • Признание + просьба: «Сам долго не понимал X. А вы как разобрались?»\n"
    "Жёсткие правила:\n"
    "  - 1-2 предложения, до 180 символов\n"
    "  - На русском, БЕЗ эмодзи в начале (можно 1 в конце)\n"
    "  - НЕ повторяй заголовок видео\n"
    "  - Без хештегов, без ссылок, без слова 'подпишись'\n"
    "  - Должно звучать как живой человек, не маркетинг\n"
    "  - Завершить ВОПРОСИТЕЛЬНЫМ ЗНАКОМ (?). Если иначе — переписать.\n"
    "Возвращай ТОЛЬКО текст комментария, без кавычек и подписей."
)


def _fallback(topic: str) -> str:
    return f"А вы как решаете {topic.lower()}? Поделитесь в комментариях 👇"


async def make_comment(topic: str, script: str) -> str:
    """Generate the CTA comment text."""
    prompt = (
        f"Тема ролика: {topic}\n\n"
        f"Содержание (для контекста):\n{(script or '')[:600]}\n\n"
        "Сгенерируй комментарий по правилам."
    )
    try:
        text = await llm_service.generate(prompt, SYSTEM_PROMPT)
    except Exception as e:
        logger.warning(f"auto_comment LLM failed ({e})")
        return _fallback(topic)
    text = (text or "").strip().strip('"').strip("'")
    # Remove markdown wrappers / labels.
    text = re.sub(r"^\s*комментарий[:\-]\s*", "", text, flags=re.I)
    text = text.split("\n", 1)[0].strip()
    if len(text) < 10 or text.startswith("[MOCK"):
        return _fallback(topic)
    # Enforce question-mark ending (engagement is much higher on questions).
    # If the LLM gave us a statement, append a generic engagement nudge so
    # the comment still ends with a "?". Cheaper than a second LLM call.
    if not text.rstrip().endswith(("?", "؟")):
        text = text.rstrip(".!… ") + " — а у вас как?"
    return text[:200]


REPLY_SYSTEM_PROMPT = (
    "Ты пишешь КОРОТКИЙ ответ на свой же закреплённый комментарий под "
    "своим YouTube Shorts, чтобы запустить ветку (зрители охотнее пишут "
    "когда видят живой ответ).\n"
    "Правила:\n"
    "  - 1 предложение, до 120 символов\n"
    "  - На русском, без эмодзи в начале (можно 1 в конце)\n"
    "  - Дай КОНКРЕТНЫЙ собственный ответ на вопрос из верхнего комментария\n"
    "    (как будто ты сам отвечаешь зрителям первым)\n"
    "  - Закончи мини-вопросом «А у вас?» / «Согласны?» / «Кто иначе?» "
    "    чтобы ветка продолжалась\n"
    "  - Никаких ссылок, никаких хештегов, никакого 'подпишись'\n"
    "Верни ТОЛЬКО текст ответа, без кавычек."
)


async def make_reply(parent_text: str, topic: str) -> str:
    """Generate a follow-up reply text seeded by the parent CTA."""
    prompt = (
        f"Тема ролика: {topic}\n"
        f"Мой верхний комментарий (на который ОТВЕЧАЮ я сам):\n"
        f"  «{(parent_text or '')[:300]}»\n\n"
        "Сгенерируй короткий ответ-затравку по правилам."
    )
    try:
        text = await llm_service.generate(prompt, REPLY_SYSTEM_PROMPT)
    except Exception as e:
        logger.warning(f"auto_comment reply LLM failed ({e})")
        text = f"Сам сейчас тестирую разные подходы к {topic.lower()}. А у вас как?"
    text = (text or "").strip().strip('"').strip("'").split("\n", 1)[0].strip()
    if len(text) < 8 or text.startswith("[MOCK"):
        text = f"Сам долго искал ответ, и до сих пор пробую разные. А у вас как?"
    return text[:200]


async def _delayed_reply(parent_id: str, parent_text: str, topic: str,
                         delay_s: int, video_external_id: str) -> None:
    """Sleep `delay_s` then post a self-reply to seed the thread."""
    try:
        await asyncio.sleep(max(0, int(delay_s)))
        text = await make_reply(parent_text, topic)
        from core.youtube_publisher import youtube_publisher
        rid = await asyncio.to_thread(youtube_publisher.post_reply, parent_id, text)
        if rid:
            logger.info(
                f"AUTO-REPLY seeded on {video_external_id} under {parent_id}: \"{text}\""
            )
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(f"auto_comment delayed reply failed: {e}")


async def post_pinned(video_external_id: str, topic: str, script: str,
                       seed_comment: str = "",
                       reply_delay_s: int = 600,
                       schedule_reply: bool = True) -> str | None:
    """Generate + post a CTA comment under the freshly published video.

    If `seed_comment` is provided (provocative opinion from self_qa), post it
    as a SECOND top-level comment to seed discussion. YouTube doesn't expose
    pinning via API, so creator-tag visibility is what we rely on.

    When `schedule_reply` is True (default), a SELF-REPLY is scheduled
    `reply_delay_s` seconds later under the auto-comment to seed the thread.
    The reply task is fire-and-forget — we don't await it.
    """
    if not video_external_id:
        return None
    text = await make_comment(topic, script)
    try:
        from core.youtube_publisher import youtube_publisher
        cid = await asyncio.to_thread(
            youtube_publisher.post_comment, video_external_id, text
        )
        if cid:
            studio_link = (
                f"https://studio.youtube.com/video/{video_external_id}/comments"
            )
            logger.info(
                f"AUTO-COMMENT posted on {video_external_id}: \"{text}\". "
                f"1-click pin: {studio_link}"
            )
        # Seed comment fires only if non-empty and CTA succeeded.
        if cid and seed_comment:
            try:
                await asyncio.to_thread(
                    youtube_publisher.post_comment,
                    video_external_id, seed_comment[:200],
                )
                logger.info(
                    f"SEED-COMMENT posted on {video_external_id}: \"{seed_comment[:80]}\""
                )
            except Exception as e:
                logger.warning(f"seed comment failed: {e}")
        # Fire-and-forget self-reply seeder.
        if cid and schedule_reply:
            try:
                asyncio.create_task(
                    _delayed_reply(cid, text, topic, reply_delay_s, video_external_id)
                )
            except RuntimeError:
                # No running loop (sync caller). Skip silently — the CTA is up.
                logger.debug("auto_comment: no event loop for reply seeder; skipping")
        return cid
    except Exception as e:
        logger.warning(f"post_pinned failed: {e}")
        return None
