"""
Multi-source research synthesis (anti-hallucination grounding).

Before the script generator runs, fetch up to N short factual snippets
from real sources (RSS feeds, Hacker News, Wikipedia) and ask the LLM to
distill them into 5-7 grounded fact bullets. Those bullets ride along as
a "FACTS YOU CAN CITE" block in the system prompt — the script LLM then
has *real* numbers / names / dates to weave in instead of hallucinating
generic plausibilities.

Effects:
  * Concrete numbers, years, and proper nouns instead of vague "many
    studies show" filler.
  * Lower hallucination rate — when the LLM has a curated list of true
    facts adjacent to its prompt, it leans on them.
  * Each video genuinely *says something*, not "5 things about X".

Latency budget: ~2-3s per topic on first hit. Cached for 24h by topic
hash so repeat-topic generations (queue, series, retries) are free.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from pathlib import Path

import requests
import yaml

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = _ROOT / "data" / "research_cache.yaml"

DEFAULT_TIMEOUT = 6
CACHE_TTL_SECONDS = 24 * 3600
MAX_SNIPPETS_PER_SOURCE = 4
MAX_SNIPPET_CHARS = 280
MAX_FACTS = 7


# --------------- cache ---------------

def _topic_key(topic: str) -> str:
    """Stable hash on lowercase + collapsed whitespace topic."""
    norm = re.sub(r"\s+", " ", (topic or "").strip().lower())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def _load_cache() -> dict:
    if not CACHE_PATH.exists():
        return {"by_topic": {}}
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("by_topic", {})
        return d
    except Exception:
        return {"by_topic": {}}


def _save_cache(d: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


# --------------- source fetchers ---------------

def _wiki_summary(topic: str) -> dict | None:
    """Pull a short Wikipedia summary in the channel's language. Free, no key."""
    lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
    url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{topic}"
    try:
        r = requests.get(url, timeout=DEFAULT_TIMEOUT,
                         headers={"User-Agent": "ai-shorts-research/1.0"})
        if r.status_code != 200:
            return None
        data = r.json() or {}
        extract = (data.get("extract") or "").strip()
        if not extract:
            return None
        return {
            "title": (data.get("title") or topic)[:140],
            "url": (data.get("content_urls", {}).get("desktop", {}).get("page")
                    or f"https://{lang}.wikipedia.org/wiki/{topic}"),
            "snippet": extract[:MAX_SNIPPET_CHARS],
            "source": "wiki",
        }
    except Exception as e:
        logger.debug(f"research: wiki fetch failed ({e})")
        return None


def _topic_keywords(topic: str) -> list[str]:
    """Extract 1-3-char-or-longer tokens for naive title matching."""
    words = re.findall(r"[\w\-]{3,}", (topic or "").lower(), flags=re.UNICODE)
    # Drop obvious stopwords. Keep ASCII + Cyrillic.
    stop = {"что", "это", "как", "для", "при", "or", "the", "and", "with",
            "почему", "когда", "если", "какой", "какие"}
    return [w for w in words if w not in stop][:5]


def _filter_by_keywords(items: list[dict], topic: str, limit: int) -> list[dict]:
    """Keep items whose title or snippet contains ≥1 topic keyword."""
    kws = _topic_keywords(topic)
    if not kws:
        return items[:limit]
    out: list[dict] = []
    for it in items:
        hay = ((it.get("title") or "") + " " + (it.get("snippet") or "")).lower()
        if any(kw in hay for kw in kws):
            out.append(it)
        if len(out) >= limit:
            break
    return out


# Minimum char-trigram cosine similarity between topic and (title+snippet)
# for an item to survive the relevance gate. Below this we treat the
# snippet as drift (e.g. "Шесть техник промптинга" surfaced because it
# happened to mention 'git' once for a "Топ-3 команды Git" video — that
# substring match passed `_filter_by_keywords` but is semantically off).
RELEVANCE_THRESHOLD = float(getattr(settings, "RESEARCH_RELEVANCE_THRESHOLD", 0.15))


