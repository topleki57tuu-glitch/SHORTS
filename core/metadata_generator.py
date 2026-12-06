"""
Generate engaging YouTube title + description with hashtags via LLM.
"""

import json
import re
from core.llm_service import llm_service
from core.logger import logger
from config import settings


SYSTEM_RU = (
    "Ты эксперт по SEO YouTube Shorts на русском. Возвращаешь ТОЛЬКО JSON без обёрток. "
    "Структура: {\"titles\": [\"...\", \"...\", \"...\", \"...\"], \"description\": \"...\", \"hashtags\": [\"#...\", ...]}.\n"
    "titles: РОВНО 4 разных варианта тайтла, каждый до 65 символов. "
    "СТРОГИЕ ПРАВИЛА для каждого заголовка:\n"
    "  • ЗАПРЕЩЕНО начинать с 'Узнай', 'Узнайте', 'Вы не поверите', 'Прямо сейчас', 'Невероятно', 'Вот как'.\n"
    "  • ОБЯЗАТЕЛЬНО: конкретный инструмент/технология (Claude, GPT, Python, Cursor, SQL, Git, Docker, Polars и т.д.).\n"
    "  • ОБЯЗАТЕЛЬНО: число, процент или временна́я рамка ('за 30 сек', 'в 3 раза', '80% разработчиков').\n"
    "  • МАКСИМУМ 1 эмодзи на заголовок (не 3-4).\n"
    "  • Используй action verbs: 'Сравни', 'Проверь', 'Разбор:', 'Перестань', 'Смотри результат'.\n"
    "Стилистически разные 4 варианта:\n"
    "  1) шок-число/паттерн-интерапт (цифра + контраст),\n"
    "  2) вопрос-загадка (конкретный, с инструментом),\n"
    "  3) практический бенефит (конкретный результат + время),\n"
    "  4) провокация ('X мёртв' / 'Перестань делать Y' / 'Никто не говорит о Z').\n"
    "Никогда не пиши слово 'Shorts' — добавится автоматически.\n"
    "description: 2-3 строки, интригующее описание + призыв подписаться.\n"
    "hashtags: 8-12 релевантных русских и английских хэштегов, начинаются с #, без пробелов внутри."
)
SYSTEM_EN = (
    "You are a YouTube Shorts SEO expert. Return ONLY JSON, no wrappers. "
    "Schema: {\"titles\": [\"...\", \"...\", \"...\"], \"description\": \"...\", \"hashtags\": [\"#...\", ...]}.\n"
    "titles: EXACTLY 3 distinct title variants, each under 70 chars, catchy, 1-2 emojis. Don't write 'Shorts'.\n"
    "description: 2-3 lines.\n"
    "hashtags: 8-12 relevant tags."
)


