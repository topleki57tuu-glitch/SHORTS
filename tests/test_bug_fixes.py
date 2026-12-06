"""Regression tests for bugs found during the 2026-05-24 stability audit.

Each test pins a real, log-evidenced bug:

  - ``comment_pin._fetch_youtube_client`` called the non-existent
    ``YouTubePublisher.get_authenticated_service``. Every comment-pin
    job emitted ``AttributeError`` and silently no-op'd.
  - ``ops_dashboard._publishing_section`` and ``_performance_section``
    iterated ORM instances AFTER the session closed, raising
    ``Instance is not bound to a Session; attribute refresh
    operation cannot proceed`` once a day.

These tests would FAIL against the pre-fix code; they exist to keep
the regressions from quietly returning.
"""
from __future__ import annotations

import inspect
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager


# -----------------------------------------------------------------------------
# Bug 2: comment_pin must call a method that ACTUALLY exists.
# -----------------------------------------------------------------------------

def test_comment_pin_uses_real_publisher_method():
    """The publisher method ``_get_service`` exists; the previously-used
    ``get_authenticated_service`` does not. Pin the wiring at static
    level so we don't have to hit OAuth at test time."""
    from core import comment_pin
    from core.youtube_publisher import YouTubePublisher

    src = inspect.getsource(comment_pin._fetch_youtube_client)
    assert "_get_service" in src, (
        "comment_pin must call youtube_publisher._get_service "
        "(real method); pre-fix it called the non-existent "
        "get_authenticated_service"
    )
    assert hasattr(YouTubePublisher, "_get_service")
    assert not hasattr(YouTubePublisher, "get_authenticated_service")


# -----------------------------------------------------------------------------
# Bug 3: ops_dashboard sections must materialise primitives BEFORE the
#        session closes. We simulate a session that detaches all attrs
#        on exit; if the code touches an ORM attribute after, we crash.
# -----------------------------------------------------------------------------

class _FakeTask:
    def __init__(self, status, created_at):
        self._status = status
        self.created_at = created_at
        self._detached = False

    @property
    def status(self):
        if self._detached:
            raise RuntimeError(
                "Instance not bound to a Session; attribute refresh "
                "operation cannot proceed"
            )
        return self._status


class _FakeVideo:
    def __init__(self, *, external_id, topic, views, avg_view_pct,
                 published_at, status):
        self._external_id = external_id
        self._topic = topic
        self._views = views
        self._avg_view_pct = avg_view_pct
        self.published_at = published_at
        self.status = status
        self._detached = False

    def _check(self):
        if self._detached:
            raise RuntimeError(
                "Instance not bound to a Session; attribute refresh "
                "operation cannot proceed"
            )

    @property
    def external_id(self): self._check(); return self._external_id
    @property
    def topic(self): self._check(); return self._topic
    @property
    def views(self): self._check(); return self._views
    @property
    def avg_view_pct(self): self._check(); return self._avg_view_pct


def _install_fake_db_for_ops_dashboard(monkeypatch, tasks, videos):
    """Yield a session that detaches its rows on exit. This is the
    invariant the production bug violated."""
    from core import ops_dashboard

    class _Q:
        def __init__(self, rows): self._rows = rows
        def filter(self, *a, **kw): return self
        def order_by(self, *a, **kw): return self
        def first(self): return self._rows[0] if self._rows else None
        def all(self): return list(self._rows)

    class _S:
        def __init__(self, tasks, videos):
            self._tasks = tasks
            self._videos = videos
            self.queried_videos: list[_FakeVideo] = []
            self.queried_tasks: list[_FakeTask] = []

        def query(self, model, *a, **kw):
            name = getattr(model, "__name__", "")
            if name == "Task":
                self.queried_tasks = list(self._tasks)
                return _Q(self._tasks)
            self.queried_videos = list(self._videos)
            return _Q(self._videos)

        def __enter__(self): return self
        def __exit__(self, *a):
            for t in self.queried_tasks:
                t._detached = True
            for v in self.queried_videos:
                v._detached = True
            return False

    @contextmanager
    def _gs(): yield _S(tasks, videos)

    monkeypatch.setattr(ops_dashboard.db, "get_session", _gs)


def test_publishing_section_materialises_primitives(monkeypatch):
    """Reading task.status AFTER the session closed used to raise.
    The fix collects str(t.status) inside the with-block."""
    from core import ops_dashboard
    now = datetime.now(timezone.utc)
    tasks = [
        _FakeTask("completed", now - timedelta(hours=1)),
        _FakeTask("failed", now - timedelta(hours=2)),
        _FakeTask("running", now - timedelta(hours=3)),
    ]
    videos = [
        _FakeVideo(
            external_id="abc", topic="t", views=10, avg_view_pct=70.0,
            published_at=now, status=None,
        )
    ]
    _install_fake_db_for_ops_dashboard(monkeypatch, tasks, videos)

    out = ops_dashboard._publishing_section()

    assert out["tasks_total"] == 3
    assert out["tasks_succeeded"] == 1
    assert out["tasks_failed"] == 1
    assert out["last_publish_id"] == "abc"
    assert out["last_publish_topic"] == "t"


def test_performance_section_materialises_primitives(monkeypatch):
    """Same detached-instance discipline — building top3 outside the
    session previously crashed; fix flattens to dicts inside."""
    from core import ops_dashboard
    now = datetime.now(timezone.utc)
    videos = [
        _FakeVideo(external_id="v1", topic="best", views=500,
                   avg_view_pct=80.0, published_at=now, status=None),
        _FakeVideo(external_id="v2", topic="mid", views=100,
                   avg_view_pct=60.0, published_at=now, status=None),
        _FakeVideo(external_id="v3", topic="low", views=10,
                   avg_view_pct=None, published_at=now, status=None),
    ]
    _install_fake_db_for_ops_dashboard(monkeypatch, [], videos)

    out = ops_dashboard._performance_section()

    assert out["videos_24h"] == 3
    assert out["top3"][0]["id"] == "v1"  # sorted by views desc
    assert out["top3"][0]["views"] == 500
    assert out["mean_retention"] == 70.0  # (80 + 60) / 2; v3 excluded