def _filter_by_relevance(
    items: list[dict], topic: str, *, limit: int,
    threshold: float | None = None,
) -> list[dict]:
    """TF-IDF char-trigram cosine gate. Falls back to keyword filter if
    `core.text_vec` is unavailable.

    Stronger than `_filter_by_keywords` because it weights the *whole*
    title+snippet against the topic instead of just checking for any
    keyword substring. A passing match must look topically similar, not
    merely mention one shared word.
    """
    if not items:
        return []
    cap = threshold if threshold is not None else RELEVANCE_THRESHOLD
    try:
        from core.text_vec import vectorise, cosine
    except Exception:
        return _filter_by_keywords(items, topic, limit)
    tv = vectorise(topic or "")
    if not tv:
        return items[:limit]
    scored: list[tuple[float, dict]] = []
    for it in items:
        hay = ((it.get("title") or "") + " " + (it.get("snippet") or "")).strip()
        if not hay:
            continue
        sim = cosine(tv, vectorise(hay))
        if sim >= cap:
            scored.append((sim, it))
    scored.sort(key=lambda x: x[0], reverse=True)
    if scored:
        logger.debug(
            f"research: relevance gate kept {len(scored)}/{len(items)} "
            f"(top_sim={scored[0][0]:.2f}, threshold={cap:.2f})"
        )
    else:
        logger.info(
            f"research: relevance gate rejected ALL {len(items)} items for "
            f"topic {topic!r} (threshold={cap:.2f})"
        )
    return [it for _, it in scored[:limit]]


def _news_snippets(topic: str) -> list[dict]:
    """Reuse news_source's RSS+HN fetchers, filtered by topic keywords."""
    try:
        from core import news_source as _ns
    except Exception:
        return []
    items: list[dict] = []
    # RSS — pull a fraction of configured feeds.
    feeds_raw = (getattr(settings, "NEWS_FEEDS", None)
                 or _ns.DEFAULT_FEEDS)
    feeds = [f.strip() for f in str(feeds_raw).split(",") if f.strip()][:3]
    for url in feeds:
        try:
            for it in (_ns._fetch_rss(url) or []):
                items.append({
                    "title": (it.get("title") or "")[:140],
                    "url": it.get("url") or it.get("id") or "",
                    "snippet": (it.get("summary") or it.get("title") or "")[:MAX_SNIPPET_CHARS],
                    "source": "rss",
                })
        except Exception as e:
            logger.debug(f"research: rss fetch failed ({e})")
    # HN
    try:
        for it in (_ns._fetch_hn(limit=20) or []):
            items.append({
                "title": (it.get("title") or "")[:140],
                "url": it.get("url") or "",
                "snippet": (it.get("title") or "")[:MAX_SNIPPET_CHARS],
                "source": "hn",
            })
    except Exception as e:
        logger.debug(f"research: hn fetch failed ({e})")
    return _filter_by_relevance(items, topic, limit=MAX_SNIPPETS_PER_SOURCE)


# --------------- summarize → facts ---------------

_FACT_SYSTEM_RU = (
    "Ты — фактчекер. Тебе дают тему и набор сниппетов из реальных источников "
    "(Wikipedia, новости, форумы). Извлеки до 7 КОНКРЕТНЫХ фактов: "
    "числа, годы, имена, названия продуктов, конкретные события. "
    "Никаких общих фраз вроде «многие исследования показывают». "
    "Каждый факт — одно короткое предложение на русском. "
    "Возвращай ТОЛЬКО JSON: {\"facts\": [\"...\", \"...\"]}."
)


async def _summarize_to_facts(topic: str, snippets: list[dict]) -> list[str]:
    """Ask the LLM to distill snippets into ≤MAX_FACTS terse bullets."""
    if not snippets:
        return []
    try:
        from core.llm_service import llm_service
        from core.llm_json import loads_lenient
    except Exception:
        return []
    blob = "\n\n".join(
        f"[{i+1}] {s['title']}\n{s['snippet']}"
        for i, s in enumerate(snippets[:8])
    )
    prompt = (
        f"Тема: {topic}\n\n"
        f"Сниппеты из источников:\n{blob}\n\n"
        f"Сформулируй до {MAX_FACTS} конкретных фактов по теме."
    )
    try:
        raw = await llm_service.generate(prompt, _FACT_SYSTEM_RU)
        data = loads_lenient(raw) or {}
        facts = data.get("facts") or []
        out: list[str] = []
        for f in facts:
            t = str(f).strip(" -•—").strip()
            if 8 <= len(t) <= 220:
                out.append(t)
        return out[:MAX_FACTS]
    except Exception as e:
        logger.warning(f"research: LLM summarize failed ({e})")
        return []


# --------------- public API ---------------

