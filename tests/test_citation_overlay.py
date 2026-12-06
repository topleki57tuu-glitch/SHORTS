"""Unit tests for core.citation_overlay."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import citation_overlay as co  # noqa: E402


class _StubClip:
    def __init__(self, frame):
        self.frame = frame
        self.start = 0.0
        self.duration = 0.0

    def set_start(self, t):
        self.start = t
        return self

    def set_duration(self, d):
        self.duration = d
        return self

    def crossfadein(self, _): return self
    def crossfadeout(self, _): return self


def _w(word, start, dur=0.4):
    return {"word": word, "start": start, "end": start + dur}


def test_label_for_wikipedia_url():
    out = co.label_for_source({
        "title": "Transformer (machine learning)",
        "url": "https://ru.wikipedia.org/wiki/Transformer",
    })
    assert "Wikipedia" in out
    assert "Transformer" in out


def test_label_for_habr():
    out = co.label_for_source({
        "title": "Заголовок поста",
        "url": "https://habr.com/ru/post/12345/",
    })
    assert "Habr" in out


def test_label_handles_missing_url():
    out = co.label_for_source({"title": "Some Source"})
    assert "Some Source" in out


def test_label_truncates_long_title_on_word_boundary():
    """Regression: a long Habr title used to render as
    'Habr · Что такое MCP. Как работает килл' — i.e. the [:32] slice
    cut the word 'киллер-функция' mid-letter. Should now cut on a
    space and append an ellipsis."""
    src = {
        "url": "https://habr.com/ru/post/1/",
        "title": "Что такое MCP. Как работает киллер-функция новых LLM",
    }
    out = co.label_for_source(src)
    assert out.startswith("Habr · ")
    # The bug produced "Как работает килл" — assert that mid-word
    # truncation does NOT appear.
    assert "килл" not in out or "киллер" in out, f"mid-word cut: {out!r}"
    # Truncation must be marked with an ellipsis so it doesn't look
    # like an unfinished thought.
    assert out.endswith("…"), f"missing ellipsis: {out!r}"


def test_truncate_words_helper_basic():
    assert co._truncate_words("short", 20) == "short"
    # Word-boundary cut: "one two three" with limit 9 → "one two…"
    assert co._truncate_words("one two three four", 9) == "one two…"
    # Single oversize word: char-cut + ellipsis.
    assert co._truncate_words("abcdefghijk", 6) == "abcde…"
    # Trailing punctuation cleaned before the ellipsis.
    assert co._truncate_words("hello world, comma here", 14) == "hello world…"


def test_tokens_extract_proper_nouns_and_numbers():
    toks = co._tokens_from_text("Google в 2017 представил Transformer", k=5)
    assert "google" in toks
    assert "2017" in toks
    assert "transformer" in toks


def test_find_anchor_for_source_matches_window():
    words = [_w(w, i * 0.5) for i, w in enumerate(
        "В 2017 Google показал новый Transformer и всё".split()
    )]
    tokens = ["google", "2017", "transformer"]
    idx = co.find_anchor_for_source(tokens, words)
    # Anchor should land on or before "Google".
    assert idx is not None
    assert idx <= 4


def test_find_anchor_returns_none_for_unrelated():
    words = [_w(w, i * 0.5) for i, w in enumerate("совсем другой текст здесь".split())]
    tokens = ["wikipedia", "tensorflow", "2017"]
    assert co.find_anchor_for_source(tokens, words) is None


def test_build_overlays_returns_empty_with_no_sources():
    clips = co.build_overlays(
        ImageClip=_StubClip, width=120, height=240,
        duration_s=30.0, sources=[], facts=[], words=[],
    )
    assert clips == []


def test_build_overlays_places_matched_source():
    words = [_w(w, i * 0.4) for i, w in enumerate(
        "Сегодня Google в 2017 представил Transformer и нейросети изменились".split()
    )]
    sources = [{"title": "Transformer", "url": "https://ru.wikipedia.org/wiki/Transformer"}]
    facts = ["Transformer представлен Google в 2017"]
    clips = co.build_overlays(
        ImageClip=_StubClip, width=200, height=400,
        duration_s=30.0, sources=sources, facts=facts, words=words,
    )
    assert len(clips) == 1
    # Anchor lands somewhere inside the spoken passage (index 0..end).
    assert 0.0 <= clips[0].start < 5.0
    assert 0.5 <= clips[0].duration <= 1.5


def test_build_overlays_fallback_when_no_match():
    """Unmatched source should still get a head-of-video citation."""
    words = [_w(w, i * 0.4) for i, w in enumerate("ничего полезного нет здесь".split())]
    sources = [{"title": "Quantum Computing Review",
                "url": "https://habr.com/ru/post/777/"}]
    clips = co.build_overlays(
        ImageClip=_StubClip, width=200, height=400,
        duration_s=30.0, sources=sources, facts=["несвязанный факт"],
        words=words, fallback_first_seconds=4.0,
    )
    assert len(clips) == 1
    assert clips[0].start == 4.0
