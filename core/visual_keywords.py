"""
Generate English visual search keywords for Pexels from a topic.
Uses the existing LLM service.

Crucial guard: stock-video sites are keyword indexes — abstract phrases
like ``"personalized recommendations"`` happily match a clip of a kid
recommending sneakers in a store, because "recommendations" is the
literal indexed tag. We've shipped video 103 with that exact failure
mode. To prevent recurrence, every keyword phrase MUST end with at
least one concrete tech-visual anchor (laptop, screen, code, server,
neural network, etc.). The LLM is instructed to do this; if it slips
past, ``_anchor_if_abstract`` rewrites the phrase post-hoc.
"""

from core.llm_service import llm_service
from core.logger import logger


# Abstract nouns that on their own send Pexels chasing literal-word
# matches in unrelated domains (sales, lifestyle, marketing). Phrases
# that contain ONLY tokens from this set get a tech-anchor appended.
_ABSTRACT_TOKENS = {
    "personalized", "recommendation", "recommendations", "experience",
    "engagement", "satisfaction", "insight", "insights", "strategy",
    "solution", "solutions", "innovation", "transformation", "growth",
    "performance", "productivity", "efficiency", "improvement",
    "optimization", "analysis", "decision", "decisions", "context",
    "contextual", "integration", "scalable", "feedback", "interaction",
    "interactions", "user", "users", "customer", "customers",
}

# Concrete tech anchors. At least one must appear in every keyword
# phrase. Order matters — we prepend the first matching one when the
# phrase is fully abstract.
_TECH_ANCHORS = (
    "code", "coding", "programmer", "developer", "laptop", "keyboard",
    "screen", "monitor", "terminal", "server", "data center", "circuit",
    "neural network", "ai", "machine learning", "robot", "matrix",
    "network", "interface", "dashboard", "abstract technology",
)
_DEFAULT_ANCHOR = "abstract technology code on screen"


SYSTEM = (
    "You convert content topics into short English search queries for stock video. "
    "Return ONLY 2-4 generic visual keywords separated by spaces. "
    "EVERY query MUST contain at least one concrete physical tech subject "
    "(code, laptop, screen, server, neural network, dashboard, robot, terminal, etc.) "
    "— never just abstract concepts like 'personalized recommendations' or 'user experience'. "
    "Examples: 'neural network abstract', 'coding programmer laptop', "
    "'brain technology', 'data visualization screen'. No punctuation, no quotes."
)

SYSTEM_SCENES = (
    "You generate stock-video search queries for each scene of a short video script. "
    "Return JSON array of strings, each 2-4 generic English visual keywords (no quotes/punctuation). "
    "EVERY keyword phrase MUST contain at least one concrete physical tech subject "
    "(code, laptop, screen, server, neural network, dashboard, robot, terminal, etc.). "
    "BAD (abstract → wrong b-roll): 'personalized recommendations', 'user engagement', "
    "'contextual integration'. "
    "GOOD: 'recommendation algorithm dashboard', 'neural network visualization', "
    "'data scientist laptop screen'. "
    "Example output: [\"neural network nodes\",\"data scientist laptop\",\"futuristic city night\"]"
)


def _anchor_if_abstract(phrase: str) -> str:
    """Ensure ``phrase`` contains at least one concrete tech visual.

    If every alphabetic token in the phrase is in the abstract-noun set
    (or the phrase is empty), append a default tech anchor. Keeps
    well-formed phrases (those already containing 'laptop', 'screen',
    'code', etc.) untouched. Lowercase + bag-of-words check, ASCII-only.
    """
    if not phrase:
        return _DEFAULT_ANCHOR
    lower = phrase.lower()
    # Phrase already contains a concrete anchor → leave alone.
    if any(a in lower for a in _TECH_ANCHORS):
        return phrase
    tokens = [t for t in lower.replace("-", " ").split() if t.isalpha()]
    if not tokens:
        return phrase
    if all(t in _ABSTRACT_TOKENS for t in tokens):
        # Whole phrase is abstract — replace with a safe default rather
        # than concatenate, otherwise we'd get "personalized recommendations
        # abstract technology" which still triggers the bug.
        logger.info(
            f"visual_keywords: rewrote fully-abstract phrase {phrase!r} -> "
            f"{_DEFAULT_ANCHOR!r}"
        )
        return _DEFAULT_ANCHOR
    # Mixed phrase — append an anchor so Pexels gets at least one
    # concrete hint to disambiguate.
    return f"{phrase} screen"


async def keywords_for(topic: str) -> str:
    prompt = f"Topic: {topic}\nVisual keywords:"
    try:
        kw = await llm_service.generate(prompt, SYSTEM)
        kw = kw.strip().strip('"\'').splitlines()[0]
        kw = " ".join(kw.split())[:60]
        if not kw:
            raise ValueError("empty")
        kw = _anchor_if_abstract(kw)
        logger.info(f"Visual keywords: '{topic}' -> '{kw}'")
        return kw
    except Exception as e:
        logger.warning(f"Keyword generation failed ({e}); fallback 'technology abstract'")
        return "technology abstract code on screen"


async def scene_keywords(topic: str, script: str, n: int = 3) -> list:
    """Return list of N visual keyword queries for sequential scenes.

    Biases the LLM toward historically high-retention keywords by injecting
    them as preferred examples (`core.broll_perf.top_keywords()`).
    """
    import json
    import re

    # Pull historically winning keywords (silent fallback if no data yet).
    favored_block = ""
    try:
        from core.broll_perf import top_keywords as _top_kws
        top = _top_kws(n=10)
        if top:
            sample = ", ".join(f'"{k}"' for k in top[:10])
            favored_block = (
                "\nPrefer phrasings similar to these proven-performing queries "
                f"(reuse when topic matches): {sample}.\n"
            )
    except Exception as e:
        logger.debug(f"broll_perf top_keywords unavailable ({e})")

    prompt = (
        f"Topic: {topic}\nScript:\n{script[:1200]}\n"
        f"{favored_block}"
        f"\nReturn JSON array of EXACTLY {n} visual keyword strings, one per scene, in story order."
    )
    try:
        raw = await llm_service.generate(prompt, SYSTEM_SCENES)
        from core.llm_json import loads_lenient
        arr = loads_lenient(raw, default=[])
        kws = [" ".join(str(x).split())[:60] for x in arr if str(x).strip()]
        # Anchor every per-scene keyword so Pexels can't return e.g.
        # "personalized recommendations" → sneaker store (real bug
        # observed on video 103). Cheap O(n) post-pass.
        kws = [_anchor_if_abstract(k) for k in kws]
        if len(kws) < n:
            base = await keywords_for(topic)
            kws += [base] * (n - len(kws))
        logger.info(f"Scene keywords ({len(kws)}): {kws}")
        return kws[:n]
    except Exception as e:
        logger.warning(f"Scene keywords failed ({e}); using single keyword for all")
        base = await keywords_for(topic)
        return [base] * n
