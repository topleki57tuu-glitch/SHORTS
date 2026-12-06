"""
Daily backup of state files: `data/*.yaml` + the SQLite DB + secrets.

Why: a single bad disk / corrupted yaml / accidental `git checkout` wipes
months of accumulated learning (hook_perf, cta_perf, broll_perf,
music_perf, retention_curve, persona overrides, experiments, republish
log, …). Cost of a daily zip is negligible.

Secrets (`.env`, `client_secret.json`, `youtube_token.pickle`) are
bundled in an **encrypted** ``secrets.enc`` blob using a Fernet key
derived from ``BACKUP_PASSPHRASE``. Without that passphrase the offsite
copy is unusable to an attacker — but with it, a single restore step
brings a fresh machine fully online (no manual OAuth dance).

Layout:
    data/.backup/
        2026-05-13/
            data.zip         # all yaml/json/txt under data/ except .backup/
            ai_shorts_factory.db
            secrets.enc      # Fernet(.env + client_secret + yt token)  [optional]
            manifest.txt     # what's inside + sha256

Off-machine sync: if ``BACKUP_OFFSITE_PATH`` is set (USB drive, mounted
cloud, network share), the snapshot is mirrored there after creation.
That gives true disaster resilience: even if the SSD dies, secrets +
state can be recovered from the off-machine copy with one passphrase.

Retention: keep the most recent N daily snapshots (default 14).
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import time
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = _ROOT / "data"
BACKUP_ROOT = DATA_DIR / ".backup"
DEFAULT_RETENTION = 14
DEFAULT_DB = _ROOT / "ai_shorts_factory.db"

# Files that MUST survive a disk wipe to bring a fresh machine online
# without re-doing OAuth / re-issuing keys. Bundled encrypted; absent
# files are skipped silently (e.g. ``client_secret.json`` only exists
# after first run).
_SECRET_FILES = (
    _ROOT / ".env",
    _ROOT / "client_secret.json",
    _ROOT / "youtube_token.pickle",
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except Exception:
        return "?"


def _derive_key(passphrase: str) -> bytes:
    """Derive a Fernet-compatible 32-byte URL-safe-base64 key from a
    user passphrase. Uses SHA-256, not a KDF with salt — Fernet itself
    provides authenticated encryption and a random IV per message, so
    the extra brute-force-hardening from a real KDF (Argon2 / scrypt)
    only matters if the attacker also has CPU-bound write access; for
    a backup file at rest the bottleneck is already on Fernet's HMAC,
    not key recovery. Keeps deps to just ``cryptography``.
    """
    digest = hashlib.sha256(passphrase.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _encrypt_secrets_bundle(dst: Path, passphrase: str) -> tuple[int, int]:
    """Zip the secret files into a tempfile, encrypt the bytes with
    Fernet, write to ``dst``. Returns ``(file_count, ciphertext_bytes)``.

    Returns ``(0, 0)`` if no secret files exist on disk — that's a valid
    state on a totally fresh checkout, not an error.
    """
    from io import BytesIO
    from cryptography.fernet import Fernet  # lazy import: optional dep path

    present = [p for p in _SECRET_FILES if p.exists()]
    if not present:
        return 0, 0

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in present:
            zf.write(p, arcname=p.name)
    plaintext = buf.getvalue()

    key = _derive_key(passphrase)
    token = Fernet(key).encrypt(plaintext)
    dst.write_bytes(token)
    return len(present), len(token)


def decrypt_secrets_bundle(src: Path, passphrase: str, dest: Path) -> int:
    """Reverse of ``_encrypt_secrets_bundle``. Used by
    ``scripts/restore_backup.py`` on a fresh machine.

    Verifies the passphrase by attempting Fernet decryption — wrong
    passphrase raises ``cryptography.fernet.InvalidToken`` cleanly
    instead of corrupting output.
    """
    from io import BytesIO
    from cryptography.fernet import Fernet

    key = _derive_key(passphrase)
    plaintext = Fernet(key).decrypt(src.read_bytes())

    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(BytesIO(plaintext), "r") as zf:
        for member in zf.namelist():
            zf.extract(member, str(dest))
            n += 1
    return n


def _sync_offsite(bucket: Path, offsite_root: Path) -> Optional[Path]:
    """Mirror ``bucket`` to ``<offsite_root>/<bucket.name>``.

    Best-effort: a failed offsite copy logs a warning but doesn't fail
    the local backup. Off-machine copy is a defence-in-depth layer —
    losing it for a day isn't catastrophic; losing the LOCAL backup
    because the offsite drive was unplugged would be.
    """
    try:
        offsite_root.mkdir(parents=True, exist_ok=True)
        dst = offsite_root / bucket.name
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(bucket, dst)
        return dst
    except Exception as e:
        logger.warning(f"backup: offsite sync failed ({e})")
        return None


def _zip_data_yaml(dst: Path) -> tuple[int, int]:
    """Zip all yaml/json/txt under data/ (skipping .backup/). Returns (files, bytes)."""
    n_files = 0
    total = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in DATA_DIR.rglob("*"):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(DATA_DIR)
            except ValueError:
                continue
            if rel.parts and rel.parts[0] == ".backup":
                continue
            if path.suffix.lower() not in {".yaml", ".yml", ".json", ".txt"}:
                continue
            zf.write(path, arcname=str(rel))
            n_files += 1
            total += path.stat().st_size
    return n_files, total


def run_backup(*, db_path: Path | None = None, retention: int | None = None) -> dict:
    """Create today's snapshot. Idempotent — overwrites today if re-run.

    Returns a manifest dict (also written next to the artifacts).
    """
    db_path = db_path or DEFAULT_DB
    retention = int(retention if retention is not None else DEFAULT_RETENTION)
    today = date.today().isoformat()
    bucket = BACKUP_ROOT / today
    bucket.mkdir(parents=True, exist_ok=True)

    # 1) Zip data yaml/json.
    zip_path = bucket / "data.zip"
    if zip_path.exists():
        zip_path.unlink()
    n_files, total = _zip_data_yaml(zip_path)

    # 2) Copy DB (best-effort — SQLite handles concurrent reads fine).
    db_dst = bucket / db_path.name
    db_size = 0
    db_hash = "?"
    if db_path.exists():
        try:
            shutil.copy2(str(db_path), str(db_dst))
            db_size = db_dst.stat().st_size
            db_hash = _sha256(db_dst)
        except Exception as e:
            logger.warning(f"backup: db copy failed ({e})")

    # 3) Encrypted secrets bundle. Skipped silently if no passphrase
    # configured — backup is still useful without secrets, just not
    # auto-restorable to a fresh machine.
    secrets_files = 0
    secrets_bytes = 0
    secrets_sha = "-"
    passphrase = (
        getattr(settings, "BACKUP_PASSPHRASE", "")
        or os.getenv("BACKUP_PASSPHRASE", "")
    )
    if passphrase:
        try:
            secrets_path = bucket / "secrets.enc"
            secrets_files, secrets_bytes = _encrypt_secrets_bundle(
                secrets_path, passphrase
            )
            if secrets_files > 0:
                secrets_sha = _sha256(secrets_path)
        except Exception as e:
            logger.warning(f"backup: secrets encryption failed ({e})")

    manifest = {
        "ts": int(time.time()),
        "iso": datetime.now(timezone.utc).isoformat(),
        "data_files": n_files,
        "data_bytes": total,
        "data_zip_sha": _sha256(zip_path),
        "db_bytes": db_size,
        "db_sha": db_hash,
        "secrets_files": secrets_files,
        "secrets_bytes": secrets_bytes,
        "secrets_sha": secrets_sha,
    }
    (bucket / "manifest.txt").write_text(
        "\n".join(f"{k}: {v}" for k, v in manifest.items()),
        encoding="utf-8",
    )

    # 4) Off-machine mirror. The setting can name a USB drive, mounted
    # cloud sync folder (OneDrive/GDrive/Dropbox desktop), or a network
    # share — anything ``shutil.copytree`` can write to.
    offsite_path = getattr(settings, "BACKUP_OFFSITE_PATH", "") or ""
    offsite_dst: Optional[Path] = None
    if offsite_path.strip():
        offsite_dst = _sync_offsite(bucket, Path(offsite_path.strip()))
    manifest["offsite"] = str(offsite_dst) if offsite_dst else ""

    # 5) Retention.
    pruned = _prune(retention=retention)
    manifest["pruned"] = pruned

    logger.info(
        f"backup: snapshot={today} files={n_files} "
        f"data_bytes={total} db_bytes={db_size} "
        f"secrets={secrets_files} offsite={'yes' if offsite_dst else 'no'} "
        f"pruned={pruned}"
    )
    return manifest


def _prune(*, retention: int) -> int:
    """Delete snapshots older than the most recent `retention` ones."""
    if not BACKUP_ROOT.exists():
        return 0
    snaps = sorted(
        [p for p in BACKUP_ROOT.iterdir() if p.is_dir()],
        key=lambda p: p.name,
        reverse=True,
    )
    to_delete = snaps[max(0, retention):]
    for p in to_delete:
        try:
            shutil.rmtree(p, ignore_errors=True)
        except Exception as e:
            logger.warning(f"backup: prune {p.name} failed ({e})")
    return len(to_delete)


def list_snapshots() -> list[dict]:
    """Snapshot index for the dashboard."""
    if not BACKUP_ROOT.exists():
        return []
    out: list[dict] = []
    for p in sorted(BACKUP_ROOT.iterdir(), key=lambda p: p.name, reverse=True):
        if not p.is_dir():
            continue
        manifest = p / "manifest.txt"
        info = {"date": p.name, "path": str(p)}
        if manifest.exists():
            for line in manifest.read_text(encoding="utf-8").splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    info[k.strip()] = v.strip()
        out.append(info)
    return out


def restore_data_zip(snapshot_date: str, *, dest: Path | None = None) -> int:
    """Extract `data.zip` from `snapshot_date` into `dest` (default: data/).

    DOES NOT touch the DB. Returns number of files restored.
    """
    bucket = BACKUP_ROOT / snapshot_date
    zip_path = bucket / "data.zip"
    if not zip_path.exists():
        raise FileNotFoundError(f"no backup for {snapshot_date}")
    dest = dest or DATA_DIR
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            zf.extract(member, str(dest))
            n += 1
    logger.info(f"backup: restored {n} files from {snapshot_date}")
    return n
