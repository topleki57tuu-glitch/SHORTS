"""Regression tests for round-2 DetachedInstance fixes.

Round 1 covered ``hindsight_hooks``, ``channel_trailer``, ``view_predictor``.
Round 2 covers two more sites that surfaced from production logs:

  - ``core.comment_pin._eligible_videos`` — was returning detached
    ``Video`` ORM rows; the caller iterated them and accessed
    ``v.external_id`` after session close. Fixed by materialising plain
    ``str`` ids inside the ``with`` block.

  - ``core.sponsor_slot.list_ready`` — was running ``evaluate_video`` on
    detached rows after the session was closed. Fixed by moving the
    evaluate call inside the ``with`` block (returns plain dicts).

Also covers Bug B — ``core.youtube_analytics.get_client`` is now a
public accessor that returns ``None`` on failure instead of raising
``ImportError`` from ``core.revenue_tracker``.
"""
from __future__ import annotations

import inspect
from unittest.mock import MagicMock, patch

import pytest


# ─────────────── comment_pin._eligible_videos ─────────────────────────────

def test_eligible_videos_returns_strings_not_orm(tmp_path, monkeypatch):
    """The function must return a list of plain strings (external_ids).

    If a future refactor accidentally returns ORM ``Video`` objects again,
    callers will hit DetachedInstanceError on iteration. The type-check
    below is the cheapest possible regression guard.
    """
    from core import comment_pin

    # Patch the session: yield two fake "rows" (Row tuples → 1-element).
    fake_rows = [("ext_alpha",), ("ext_beta",), ("ext_gamma",)]

    class _FakeQuery:
        def __init__(self, rows): self._rows = rows
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def all(self): return self._rows

    class _FakeSession:
        def query(self, *a, **k): return _FakeQuery(fake_rows)
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(comment_pin.db, "get_session", lambda: _FakeSession())
    monkeypatch.setattr(comment_pin, "_already_pinned", lambda _id: False)

    out = comment_pin._eligible_videos(age_hours=24, limit=10)
    assert all(isinstance(x, str) for x in out), \
        "must return plain strings — no ORM objects can leak the session"
    assert out == ["ext_alpha", "ext_beta", "ext_gamma"]


def test_eligible_videos_filters_already_pinned(monkeypatch):
    from core import comment_pin

    fake_rows = [("a",), ("b",), ("c",)]

    class _FakeQuery:
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def all(self): return fake_rows

    class _FakeSession:
        def query(self, *a, **k): return _FakeQuery()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(comment_pin.db, "get_session", lambda: _FakeSession())
    monkeypatch.setattr(comment_pin, "_already_pinned",
                        lambda eid: eid == "b")  # b is already pinned

    out = comment_pin._eligible_videos(age_hours=24, limit=10)
    assert out == ["a", "c"]


def test_run_pin_pass_iterates_strings(monkeypatch):
    """Drive the full pin pass with stub deps. Verifies callers handle
    the new ``list[str]`` contract correctly (no AttributeError on
    ``.external_id``)."""
    import asyncio
    from core import comment_pin

    monkeypatch.setattr(
        comment_pin, "_eligible_videos",
        lambda *a, **k: ["ext_xyz"],
    )
    monkeypatch.setattr(comment_pin, "_fetch_youtube_client",
                        lambda: MagicMock())
    monkeypatch.setattr(
        comment_pin, "_list_top_comments",
        lambda yt, vid: [{
            "snippet": {
                "topLevelComment": {
                    "id": "c123",
                    "snippet": {
                        "textOriginal": "great content",
                        "likeCount": 50,
                        "authorChannelId": {"value": "viewer"},
                    },
                },
                "totalReplyCount": 1,
            },
        }],
    )
    monkeypatch.setattr(comment_pin, "_pin_comment", lambda yt, cid: True)
    pin_records: list[tuple] = []
    monkeypatch.setattr(
        comment_pin, "_record_pin",
        lambda vid, cid, score: pin_records.append((vid, cid, score)),
    )

    result = asyncio.run(comment_pin.run_pin_pass())
    assert result == 1
    # The video id passed to _record_pin must be the plain string from
    # _eligible_videos — proves run_pin_pass is no longer using
    # ``v.external_id``.
    assert pin_records == [("ext_xyz", "c123", 50 + 2 * 1)]


