"""
Pull trending topics from free public sources.
Currently: HackerNews top stories + Lobste.rs hottest.
LLM rewrites the headline into a Russian short-video topic + format config.
"""

import json
import random
import re
import requests
from config import settings
from core.llm_service import llm_service
from core.logger import logger


HN_TOP = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM = "https://hacker-news.firebaseio.com/v0/item/{id}.json"
LOBSTERS = "https://lobste.rs/hottest.json"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
}


def fetch_hn_titles(limit: int = 15) -> list[str]:
    ids = requests.get(HN_TOP, headers=HEADERS, timeout=20).json()[:limit]
    titles = []
    for hid in ids:
        try:
            item = requests.get(HN_ITEM.format(id=hid), headers=HEADERS, timeout=10).json()
            t = item.get("title")
            if t:
                titles.append(t.strip())
        except Exception:
            continue
    return titles


def fetch_lobsters_titles(limit: int = 15) -> list[str]:
    r = requests.get(LOBSTERS, headers=HEADERS, timeout=20)
    r.raise_for_status()
    return [item.get("title", "").strip() for item in r.json()[:limit] if item.get("title")]


def fetch_github_trending(limit: int = 15) -> list[str]:
    """Scrape github.com/trending. Returns "owner/repo — description" strings.

    Splits the HTML into <article class="Box-row"> blocks and extracts inside
    each: the repo path from the <h2 class="...lh-condensed..."><a href=...>
    and the first <p class="col-9 ...">description</p>.
    """
    out = []
    try:
        url = "https://github.com/trending?since=daily"
        r = requests.get(url, headers={**HEADERS, "Accept": "text/html"}, timeout=20)
        r.raise_for_status()
        # Split per article block.
        articles = re.split(r'<article class="Box-row">', r.text)[1:]
        for art in articles[:limit]:
            slug_m = re.search(
                r'<h2[^>]*lh-condensed[^>]*>.*?href="(/[^"]+)"', art, re.S
            )
            if not slug_m:
                continue
            slug = re.sub(r"\s+", "", slug_m.group(1).strip("/"))
            desc = ""
            d_m = re.search(r'<p[^>]*class="col-9[^"]*"[^>]*>(.+?)</p>', art, re.S)
            if d_m:
                desc = re.sub(r"<[^>]+>", "", d_m.group(1))
                desc = re.sub(r"\s+", " ", desc).strip()[:140]
            out.append(f"GitHub: {slug} — {desc}" if desc else f"GitHub: {slug}")
    except Exception as e:
        logger.warning(f"GitHub trending fetch failed: {e}")
    return out


def _parse_rss_titles(xml_text: str, limit: int) -> list[str]:
    """Generic RSS/Atom <title> extractor with CDATA support."""
    out = []
    # Skip the channel-level title (first <title> in RSS) by using <item>/<entry>.
    blocks = re.findall(r"<(?:item|entry)>(.*?)</(?:item|entry)>", xml_text, re.S)
    for block in blocks[:limit]:
        m = re.search(
            r"<title[^>]*>\s*(?:<!\[CDATA\[)?(.+?)(?:\]\]>)?\s*</title>",
            block, re.S,
        )
        if not m:
            continue
        title = re.sub(r"<[^>]+>", "", m.group(1))
        title = re.sub(r"\s+", " ", title).strip()
        if title:
            out.append(title[:200])
    return out


def fetch_habr_titles(limit: int = 15) -> list[str]:
    """Top posts from Habr (RU dev/AI). Uses public RSS feed.

    Habr's main feed gives ~30 latest articles; we score-filter via the hub-aggregated
    `/rss/articles/` endpoint which orders by recent + voted.
    """
    out = []
    # Best-rated of the day: dev + AI hubs combined.
    feeds = [
        "https://habr.com/ru/rss/articles/top/daily/?fl=ru",
        "https://habr.com/ru/rss/hub/artificial_intelligence/all/",
        "https://habr.com/ru/rss/hub/programming/all/",
    ]
    for url in feeds:
        try:
            r = requests.get(url, headers={**HEADERS, "Accept": "application/rss+xml"}, timeout=20)
            r.raise_for_status()
            titles = _parse_rss_titles(r.text, limit=limit)
            out += [f"Habr: {t}" for t in titles]
        except Exception as e:
            logger.warning(f"Habr fetch failed ({url}): {e}")
    # Dedupe preserving order.
    seen = set()
    deduped = []
    for t in out:
        if t.lower() not in seen:
            deduped.append(t)
            seen.add(t.lower())
    return deduped[:limit]


