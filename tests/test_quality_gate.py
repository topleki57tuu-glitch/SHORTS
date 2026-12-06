"""Tests for quality_gate quarantine + stats bookkeeping.

Note: we don't exercise the full ffmpeg/moviepy validate path here — those
need real video files and are covered by the integration smoke run on real
output. These tests cover the new orchestration logic.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import quality_gate


@pytest.fixture
def isolated_log(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_gate, "LOG_PATH", tmp_path / "qg.yaml")
    monkeypatch.setattr(quality_gate, "QUARANTINE_DIR", tmp_path / "quarantine")
    return tmp_path


def test_record_pass_increments_counter(isolated_log):
    quality_gate.record_pass(1)
    quality_gate.record_pass(2)
    s = quality_gate.stats()
    assert s["passes_total"] == 2


def test_record_rejection_appends(isolated_log):
    quality_gate.record_rejection(7, "audio too quiet (rms=0.001)", "/tmp/v.mp4")
    s = quality_gate.stats()
    assert s["rejections_total"] == 1
    assert s["rejections_window"] == 1
    assert "audio too quiet" in s["top_reasons"]


def test_stats_groups_reasons(isolated_log):
    for _ in range(3):
        quality_gate.record_rejection(1, "audio too quiet (rms=0.001)")
    quality_gate.record_rejection(2, "frame too dark (4.2)")
    s = quality_gate.stats()
    assert s["top_reasons"]["audio too quiet"] == 3
    assert s["top_reasons"]["frame too dark"] == 1


def test_stats_window_filter(isolated_log):
    """Old rejections should not be counted in the rolling window."""
    quality_gate.record_rejection(1, "old fail")
    # Manually backdate the entry.
    data = quality_gate._load_log()
    data["rejections"][0]["ts"] = int(time.time()) - 30 * 86400
    quality_gate._save_log(data)
    s = quality_gate.stats(days=7)
    assert s["rejections_total"] == 1   # all-time
    assert s["rejections_window"] == 0  # last 7 days


def test_rejection_log_caps_size(isolated_log, monkeypatch):
    monkeypatch.setattr(quality_gate, "MAX_LOG_ENTRIES", 10)
    for i in range(15):
        quality_gate.record_rejection(i, f"reason {i}")
    data = quality_gate._load_log()
    assert len(data["rejections"]) == 10
    # Newest should be retained.
    assert data["rejections"][-1]["video_id"] == 14


def test_quarantine_moves_file(isolated_log, tmp_path):
    src = tmp_path / "video_99.mp4"
    src.write_bytes(b"fake video bytes" * 1000)
    dst = quality_gate.quarantine(str(src), 99, "frame too dark (3.0)")
    assert dst is not None
    assert not src.exists()
    assert Path(dst).exists()
    # Reason file is sibling.
    reason_file = Path(dst).parent / "reason.txt"
    assert reason_file.exists()
    assert "frame too dark" in reason_file.read_text(encoding="utf-8")


def test_quarantine_missing_file_returns_none(isolated_log):
    assert quality_gate.quarantine("/nonexistent/path.mp4", 1, "x") is None


def test_quarantine_unknown_video_id_uses_unknown_bucket(isolated_log, tmp_path):
    src = tmp_path / "orphan.mp4"
    src.write_bytes(b"x" * 100)
    dst = quality_gate.quarantine(str(src), None, "test")
    assert dst is not None
    assert "unknown" in str(dst)


# --------------- LUFS check ---------------

def test_loudness_probe_parses_json(monkeypatch, tmp_path):
    """The probe should extract input_i / input_tp from loudnorm JSON."""
    fake_stderr = (
        "[Parsed_loudnorm_0 @ 0x123] \n"
        '{\n'
        '    "input_i" : "-14.5",\n'
        '    "input_tp" : "-1.2",\n'
        '    "input_lra" : "5.0",\n'
        '    "input_thresh" : "-25.0"\n'
        '}\n'
    )
    class _P:
        stderr = fake_stderr
        stdout = ""
        returncode = 0
    monkeypatch.setattr(quality_gate.subprocess, "run", lambda *a, **kw: _P())
    src = tmp_path / "v.mp4"; src.write_bytes(b"x" * 1000)
    out = quality_gate._ffmpeg_probe_loudness(src)
    assert out is not None
    assert abs(out["integrated_lufs"] - (-14.5)) < 1e-6
    assert abs(out["true_peak_dbtp"] - (-1.2)) < 1e-6


def test_loudness_probe_returns_none_when_no_json(monkeypatch, tmp_path):
    class _P:
        stderr = "ffmpeg version blabla\n(no loudnorm block here)"
        stdout = ""
        returncode = 0
    monkeypatch.setattr(quality_gate.subprocess, "run", lambda *a, **kw: _P())
    src = tmp_path / "v.mp4"; src.write_bytes(b"x" * 1000)
    assert quality_gate._ffmpeg_probe_loudness(src) is None


def test_loudness_probe_handles_subprocess_error(monkeypatch, tmp_path):
    def _boom(*a, **kw):
        raise OSError("ffmpeg missing")
    monkeypatch.setattr(quality_gate.subprocess, "run", _boom)
    src = tmp_path / "v.mp4"; src.write_bytes(b"x" * 1000)
    assert quality_gate._ffmpeg_probe_loudness(src) is None


def test_lufs_thresholds_sanity():
    """The reject window must include YT's target (-14 LUFS) and exclude obvious extremes."""
    assert quality_gate.MIN_INTEGRATED_LUFS <= -14.0 <= quality_gate.MAX_INTEGRATED_LUFS
    assert quality_gate.MIN_INTEGRATED_LUFS < quality_gate.MAX_INTEGRATED_LUFS
    assert quality_gate.MAX_TRUE_PEAK_DBTP <= 0.0