# ─────────────── sponsor_slot.list_ready ──────────────────────────────────

def test_list_ready_evaluates_inside_session(monkeypatch):
    """The fix moves ``evaluate_video`` calls INSIDE the with-block.
    We verify by recording when ``evaluate_video`` is called relative to
    the session lifecycle.
    """
    from core import sponsor_slot

    call_log: list[str] = []

    fake_rows = [MagicMock(name="v1"), MagicMock(name="v2")]

    class _FakeQuery:
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def all(self): return fake_rows

    class _FakeSession:
        def query(self, *a, **k): return _FakeQuery()
        def __enter__(self):
            call_log.append("session_open")
            return self
        def __exit__(self, *a):
            call_log.append("session_close")
            return False

    monkeypatch.setattr(sponsor_slot.db, "get_session",
                        lambda: _FakeSession())

    def _stub_evaluate(v, *, thresholds):
        call_log.append("evaluate")
        return {"video_id": "x", "topic": "t", "views": 1000,
                "retention_pct": 50.0, "engagement_pct": 5.0,
                "brand_risk": 0.1, "checks": {}, "ready": True}

    monkeypatch.setattr(sponsor_slot, "evaluate_video", _stub_evaluate)

    sponsor_slot.list_ready()

    # Required ordering: open → evaluate (×N) → close.
    assert call_log[0] == "session_open"
    assert call_log[-1] == "session_close"
    eval_indices = [i for i, e in enumerate(call_log) if e == "evaluate"]
    assert eval_indices, "evaluate_video must be called"
    for idx in eval_indices:
        assert 0 < idx < len(call_log) - 1, (
            f"evaluate_video must be called INSIDE the session "
            f"(open at 0, close at last); got call_log={call_log}"
        )


def test_persist_snapshot_does_not_raise_on_empty_db(tmp_path, monkeypatch):
    """End-to-end smoke: ``persist_snapshot`` must complete cleanly even
    when the DB returns zero rows (was previously masked by the
    DetachedInstance error)."""
    from core import sponsor_slot

    class _EmptyQuery:
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def all(self): return []

    class _FakeSession:
        def query(self, *a, **k): return _EmptyQuery()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(sponsor_slot.db, "get_session",
                        lambda: _FakeSession())
    monkeypatch.setattr(sponsor_slot, "LOG_PATH",
                        tmp_path / "sponsor_ready.yaml")

    n = sponsor_slot.persist_snapshot()
    assert n == 0
    assert (tmp_path / "sponsor_ready.yaml").exists()


# ─────────────── youtube_analytics.get_client (Bug B) ─────────────────────

def test_get_client_is_callable_and_returns_none_on_failure():
    """The public accessor must exist (not raise ImportError) and must
    return ``None`` when underlying ``_service()`` raises. This is the
    contract ``revenue_tracker._get_analytics_client`` relies on."""
    from core import youtube_analytics

    assert hasattr(youtube_analytics, "get_client")
    assert callable(youtube_analytics.get_client)

    with patch.object(youtube_analytics, "_service",
                      side_effect=RuntimeError("creds missing")):
        out = youtube_analytics.get_client()
    assert out is None, "must swallow exceptions, not propagate"


def test_get_client_returns_service_on_success():
    from core import youtube_analytics

    fake_service = object()
    with patch.object(youtube_analytics, "_service",
                      return_value=fake_service):
        out = youtube_analytics.get_client()
    assert out is fake_service


def test_revenue_tracker_can_import_get_client():
    """Static check: the import that previously raised ImportError now
    resolves, exercising the integration end-to-end."""
    from core.revenue_tracker import _get_analytics_client

    # Just calling it must not raise. With no creds it returns None,
    # but it absolutely must not raise ImportError on the import line.
    out = _get_analytics_client()
    assert out is None or out is not None  # i.e., no exception


# ─────────────── meta-test: function is still async-compatible ────────────

def test_run_pin_pass_is_async():
    """If someone accidentally drops the ``async`` keyword, this fires."""
    from core.comment_pin import run_pin_pass
    assert inspect.iscoroutinefunction(run_pin_pass)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
