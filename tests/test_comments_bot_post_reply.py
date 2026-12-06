"""Tests for the breaker + rate-limit hardening in
``core.comments_bot._post_reply``.

The reply-post path used to log a fresh WARNING for every failed
attempt, which during transient YouTube outages produced 100+
identical lines per hour. Now it goes through a circuit breaker and
the WARNING is rate-limited per error class — these tests pin both
behaviours so a future refactor can't silently regress them.

We exercise the production code path directly (no module reload tricks)
by:

  - Pre-flighting any required state (clearing the rate-limit dict and
    breaker state for our test key).
  - Stubbing ``_yt_service`` so we never touch the real Google client.
  - Asserting on observable outputs: the function's return value, the
    breaker's open/closed state, and the recorded warnings.

Note on log capture: this codebase uses ``loguru``, which does NOT
integrate with the stdlib ``logging`` module that pytest's ``caplog``
fixture taps into. We capture warnings by monkeypatching
``comments_bot.logger.warning`` directly — the same approach used
across the existing test suite.
"""
from __future__ import annotations

import pytest

from core import comments_bot
from core.circuit_breaker import breaker


@pytest.fixture
def captured_warnings(monkeypatch):
    """Replace ``logger.warning`` with a list-appender so tests can
    assert on emitted warnings without depending on loguru internals."""
    out: list[str] = []
    monkeypatch.setattr(
        comments_bot.logger, "warning", lambda msg, *a, **kw: out.append(str(msg))
    )
    return out


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch):
    """Ensure every test starts with a clean breaker + warn-throttle.

    Otherwise tests interact: the FIRST failure trips the breaker and
    every subsequent test sees ``is_open() == True`` even before its
    own setup runs.
    """
    # Clear rate-limit dedup memory between tests.
    comments_bot._REPLIES_LAST_WARN.clear()
    # Reset breaker state for our key. CircuitBreaker doesn't expose a
    # 'reset' method, but record_success() with a clean slate is the
    # documented way to clear failures, and is_open() short-circuits
    # to False when there are no recent failures.
    try:
        breaker._state.pop(comments_bot._REPLIES_BREAKER_KEY, None)  # type: ignore[attr-defined]
    except Exception:
        # If the internal dict name changes in a future refactor, fall
        # back to recording successes — also resets the count.
        for _ in range(10):
            breaker.record_success(comments_bot._REPLIES_BREAKER_KEY)
    yield
    comments_bot._REPLIES_LAST_WARN.clear()


class _FakeService:
    """Minimal stand-in for the YouTube ``Resource`` chain.

    The real chain is ``svc.comments().insert(...).execute()``. We mirror
    that exactly so the production code is exercised without changes.
    """

    def __init__(self, *, fail_with: Exception | None = None,
                 returned_id: str = "ytcomment_42"):
        self._fail = fail_with
        self._id = returned_id
        self.calls = 0

    def comments(self):
        return self

    def insert(self, **kwargs):
        return self

    def execute(self):
        self.calls += 1
        if self._fail is not None:
            raise self._fail
        return {"id": self._id}


def test_success_returns_id_and_resets_breaker(monkeypatch):
    fake = _FakeService(returned_id="abc123")
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)

    out = comments_bot._post_reply("parent_xyz", "thanks!")

    assert out == "abc123"
    assert fake.calls == 1
    assert not breaker.is_open(comments_bot._REPLIES_BREAKER_KEY)


def test_failure_returns_none_and_logs_warning(monkeypatch, captured_warnings):
    fake = _FakeService(fail_with=RuntimeError("transient 500"))
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)

    out = comments_bot._post_reply("parent_xyz", "hi")

    assert out is None
    assert any("Reply post failed" in m for m in captured_warnings)


def test_repeat_failures_same_class_log_once_within_window(
        monkeypatch, captured_warnings):
    """Two failures of the same class within the rate window must
    produce ONE warning, not two. The dedup key is ``type(e).__name__``."""
    fake = _FakeService(fail_with=RuntimeError("blip"))
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)

    comments_bot._post_reply("p1", "x")
    comments_bot._post_reply("p2", "x")

    relevant = [m for m in captured_warnings if "Reply post failed" in m]
    assert len(relevant) == 1, (
        f"expected 1 warning, got {len(relevant)}: {relevant}"
    )


def test_different_error_classes_log_separately(monkeypatch, captured_warnings):
    """A new error CLASS resets the dedup window — operators need to
    see when the failure mode changes (e.g., timeout -> 403)."""
    monkeypatch.setattr(comments_bot, "_yt_service",
                        lambda: _FakeService(fail_with=RuntimeError("timeout")))
    comments_bot._post_reply("p1", "x")

    monkeypatch.setattr(comments_bot, "_yt_service",
                        lambda: _FakeService(fail_with=ValueError("403")))
    comments_bot._post_reply("p2", "x")

    relevant = [m for m in captured_warnings if "Reply post failed" in m]
    assert len(relevant) == 2


