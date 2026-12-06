"""
Regression tests for ``core.audio_finalizer.apply_final_limiter``.

Pin the contract that protects publishing from being blocked by
quality_gate when the muxed audio mix overshoots the -0.5 dBTP
ceiling:

* Missing / tiny / non-existent input → returns False, no crash.
* ffmpeg success → file is replaced and ``True`` is returned.
* ffmpeg timeout / non-zero exit → file is left untouched and
  ``False`` is returned (so the caller falls through to the
  un-limited mix and lets QG decide).
* The limiter pass writes a tmp sibling and only replaces the
  source on a sane (non-tiny) output.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def fake_mp4(tmp_path) -> Path:
    """Plausible MP4 sentinel (>100KB) — limiter will treat it as
    valid input. ffmpeg is mocked so the bytes don't matter."""
    p = tmp_path / "in.mp4"
    p.write_bytes(b"\x00" * 200_000)
    return p


def test_missing_file_returns_false(tmp_path):
    from core.audio_finalizer import apply_final_limiter
    assert apply_final_limiter(tmp_path / "nope.mp4") is False


def test_tiny_file_returns_false(tmp_path):
    from core.audio_finalizer import apply_final_limiter
    p = tmp_path / "tiny.mp4"
    p.write_bytes(b"\x00" * 10)
    assert apply_final_limiter(p) is False


def test_ffmpeg_success_replaces_file(fake_mp4):
    """Successful ffmpeg run → tmp file gets renamed onto src."""
    from core import audio_finalizer

    def _fake_run(cmd, **kwargs):
        # Write a plausible "limited" output to the requested path.
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"\x00" * 250_000)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch.object(subprocess, "run", side_effect=_fake_run):
        result = audio_finalizer.apply_final_limiter(fake_mp4)

    assert result is True
    assert fake_mp4.exists()
    # Tmp sibling must be cleaned up.
    assert not (fake_mp4.with_suffix(fake_mp4.suffix + ".lim.mp4")).exists()


def test_ffmpeg_failure_keeps_original(fake_mp4):
    """Non-zero ffmpeg exit → src preserved untouched, ``False``."""
    from core import audio_finalizer

    original_bytes = fake_mp4.read_bytes()

    def _failing_run(cmd, **kwargs):
        # Simulate ffmpeg writing a partial file *then* failing — the
        # finalizer must still clean it up.
        Path(cmd[-1]).write_bytes(b"\x00" * 1000)
        raise subprocess.CalledProcessError(1, cmd, b"", b"err")

    with patch.object(subprocess, "run", side_effect=_failing_run):
        result = audio_finalizer.apply_final_limiter(fake_mp4)

    assert result is False
    # Source must be byte-identical (caller falls through to QG).
    assert fake_mp4.read_bytes() == original_bytes
    assert not (fake_mp4.with_suffix(fake_mp4.suffix + ".lim.mp4")).exists()


def test_ffmpeg_timeout_keeps_original(fake_mp4):
    from core import audio_finalizer

    def _timeout_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=60)

    with patch.object(subprocess, "run", side_effect=_timeout_run):
        result = audio_finalizer.apply_final_limiter(fake_mp4)

    assert result is False
    assert fake_mp4.exists()


def test_tiny_output_treated_as_failure(fake_mp4):
    """If ffmpeg returns 0 but output is suspiciously small,
    the finalizer must NOT replace the src."""
    from core import audio_finalizer

    original_bytes = fake_mp4.read_bytes()

    def _suspicious_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"\x00" * 50)   # < 100KB threshold
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch.object(subprocess, "run", side_effect=_suspicious_run):
        result = audio_finalizer.apply_final_limiter(fake_mp4)

    assert result is False
    assert fake_mp4.read_bytes() == original_bytes


def test_limit_passed_into_ffmpeg_filter(fake_mp4):
    """The ``limit`` parameter must end up inside the ``-af`` filter
    string. Pin this so future refactors can't silently regress
    the QG ceiling protection."""
    from core import audio_finalizer

    captured = {}

    def _capture_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        Path(cmd[-1]).write_bytes(b"\x00" * 250_000)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch.object(subprocess, "run", side_effect=_capture_run):
        audio_finalizer.apply_final_limiter(fake_mp4, limit=0.7)

    af_idx = captured["cmd"].index("-af")
    af_value = captured["cmd"][af_idx + 1]
    assert "alimiter" in af_value
    assert "limit=0.700" in af_value


def test_video_stream_is_copied_not_re_encoded(fake_mp4):
    """Critical performance contract: ``-c:v copy`` so we never
    spend minutes re-encoding the picture just to re-master audio."""
    from core import audio_finalizer

    captured = {}

    def _capture_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        Path(cmd[-1]).write_bytes(b"\x00" * 250_000)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch.object(subprocess, "run", side_effect=_capture_run):
        audio_finalizer.apply_final_limiter(fake_mp4)

    # Find ``-c:v`` argument and check its value is ``copy``.
    cmd = captured["cmd"]
    cv_idx = cmd.index("-c:v")
    assert cmd[cv_idx + 1] == "copy"
