"""
Pexels stock video service.
Free API: https://www.pexels.com/api/
Searches for vertical (portrait) HD video and downloads to output/pexels/.
"""

import random
import requests
from config import settings
from core.logger import logger
from core.net_resilience import with_retry
from core.stock_dedup import try_claim
from core.stock_filter import is_semantic_mismatch


class PexelsService:
    """Fetch free stock videos from Pexels."""

    SEARCH_URL = "https://api.pexels.com/videos/search"

    def __init__(self):
        self.output_dir = settings.PROJECT_ROOT / "output" / "pexels"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()

    def _search(self, headers: dict, query: str, portrait: bool = True,
                page: int | None = None) -> list:
        # Page-shuffle: rotating the starting page across requests adds
        # ~25 fresh candidates per page, which after 60 days of dedup
        # claims is the difference between "allowing reuse" and a clean
        # never-shipped clip. We pin to pages 1..3 because Pexels
        # relevance falls off a cliff past that for our typical short
        # query strings.
        if page is None:
            page = random.randint(1, 3)
        params = {"query": query, "size": "medium", "per_page": 25, "page": page}
        if portrait:
            params["orientation"] = "portrait"
        r = with_retry(
            self.session.get,
            self.SEARCH_URL,
            headers=headers,
            params=params,
            timeout=30,
            label="pexels_search",
        )
        r.raise_for_status()
        return r.json().get("videos", [])

    @staticmethod
    def _query_variants(query: str) -> list[str]:
        """Yield progressively-broader query variants of `query`.
        E.g. 'developer coding screen modern' -> ['developer coding screen', 'developer coding', 'developer']."""
        words = [w for w in query.strip().split() if w]
        seen = {query}
        out: list[str] = []
        # Drop trailing words one by one (keeps the most specific noun first).
        for n in range(len(words) - 1, 0, -1):
            v = " ".join(words[:n]).strip()
            if v and v not in seen:
                out.append(v)
                seen.add(v)
        return out

    def fetch(self, query: str, video_id: int, suffix: str = "") -> str:
        """Search Pexels by query, download first suitable vertical clip; return path.
        Tries broader keyword variants if all top results have been used recently."""
        if not settings.PEXELS_API_KEY:
            raise RuntimeError("PEXELS_API_KEY not set in .env")

        headers = {"Authorization": settings.PEXELS_API_KEY}

        attempts: list[tuple[str, list]] = []  # (query_used, videos)
        # Primary query (portrait first, then any orientation).
        logger.info(f"Pexels: searching '{query}'")
        videos = self._search(headers, query, portrait=True)
        if not videos:
            videos = self._search(headers, query, portrait=False)
        if videos:
            attempts.append((query, videos))

        def _filter_mismatches(pool: list, q: str) -> list:
            """Strip results whose tags look like an off-topic homonym match
            for ``q`` (e.g. Pexels returning snake footage for 'Python')."""
            kept = [v for v in pool
                    if not is_semantic_mismatch(q, v.get("tags") or v.get("user", {}).get("name"))]
            dropped = len(pool) - len(kept)
            if dropped:
                logger.info(
                    f"Pexels: stock_filter dropped {dropped}/{len(pool)} "
                    f"semantically-mismatched candidates for '{q}'"
                )
            return kept

        chosen = None
        chosen_query = query
        # Try the primary query, then broader variants. ``try_claim`` is
        # atomic: it picks the first un-used candidate AND marks it as
        # used under a single lock, so parallel B-roll fetches racing
        # on the same top result will pick different clips. The
        # semantic filter runs FIRST so we don't waste a claim on a
        # snake clip when we asked for Python.
        # Try top-8 first (relevance-prioritised), then go DEEPER into
        # the same result set (positions 8..25) before declaring failure.
        # The 60-day dedup TTL plus narrow LLM queries makes the same
        # top-8 results recur across many videos — we kept hitting
        # "allowing reuse" for clips that had a perfectly-good 9th-15th
        # neighbour we never tried. Two-tier search closes that gap
        # without sacrificing relevance ranking for the typical case.
        def _try_pool(pool: list, q: str):
            top = _filter_mismatches(pool, q)
            cand_ids = [v.get("id") for v in top]
            claimed = try_claim("pexels", cand_ids)
            if claimed is None:
                return None
            return next((v for v in top if v.get("id") == claimed), None)

        # Phase 1 — primary query: top-8, then deeper 8..25.
        for q, vids in attempts:
            chosen = _try_pool(vids[: min(8, len(vids))], q)
            if chosen is not None:
                chosen_query = q
                break
            chosen = _try_pool(vids[8: min(25, len(vids))], q)
            if chosen is not None:
                logger.info(f"Pexels: deeper-pool hit for '{q}' (positions 8..25)")
                chosen_query = q
                break

        if chosen is None and attempts:
            # Phase 2 — broader variants, again top-8 then deep.
            for variant in self._query_variants(query):
                logger.info(f"Pexels: broadening '{query}' -> '{variant}'")
                v_videos = self._search(headers, variant, portrait=True)
                if not v_videos:
                    continue
                chosen = _try_pool(v_videos[: min(8, len(v_videos))], variant)
                if chosen is None:
                    chosen = _try_pool(v_videos[8: min(25, len(v_videos))], variant)
                if chosen is not None:
                    chosen_query = variant
                    break

        if chosen is None and attempts:
            # Phase 3 — re-search the primary query on a different page.
            # Still cheap (one HTTP call), often unlocks 25 fresh ids.
            try:
                alt_page = random.choice([2, 3, 4, 5])
                logger.info(f"Pexels: page-rotate for '{query}' page={alt_page}")
                alt_videos = self._search(headers, query, portrait=True, page=alt_page)
                if alt_videos:
                    chosen = _try_pool(alt_videos[: min(15, len(alt_videos))], query)
                    if chosen is not None:
                        chosen_query = query
            except Exception as e:
                logger.debug(f"Pexels: page-rotate fallback failed ({e})")

        if chosen is None:
            # Last resort: re-use the best clip from the original query
            # (still a valid video, just one we've shipped before).
            if not attempts:
                raise RuntimeError(f"No Pexels videos found for: {query}")
            q, vids = attempts[0]
            logger.info(f"Pexels: no fresh clips for '{q}' or its variants; allowing reuse")
            chosen = random.choice(vids[: min(8, len(vids))])
            chosen_query = q

        videos = [chosen]  # downstream code only needs the chosen one

        # Pick best video file: prefer HD vertical, fallback to highest portrait or any
        files = chosen.get("video_files", [])
        portrait = [f for f in files if (f.get("height") or 0) > (f.get("width") or 1)]
        candidates = portrait or files
        # Prefer ~1080p
        candidates.sort(
            key=lambda f: abs((f.get("height") or 0) - 1080)
        )
        target = candidates[0]
        url = target["link"]

        out_path = self.output_dir / f"pexels_{video_id}{suffix}.mp4"
        logger.info(
            f"Pexels: downloading {target.get('width')}x{target.get('height')} -> {out_path.name}"
        )
        # Pexels CDN (videos.pexels.com) rejects default python-requests UA with 403.
        # Use a browser-like UA + Referer; do NOT send the API Authorization header here
        # (CDN treats authenticated downloads as hotlink abuse).
        download_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.pexels.com/",
            "Accept": "video/mp4,video/*;q=0.9,*/*;q=0.8",
        }
        def _download():
            with self.session.get(url, headers=download_headers, stream=True, timeout=120) as resp:
                resp.raise_for_status()
                with open(out_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        f.write(chunk)

        with_retry(_download, label="pexels_download")

        return str(out_path)


pexels_service = PexelsService()
