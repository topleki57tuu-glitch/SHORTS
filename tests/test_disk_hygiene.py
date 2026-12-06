"""Unit tests for core.disk_hygiene."""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import disk_hygiene  # noqa: E402


def _make(p: Path, age_days: float, size: int = 100):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    past = time.time() - age_days * 86400
    os.utime(p, (past, past))


def test_eligible_threshold():
    p = Path(__file__).parent / "_tmp_dh.txt"
    _make(p, age_days=10)
    assert disk_hygiene._eligible(p, max_age_days=5) is True
    assert disk_hygiene._eligible(p, max_age_days=20) is False
    p.unlink()


def test_sweep_dry_run_doesnt_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    rules = {"output/audio": 7}
    audio = tmp_path / "output" / "audio"
    _make(audio / "old.wav", age_days=10)
    _make(audio / "new.wav", age_days=1)

    res = disk_hygiene.sweep(apply=False, rules=rules)
    assert res["files"] == 1
    # Files still present.
    assert (audio / "old.wav").exists()
    assert (audio / "new.wav").exists()


def test_sweep_apply_removes_old(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    rules = {"output/audio": 7}
    audio = tmp_path / "output" / "audio"
    _make(audio / "old.wav", age_days=10, size=500)
    _make(audio / "new.wav", age_days=1, size=300)

    res = disk_hygiene.sweep(apply=True, rules=rules)
    assert res["files"] == 1
    assert res["freed_bytes"] == 500
    assert not (audio / "old.wav").exists()
    assert (audio / "new.wav").exists()


def test_sweep_skips_missing_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    rules = {"output/does_not_exist": 7}
    res = disk_hygiene.sweep(apply=True, rules=rules)
    assert res["files"] == 0


def test_sweep_recursive(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    rules = {"output/pexels": 7}
    deep = tmp_path / "output" / "pexels" / "subdir"
    _make(deep / "old.mp4", age_days=10, size=1000)
    res = disk_hygiene.sweep(apply=True, rules=rules)
    assert res["files"] == 1
    assert not (deep / "old.mp4").exists()
