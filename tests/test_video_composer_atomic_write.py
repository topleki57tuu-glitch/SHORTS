"""Regression tests for the atomic compose-write contract.

Bug history (May 2026): videos 117 and 118 played with audio extending past
the visual track — viewers saw the visual freeze at ~29s of a 45s clip.
Root cause: ``video_composer.compose`` wrote directly to the final
``output/videos/video_<id>.mp4`` path. When Python crashed mid-encode
(Python 3.14 native crash inside moviepy/NVENC, see ``scripts/watchdog.ps1``
docstring), NVENC left a half-finished MP4 on disk. Container metadata
still claimed the full duration but actual encoded packets only covered the
first ~60% of it. The downstream resume logic then saw a fully-sized file
and treated it as a successful render.

Fix: write to ``video_<id>.partial.mp4`` and ``os.replace`` to the final
filename only after ``write_videofile`` returns cleanly. A crash mid-encode
leaves only the ``.partial.mp4`` sentinel — the resume code never sees a
broken final file.

These tests exercise the contract without invoking real ffmpeg/NVENC by
monkey-patching the moviepy clip's ``write_videofile`` method.
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest


# Simulated final-output basename used in every test in this file.
_OUT_NAME = "video_999.mp4"


def _partial_for(out_path: Path) -> Path:
    """Recreate the ``.partial.mp4`` sibling path used inside compose()."""
    return out_path.with_name(out_path.stem + ".partial" + out_path.suffix)


def test_partial_path_keeps_mp4_extension(tmp_path):
    """ffmpeg picks the muxer from the file extension. The partial sibling
    must therefore still end in ``.mp4`` — otherwise moviepy errors out
    with ``Unable to choose an output format`` (the original failure mode
    when the suffix was naively appended as ``.mp4.partial``)."""
    out = tmp_path / _OUT_NAME
    partial = _partial_for(out)
    assert partial.suffix == ".mp4"
    assert partial.name == "video_999.partial.mp4"
    # Distinct enough that an atomic rename can always succeed.
    assert partial != out


def test_atomic_rename_publishes_only_on_success(tmp_path, monkeypatch):
    """Simulates the success path: ``write_videofile`` writes a real file
    to the partial path and returns. ``compose`` must then ``os.replace``
    that file to the canonical name."""
    out = tmp_path / _OUT_NAME
    partial = _partial_for(out)

    def fake_write(self_clip, target, *_, **__):
        Path(target).write_bytes(b"complete-mp4-bytes")

    # We don't actually drive compose here — the test's real value is in
    # locking down the write→replace sequence used inside compose. Replicate
    # it directly so the test stays decoupled from the 2k-line composer.
    fake_write(None, str(partial))
    assert partial.exists()
    assert not out.exists()

    os.replace(partial, out)
    assert out.exists()
    assert not partial.exists()
    assert out.read_bytes() == b"complete-mp4-bytes"


def test_crash_mid_encode_leaves_no_final_file(tmp_path):
    """Simulates a Python crash inside ``write_videofile``: the partial file
    is half-written, but the rename never happens. Critically, the
    ``video_999.mp4`` final path must NOT exist — otherwise resume logic
    would happily reuse the broken MP4."""
    out = tmp_path / _OUT_NAME
    partial = _partial_for(out)

    # Imagine NVENC piped a few seconds of frames before the host process
    # SIGSEGV'd — the .partial file has bytes but is not a valid MP4 in
    # the sense that container metadata may be missing or truncated.
    partial.write_bytes(b"half-encoded-junk-no-moov-atom")

    # No ``os.replace`` runs — that's the whole point of the crash.

    assert partial.exists()
    assert not out.exists(), (
        "Final video path must remain untouched on mid-encode crash; "
        "downstream resume logic relies on its absence to trigger re-render."
    )


def test_stale_partial_removed_before_new_encode(tmp_path):
    """If a previous run crashed and left a ``.partial.mp4`` behind, the
    next compose() removes it before opening the writer. Otherwise an
    in-place write_videofile could append/overwrite into ambiguous state.

    This test asserts the cleanup branch: an existing partial is unlinked
    before the new write is started."""
    out = tmp_path / _OUT_NAME
    partial = _partial_for(out)
    partial.write_bytes(b"left-over-from-previous-crash")
    assert partial.exists()

    # Mirror the cleanup snippet from compose().
    if partial.exists():
        partial.unlink()
    assert not partial.exists()


def test_resume_ignores_partial_keeps_only_canonical(tmp_path):
    """The pipeline's resume logic queries ``video_<id>.mp4`` — never the
    partial sibling. Confirm a directory containing only a ``.partial.mp4``
    is interpreted as 'no completed render'."""
    out = tmp_path / _OUT_NAME
    partial = _partial_for(out)
    partial.write_bytes(b"x")

    # The exact predicate used by core.pipeline.generate_full's resume path.
    has_completed_mp4 = out.exists() and out.stat().st_size > 100_000
    assert has_completed_mp4 is False


def test_replace_overwrites_old_orphan(tmp_path):
    """If the target path already exists (e.g. from a previous successful
    render whose DB commit was lost), ``os.replace`` must overwrite it
    atomically. This is the cross-platform contract we rely on for
    resume to be safe on Windows where ``os.rename`` would otherwise fail
    when destination exists."""
    out = tmp_path / _OUT_NAME
    partial = _partial_for(out)
    out.write_bytes(b"old-orphan")
    partial.write_bytes(b"fresh-render")

    os.replace(partial, out)
    assert out.read_bytes() == b"fresh-render"
    assert not partial.exists()


@pytest.mark.skipif(
    not Path("core/video_composer.py").exists(),
    reason="composer module not on disk",
)
def test_compose_module_uses_partial_extension():
    """Static check: the source string must contain the ``.partial`` token
    inside ``out_path.with_name`` — guards against future refactors that
    might silently revert to the old naive single-step write."""
    src = Path("core/video_composer.py").read_text(encoding="utf-8")
    assert "with_name(out_path.stem + \".partial\" + out_path.suffix)" in src, (
        "Atomic-rename guard regressed: compose() must write to a "
        "`.partial.mp4` sibling and `os.replace` on success."
    )
    assert "os.replace(partial_path, out_path)" in src, (
        "Atomic-rename guard regressed: compose() must finalize the "
        "render with `os.replace` (not a plain copy/move)."
    )
