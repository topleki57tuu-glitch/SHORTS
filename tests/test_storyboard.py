"""Tests for storyboard: beat splitting, prompt gen, backend abstraction, ffmpeg."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import storyboard


# --------------- split_beats ---------------

def test_split_beats_empty():
    assert storyboard.split_beats("") == []
    assert storyboard.split_beats("    ") == []


def test_split_beats_strips_dialog_tags():
    s = (
        "[A]: Слушайте, я обнаружил вот что. "
        "[B]: А что именно? "
        "[A]: GPT-5 умеет делать редкие вещи. "
        "[B]: Ого! Расскажи подробнее."
    )
    beats = storyboard.split_beats(s, target_count=4)
    assert beats
    assert all("[A]:" not in b and "[B]:" not in b for b in beats)


def test_split_beats_merges_short_sentences():
    s = "Это коротко. И это. И вот это. А теперь длинное предложение для теста."
    beats = storyboard.split_beats(s, target_count=5)
    # Short sentences should be coalesced to meet MIN_BEAT_CHARS.
    assert all(len(b) >= 20 or b == beats[-1] for b in beats)


def test_split_beats_caps_to_target_count():
    long = " ".join(f"Предложение номер {i}, оно достаточно длинное для теста." for i in range(20))
    beats = storyboard.split_beats(long, target_count=3)
    assert len(beats) == 3


# --------------- make_image_prompt ---------------

@pytest.mark.asyncio
async def test_make_image_prompt_uses_llm(monkeypatch):
    async def _fake(p, s):
        return "a developer staring at a glowing monitor in a dim room"
    class _M: pass
    _M.generate = _fake
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    out = await storyboard.make_image_prompt("Программист тестирует AI агента")
    assert "developer" in out.lower()
    # Style tail enforced.
    assert "9:16" in out.lower()
    assert "no text" in out.lower()


@pytest.mark.asyncio
async def test_make_image_prompt_falls_back_on_llm_failure(monkeypatch):
    async def _err(p, s):
        raise RuntimeError("boom")
    class _M: pass
    _M.generate = _err
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    out = await storyboard.make_image_prompt("Тестовая реплика про AI")
    assert "vertical 9:16" in out
    assert "Тестовая реплика" in out


@pytest.mark.asyncio
async def test_make_image_prompt_falls_back_on_short_response(monkeypatch):
    async def _short(p, s):
        return "ok"
    class _M: pass
    _M.generate = _short
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    out = await storyboard.make_image_prompt("Реальный осмысленный текст")
    assert len(out) > 30


@pytest.mark.asyncio
async def test_make_image_prompt_empty_beat_returns_fallback():
    out = await storyboard.make_image_prompt("")
    assert "vertical" in out.lower()


# --------------- backend ---------------

class _StubBackend(storyboard.ImageBackend):
    def __init__(self):
        self.calls = []

    def generate(self, prompt, out_path, *, video_id):
        self.calls.append((prompt, str(out_path), video_id))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
        return out_path


def test_set_and_get_backend(monkeypatch):
    stub = _StubBackend()
    storyboard.set_backend(stub)
    assert storyboard.get_backend() is stub


# --------------- compose_clip ---------------

def test_compose_clip_returns_none_when_image_missing(tmp_path):
    out = storyboard.compose_clip(tmp_path / "missing.png", tmp_path / "out.mp4")
    assert out is None


def test_compose_clip_calls_ffmpeg(monkeypatch, tmp_path):
    img = tmp_path / "in.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 200)
    out = tmp_path / "out.mp4"

    seen: dict = {}
    def _fake_run(cmd, **kw):
        seen["cmd"] = cmd
        out.write_bytes(b"FAKE_MP4")
        class _R: returncode = 0
        return _R()
    monkeypatch.setattr(storyboard.subprocess, "run", _fake_run)

    res = storyboard.compose_clip(img, out, duration_s=3.0)
    assert res == out
    # Sanity: zoompan filter present.
    flat = " ".join(seen["cmd"])
    assert "zoompan" in flat
    assert "1080x1920" in flat


def test_compose_clip_swallows_ffmpeg_error(monkeypatch, tmp_path):
    img = tmp_path / "in.png"; img.write_bytes(b"x")
    def _err(cmd, **kw):
        raise RuntimeError("ffmpeg failed")
    monkeypatch.setattr(storyboard.subprocess, "run", _err)
    assert storyboard.compose_clip(img, tmp_path / "o.mp4") is None


# --------------- compose_storyboard ---------------

@pytest.mark.asyncio
async def test_compose_storyboard_disabled_returns_empty(monkeypatch):
    monkeypatch.setattr(storyboard.settings, "STORYBOARD_ENABLED", False)
    out = await storyboard.compose_storyboard("Текст", video_id=1)
    assert out == []


@pytest.mark.asyncio
async def test_compose_storyboard_empty_script(monkeypatch):
    monkeypatch.setattr(storyboard.settings, "STORYBOARD_ENABLED", True)
    out = await storyboard.compose_storyboard("", video_id=1)
    assert out == []


@pytest.mark.asyncio
async def test_compose_storyboard_full_flow(monkeypatch, tmp_path):
    monkeypatch.setattr(storyboard.settings, "STORYBOARD_ENABLED", True)
    monkeypatch.setattr(storyboard, "OUTPUT_DIR", tmp_path / "sb")
    monkeypatch.setattr(storyboard, "make_image_prompt",
                        AsyncMock(return_value="dummy prompt 9:16 no text"))
    stub = _StubBackend()
    storyboard.set_backend(stub)

    composed_paths: list = []
    def _fake_compose(img, mp4, **kw):
        mp4.write_bytes(b"x")
        composed_paths.append(mp4)
        return mp4
    monkeypatch.setattr(storyboard, "compose_clip", _fake_compose)

    script = (
        "Слушайте, у меня есть забавный пример из практики. "
        "Возьмём агента и попросим его написать SQL. "
        "Он сделает это, но с одной странной ошибкой. "
        "А вы попадались на такое же? Расскажите в комментариях."
    )
    out = await storyboard.compose_storyboard(script, video_id=42, beats=3)
    assert len(out) == 3
    assert len(stub.calls) == 3
    # Files placed under the right per-video dir.
    assert all(str(tmp_path / "sb" / "42") in str(p) for p in out)
