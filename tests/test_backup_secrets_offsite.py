"""Tests for the encrypted-secrets + off-machine sync extensions to
``core.backup``.

The original ``run_backup`` was already covered by light smoke tests
elsewhere. This file pins the NEW behaviour:

  - Secrets are encrypted with Fernet and round-trip cleanly with the
    correct passphrase.
  - Wrong passphrase fails BEFORE writing anything (no silent corrupt).
  - Off-machine sync mirrors the snapshot under the configured path.
  - Both features fail-open: a broken offsite drive or missing
    passphrase must NOT fail the local backup.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from core import backup as backup_mod


@pytest.fixture
def fake_secrets(tmp_path, monkeypatch):
    """Stub the secret-files list to point at a sandbox dir so the test
    doesn't depend on the developer's actual `.env`."""
    secret1 = tmp_path / "fake.env"
    secret1.write_text("LLM_API_KEY=sk-test123\n", encoding="utf-8")
    secret2 = tmp_path / "fake_token.pickle"
    secret2.write_bytes(b"\x80\x04fake-pickle-bytes")
    monkeypatch.setattr(backup_mod, "_SECRET_FILES", (secret1, secret2))
    return [secret1, secret2]


class TestSecretsRoundtrip:
    def test_encrypt_then_decrypt_recovers_originals(self, tmp_path, fake_secrets):
        bundle = tmp_path / "secrets.enc"
        n_files, n_bytes = backup_mod._encrypt_secrets_bundle(bundle, "right-pass")

        assert n_files == 2
        assert n_bytes > 0
        assert bundle.exists()
        # Ciphertext should NOT contain the plaintext API key.
        raw = bundle.read_bytes()
        assert b"sk-test123" not in raw

        dest = tmp_path / "restored"
        n = backup_mod.decrypt_secrets_bundle(bundle, "right-pass", dest)
        assert n == 2
        assert (dest / "fake.env").read_text(encoding="utf-8") == "LLM_API_KEY=sk-test123\n"
        assert (dest / "fake_token.pickle").read_bytes() == b"\x80\x04fake-pickle-bytes"

    def test_wrong_passphrase_fails_cleanly(self, tmp_path, fake_secrets):
        from cryptography.fernet import InvalidToken

        bundle = tmp_path / "secrets.enc"
        backup_mod._encrypt_secrets_bundle(bundle, "right-pass")

        dest = tmp_path / "restored"
        with pytest.raises(InvalidToken):
            backup_mod.decrypt_secrets_bundle(bundle, "wrong-pass", dest)

        # Critically: dest must be empty — no partial write on auth fail.
        assert not dest.exists() or not any(dest.iterdir())

    def test_no_secret_files_returns_zero_no_crash(self, tmp_path, monkeypatch):
        """Fresh checkout with no .env yet must not error out — the
        rest of the backup (yaml + db) should still proceed."""
        monkeypatch.setattr(backup_mod, "_SECRET_FILES", (tmp_path / "nonexistent",))
        bundle = tmp_path / "secrets.enc"

        n_files, n_bytes = backup_mod._encrypt_secrets_bundle(bundle, "anything")

        assert n_files == 0 and n_bytes == 0
        assert not bundle.exists()  # nothing to write


class TestOffsiteSync:
    def test_copies_bucket_to_offsite_root(self, tmp_path):
        bucket = tmp_path / "src" / "2026-05-23"
        bucket.mkdir(parents=True)
        (bucket / "data.zip").write_bytes(b"fake-zip-data")
        (bucket / "manifest.txt").write_text("ts: 123\n", encoding="utf-8")

        offsite_root = tmp_path / "offsite"
        result = backup_mod._sync_offsite(bucket, offsite_root)

        assert result is not None
        mirrored = offsite_root / "2026-05-23"
        assert mirrored.exists()
        assert (mirrored / "data.zip").read_bytes() == b"fake-zip-data"
        assert (mirrored / "manifest.txt").read_text(encoding="utf-8") == "ts: 123\n"

    def test_replaces_existing_bucket_idempotently(self, tmp_path):
        """Re-running the daily backup must not pile up old files in
        the offsite mirror — we want today's state to match exactly."""
        bucket = tmp_path / "src" / "2026-05-23"
        bucket.mkdir(parents=True)
        (bucket / "data.zip").write_bytes(b"v2")

        offsite_root = tmp_path / "offsite"
        stale = offsite_root / "2026-05-23"
        stale.mkdir(parents=True)
        (stale / "stale-file.txt").write_text("should be removed", encoding="utf-8")

        backup_mod._sync_offsite(bucket, offsite_root)

        assert not (stale / "stale-file.txt").exists()
        assert (stale / "data.zip").read_bytes() == b"v2"

    def test_unreachable_offsite_path_returns_none_and_does_not_raise(
            self, tmp_path):
        """Critical fail-open: an unplugged USB drive or unmounted
        network share must NOT fail the entire backup job."""
        bucket = tmp_path / "src" / "2026-05-23"
        bucket.mkdir(parents=True)
        (bucket / "data.zip").write_bytes(b"x")

        # Use a clearly-invalid path that copytree will reject. On both
        # POSIX and Windows, a path containing a NUL byte or a path
        # under a non-existent drive letter raises predictably. We use
        # an unwritable read-only location: a regular file used as a
        # parent directory.
        not_a_dir = tmp_path / "not_a_dir"
        not_a_dir.write_text("I'm a file, not a directory", encoding="utf-8")
        bad_offsite = not_a_dir / "subdir"

        # Should not raise; should return None and log a warning.
        result = backup_mod._sync_offsite(bucket, bad_offsite)
        assert result is None


class TestKeyDerivation:
    def test_same_passphrase_yields_same_key(self):
        k1 = backup_mod._derive_key("alpha")
        k2 = backup_mod._derive_key("alpha")
        assert k1 == k2

    def test_different_passphrases_yield_different_keys(self):
        k1 = backup_mod._derive_key("alpha")
        k2 = backup_mod._derive_key("beta")
        assert k1 != k2

    def test_key_is_fernet_compatible(self):
        from cryptography.fernet import Fernet

        key = backup_mod._derive_key("anything")
        # Fernet's constructor raises ValueError if key isn't 32 bytes
        # URL-safe base64 — so this round-trip is the spec check.
        f = Fernet(key)
        token = f.encrypt(b"hello")
        assert f.decrypt(token) == b"hello"