async def generate_metadata(topic: str, script: str) -> dict:
    """Return {'title','description','hashtags':[...]} based on topic + script."""

    try:
        sys = SYSTEM_RU if settings.CONTENT_LANGUAGE == "ru" else SYSTEM_EN

        # Inject viral examples from real trending Shorts (if cached)
        examples_block = ""
        try:
            from core.youtube_trends import get_examples
            ex = get_examples(5)
            if ex:
                lines = []
                for e in ex:
                    tags = " ".join(e.get("tags", [])[:8])
                    lines.append(f"- {e['title']} | tags: {tags}")
                examples_block = (
                    "\n\nПримеры реальных виральных Shorts (учись на их СТИЛЕ заголовков и хэштегах):\n"
                    + "\n".join(lines)
                )
        except Exception:
            pass

        prompt = f"Тема: {topic}\n\nСкрипт:\n{script[:1500]}{examples_block}\n\nJSON:"

        try:
            raw = await llm_service.generate(prompt, sys)
            # Tolerant parse: handles fences + trailing prose / extra objects.
            from core.llm_json import loads_lenient
            data = loads_lenient(raw)
            if not isinstance(data, dict):
                raise ValueError(f"metadata JSON not an object: {type(data).__name__}")

            # Backward compat: accept either "titles" (list) or single "title".
            titles = data.get("titles") or ([data["title"]] if data.get("title") else [topic])
            titles = [str(t).strip()[:90] for t in titles if str(t).strip()]
            if not titles:
                titles = [topic]

            # ── Title quality gate (title_rules) ──
            # 1. Strip excess emojis (max 1).
            # 2. Filter banned openers.
            # 3. Score by keyword weight + structural signals.
            try:
                from core.title_rules import (
                    strip_excess_emojis, filter_banned_patterns,
                    score_title, pick_best,
                )
                titles = [strip_excess_emojis(t, max_emojis=1) for t in titles]
                clean = [t for t in titles if filter_banned_patterns(t)]
                if clean:
                    titles = clean
                else:
                    logger.warning("All LLM titles matched banned patterns; using as-is")
            except Exception as e:
                logger.debug(f"title_rules import/apply failed ({e})")

            # A/B pick the best title via LLM judge, then cross-check with
            # title_rules scoring to break ties.
            from core.ab_select import pick_best_title
            try:
                idx = await pick_best_title(titles)
            except Exception as e:
                logger.warning(f"Title A/B failed ({e}); falling back to title_rules")
                try:
                    from core.title_rules import pick_best
                    idx = pick_best(titles)
                except Exception:
                    idx = 0
            title = titles[idx]
        except Exception as inner_e:
            logger.error(f"metadata: LLM metadata failed ({inner_e}); trying title_optimizer")
            data = {}
            title = topic[:90]
            titles = [title]
            try:
                from core.title_optimizer import generate_title_variants, pick_best_title as pick_optimized_title
                title_variants = await generate_title_variants(script, topic, count=4)
                if title_variants:
                    title = pick_optimized_title(title_variants)["title"]
                    titles = [v["title"] for v in title_variants]
            except Exception as e:
                logger.warning(f"metadata: title_optimizer failed ({e}); using topic")

        description = str(data.get("description", ""))
        hashtags = [str(h).strip() for h in data.get("hashtags", []) if str(h).strip().startswith("#")]
        if not hashtags:
            hashtags = ["#shorts"]
        if "#Shorts" not in hashtags and "#shorts" not in hashtags:
            hashtags.insert(0, "#Shorts")

        # Inject currently-trending hashtags (mined from top niche Shorts in
        # the last 7d, cached 6h). Algo strongly clusters Shorts by hashtag
        # co-occurrence, so riding 2-3 hot tags is a free reach lift.
        if getattr(settings, "TRENDING_TAGS_ENABLED", True):
            try:
                from core.trending_tags import mine_trending_tags
                trending = mine_trending_tags(top_n=3)
                existing_lower = {h.lower() for h in hashtags}
                added = 0
                for t in trending:
                    if t.lower() in existing_lower:
                        continue
                    hashtags.append(t)
                    existing_lower.add(t.lower())
                    added += 1
                if added:
                    logger.info(f"Metadata: injected {added} trending tags: {trending[:added]}")
            except Exception as e:
                logger.warning(f"trending tags inject failed: {e}")

        # Self-Q&A FAQ booster (best-effort).
        qa_block = ""
        seed_comment = ""
        if getattr(settings, "SELF_QA_ENABLED", True):
            try:
                from core.self_qa import generate as _gen_qa, format_description_block
                qa_data = await _gen_qa(topic, script)
                qa_block = format_description_block(qa_data.get("qa", []))
                seed_comment = qa_data.get("seed", "")
            except Exception as e:
                logger.warning(f"self_qa skipped: {e}")

        # Build description block-by-block.
        full_description = description

        # Telegram lead magnet (top — most visible above the fold).
        # Prefer the bot deep-link when the DM bot is configured: that
        # captures the user's chat_id (way more valuable than a channel
        # subscription). Falls back to the plain channel URL otherwise.
        tg_url = ""
        try:
            from core.telegram_bot import deep_link
            tg_url = deep_link(
                key=getattr(settings, "TELEGRAM_LEAD_MAGNET_KEY", "prompts")
            )
        except Exception:
            tg_url = ""
        if not tg_url:
            tg_url = (getattr(settings, "TELEGRAM_CHANNEL_URL", "") or "").strip()
        if tg_url:
            tg_pitch = getattr(settings, "TELEGRAM_LEAD_MAGNET_RU", "") or ""
            full_description = f"{tg_pitch}{tg_url}\n\n{full_description}"

        # Affiliate / referral links.
        if getattr(settings, "AFFILIATE_ENABLED", True):
            try:
                from core.affiliate import pick_for, format_block
                # video_id not yet available here — used in publish step for UTM.
                products = pick_for(topic, script, limit=2)
                aff_block = format_block(products, video_id=None,
                                         lang=settings.CONTENT_LANGUAGE)
                if aff_block:
                    full_description += "\n" + aff_block
            except Exception as e:
                logger.warning(f"affiliate inject failed: {e}")

        # FD — outro CTA (Patreon / Boosty / Ko-fi / Membership).
        # Picks one provider via bandit; only fires when ENABLED and a URL
        # is configured for that provider.
        if getattr(settings, "OUTRO_CTA_ENABLED", True):
            try:
                from core.outro_cta import build_outro
                outro = build_outro(lang=getattr(settings, "CONTENT_LANGUAGE", "ru"))
                if outro and outro.get("text"):
                    full_description += "\n\n" + outro["text"]
            except Exception as e:
                logger.warning(f"outro_cta inject failed: {e}")

        if qa_block:
            full_description += "\n" + qa_block

        # AI-disclosure — required by YouTube's "altered/synthetic content"
        # policy when voiceover and/or script are AI-generated. Adding a
        # visible note both satisfies the policy and builds viewer trust.
        if getattr(settings, "AI_DISCLOSURE_ENABLED", True):
            lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
            if lang.startswith("ru"):
                disclosure = (
                    "\n\n— — —\n"
                    "⚙️ Озвучка: AI. Сценарий: AI + редактор. "
                    "Футаж: Pexels / Pixabay (лицензии на коммерческое использование)."
                )
            else:
                disclosure = (
                    "\n\n— — —\n"
                    "⚙️ Voiceover: AI. Script: AI-assisted. "
                    "Footage: Pexels / Pixabay (commercial-use licensed)."
                )
            full_description += disclosure

        full_description += f"\n\n{' '.join(hashtags)}"

        logger.info(
            f"Metadata: title='{title}' (from {len(titles)} variants); "
            f"qa={'yes' if qa_block else 'no'}"
        )
        return {
            "title": title,
            "description": full_description,
            "hashtags": hashtags,
            "title_variants": titles,
            "seed_comment": seed_comment,
        }
    except Exception as e:
        logger.warning(f"Metadata generation failed ({e}); using fallback")
        return {
            "title": topic,
            "description": (script[:300] + "\n\n#Shorts"),
            "hashtags": ["#Shorts"],
            "title_variants": [topic],
        }