def fetch_arxiv_titles(limit: int = 10) -> list[str]:
    """Latest AI/ML papers from arXiv. Atom feed, no key needed."""
    out = []
    # cs.AI = AI; cs.LG = ML; cs.CL = NLP. Sorted by submission desc.
    url = (
        "http://export.arxiv.org/api/query?"
        "search_query=cat:cs.AI+OR+cat:cs.LG+OR+cat:cs.CL"
        "&sortBy=submittedDate&sortOrder=descending&max_results=20"
    )
    try:
        r = requests.get(url, headers={**HEADERS, "Accept": "application/atom+xml"}, timeout=25)
        r.raise_for_status()
        titles = _parse_rss_titles(r.text, limit=limit * 2)
        # Filter out non-paper entries; keep first `limit` real titles.
        for t in titles:
            t = re.sub(r"\s+", " ", t).strip()
            if 15 < len(t) < 200:
                out.append(f"arXiv: {t}")
            if len(out) >= limit:
                break
    except Exception as e:
        logger.warning(f"arXiv fetch failed: {e}")
    return out


def fetch_reddit_titles(limit: int = 12) -> list[str]:
    """Hot posts from dev/AI subreddits via public RSS (no auth).

    Each subreddit gives ~25 posts; we keep top `limit` from each, then merge.
    Reddit imposes a UA check — `HEADERS` already sends a realistic one.
    """
    subs = [
        "programming",
        "MachineLearning",
        "learnprogramming",
        "coding",
        "Python",
        "webdev",
        "compsci",
    ]
    out: list[str] = []
    for sub in subs:
        try:
            url = f"https://www.reddit.com/r/{sub}/hot/.rss?limit={limit}"
            r = requests.get(
                url, headers={**HEADERS, "Accept": "application/rss+xml,application/atom+xml"},
                timeout=20,
            )
            r.raise_for_status()
            titles = _parse_rss_titles(r.text, limit=limit)
            for t in titles:
                # Reddit titles often start with the subreddit name; strip flairs/brackets.
                t = re.sub(r"^\[[^\]]+\]\s*", "", t).strip()
                if 10 < len(t) < 220:
                    out.append(f"Reddit r/{sub}: {t}")
        except Exception as e:
            logger.warning(f"Reddit fetch failed (r/{sub}): {e}")
    # Dedupe preserving order.
    seen = set()
    deduped = []
    for t in out:
        key = t.lower()
        if key not in seen:
            deduped.append(t)
            seen.add(key)
    return deduped


def fetch_devto_titles(limit: int = 10) -> list[str]:
    """Top recent posts from dev.to via RSS (no key)."""
    out = []
    try:
        r = requests.get(
            "https://dev.to/feed",
            headers={**HEADERS, "Accept": "application/rss+xml"},
            timeout=20,
        )
        r.raise_for_status()
        titles = _parse_rss_titles(r.text, limit=limit)
        out = [f"dev.to: {t}" for t in titles]
    except Exception as e:
        logger.warning(f"dev.to fetch failed: {e}")
    return out


def fetch_producthunt_titles(limit: int = 15) -> list[str]:
    """Pull today's top Product Hunt launches via public Atom feed (no API key)."""
    out = []
    try:
        url = "https://www.producthunt.com/feed"
        r = requests.get(url, headers={**HEADERS, "Accept": "application/atom+xml"}, timeout=20)
        r.raise_for_status()
        # Atom uses <entry>...</entry> with <title>...</title>.
        entries = re.findall(r"<entry>(.*?)</entry>", r.text, re.S)
        for it in entries[:limit]:
            tm = re.search(r"<title[^>]*>\s*(?:<!\[CDATA\[)?(.+?)(?:\]\]>)?\s*</title>", it, re.S)
            if not tm:
                continue
            title = re.sub(r"\s+", " ", tm.group(1)).strip()
            if title:
                out.append(f"ProductHunt: {title[:160]}")
    except Exception as e:
        logger.warning(f"ProductHunt fetch failed: {e}")
    return out


