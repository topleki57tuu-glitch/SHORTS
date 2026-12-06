"""Regression: topic_queue.get_next must honour ``exclude`` so the scheduler
doesn't loop on the same off-niche candidate.

Bug history (2026-05): when niche_filter rejected the first queued topic,
the scheduler called ``get_next()`` again expecting a different one — but
the function had no memory of the rejected topic, returned the same string
five times in a row, burned the retry budget, and the batch tick produced
zero tasks. This forced the user to manually edit NICHE_KEYWORDS in .env
just to unstick the pipeline.
"""
from __future__ import annotations

from pathlib import Path
import yaml

import pytest

from core.topic_queue import TopicQueue


@pytest.fixture
def queue_with_three_topics(tmp_path, monkeypatch):
    """Builds a TopicQueue backed by a temp YAML file and an empty DB."""
    yaml_path = tmp_path / "topics_queue.yaml"
    payload = {"topics": [
        {"topic": "Topic A — first in queue"},
        {"topic": "Topic B — second"},
        {"topic": "Topic C — third"},
    ]}
    yaml_path.write_text(yaml.safe_dump(payload), encoding="utf-8")

    q = TopicQueue()
    q.path = yaml_path

    # Stub DB: no videos used yet, no semantic dup matches.
    monkeypatch.setattr(
        "core.topic_queue.db.get_session",
        lambda: _NullSession(),
    )
    monkeypatch.setattr(
        "core.topic_dedup.is_duplicate",
        lambda topic, used: (False, "", 0.0),
    )
    return q


class _NullSession:
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def query(self, *a, **kw):
        return self
    def order_by(self, *a, **kw):
        return self
    def first(self):
        return None
    def all(self):
        return []


def test_get_next_returns_first_when_exclude_empty(queue_with_three_topics):
    t = queue_with_three_topics.get_next()
    assert t["topic"].startswith("Topic A")


def test_get_next_skips_excluded_topic(queue_with_three_topics):
    """When caller has already rejected Topic A this tick, queue must
    advance to Topic B instead of handing back A again."""
    t = queue_with_three_topics.get_next(
        exclude={"Topic A — first in queue"},
    )
    assert t["topic"].startswith("Topic B"), (
        "exclude was ignored — caller will loop on the same rejected topic"
    )


def test_scheduler_loop_walks_down_queue(queue_with_three_topics):
    """Simulate the scheduler's retry loop: every candidate is rejected
    by niche_filter. After 3 iterations all 3 topics must have been
    surfaced exactly once and the next call must return None (drained)."""
    q = queue_with_three_topics
    seen: set[str] = set()
    surfaced: list[str] = []
    for _ in range(5):
        cand = q.get_next(exclude=seen)
        if cand is None:
            break
        seen.add(cand["topic"])
        surfaced.append(cand["topic"])

    assert len(surfaced) == 3, (
        f"expected to surface all 3 distinct topics, got {len(surfaced)}: {surfaced}"
    )
    assert len(set(surfaced)) == 3, "scheduler saw the same topic twice"


# -----------------------------------------------------------------------------
# Regression: peek_next (used to fill the outro "Дальше: ..." teaser) must
# rotate across consecutive videos. Pre-fix it always returned ``fresh[1]``,
# so dozens of videos in a row teased the same upcoming topic — exactly
# what the user reported in screenshots of video_110.mp4 / video_111.mp4
# both showing "Почему f-strings быстрее .format() в Python".
# -----------------------------------------------------------------------------

def test_peek_next_rotates_with_seed(queue_with_three_topics):
    """Different ``seed`` values (different video.id) must yield a
    teaser drawn from across the fresh pool, not the same row every
    time."""
    q = queue_with_three_topics
    teasers = {q.peek_next(seed=i)["topic"] for i in range(20)}
    # 3 fresh topics; rotation should surface all of them.
    assert len(teasers) == 3, (
        f"peek_next did not rotate — got {len(teasers)} distinct "
        f"teaser(s) across 20 different seeds: {teasers}"
    )


def test_peek_next_excludes_current_topic(queue_with_three_topics):
    """If we're rendering Topic A, the teaser must not advertise A
    (would look broken: viewer swipes up and lands on the same)."""
    q = queue_with_three_topics
    for seed in range(15):
        cand = q.peek_next(exclude_topic="Topic A — first in queue", seed=seed)
        assert cand is not None
        assert not cand["topic"].startswith("Topic A"), (
            f"peek_next leaked the excluded topic at seed={seed}: {cand}"
        )


def test_peek_next_idempotent_for_same_seed(queue_with_three_topics):
    """Same seed (re-render of same video.id) must yield the same
    teaser so retries don't change the outro card."""
    q = queue_with_three_topics
    a = q.peek_next(seed=42)
    b = q.peek_next(seed=42)
    assert a == b


def test_peek_next_empty_queue_returns_none(tmp_path, monkeypatch):
    yaml_path = tmp_path / "topics_queue.yaml"
    yaml_path.write_text(yaml.safe_dump({"topics": []}), encoding="utf-8")
    q = TopicQueue()
    q.path = yaml_path
    monkeypatch.setattr(
        "core.topic_queue.db.get_session",
        lambda: _NullSession(),
    )
    assert q.peek_next(seed=1) is None
