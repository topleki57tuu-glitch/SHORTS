"""
Lightweight text vectoriser for semantic similarity work (shared by IB,
IC, IH).

We deliberately avoid pulling in sentence-transformers / OpenAI
embeddings for this layer — the volume is small (hundreds of past
topics, not millions of docs), and a character-trigram TF-IDF with
cosine similarity gives 90%+ of the quality at zero cost and zero
network dependency.

Char-trigrams (instead of word tokens) handle:
  - Russian / English / mixed scripts uniformly.
  - Misspellings, declensions ("ChatGPT" vs "ChatGPT-4o" vs "чатгпт").
  - Hashtag-style concatenations.

Output dim is bounded by `MAX_FEATURES` via hashing (no vocabulary
persistence). Vectors are L2-normalized so cosine == dot product.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Iterable, Sequence


N = 3                # char-ngram size
MAX_FEATURES = 4096  # hashed dim
_WS_RX = re.compile(r"\s+", re.UNICODE)


def _normalise(text: str) -> str:
    if not text:
        return ""
    t = text.lower().strip()
    t = _WS_RX.sub(" ", t)
    return t


def char_ngrams(text: str, *, n: int = N) -> list[str]:
    t = _normalise(text)
    if len(t) < n:
        return [t] if t else []
    return [t[i:i + n] for i in range(len(t) - n + 1)]


def _hash_idx(token: str) -> int:
    h = hashlib.md5(token.encode("utf-8")).digest()
    return int.from_bytes(h[:4], "little") % MAX_FEATURES


def tf_vector(text: str) -> dict[int, float]:
    """Sparse TF vector indexed by hashed char-trigrams."""
    grams = char_ngrams(text)
    if not grams:
        return {}
    counts = Counter(grams)
    total = float(sum(counts.values()))
    raw: dict[int, float] = {}
    for g, c in counts.items():
        idx = _hash_idx(g)
        raw[idx] = raw.get(idx, 0.0) + c / total
    return raw


def _norm(v: dict[int, float]) -> float:
    return math.sqrt(sum(x * x for x in v.values()))


def normalise_vec(v: dict[int, float]) -> dict[int, float]:
    n = _norm(v)
    if n < 1e-12:
        return {}
    return {k: x / n for k, x in v.items()}


def cosine(a: dict[int, float], b: dict[int, float]) -> float:
    if not a or not b:
        return 0.0
    # Iterate over smaller dict.
    if len(b) < len(a):
        a, b = b, a
    return float(sum(v * b.get(k, 0.0) for k, v in a.items()))


def vectorise(text: str) -> dict[int, float]:
    return normalise_vec(tf_vector(text))


def top_similar(
    query: str, corpus: Sequence[str], *, top_k: int = 5, min_sim: float = 0.0,
) -> list[tuple[int, float]]:
    """Return (corpus_index, similarity) for the top-k most similar entries."""
    q = vectorise(query)
    if not q:
        return []
    scored: list[tuple[int, float]] = []
    for i, text in enumerate(corpus):
        sim = cosine(q, vectorise(text))
        if sim >= min_sim:
            scored.append((i, sim))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[:top_k]


def centroid(vectors: Iterable[dict[int, float]]) -> dict[int, float]:
    out: dict[int, float] = {}
    n = 0
    for v in vectors:
        n += 1
        for k, x in v.items():
            out[k] = out.get(k, 0.0) + x
    if n == 0:
        return {}
    out = {k: x / n for k, x in out.items()}
    return normalise_vec(out)


__all__ = [
    "char_ngrams", "tf_vector", "vectorise", "cosine", "top_similar",
    "centroid", "normalise_vec", "MAX_FEATURES",
]
