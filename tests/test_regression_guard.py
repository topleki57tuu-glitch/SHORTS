"""
Regression tests for ``core.config_journal`` + ``core.regression_guard``.

Pin the contracts:

* ``config_journal.snapshot_settings`` only emits whitelisted keys.
* ``hash_snapshot`` is stable across processes (sorted-keys JSON).
* ``regression_guard.evaluate`` flags a regression only when:
    1. the current cohort has >= MIN_VIDEOS_PER_COHORT measured videos,
    2. the previous cohort has >= MIN_VIDEOS_PER_COHORT measured videos,
    3. retention drop ratio >= REGRESSION_DROP_RATIO.

We patch the journal path to a tmp file and stub
``_videos_avg_view_pct`` so the test stays DB-free.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest


# ─── config_journal ─────────────────────────────────────────────────────────

class _FakeSettings:
    # Tracked
    NEON_GLOW_ENABLED = True
    AUDIO_WAVEFORM_ENABLED = True
    QUIZ_INJECT_PROBABILITY = 0.5
    SPLIT_SCREEN_SATISFYING_ENABLED = False
    # Untracked — must be ignored
    DATABASE_URL = "sqlite:///x.db"
    SECRET_KEY = "shouldnotappear"


def test_snapshot_only_whitelisted_keys():
    from core import config_journal as cj
    snap = cj.snapshot_settings(_FakeSettings())
    assert "NEON_GLOW_ENABLED" in snap
    assert "QUIZ_INJECT_PROBABILITY" in snap
    assert "DATABASE_URL" not in snap
    assert "SECRET_KEY" not in snap


def test_hash_is_stable_and_changes_when_value_changes():
    from core import config_journal as cj

    s1 = _FakeSettings()
    s2 = _FakeSettings()
    s2.NEON_GLOW_ENABLED = False  # one knob flipped

    h1a = cj.hash_snapshot(cj.snapshot_settings(s1))
    h1b = cj.hash_snapshot(cj.snapshot_settings(s1))
    h2  = cj.hash_snapshot(cj.snapshot_settings(s2))
    assert h1a == h1b               # stable
    assert h1a != h2                # sensitive to value change


def test_record_appends_jsonl(tmp_path, monkeypatch):
    from core import config_journal as cj
    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")

    h1 = cj.record(101, _FakeSettings())
    assert h1
    s2 = _FakeSettings()
    s2.NEON_GLOW_ENABLED = False
    h2 = cj.record(102, s2)
    assert h2 != h1

    lines = (tmp_path / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    e1 = json.loads(lines[0])
    e2 = json.loads(lines[1])
    assert e1["video_id"] == 101 and e1["hash"] == h1
    assert e2["video_id"] == 102 and e2["hash"] == h2


def test_diff_last_two_reports_changed_keys(tmp_path, monkeypatch):
    from core import config_journal as cj
    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")

    cj.record(1, _FakeSettings())
    cj.record(2, _FakeSettings())  # same hash
    s = _FakeSettings()
    s.AUDIO_WAVEFORM_ENABLED = False
    cj.record(3, s)

    diff = cj.diff_last_two()
    assert diff is not None
    assert "AUDIO_WAVEFORM_ENABLED" in diff["changed"]
    assert "NEON_GLOW_ENABLED" not in diff["changed"]


# ─── regression_guard ──────────────────────────────────────────────────────

def _seed_journal(tmp_path: Path, *, prev_videos: list[int],
                  curr_videos: list[int]):
    """Write a 2-cohort journal: prev_videos got config A, curr_videos got B."""
    from core import config_journal as cj
    s_prev = _FakeSettings()
    s_curr = _FakeSettings()
    s_curr.NEON_GLOW_ENABLED = False  # forces a different hash

    # Write prev cohort first, then current.
    journal = tmp_path / "journal.jsonl"
    cj.JOURNAL_PATH = journal  # type: ignore[attr-defined]
    journal.parent.mkdir(parents=True, exist_ok=True)

    h_prev = cj.hash_snapshot(cj.snapshot_settings(s_prev))
    h_curr = cj.hash_snapshot(cj.snapshot_settings(s_curr))
    lines = []
    for vid in prev_videos:
        lines.append(json.dumps({"ts": 1, "video_id": vid, "hash": h_prev,
                                  "snapshot": cj.snapshot_settings(s_prev)}))
    for vid in curr_videos:
        lines.append(json.dumps({"ts": 2, "video_id": vid, "hash": h_curr,
                                  "snapshot": cj.snapshot_settings(s_curr)}))
    journal.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return h_prev, h_curr


def test_evaluate_says_ok_when_history_too_short(tmp_path, monkeypatch):
    from core import config_journal as cj
    from core import regression_guard as rg
    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")

    cj.record(1, _FakeSettings())  # only one hash
    report = rg.evaluate()
    assert report.ok is True
    assert "history" in report.detail.lower() or "single" in report.detail.lower()


def test_evaluate_flags_significant_drop(tmp_path, monkeypatch):
    from core import config_journal as cj
    from core import regression_guard as rg
    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")

    h_prev, h_curr = _seed_journal(
        tmp_path,
        prev_videos=[10, 11, 12],
        curr_videos=[20, 21, 22],
    )
    # Previous cohort retention 60% avg, current 40% — 33% drop.
    measured = {10: 60.0, 11: 60.0, 12: 60.0,
                20: 40.0, 21: 40.0, 22: 40.0}

    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        report = rg.evaluate()

    assert report.ok is False
    assert report.drop_ratio > rg.REGRESSION_DROP_RATIO
    assert report.current.hash == h_curr
    assert report.previous.hash == h_prev
    assert "NEON_GLOW_ENABLED" in report.changed_keys


def test_evaluate_says_ok_when_drop_below_threshold(tmp_path, monkeypatch):
    from core import config_journal as cj
    from core import regression_guard as rg
    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")

    _seed_journal(tmp_path, prev_videos=[10, 11, 12], curr_videos=[20, 21, 22])
    # 60% -> 55% = ~8% drop, well below the 20% threshold.
    measured = {10: 60.0, 11: 60.0, 12: 60.0,
                20: 55.0, 21: 55.0, 22: 55.0}
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        report = rg.evaluate()
    assert report.ok is True
    assert report.drop_ratio < rg.REGRESSION_DROP_RATIO


def test_evaluate_holds_off_until_enough_measured_videos(tmp_path, monkeypatch):
    """A single bad video must NOT flip the guard — needs MIN_VIDEOS_PER_COHORT."""
    from core import config_journal as cj
    from core import regression_guard as rg
    monkeypatch.setattr(cj, "JOURNAL_PATH", tmp_path / "journal.jsonl")

    _seed_journal(tmp_path, prev_videos=[10, 11, 12], curr_videos=[20, 21, 22])
    # Only ONE video in the current cohort has analytics yet.
    measured = {10: 60.0, 11: 60.0, 12: 60.0, 20: 10.0}
    with patch.object(rg, "_videos_avg_view_pct", return_value=measured):
        report = rg.evaluate()
    assert report.ok is True
    assert "measured" in report.detail.lower()
