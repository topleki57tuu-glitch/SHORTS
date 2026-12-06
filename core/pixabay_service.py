"""
Pixabay stock video service. Free API: https://pixabay.com/api/docs/#api_videos
"""

import random
import requests
from config import settings
from core.logger import logger
from core.net_resilience import with_retry
from core.stock_dedup import try_claim
from core.stock_filter import is_semantic_mismatch


class PixabayService:
    SEARCH_URL = "https://pixabay.com/api/videos/"

    def __init__(self):
        self.output_dir = settings.PROJECT_ROOT / "output" / "pixabay"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()

    def _search(self, query: str, page: int | None = None) -> list:
        # Page-rotate (1..2) for variety — Pixabay's free tier caps at 200
        # results per query but the top-25 dominate dedup hits. Sampling
        # page=2 every other call unlocks 25 fresh ids per scene.
        if page is None:
            page = random.randint(1, 2)
        params = {
            "key": settings.PIXABAY_API_KEY,
            "q": query,
            "per_page": 25,
            "page": page,
            "safesearch": "true",
        }
        r = with_retry(
            self.session.get,
            self.SEARCH_URL,
            params=params,
            timeout=30,
            label="pixabay_search",
        )
        r.raise_for_status()
        return r.json().get("hits", [])

    @staticmethod
    def _query_variants(query: str) -> list[str]:
        words = [w for w in query.strip().split() if w]
        seen = {query}
        out: list[str] = []
        for n in range(len(words) - 1, 0, -1):
            v = " ".join(words[:n]).strip()
            if v and v not in seen:
                out.append(v)
                seen.add(v)
        return out

    def fetch(self, query: str, video_id: int, suffix: str = "") -> str:
        if not settings.PIXABAY_API_KEY:
            raise RuntimeError("PIXABAY_API_KEY not set")

        logger.info(f"Pixabay: searching '{query}'")
        hits = self._search(query)
        if not hits:
            raise RuntimeError(f"No Pixabay videos for: {query}")

        # Atomic check+claim under one lock — keeps parallel B-roll
        # fetches from racing on the same top result (see
        # ``core.stock_dedup.try_claim`` for the full rationale and
        # the stress test that proves the race goes away). We also
        # pre-filter on semantic mismatches so we don't waste a claim
        # on, say, a snake clip when the query was 'Python'.
        def _claim_from_pool(pool, q: str):
            kept = [h for h in pool if not is_semantic_mismatch(q, h.get("tags"))]
            cand_ids = [h.get("id") for h in kept]
            claimed = try_claim("pixabay", cand_ids)
            if claimed is None:
                return None
            return next((h for h in kept if h.get("id") == claimed), None)

        def _claim_two_tier(pool, q: str = query):
            # Top-8 (relevance) first; on miss go deeper into 8..25 of
            # the same result page before declaring failure. With a
            # 60-day dedup TTL and narrow LLM queries, neighbours at
            # positions 9..15 are almost always still fresh.
            top = pool[: min(8, len(pool))]
            hit = _claim_from_pool(top, q)
            if hit is not None:
                return hit
            deep = pool[8: min(25, len(pool))]
            if deep:
                hit = _claim_from_pool(deep, q)
                if hit is not None:
                    logger.info(f"Pixabay: deeper-pool hit for '{q}' (positions 8..25)")
                    return hit
            return None

        chosen = _claim_two_tier(hits)
        if chosen is None:
            for variant in self._query_variants(query):
                logger.info(f"Pixabay: broadening '{query}' -> '{variant}'")
                v_hits = self._search(variant)
                if not v_hits:
                    continue
                chosen = _claim_two_tier(v_hits, variant)
                if chosen is not None:
                    break

        if chosen is None:
            # Page-rotate before declaring reuse — 25 fresh ids per page.
            try:
                alt_page = random.choice([2, 3])
                logger.info(f"Pixabay: page-rotate for '{query}' page={alt_page}")
                alt_hits = self._search(query, page=alt_page)
                if alt_hits:
                    chosen = _claim_two_tier(alt_hits, query)
            except Exception as e:
                logger.debug(f"Pixabay: page-rotate fallback failed ({e})")

        if chosen is None:
            logger.info(f"Pixabay: no fresh clips for '{query}' or variants; allowing reuse")
            chosen = random.choice(hits[: min(8, len(hits))])
        videos = chosen.get("videos", {})
        # Prefer medium/large; pick whichever exists
        for size in ("large", "medium", "small", "tiny"):
            if size in videos and videos[size].get("url"):
                meta = videos[size]
                break
        else:
            raise RuntimeError("No usable video file in Pixabay response")

        url = meta["url"]
        out_path = self.output_dir / f"pixabay_{video_id}{suffix}.mp4"
        logger.info(
            f"Pixabay: downloading {meta.get('width')}x{meta.get('height')} -> {out_path.name}"
        )
        def _download():
            with self.session.get(url, stream=True, timeout=120) as resp:
                resp.raise_for_status()
                with open(out_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        f.write(chunk)

        with_retry(_download, label="pixabay_download")
        return str(out_path)


pixabay_service = PixabayService()
