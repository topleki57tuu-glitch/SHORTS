"""Unit tests for core.auto_remix."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import auto_remix  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(auto_remix, "QUEUE_PATH", tmp_path / "queue.yaml")
    monkeypatch.setattr(auto_remix, "LOG_PATH", tmp_path / "log.yaml")
    yield


def test_enqueue_and_consume_roundtrip():
    auto_remix.enqueue(7, "Новая тема ремикса")
    assert auto_remix.queue_size() == 1
    cfg = auto_remix.consume()
    assert cfg is not None
    assert cfg["topic"] == "Новая тема ремикса"
    assert cfg["_remix_of"] == 7
    assert auto_remix.queue_size() == 0


def test_enqueue_skips_duplicates():
    auto_remix.enqueue(1, "X")
    auto_remix.enqueue(2, "X")
    assert auto_remix.queue_size() == 1


def test_enqueue_logs_parent():
    auto_remix.enqueue(99, "Тема")
    log = auto_remix._load_log()
    assert "99" in log["remixed"]


def test_consume_empty_returns_none():
    assert auto_remix.consume() is None


def test_find_top_performers_filters_by_views(monkeypatch):
    """Stub the DB session to return synthetic rows."""
    from datetime import datetime, timezone

    class _StubSession:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args):
            self._args = args
            return self
        def filter(self, *a, **kw): return self
        def all(self):
            now = datetime.now(timezone.utc)
            # (id, topic, script, views, retention_pct, published_at)
            return [
                (1, "Hot topic A", "scr A", 5000, 70.0, now),
                (2, "Cold topic", "scr B", 10, 5.0, now),     # filtered: views < 100
                (3, "Hot topic B", "scr C", 2000, 80.0, now),
                (4, "[remix] Already a remix", "scr D", 9999, 90.0, now),  # filtered: tag
            ]

    class _StubDB:
        def get_session(self): return _StubSession()

    monkeypatch.setattr(auto_remix, "db", _StubDB())
    top = auto_remix.find_top_performers(window_days=14, top_k=5, min_views=100)
    ids = [t["video_id"] for t in top]
    assert 1 in ids
    assert 3 in ids
    assert 2 not in ids
    assert 4 not in ids
    # Sorted by score desc.
    assert top[0]["score"] >= top[-1]["score"]


def test_find_top_performers_excludes_already_remixed(monkeypatch):
    from datetime import datetime, timezone

    # Pre-mark video 1 as already remixed.
    auto_remix.enqueue(1, "first remix")  # pollutes log
    # Drain queue but keep log.
    auto_remix.consume()

    class _StubSession:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return self
        def filter(self, *a, **kw): return self
        def all(self):
            now = datetime.now(timezone.utc)
            return [(1, "T1", "s", 1000, 60.0, now),
                    (2, "T2", "s", 1000, 60.0, now)]

    class _StubDB:
        def get_session(self): return _StubSession()

    monkeypatch.setattr(auto_remix, "db", _StubDB())
    top = auto_remix.find_top_performers(window_days=14, top_k=5, min_views=100)
    ids = [t["video_id"] for t in top]
    assert 1 not in ids
    assert 2 in ids


@pytest.mark.asyncio
async def test_generate_remix_topic_uses_llm(monkeypatch):
    class _StubLLM:
        async def generate(self, prompt, system):
            return "Свежий угол на тему X"
    import core.llm_service as ls
    monkeypatch.setattr(ls, "llm_service", _StubLLM())
    out = await auto_remix.generate_remix_topic("Старая тема", "скрипт")
    assert "Свежий угол" in out


@pytest.mark.asyncio
async def test_maybe_enqueue_remixes_end_to_end(monkeypatch):
    monkeypatch.setattr(
        auto_remix, "find_top_performers",
        lambda **kw: [{"video_id": 10, "topic": "T", "script": "S",
                       "views": 1000, "retention": 70.0, "score": 700.0}],
    )

    async def _gen(*a, **kw):
        return "Remix angle"
    monkeypatch.setattr(auto_remix, "generate_remix_topic", _gen)

    out = await auto_remix.maybe_enqueue_remixes(max_per_run=1)
    assert len(out) == 1
    assert auto_remix.queue_size() == 1
    cfg = auto_remix.consume()
    assert cfg["_remix_of"] == 10


@pytest.mark.asyncio
async def test_maybe_enqueue_skips_when_no_top(monkeypatch):
    monkeypatch.setattr(auto_remix, "find_top_performers", lambda **kw: [])
    out = await auto_remix.maybe_enqueue_remixes(max_per_run=2)
    assert out == []
