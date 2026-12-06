"""Tests for one-button background music update workflow."""
from __future__ import annotations

from pathlib import Path

from core import music_update as mu


def _isolate(monkeypatch, tmp_path):
    incoming = tmp_path / "assets" / "music_incoming"
    active = tmp_path / "assets" / "music"
    incoming.mkdir(parents=True)
    active.mkdir(parents=True)
    monkeypatch.setattr(mu, "ROOT", tmp_path)
    monkeypatch.setattr(mu, "INCOMING", incoming)
    monkeypatch.setattr(mu, "ACTIVE", active)
    monkeypatch.setattr(mu, "LICENSES", tmp_path / "assets" / "LICENSES.md")
    return incoming, active


def test_update_music_dry_run_does_not_move(monkeypatch, tmp_path):
    incoming, active = _isolate(monkeypatch, tmp_path)
    src = incoming / "Cool Track 12345.mp3"
    src.write_bytes(b"x" * 600_000)

    result = mu.update_music(apply=False)

    assert result.ok is True
    assert src.exists()
    assert not list(active.iterdir())
    assert result.moved[0][0] == "Cool Track 12345.mp3"


def test_update_music_moves_refreshes_and_checks(monkeypatch, tmp_path):
    incoming, active = _isolate(monkeypatch, tmp_path)
    src = incoming / "Cool Track 12345.mp3"
    src.write_bytes(b"x" * 600_000)

    calls: list[tuple[str, tuple[str, ...]]] = []
    def fake_run(script: str, *args: str):
        calls.append((script, args))
        return 0, f"OK {script}"
    monkeypatch.setattr(mu, "_run_py_script", fake_run)

    result = mu.update_music(apply=True)

    assert result.ok is True
    assert not src.exists()
    moved_files = list(active.glob("*.mp3"))
    assert len(moved_files) == 1
    assert moved_files[0].read_bytes() == b"x" * 600_000
    assert ("refresh_licenses.py", ()) in calls
    assert ("verify_licenses.py", ()) in calls


def test_update_music_fails_on_sfx_sized_music(monkeypatch, tmp_path):
    incoming, active = _isolate(monkeypatch, tmp_path)
    src = incoming / "Tiny.mp3"
    src.write_bytes(b"x" * 100)
    monkeypatch.setattr(mu, "_run_py_script", lambda *a: (0, "OK"))

    result = mu.update_music(apply=True)

    assert result.ok is False
    assert any("< 500 KB" in e for e in result.errors)


def test_telegram_music_update_handler(monkeypatch, tmp_path):
    from core import telegram_admin as ta

    sent: list[str] = []
    monkeypatch.setattr(ta, "_send", lambda chat_id, text, parse_mode="HTML": sent.append(text))

    class FakeResult:
        ok = True
        def summary_text(self):
            return "OK moved 1"

    import core.music_update as mu_mod
    monkeypatch.setattr(mu_mod, "INCOMING", tmp_path / "assets" / "music_incoming")
    monkeypatch.setattr(mu_mod, "update_music", lambda apply=True: FakeResult())

    ta.cmd_music_update(123, "")

    assert len(sent) == 2
    assert "Обновляю музыку" in sent[0]
    assert "OK moved 1" in sent[1]
