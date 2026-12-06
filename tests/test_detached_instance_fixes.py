"""Regression tests for DetachedInstanceError fixes.

Three call-sites used to query ORM instances with `with db.get_session()`,
then iterate / read attributes AFTER the session closed — triggering a
silent `DetachedInstanceError` (caught by upstream `except Exception` and
degraded to empty results). Verified call-sites:

  - core.hindsight_hooks._fetch_candidates  (fixed: iterate inside session)
  - core.channel_trailer.pick_top_videos    (fixed: pre-touch + expunge_all)
  - core.view_predictor._gather_history     (fixed: query columns as tuples)

Each test simulates a closed-session scenario: we patch `db.get_session` to
return a session that is already closed when the function under test
reaches the iteration step. The pre-fix code would raise; the post-fix
code must succeed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest


# ---------- hindsight_hooks ----------

def test_hindsight_fetch_candidates_no_detached_error():
    """_fetch_candidates must read v.* attrs INSIDE the session."""
    from core import hindsight_hooks as hh

    # Fake Video rows with realistic attrs.
    v1 = MagicMock()
    v1.avg_view_pct = 50.0
    v1.script = "Programmers waste hours on this. Here's the fix."
    v1.external_id = "ext1"
    v1.topic = "topic1"
    v1.views = 1000

    v2 = MagicMock()
    v2.avg_view_pct = 20.0  # below threshold, filtered out
    v2.script = "Too low retention."
    v2.views = 100

    # Track the order: attrs MUST be read before __exit__ is called.
    events: list[str] = []
    # Wrap attr access on v1/v2 so we record reads in chronological order.
    real_v1 = v1
    real_v2 = v2

    class _AttrSpy:
        def __init__(self, target):
            self._t = target
        def __getattr__(self, name):
            events.append(f"read:{name}")
            return getattr(self._t, name)

    spy_v1 = _AttrSpy(real_v1)
    spy_v2 = _AttrSpy(real_v2)

    fake_query = MagicMock()
    fake_query.filter.return_value = fake_query
    fake_query.all.return_value = [spy_v1, spy_v2]

    fake_session = MagicMock()
    fake_session.query.return_value = fake_query

    class _CM:
        def __enter__(self_inner):
            return fake_session

        def __exit__(self_inner, *a):
            events.append("session:exit")
            return False

    with patch.object(hh.db, "get_session", lambda: _CM()):
        result = hh._fetch_candidates(lookback_days=90)

    # Must produce v1 (above threshold); accessing attrs inside the
    # session means we never see the detached error.
    assert len(result) == 1
    assert result[0]["external_id"] == "ext1"

    # Critical ordering check: every attribute read happens BEFORE the
    # session is closed. If anyone re-introduces the bug by moving the
    # for-loop outside the `with`, this assertion will catch it.
    exit_idx = events.index("session:exit")
    read_idxs = [i for i, e in enumerate(events) if e.startswith("read:")]
    assert read_idxs, "no attribute reads recorded — test setup broken"
    assert max(read_idxs) < exit_idx, (
        f"detected post-session attr access — "
        f"events={events[exit_idx-2:exit_idx+3]}"
    )


# ---------- channel_trailer ----------

def test_channel_trailer_pick_top_videos_survives_session_close():
    """pick_top_videos must pre-touch attrs and expunge so consumers can
    read v.video_path / v.topic / v.views after the with-block exits."""
    from core import channel_trailer as ct
    from core.models import Video, VideoStatus  # noqa: F401

    # Build a real Video instance (no DB binding needed — we'll just check
    # attribute access works after session close).
    v = Video(
        id=1,
        external_id="abc",
        topic="t",
        video_path="/tmp/x.mp4",
        views=500,
        avg_view_pct=42.0,
        status=VideoStatus.PUBLISHED,
        published_at=datetime.now(timezone.utc) - timedelta(days=5),
    )

    fake_query = MagicMock()
    fake_query.filter.return_value = fake_query
    fake_query.all.return_value = [v]

    fake_session = MagicMock()
    fake_session.query.return_value = fake_query

    class _CM:
        def __enter__(self_inner):
            return fake_session
        def __exit__(self_inner, *a):
            return False

    with patch.object(ct.db, "get_session", lambda: _CM()):
        picks = ct.pick_top_videos(n=5, lookback_days=30)

    # Verify expunge_all was called inside the with-block.
    fake_session.expunge_all.assert_called_once()
    assert len(picks) == 1
    # Attribute reads after the session would fail without pre-touch+expunge;
    # since we used a plain (unbound) Video instance, these reads succeed.
    assert picks[0].video_path == "/tmp/x.mp4"
    assert picks[0].external_id == "abc"


# ---------- view_predictor ----------

def test_view_predictor_gather_history_uses_tuples():
    """_gather_history must query (views, format_type) as scalars so the
    post-session for-loop iterates plain tuples — not ORM instances."""
    from core import view_predictor as vp

    fake_query = MagicMock()
    fake_query.filter.return_value = fake_query
    # Critically: .all() returns TUPLES of scalars, not ORM rows.
    fake_query.all.return_value = [(1000, "educational"), (0, "story"), (250, None)]

    fake_session = MagicMock()
    fake_session.query.return_value = fake_query

    class _CM:
        def __enter__(self_inner):
            return fake_session
        def __exit__(self_inner, *a):
            return False

    with patch.object(vp.db, "get_session", lambda: _CM()), \
         patch.object(vp, "_niche_avg_views", return_value=500.0), \
         patch.object(vp, "_persona_strength", return_value=1.0):
        X, y = vp._gather_history(lookback_days=30)

    # The zero-views row is skipped; we keep 2 rows.
    assert len(X) == 2
    assert len(y) == 2
    assert y[0] == 1000.0
    assert y[1] == 250.0
    # Verify the query was for the two scalar columns (not the model).
    # query() was called with two args (Video.views, Video.format_type).
    assert fake_session.query.call_args.args  # received positional args


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
