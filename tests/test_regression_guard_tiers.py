"""
Regression tests for the tiered recovery actions in
``core.regression_guard``.

Pin the severity matrix:

    drop / cohort   | severity
    < 20%           | ok
    20-35%, n>=3    | alert
    35-50%, n>=5    | soft_revert
    >=50%, n>=5     | hard_pause

And the action contracts:

* ``soft_revert`` writes ``.env.rollback`` containing the previous-cohort
  value of every changed setting.
* ``hard_pause`` writes ``data/regression_pause_until.txt`` with a unix
  timestamp ``HARD_PAUSE_DURATION_S`` in the future.
* ``is_publish_paused`` honours the file but auto-cleans it when the
  deadline passes.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import patch


# Reuse the journal seeding helper from the original test file.
from tests.test_regression_guard import _FakeSettings, _seed_journal


def _isolate_state(monkeypatch, tmp_path: Path):
    """Redirect every disk artefact (audit log, env override, pause
    file) into ``tmp_path`` so tests can't pollute the real repo."""
    from core import regression_guard as rg
    monkeypatch.setattr(rg, "_DATA_DIR", tmp_path)
    monkeypatch.setattr(rg, "_ACTIONS_LOG", tmp_path / "actions.jsonl")
    monkeypatch.setattr(rg, "_PAUSE_FILE", tmp_path / "pause.txt")
    monkeypatch.setattr(rg, "_ENV_ROLLBACK", tmp_path / ".env.rollback")


# ─── Severity classification ────────────────────────────────────────────────

def test_alert_tier_for_modest_drop(tmp_path, monkeypatch):
    """20-35% drop with 3+ videos -> alert (no recovery action)."""
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _seed_journal(tmp_path,
                   prev_videos=[10, 11, 12],
                   curr_videos=[20, 21, 22])
    # 60 -> 45 = 25% drop, exactly in the alert range.
    measured = {10: 60.0, 11: 60.0, 12: 60.0,
                20: 45.0, 21: 45.0, 22: 45.0}
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rep = rg.evaluate()
    assert rep.severity == "alert"
    assert rep.ok is False


def test_soft_revert_tier_for_significant_drop(tmp_path, monkeypatch):
    """35-50% drop with >=5 videos -> soft_revert."""
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _seed_journal(tmp_path,
                   prev_videos=[1, 2, 3, 4, 5],
                   curr_videos=[10, 11, 12, 13, 14])
    measured = {**{i: 70.0 for i in (1, 2, 3, 4, 5)},
                **{i: 42.0 for i in (10, 11, 12, 13, 14)}}  # 40% drop
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rep = rg.evaluate()
    assert rep.severity == "soft_revert"


def test_hard_pause_tier_for_catastrophic_drop(tmp_path, monkeypatch):
    """>=50% drop with >=5 videos -> hard_pause."""
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _seed_journal(tmp_path,
                   prev_videos=[1, 2, 3, 4, 5],
                   curr_videos=[10, 11, 12, 13, 14])
    measured = {**{i: 70.0 for i in (1, 2, 3, 4, 5)},
                **{i: 30.0 for i in (10, 11, 12, 13, 14)}}  # 57% drop
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rep = rg.evaluate()
    assert rep.severity == "hard_pause"


def test_no_escalation_until_cohort_grows(tmp_path, monkeypatch):
    """Even a 60% drop stays at ``alert`` if only 3 videos vouch for it.

    Defends against a hair-trigger pause off three unlucky videos.
    """
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _seed_journal(tmp_path,
                   prev_videos=[1, 2, 3, 4, 5],
                   curr_videos=[10, 11, 12])  # only 3 in current cohort
    measured = {**{i: 70.0 for i in (1, 2, 3, 4, 5)},
                **{i: 25.0 for i in (10, 11, 12)}}  # 64% drop, 3 videos
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rep = rg.evaluate()
    assert rep.severity == "alert"


# ─── apply_action: soft_revert ──────────────────────────────────────────────

def test_soft_revert_writes_env_rollback(tmp_path, monkeypatch):
    """``apply_action`` for soft_revert must write a complete .env.rollback."""
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _isolate_state(monkeypatch, tmp_path)
    h_prev, _ = _seed_journal(tmp_path,
                                prev_videos=[1, 2, 3, 4, 5],
                                curr_videos=[10, 11, 12, 13, 14])
    measured = {**{i: 70.0 for i in (1, 2, 3, 4, 5)},
                **{i: 42.0 for i in (10, 11, 12, 13, 14)}}
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rep = rg.evaluate()
    assert rep.severity == "soft_revert"

    result = rg.apply_action(rep)
    env_file = tmp_path / ".env.rollback"
    assert env_file.exists()
    body = env_file.read_text(encoding="utf-8")
    # _seed_journal flips NEON_GLOW_ENABLED to False — the revert must
    # restore it to the previous "true" value.
    assert "NEON_GLOW_ENABLED=true" in body
    assert result["action"] == "soft_revert"

    # Audit log must capture the action.
    audit = (tmp_path / "actions.jsonl").read_text(encoding="utf-8")
    assert "soft_revert" in audit


# ─── apply_action: hard_pause ───────────────────────────────────────────────

def test_hard_pause_writes_pause_file_and_blocks_publishes(
    tmp_path, monkeypatch
):
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _isolate_state(monkeypatch, tmp_path)
    _seed_journal(tmp_path,
                   prev_videos=[1, 2, 3, 4, 5],
                   curr_videos=[10, 11, 12, 13, 14])
    measured = {**{i: 70.0 for i in (1, 2, 3, 4, 5)},
                **{i: 25.0 for i in (10, 11, 12, 13, 14)}}
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rep = rg.evaluate()
    assert rep.severity == "hard_pause"

    rg.apply_action(rep)
    pause_file = tmp_path / "pause.txt"
    assert pause_file.exists()
    until = int(pause_file.read_text(encoding="utf-8").strip())
    assert until > int(time.time())

    paused, remaining = rg.is_publish_paused()
    assert paused is True
    assert remaining > 0


