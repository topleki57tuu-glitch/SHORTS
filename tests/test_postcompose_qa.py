"""
Regression tests for ``core.postcompose_qa``.

The historical bugs we want to never re-ship:

* video_117 — visual frozen at 29s while audio kept playing
  (atomic-rename history). Surfaced by ``frame_freeze`` anomaly.

* video_119 — ElevenLabs returned 16 word timings for a 36s audio.
  Surfaced by ``karaoke_coverage`` anomaly. Recovery deletes the
  sidecar so transcriber falls back to Whisper.

These tests pin the decision matrix without invoking any real
ffmpeg / moviepy. We mock the probe helpers; only ``evaluate``'s
own logic is under test.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest


def _write_sidecar(audio_path: Path, last_word_end: float, n_words: int = 5):
    """Build a minimal words sidecar matching the production schema."""
    words = []
    step = last_word_end / max(1, n_words)
    for i in range(n_words):
        words.append({"word": f"w{i}", "start": i * step, "end": (i + 1) * step})
    sidecar = audio_path.with_suffix(".words.json")
    sidecar.write_text(
        json.dumps({"source": "elevenlabs", "speed": 1.0, "words": words}),
        encoding="utf-8",
    )
    return sidecar


# ─── Decision matrix ─────────────────────────────────────────────────────────

def test_pass_when_everything_is_healthy(tmp_path):
    """Healthy compose: full coverage, matching durations, no freeze."""
    from core import postcompose_qa as qa

    audio = tmp_path / "video_42.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_42.mp4"
    video.write_bytes(b"\x00" * 4096)
    _write_sidecar(audio, last_word_end=29.5)  # ~98% of 30s audio

    with patch.object(qa, "_ffprobe_duration", side_effect=[30.0, 31.5]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.10):
        report = qa.evaluate(video_path=video, audio_path=audio)

    assert report.ok is True
    assert report.action == "pass"
    assert report.anomalies == []
    assert report.karaoke_coverage > 0.9


def test_recompose_on_low_karaoke_coverage(tmp_path):
    """Truncated alignment (video 119 case) → recompose."""
    from core import postcompose_qa as qa

    audio = tmp_path / "video_119.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_119.mp4"
    video.write_bytes(b"\x00" * 4096)
    # 5.54s out of 36.5s = ~15% coverage — exactly the historical bug.
    _write_sidecar(audio, last_word_end=5.54)

    with patch.object(qa, "_ffprobe_duration", side_effect=[36.5, 38.0]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.10):
        report = qa.evaluate(video_path=video, audio_path=audio)

    assert report.ok is False
    assert report.action == "recompose"
    kinds = {a.kind for a in report.anomalies}
    assert "karaoke_coverage" in kinds
    assert all(a.recoverable for a in report.anomalies if a.severity == "critical")


def test_recompose_on_frame_freeze(tmp_path):
    """Frozen mid-encode (video 117 case) → recompose."""
    from core import postcompose_qa as qa

    audio = tmp_path / "video_117.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_117.mp4"
    video.write_bytes(b"\x00" * 4096)
    _write_sidecar(audio, last_word_end=44.0)  # coverage ok

    with patch.object(qa, "_ffprobe_duration", side_effect=[45.6, 47.1]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.85):
        report = qa.evaluate(video_path=video, audio_path=audio)

    assert report.ok is False
    assert report.action == "recompose"
    kinds = {a.kind for a in report.anomalies}
    assert "frame_freeze" in kinds


def test_quarantine_on_truncated_mp4_duration(tmp_path):
    """mp4 shorter than audio → critical & not recoverable by recompose-only.

    A truncated MP4 still triggers recompose since it IS recoverable
    (re-encode usually succeeds). This test pins that we at least
    flag it as critical and don't silently publish.
    """
    from core import postcompose_qa as qa

    audio = tmp_path / "video_55.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_55.mp4"
    video.write_bytes(b"\x00" * 4096)
    _write_sidecar(audio, last_word_end=29.5)

    # mp4 is 5s shorter than audio — clearly truncated.
    with patch.object(qa, "_ffprobe_duration", side_effect=[30.0, 25.0]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.10):
        report = qa.evaluate(video_path=video, audio_path=audio)

    assert report.ok is False
    kinds = {a.kind for a in report.anomalies}
    assert "duration_drift" in kinds


def test_quarantine_when_mp4_missing(tmp_path):
    from core import postcompose_qa as qa

    audio = tmp_path / "video_99.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_99.mp4"  # not created

    report = qa.evaluate(video_path=video, audio_path=audio)
    assert report.ok is False
    assert report.action == "quarantine"
    assert any(a.kind == "missing_file" for a in report.anomalies)


def test_full_coverage_assumed_when_sidecar_absent(tmp_path):
    """Whisper path: no sidecar → coverage assumed 1.0, no false alarm."""
    from core import postcompose_qa as qa

    audio = tmp_path / "video_88.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_88.mp4"
    video.write_bytes(b"\x00" * 4096)
    # no sidecar created

    with patch.object(qa, "_ffprobe_duration", side_effect=[20.0, 21.5]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.10):
        report = qa.evaluate(video_path=video, audio_path=audio)

    assert report.action == "pass"
    assert report.karaoke_coverage == 1.0


# ─── prepare_recompose semantics ─────────────────────────────────────────────

def test_prepare_recompose_removes_mp4_and_sidecar_when_blamed(tmp_path):
    from core import postcompose_qa as qa

    audio = tmp_path / "video_77.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_77.mp4"
    video.write_bytes(b"\x00" * 4096)
    sidecar = _write_sidecar(audio, last_word_end=4.0)

    anom = qa.Anomaly(kind="karaoke_coverage", severity="critical",
                      detail="too low", recoverable=True)
    actions = qa.prepare_recompose(
        video_id=77, audio_path=audio, video_path=video,
        anomalies=[anom],
    )
    assert not video.exists()
    assert not sidecar.exists()
    assert str(video) in actions["removed"]
    assert str(sidecar) in actions["removed"]


def test_prepare_recompose_keeps_sidecar_when_not_blamed(tmp_path):
    """Frame-freeze recompose must NOT delete a healthy sidecar."""
    from core import postcompose_qa as qa

    audio = tmp_path / "video_78.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_78.mp4"
    video.write_bytes(b"\x00" * 4096)
    sidecar = _write_sidecar(audio, last_word_end=29.5)

    anom = qa.Anomaly(kind="frame_freeze", severity="critical",
                      detail="frozen", recoverable=True)
    qa.prepare_recompose(
        video_id=78, audio_path=audio, video_path=video,
        anomalies=[anom],
    )
    assert not video.exists()
    assert sidecar.exists()  # sidecar untouched


# ─── persistence ─────────────────────────────────────────────────────────────

def test_vlm_skipped_when_no_script(tmp_path):
    """Without a script the VLM probe must not fire — saves API cost."""
    from core import postcompose_qa as qa
    from unittest.mock import patch

    audio = tmp_path / "video_70.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_70.mp4"
    video.write_bytes(b"\x00" * 4096)
    _write_sidecar(audio, last_word_end=29.5)

    with patch.object(qa, "_ffprobe_duration", side_effect=[30.0, 31.5]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.10):
        with patch("core.vlm_judge.judge") as mock_judge:
            qa.evaluate(video_path=video, audio_path=audio)
            mock_judge.assert_not_called()


def test_vlm_low_score_adds_warning_anomaly(tmp_path):
    """A weak VLM score must surface as an anomaly without blocking publish
    (unless VLM_JUDGE_BLOCK_THRESHOLD is set)."""
    from core import postcompose_qa as qa
    from core import vlm_judge
    from unittest.mock import patch

    audio = tmp_path / "video_71.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_71.mp4"
    video.write_bytes(b"\x00" * 4096)
    _write_sidecar(audio, last_word_end=29.5)

    fake_report = vlm_judge.JudgeReport(
        enabled=True, score=0.42, n_frames=4,
        issues=["frame 2 stock footage doesn't match"],
        cost_usd=0.0005, model="gpt-4o-mini",
    )
    with patch.object(qa, "_ffprobe_duration", side_effect=[30.0, 31.5]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.10), \
         patch.object(vlm_judge, "judge", return_value=fake_report):
        report = qa.evaluate(video_path=video, audio_path=audio,
                              script="The new Tesla Model Y has...")

    assert report.vlm_score == 0.42
    assert report.vlm_issues == ["frame 2 stock footage doesn't match"]
    kinds = {a.kind for a in report.anomalies}
    severities = {a.severity for a in report.anomalies}
    assert "vlm_mismatch" in kinds
    # Warning-level by default — does NOT change the verdict to fail.
    assert "warning" in severities
    assert report.action == "pass"


def test_vlm_skipped_when_critical_anomaly_already_found(tmp_path):
    """If structural QA already wants to recompose, don't burn VLM tokens."""
    from core import postcompose_qa as qa
    from unittest.mock import patch

    audio = tmp_path / "video_72.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 1024)
    video = tmp_path / "video_72.mp4"
    video.write_bytes(b"\x00" * 4096)
    _write_sidecar(audio, last_word_end=4.0)  # truncated → critical

    with patch.object(qa, "_ffprobe_duration", side_effect=[30.0, 31.5]), \
         patch.object(qa, "_duplicate_frame_ratio", return_value=0.10):
        with patch("core.vlm_judge.judge") as mock_judge:
            report = qa.evaluate(video_path=video, audio_path=audio,
                                  script="some narration")
            mock_judge.assert_not_called()
    assert report.action == "recompose"


def test_record_appends_history(tmp_path, monkeypatch):
    from core import postcompose_qa as qa

    monkeypatch.setattr(qa, "_REPORT_DIR", tmp_path)
    rep1 = qa.QAReport(ok=True, action="pass", audio_duration_s=30.0,
                       video_duration_s=31.5, karaoke_coverage=0.99)
    rep2 = qa.QAReport(ok=False, action="recompose")
    qa.record(123, rep1)
    qa.record(123, rep2)

    p = tmp_path / "123.json"
    history = json.loads(p.read_text(encoding="utf-8"))
    assert len(history) == 2
    assert history[0]["action"] == "pass"
    assert history[1]["action"] == "recompose"
