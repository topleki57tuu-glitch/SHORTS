"""
Regression tests for the analytics→bandit feedback loop in
``core.ab_hook_length``.

Closes the gap where ``last_hook_bucket`` was picked per video but
never credited back to the bandit. Pin the new contract:

* ``record_choice`` persists ``video_id -> bucket`` to disk.
* ``refresh_from_db`` reads that map, fetches retention from the DB,
  calls ``record_outcome`` once per new video, and remembers it so a
  second call is a no-op (idempotent).
* ``refresh_weights`` runs ``refresh_from_db`` first so the orchestrator
  ``bandit_feedback.refresh_all`` gets fresh weights without an extra
  invocation.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def isolate_log(tmp_path, monkeypatch):
    """Redirect the YAML log to a tmp path so tests don't touch prod data."""
    from core import ab_hook_length as ab
    monkeypatch.setattr(ab, "LOG_PATH", tmp_path / "ab_hook_length_log.yaml")
    yield


def _stub_db_with_retention(retention_by_id: dict[int, float]):
    """Build a context-manager stub that mimics ``db.get_session()``."""
    rows = [(vid, pct) for vid, pct in retention_by_id.items()]

    class _Session:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def query(self, *a, **kw):
            return self
        def filter(self, *a, **kw):
            return self
        def all(self):
            return rows

    db_stub = MagicMock()
    db_stub.get_session.return_value = _Session()
    return db_stub


# ─── record_choice ──────────────────────────────────────────────────────────

def test_record_choice_persists_video_to_bucket():
    from core import ab_hook_length as ab

    ab.record_choice(101, 22)
    log = ab._load_log()
    assert log["videos"]["101"] == 22


def test_record_choice_zero_bucket_is_noop():
    """Falsy buckets shouldn't poison the journal."""
    from core import ab_hook_length as ab

    ab.record_choice(102, 0)
    log = ab._load_log()
    assert "102" not in (log.get("videos") or {})


# ─── refresh_from_db ────────────────────────────────────────────────────────

def test_refresh_from_db_credits_each_video_exactly_once(monkeypatch):
    from core import ab_hook_length as ab

    ab.record_choice(201, 18)  # short hook
    ab.record_choice(202, 32)  # long hook
    ab.record_choice(203, 22)  # mid hook

    fake_db = _stub_db_with_retention({201: 40.0, 202: 80.0, 203: 60.0})
    monkeypatch.setattr("core.db.db", fake_db)

    n = ab.refresh_from_db()
    assert n == 3

    log = ab._load_log()
    assert set(log["credited"]) == {"201", "202", "203"}
    # bucket 18 got 40, bucket 32 got 80, bucket 22 got 60.
    assert log["buckets"]["18"]["n"] == 1
    assert log["buckets"]["32"]["retention_sum"] == 80.0
    assert log["buckets"]["22"]["retention_sum"] == 60.0

    # Second pass: nothing new, all videos already credited.
    n2 = ab.refresh_from_db()
    assert n2 == 0
    log = ab._load_log()
    assert log["buckets"]["32"]["n"] == 1  # unchanged


def test_refresh_from_db_skips_videos_without_retention(monkeypatch):
    """A video without analytics yet must stay pending, not be marked credited."""
    from core import ab_hook_length as ab

    ab.record_choice(301, 22)
    ab.record_choice(302, 26)  # this one has no retention yet
    fake_db = _stub_db_with_retention({301: 70.0})  # 302 missing
    monkeypatch.setattr("core.db.db", fake_db)

    n = ab.refresh_from_db()
    assert n == 1

    log = ab._load_log()
    assert log["credited"] == ["301"]   # 302 stays pending

    # When 302 finally gets retention, the next pass picks it up.
    fake_db2 = _stub_db_with_retention({301: 70.0, 302: 55.0})
    monkeypatch.setattr("core.db.db", fake_db2)
    n2 = ab.refresh_from_db()
    assert n2 == 1
    log = ab._load_log()
    assert set(log["credited"]) == {"301", "302"}


def test_refresh_from_db_empty_log_is_noop():
    from core import ab_hook_length as ab

    n = ab.refresh_from_db()
    assert n == 0


def test_refresh_from_db_db_failure_is_silent(monkeypatch):
    """A broken DB connection must NOT raise — just return 0."""
    from core import ab_hook_length as ab

    ab.record_choice(401, 22)

    bad_db = MagicMock()
    bad_db.get_session.side_effect = RuntimeError("db down")
    monkeypatch.setattr("core.db.db", bad_db)

    n = ab.refresh_from_db()
    assert n == 0
    # Pending video remains uncredited so a future healthy run picks it up.
    log = ab._load_log()
    assert "401" not in (log.get("credited") or [])


# ─── refresh_weights wiring ─────────────────────────────────────────────────

def test_refresh_weights_runs_refresh_from_db_first(monkeypatch):
    """``refresh_weights`` should refresh credits before computing weights,
    so a single orchestrator call closes the loop end-to-end."""
    from core import ab_hook_length as ab

    ab.record_choice(501, 18)
    ab.record_choice(502, 32)

    fake_db = _stub_db_with_retention({501: 30.0, 502: 90.0})
    monkeypatch.setattr("core.db.db", fake_db)

    weights = ab.refresh_weights()
    # 501 -> bucket 18 retained 30%, 502 -> bucket 32 retained 90%.
    # After normalization the long hook bucket must outrank the short one.
    assert weights["32"] > weights["18"]


def test_refresh_weights_survives_refresh_from_db_failure(monkeypatch):
    """If credit-pull blows up, weight computation must still produce
    results from any pre-existing buckets."""
    from core import ab_hook_length as ab

    ab.record_outcome(15, retention_first_3s=40.0)
    ab.record_outcome(22, retention_first_3s=80.0)

    with patch.object(ab, "refresh_from_db", side_effect=RuntimeError("x")):
        weights = ab.refresh_weights()
    assert "22" in weights and "15" in weights
    assert weights["22"] > weights["15"]