def collect_trending() -> list[str]:
    """Mix HN + Lobsters + top YouTube Shorts (RU)."""
    pool = []
    try:
        from core.youtube_trends import fetch_trending_shorts
        yt = fetch_trending_shorts(region="RU", max_results=20, days=7)
        pool += [v["title"] for v in yt[:15]]
    except Exception as e:
        logger.warning(f"YT Shorts trends failed: {e}")
    try:
        hn = fetch_hn_titles(10)
        pool += hn
        logger.info(f"Trends: pulled {len(hn)} HN titles")
    except Exception as e:
        logger.warning(f"HN fetch failed: {e}")
    try:
        lo = fetch_lobsters_titles(10)
        pool += lo
        logger.info(f"Trends: pulled {len(lo)} Lobsters titles")
    except Exception as e:
        logger.warning(f"Lobsters fetch failed: {e}")
    try:
        gh = fetch_github_trending(15)
        pool += gh
        logger.info(f"Trends: pulled {len(gh)} GitHub trending repos")
    except Exception as e:
        logger.warning(f"GitHub trending fetch failed: {e}")
    try:
        ph = fetch_producthunt_titles(10)
        pool += ph
        logger.info(f"Trends: pulled {len(ph)} ProductHunt launches")
    except Exception as e:
        logger.warning(f"ProductHunt fetch failed: {e}")
    try:
        habr = fetch_habr_titles(15)
        pool += habr
        logger.info(f"Trends: pulled {len(habr)} Habr posts")
    except Exception as e:
        logger.warning(f"Habr fetch failed: {e}")
    try:
        ax = fetch_arxiv_titles(8)
        pool += ax
        logger.info(f"Trends: pulled {len(ax)} arXiv papers")
    except Exception as e:
        logger.warning(f"arXiv fetch failed: {e}")
    try:
        rd = fetch_reddit_titles(8)
        pool += rd
        logger.info(f"Trends: pulled {len(rd)} Reddit posts")
    except Exception as e:
        logger.warning(f"Reddit fetch failed: {e}")
    try:
        dt = fetch_devto_titles(8)
        pool += dt
        logger.info(f"Trends: pulled {len(dt)} dev.to posts")
    except Exception as e:
        logger.warning(f"dev.to fetch failed: {e}")
    pool = list(dict.fromkeys(pool))
    random.shuffle(pool)
    return pool


SYSTEM = (
    "Ты выбираешь и адаптируешь трендовые заголовки "
    "(YouTube Shorts, HackerNews, Lobsters, GitHub trending, ProductHunt, Habr, arXiv, dev.to) "
    "в темы для русскоязычного образовательного YouTube Short. "
    "Если в списке есть русские заголовки — они приоритетнее (это уже работающие шорты). "
    "Возвращай ТОЛЬКО JSON: "
    "{\"topic\":\"русская тема\",\"format_type\":\"educational|tutorial|entertainment\","
    "\"hook_style\":\"question|shocking|curiosity|relatable\","
    "\"content_type\":\"fact|list|comparison|myth_busting\","
    "\"cta_type\":\"follow|save|share|comment\"}.\n"
    "Тема: ёмкая русская формулировка на 30-45 сек. Без кавычек."
)


def _niche_keywords() -> list:
    raw = (getattr(settings, "NICHE_KEYWORDS", "") or "").strip()
    if not raw:
        return []
    return [k.strip().lower() for k in raw.split(",") if k.strip()]


