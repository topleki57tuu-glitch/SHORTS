"""Restore a backup snapshot onto a (possibly fresh) machine.

Use this after a disk replacement / new laptop / "I just want to bring
the canary up" scenario. The pipeline is designed so that running this
script + ``python main.py`` is the entire recovery procedure:

  1. ``python scripts/restore_backup.py <date> [--from <offsite-path>]``
  2. ``python main.py``

What gets restored:

  - All yaml/json under ``data/`` (hook_perf, retention_curve,
    cost_log, etc.) — overwrites in place.
  - ``ai_shorts_factory.db`` — overwrites the live DB only if the
    target file doesn't exist OR ``--force-db`` is passed (refusing
    to silently clobber the running DB is a deliberate safety net).
  - ``.env``, ``client_secret.json``, ``youtube_token.pickle`` — only
    if ``secrets.enc`` is present in the snapshot AND
    ``BACKUP_PASSPHRASE`` (or ``--passphrase``) is provided.

A wrong passphrase fails cleanly with an ``InvalidToken`` error before
anything is written, so it's safe to retry.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.backup import (  # noqa: E402
    BACKUP_ROOT, DATA_DIR, DEFAULT_DB, decrypt_secrets_bundle, list_snapshots,
)


def _restore_data_zip(zip_path: Path) -> int:
    """Extract data.zip back into DATA_DIR. Existing files are
    overwritten — that's the whole point of restore."""
    if not zip_path.exists():
        return 0
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            zf.extract(member, str(DATA_DIR))
            n += 1
    return n


def _restore_db(src: Path, *, force: bool) -> tuple[bool, str]:
    """Copy the SQLite file back into place. Refuses to overwrite a
    live DB unless ``--force-db`` is set — the operator running this
    script on the production box by mistake would otherwise lose state
    accumulated since the last backup."""
    if not src.exists():
        return False, "no db in snapshot"
    if DEFAULT_DB.exists() and not force:
        return False, (
            f"refusing to overwrite existing {DEFAULT_DB.name} "
            f"(pass --force-db to confirm)"
        )
    shutil.copy2(src, DEFAULT_DB)
    return True, f"restored {DEFAULT_DB.name} ({src.stat().st_size} bytes)"


def _restore_secrets(src: Path, passphrase: str) -> tuple[bool, str]:
    if not src.exists():
        return False, "no secrets.enc in snapshot"
    if not passphrase:
        return False, "secrets.enc present but --passphrase / BACKUP_PASSPHRASE not provided"
    n = decrypt_secrets_bundle(src, passphrase, dest=Path(__file__).resolve().parent.parent)
    return True, f"restored {n} secret file(s)"


def main() -> int:
    parser = argparse.ArgumentParser(description="Restore an AI Shorts Factory backup snapshot")
    parser.add_argument("date", nargs="?", help="Snapshot date YYYY-MM-DD. Omit to list available.")
    parser.add_argument(
        "--from", dest="from_path",
        help="Source root (e.g. an offsite path). Default: data/.backup/",
    )
    parser.add_argument(
        "--passphrase", default=os.getenv("BACKUP_PASSPHRASE", ""),
        help="Decryption passphrase for secrets.enc (defaults to $BACKUP_PASSPHRASE)",
    )
    parser.add_argument(
        "--force-db", action="store_true",
        help="Allow overwriting an existing live DB. DESTRUCTIVE.",
    )
    args = parser.parse_args()

    src_root = Path(args.from_path).resolve() if args.from_path else BACKUP_ROOT

    if not args.date:
        snaps = []
        if src_root.exists():
            snaps = sorted(
                [p.name for p in src_root.iterdir() if p.is_dir()],
                reverse=True,
            )
        if not snaps:
            print(f"No snapshots found under {src_root}")
            return 1
        print(f"Available snapshots in {src_root}:")
        for s in snaps[:20]:
            print(f"  {s}")
        print("\nUsage:  python scripts/restore_backup.py <YYYY-MM-DD>")
        return 0

    bucket = src_root / args.date
    if not bucket.exists():
        print(f"FAIL: no snapshot at {bucket}")
        return 1

    print(f"Restoring from {bucket}")
    n_yaml = _restore_data_zip(bucket / "data.zip")
    print(f"  data: {n_yaml} file(s)")

    db_src = next(bucket.glob("*.db"), None)
    if db_src is not None:
        ok, msg = _restore_db(db_src, force=args.force_db)
        print(f"  db:   {'ok' if ok else 'skip'} — {msg}")
    else:
        print("  db:   skip — no .db in snapshot")

    secrets_src = bucket / "secrets.enc"
    if secrets_src.exists():
        ok, msg = _restore_secrets(secrets_src, args.passphrase)
        print(f"  sec:  {'ok' if ok else 'skip'} — {msg}")
    else:
        print("  sec:  skip — no secrets.enc in snapshot")

    print("\nDone. Next: python main.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
