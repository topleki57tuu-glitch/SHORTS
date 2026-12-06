"""Unit tests for core.velocity_launcher (CA)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import velocity_launcher as vl  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(vl, "LOG_PATH", tmp_path / "velocity.yaml")
    yield


def test_record_and_classify_viral():
    vl.record_probe("vid1", "t5min", 7)
    assert vl.classify("vid1") == "viral"


def test_record_and_classify_dead():
    vl.record_probe("vid2", "t5min", 0)
    vl.record_probe("vid2", "t15min", 0)
    assert vl.classify("vid2") == "dead"


def test_classify_pending_when_no_probes():
    assert vl.classify("never_seen") == "pending"


def test_classify_normal_intermediate():
    vl.record_probe("vid3", "t5min", 2)
    vl.record_probe("vid3", "t15min", 4)
    assert vl.classify("vid3") == "normal"


def test_record_probe_noop_on_empty():
    vl.record_probe("", "t5min", 5)
    vl.record_probe("vid4", "", 5)
    # Neither should crash; classify still pending for unknown ids.
    assert vl.classify("vid4") == "pending"