def test_open_breaker_short_circuits_without_calling_api(monkeypatch):
    """When the breaker is open, ``_post_reply`` must skip the network
    call entirely. This is the whole point of the breaker — protect
    YouTube quota during a known outage."""
    # Trip the breaker via repeated record_failure calls. We pump enough
    # failures to clear any default trip threshold. CircuitBreaker is
    # implemented in core.circuit_breaker; we don't depend on its
    # internals beyond the public is_open / record_failure API.
    for _ in range(20):
        breaker.record_failure(comments_bot._REPLIES_BREAKER_KEY)
    assert breaker.is_open(comments_bot._REPLIES_BREAKER_KEY)

    fake = _FakeService(returned_id="should_not_be_called")
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)

    out = comments_bot._post_reply("p1", "x")

    assert out is None
    assert fake.calls == 0, "must not call the API while breaker is open"


def test_brand_safe_blocks_unsafe_reply_before_api(monkeypatch, captured_warnings):
    """An LLM-generated reply that trips ``brand_safe`` MUST be dropped
    locally — never reach YouTube. This guards against Community
    Guideline strikes that would otherwise be triggered by a single
    bad model completion."""
    fake = _FakeService(returned_id="should_not_be_called")
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)

    # Stub brand_safe.check_or_block to declare the reply unsafe. We
    # patch via sys.modules so the local `from core.brand_safe import
    # check_or_block` inside `_post_reply` picks up our stub.
    import core.brand_safe as bs
    monkeypatch.setattr(
        bs, "check_or_block",
        lambda text, label="": (False, {
            "score": 0.95,
            "matched_categories": ["hate"],
            "hits": [],
        }),
    )

    out = comments_bot._post_reply("parent_xyz", "any text")

    assert out is None, "unsafe reply must be dropped"
    assert fake.calls == 0, "must NOT call the API for unsafe content"
    assert any("DROPPED unsafe reply" in m for m in captured_warnings)


def test_brand_safe_allows_clean_reply_through(monkeypatch):
    """The common case: a clean reply must not be affected by the new
    gate. This is the regression test that catches a future refactor
    accidentally inverting the safe/unsafe boolean."""
    fake = _FakeService(returned_id="clean_reply_id")
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)

    import core.brand_safe as bs
    monkeypatch.setattr(
        bs, "check_or_block",
        lambda text, label="": (True, {"score": 0.0, "matched_categories": []}),
    )

    out = comments_bot._post_reply("parent_xyz", "thanks, great point!")

    assert out == "clean_reply_id"
    assert fake.calls == 1


def test_brand_safe_crash_falls_open(monkeypatch, captured_warnings):
    """If brand_safe itself raises (e.g. broken regex update), the
    reply MUST still go through. A missing brand_safe is worse for
    the channel than a missing reply gate — the script-side gate
    upstream already vetted what gets published."""
    fake = _FakeService(returned_id="fallback_through")
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)

    import core.brand_safe as bs

    def _boom(text, label=""):
        raise RuntimeError("brand_safe internals broken")

    monkeypatch.setattr(bs, "check_or_block", _boom)

    out = comments_bot._post_reply("parent_xyz", "hi")

    assert out == "fallback_through"
    assert any("brand_safe check skipped" in m for m in captured_warnings)


def test_fetch_and_reply_breakers_are_independent(monkeypatch):
    """A fetch-side outage must not block the reply path (and vice
    versa). Mixing them caused real prod confusion: read API was
    timing out for hours but write was fine, and we silenced both."""
    # Trip the FETCH breaker.
    for _ in range(20):
        breaker.record_failure(comments_bot._COMMENTS_BREAKER_KEY)
    assert breaker.is_open(comments_bot._COMMENTS_BREAKER_KEY)
    # Reply breaker must still be closed.
    assert not breaker.is_open(comments_bot._REPLIES_BREAKER_KEY)

    fake = _FakeService(returned_id="ok")
    monkeypatch.setattr(comments_bot, "_yt_service", lambda: fake)
    out = comments_bot._post_reply("p1", "x")

    assert out == "ok", "reply path should NOT be gated by fetch breaker"
    # Reset fetch breaker so other tests don't see it open.
    try:
        breaker._state.pop(comments_bot._COMMENTS_BREAKER_KEY, None)  # type: ignore[attr-defined]
    except Exception:
        pass
