"""Unit tests for core.backup."""

import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import backup  # noqa: E402


@pytest.fixture
def fake_data(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "hook_perf.yaml").write_text("weights:\n  a: 0.5\n", encoding="utf-8")
    (data / "cta_perf.yaml").write_text("videos: {}\n", encoding="utf-8")
    sub = data / "subdir"
    sub.mkdir()
    (sub / "nested.json").write_text("{}", encoding="utf-8")
    # Junk that should be skipped.
    (data / "skip.bin").write_bytes(b"\x00\x01\x02")
    db = tmp_path / "fake.db"
    db.write_bytes(b"SQLITE_FAKE")
    monkeypatch.setattr(backup, "DATA_DIR", data)
    monkeypatch.setattr(backup, "BACKUP_ROOT", data / ".backup")
    monkeypatch.setattr(backup, "DEFAULT_DB", db)
    return tmp_path


def test_run_backup_creates_zip_and_db_copy(fake_data):
    manifest = backup.run_backup()
    assert manifest["data_files"] == 3  # hook_perf, cta_perf, subdir/nested
    assert manifest["db_bytes"] > 0
    snaps = backup.list_snapshots()
    assert len(snaps) == 1
    bucket = Path(snaps[0]["path"])
    assert (bucket / "data.zip").exists()
    assert (bucket / "fake.db").exists()
    assert (bucket / "manifest.txt").exists()
    # Zip contents
    with zipfile.ZipFile(bucket / "data.zip") as zf:
        names = set(zf.namelist())
    assert any(n.endswith("hook_perf.yaml") for n in names)
    assert any("nested.json" in n for n in names)
    assert not any(n.endswith("skip.bin") for n in names)


def test_run_backup_idempotent_same_day(fake_data):
    backup.run_backup()
    backup.run_backup()  # should overwrite, not duplicate
    assert len(backup.list_snapshots()) == 1


def test_retention_prunes_old_snapshots(fake_data, monkeypatch):
    # Pre-create 5 fake old snapshots.
    for d in ("2020-01-01", "2020-01-02", "2020-01-03", "2020-01-04", "2020-01-05"):
        (backup.BACKUP_ROOT / d).mkdir(parents=True)
        (backup.BACKUP_ROOT / d / "manifest.txt").write_text("ts: 0", encoding="utf-8")
    backup.run_backup(retention=3)
    snaps = [s["date"] for s in backup.list_snapshots()]
    assert len(snaps) == 3
    # Today's snapshot must be present.
    today = snaps[0]
    assert today >= "2020-01-05"


def test_restore_data_zip_extracts(fake_data, tmp_path):
    backup.run_backup()
    snaps = backup.list_snapshots()
    dest = tmp_path / "restored"
    n = backup.restore_data_zip(snaps[0]["date"], dest=dest)
    assert n == 3
    assert (dest / "hook_perf.yaml").exists()
    assert (dest / "subdir" / "nested.json").exists()


def test_restore_missing_snapshot_raises(fake_data):
    with pytest.raises(FileNotFoundError):
        backup.restore_data_zip("1999-01-01")