async def pick_trending_topic() -> dict | None:
    """Return topic config dict for the scheduler, or None on failure."""
    titles = collect_trending()
    if not titles:
        return None

    # Niche binding: keep only titles that mention a configured keyword (if any).
    niche = _niche_keywords()
    if niche:
        before = len(titles)
        matched = [t for t in titles if any(k in t.lower() for k in niche)]
        if matched:
            titles = matched
            logger.info(f"Niche filter: kept {len(titles)}/{before} titles "
                        f"(keywords={niche})")
        else:
            logger.info(f"Niche filter: no titles matched {niche}; using all")

    # Filter out titles matching the banned-topic keywords.
    try:
        from core.topic_performance import is_topic_banned, favored_keywords
        clean = []
        for t in titles:
            banned, hits = is_topic_banned(t)
            if banned:
                logger.info(f"Trends: banlist skips '{t[:60]}' (hits={hits})")
                continue
            clean.append(t)
        titles = clean or titles  # fall back if everything banned

        # Profit-aware filter: drop titles whose every keyword has
        # been historically unprofitable (≥MIN_SAMPLES videos with
        # EPV < threshold). Cold-start no-op until revenue accrues.
        try:
            from core import profit_ranker
            n_before = len(titles)
            titles = [t for t in titles
                      if not profit_ranker.is_unprofitable(t)]
            n_skipped = n_before - len(titles)
            if n_skipped > 0:
                logger.info(f"Trends: profit_ranker skipped "
                            f"{n_skipped}/{n_before} unprofitable titles")
            # Fallback if everything got pruned (e.g. brand-new niche
            # in cold-start window where revenue data is sparse).
            if not titles:
                titles = clean
        except Exception as e:
            logger.debug(f"profit_ranker filter skipped ({e})")

        # Boost titles by weighted growth-score: higher-performing keywords
        # weigh more (retention × log views). Falls back to set membership.
        try:
            from core.topic_performance import keyword_weights as _kw_weights
            weights = _kw_weights()
        except Exception:
            weights = {}
        favored = set(favored_keywords())
        # Combine retention weights with profit_ranker EPV. The profit
        # signal is only meaningful when revenue data exists; before
        # then ``rank_topic`` returns 0.0 and the existing retention
        # ordering wins by default.
        try:
            from core import profit_ranker as _pr
            def score(t: str) -> float:
                tl = t.lower()
                base = (sum(w for kw, w in weights.items() if kw in tl)
                         if weights
                         else float(sum(1 for kw in favored if kw in tl)))
                # 10× multiplier puts EPV (USD) on roughly the same scale
                # as retention weights (typically 0.5–5.0 each).
                profit = 10.0 * float(_pr.rank_topic(t))
                return base + profit
        except Exception:
            def score(t: str) -> float:
                tl = t.lower()
                if weights:
                    return sum(w for kw, w in weights.items() if kw in tl)
                return float(sum(1 for kw in favored if kw in tl))
        if weights or favored:
            titles = sorted(titles, key=score, reverse=True)
    except Exception as e:
        logger.warning(f"topic performance filter failed ({e})")

    # Semantic dedup against already-published topics.
    try:
        from core.topic_dedup import filter_duplicates
        before = len(titles)
        titles = filter_duplicates(titles)
        if len(titles) < before:
            logger.info(f"Trends: dedup removed {before - len(titles)} near-duplicate titles")
    except Exception as e:
        logger.warning(f"trends dedup failed ({e})")

    if not titles:
        logger.info("Trends: all candidates were duplicates; falling back to queue")
        return None

    sample = titles[:12]
    prompt = (
        "Тренды (англ.):\n"
        + "\n".join(f"- {t}" for t in sample)
        + "\n\nВыбери ОДИН самый интересный для русскоязычного образовательного шорта. JSON:"
    )
    try:
        raw = await llm_service.generate(prompt, SYSTEM)
        from core.llm_json import loads_lenient
        cfg = loads_lenient(raw)
        if not isinstance(cfg, dict) or not cfg.get("topic"):
            return None
        cfg.setdefault("format_type", "educational")
        cfg.setdefault("hook_style", "curiosity")
        cfg.setdefault("content_type", "fact")
        cfg.setdefault("cta_type", "follow")
        logger.info(f"Trends: chose '{cfg['topic']}'")
        return cfg
    except Exception as e:
        logger.warning(f"Trends LLM pick failed ({e}); falling back to first title")
        return {
            "topic": sample[0][:120],
            "format_type": "educational",
            "hook_style": "curiosity",
            "content_type": "fact",
            "cta_type": "follow",
        }