def test_is_publish_paused_auto_cleans_expired_file(tmp_path, monkeypatch):
    """Stale pause from yesterday should NOT keep blocking publishes today."""
    from core import regression_guard as rg
    _isolate_state(monkeypatch, tmp_path)

    pause_file = tmp_path / "pause.txt"
    pause_file.write_text(str(int(time.time()) - 10), encoding="utf-8")

    paused, remaining = rg.is_publish_paused()
    assert paused is False
    assert remaining == 0
    assert not pause_file.exists()  # auto-cleaned


def test_clear_pause_removes_file(tmp_path, monkeypatch):
    from core import regression_guard as rg
    _isolate_state(monkeypatch, tmp_path)

    pause_file = tmp_path / "pause.txt"
    pause_file.write_text(str(int(time.time()) + 3600), encoding="utf-8")

    assert rg.clear_pause() is True
    assert not pause_file.exists()
    assert rg.clear_pause() is False  # idempotent: nothing to clear


# ─── log_evaluation auto-apply integration ──────────────────────────────────

def test_log_evaluation_auto_applies_hard_pause(tmp_path, monkeypatch):
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _isolate_state(monkeypatch, tmp_path)
    _seed_journal(tmp_path,
                   prev_videos=[1, 2, 3, 4, 5],
                   curr_videos=[10, 11, 12, 13, 14])
    measured = {**{i: 70.0 for i in (1, 2, 3, 4, 5)},
                **{i: 25.0 for i in (10, 11, 12, 13, 14)}}
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rep = rg.log_evaluation()  # default auto_apply=True

    assert rep.severity == "hard_pause"
    assert (tmp_path / "pause.txt").exists()


def test_consume_rollback_merges_into_env(tmp_path, monkeypatch):
    """At startup, .env.rollback should be merged into .env and archived."""
    from core import regression_guard as rg
    monkeypatch.setattr(rg, "_ROOT", tmp_path)
    monkeypatch.setattr(rg, "_DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(rg, "_ACTIONS_LOG",
                         tmp_path / "data" / "actions.jsonl")
    monkeypatch.setattr(rg, "_PAUSE_FILE",
                         tmp_path / "data" / "pause.txt")
    monkeypatch.setattr(rg, "_ENV_ROLLBACK", tmp_path / ".env.rollback")

    # Seed an existing .env with one of the keys we'll override + a new one.
    (tmp_path / ".env").write_text(
        "EXISTING_KEY=old_value\n"
        "OTHER_KEY=keep_me\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.rollback").write_text(
        "EXISTING_KEY=new_value\n"
        "NEW_KEY=also_new\n",
        encoding="utf-8",
    )

    result = rg.consume_rollback_at_startup()
    assert set(result["applied"]) == {"EXISTING_KEY", "NEW_KEY"}

    final = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "EXISTING_KEY=new_value" in final
    assert "OTHER_KEY=keep_me" in final     # untouched
    assert "NEW_KEY=also_new" in final
    assert "EXISTING_KEY=old_value" not in final  # replaced

    # Rollback file archived, not re-applied.
    assert not (tmp_path / ".env.rollback").exists()
    archives = list(tmp_path.glob(".env.rollback.applied-*"))
    assert len(archives) == 1


def test_consume_rollback_noop_when_file_missing(tmp_path, monkeypatch):
    from core import regression_guard as rg
    monkeypatch.setattr(rg, "_ROOT", tmp_path)
    monkeypatch.setattr(rg, "_ENV_ROLLBACK", tmp_path / ".env.rollback")
    result = rg.consume_rollback_at_startup()
    assert result["applied"] == []


def test_consume_rollback_idempotent_after_archive(tmp_path, monkeypatch):
    """A second call after the first one already archived must be no-op."""
    from core import regression_guard as rg
    monkeypatch.setattr(rg, "_ROOT", tmp_path)
    monkeypatch.setattr(rg, "_DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(rg, "_ACTIONS_LOG",
                         tmp_path / "data" / "actions.jsonl")
    monkeypatch.setattr(rg, "_PAUSE_FILE",
                         tmp_path / "data" / "pause.txt")
    monkeypatch.setattr(rg, "_ENV_ROLLBACK", tmp_path / ".env.rollback")

    (tmp_path / ".env").write_text("K=v\n", encoding="utf-8")
    (tmp_path / ".env.rollback").write_text("K=new_v\n", encoding="utf-8")

    rg.consume_rollback_at_startup()
    second = rg.consume_rollback_at_startup()
    assert second["applied"] == []


def test_log_evaluation_skips_action_when_auto_apply_false(
    tmp_path, monkeypatch
):
    """Operator-driven flow: evaluate but don't act."""
    from core import config_journal as cj
    from core import regression_guard as rg

    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    _isolate_state(monkeypatch, tmp_path)
    _seed_journal(tmp_path,
                   prev_videos=[1, 2, 3, 4, 5],
                   curr_videos=[10, 11, 12, 13, 14])
    measured = {**{i: 70.0 for i in (1, 2, 3, 4, 5)},
                **{i: 25.0 for i in (10, 11, 12, 13, 14)}}
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        rg.log_evaluation(auto_apply=False)

    assert not (tmp_path / "pause.txt").exists()
    assert not (tmp_path / ".env.rollback").exists()