async def gather_for_topic(topic: str, *, force: bool = False) -> dict:
    """Return {facts, sources}. 24h-cached by topic hash.

    Cache hierarchy (cheap → expensive):
      1. **Local YAML cache** (24h, per-channel) — fastest, no network.
      2. **Zerve Bridge** (cross-channel, optional) — sister channel
         may have already researched this topic; saves ~3-5s + LLM
         summarize round-trip. Soft-fails to step 3 on any error.
      3. **Live fetch** — Wikipedia + RSS + LLM summarize. After a
         fresh fetch we ingest the result back into Zerve so the
         next channel hits step 2 instead of step 3.
    """
    if not topic or not topic.strip():
        return {"facts": [], "sources": []}
    key = _topic_key(topic)
    cache = _load_cache()
    rec = (cache.get("by_topic") or {}).get(key)
    if rec and not force and (time.time() - int(rec.get("fetched_at", 0))) < CACHE_TTL_SECONDS:
        return {"facts": list(rec.get("facts") or []),
                "sources": list(rec.get("sources") or [])}

    # 2. Cross-channel Zerve bridge lookup (soft-fail).
    if not force:
        try:
            from core import zerve_bridge as _zb
            warm = await asyncio.to_thread(_zb.lookup, topic)
        except Exception as e:
            logger.debug(f"research: zerve lookup wrapper failed ({e})")
            warm = None
        if warm and warm.get("facts"):
            facts = list(warm["facts"])[:MAX_FACTS]
            sources = list(warm.get("sources") or [])[:5]
            cache.setdefault("by_topic", {})[key] = {
                "topic": topic[:200],
                "facts": facts,
                "sources": sources,
                "fetched_at": int(time.time()),
                "origin": "zerve",
            }
            _save_cache(cache)
            return {"facts": facts, "sources": sources}

    # 3. Live fetch — run both source fetchers in threads (network-bound).
    snippets: list[dict] = []
    try:
        wiki, news = await asyncio.gather(
            asyncio.to_thread(_wiki_summary, topic),
            asyncio.to_thread(_news_snippets, topic),
            return_exceptions=True,
        )
        if isinstance(wiki, dict) and wiki:
            snippets.append(wiki)
        if isinstance(news, list):
            snippets.extend(news)
    except Exception as e:
        logger.debug(f"research: gather failed ({e})")

    # Final relevance gate before LLM sees anything. The wiki summary
    # often passes its own internal title-match logic but can still drift
    # for ambiguous topics (e.g. wiki article about a band with the same
    # name as a programming concept). One last cosine-similarity check
    # eliminates this class of off-topic source citation reaching the
    # citation_overlay.
    snippets = _filter_by_relevance(
        snippets, topic, limit=MAX_SNIPPETS_PER_SOURCE * 2,
    )

    facts = await _summarize_to_facts(topic, snippets)
    out = {
        "facts": facts,
        "sources": [{"title": s["title"], "url": s.get("url", "")} for s in snippets[:5]],
    }
    cache.setdefault("by_topic", {})[key] = {
        "topic": topic[:200],
        "facts": facts,
        "sources": out["sources"],
        "fetched_at": int(time.time()),
    }
    # Bound cache size — keep last 200 topics.
    items = sorted(cache["by_topic"].items(),
                   key=lambda kv: int(kv[1].get("fetched_at", 0)))
    cache["by_topic"] = dict(items[-200:])
    _save_cache(cache)

    # Push fresh research up to the cross-channel bridge so sister
    # channels can hit step 2 instead of step 3 next time. Fire-and-
    # forget: any bridge error is soft-failed inside zerve_bridge.
    if facts:
        try:
            from core import zerve_bridge as _zb
            if _zb.is_enabled():
                await asyncio.to_thread(
                    _zb.ingest, topic, facts, out["sources"],
                )
        except Exception as e:
            logger.debug(f"research: zerve ingest wrapper failed ({e})")

    return out


async def prompt_fragment(topic: str) -> str:
    """Async-friendly system-prompt addendum carrying the grounded facts.

    Returns "" when disabled, when the topic is empty, or when no facts
    could be gathered (cold sources / LLM down). The script generator must
    handle the empty-string case as a no-op.
    """
    if not getattr(settings, "RESEARCH_ENABLED", True):
        return ""
    data = await gather_for_topic(topic)
    facts = data.get("facts") or []
    if not facts:
        return ""
    bullets = "\n".join(f"  • {f}" for f in facts)
    return (
        "\n\n# FACTS YOU CAN CITE (выверенные факты по теме)\n"
        "Ниже — реальные факты из открытых источников. Используй любой "
        "из них, чтобы скрипт звучал конкретно (числа, имена, годы). "
        "НЕЛЬЗЯ выдумывать факты, которых тут нет. Если факт не подходит "
        "по смыслу — пропусти его, а не искажай.\n"
        f"{bullets}"
    )
