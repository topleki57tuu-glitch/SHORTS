"""Install repo Git hooks into ``.git/hooks/``.

``.git/`` is not version-controlled, so we keep canonical hook scripts
under ``scripts/git-hooks/`` and copy them in. Run once per fresh clone:

    python scripts/install_hooks.py

Idempotent — re-running just overwrites with the latest version. Pass
``--check`` to only verify the installed hook matches the canonical
source (useful from CI: warn if a developer hand-edited their local
hook and forgot to commit the change).
"""
from __future__ import annotations

import shutil
import stat
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "scripts" / "git-hooks"
DST_DIR = REPO_ROOT / ".git" / "hooks"

# Hooks we manage. Add new ones here as they're created.
HOOKS = ("pre-commit",)


def _read(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _install_one(name: str) -> str:
    src = SRC_DIR / name
    if not src.exists():
        raise FileNotFoundError(f"missing canonical hook: {src}")
    DST_DIR.mkdir(parents=True, exist_ok=True)
    dst = DST_DIR / name
    shutil.copyfile(src, dst)
    # Mark executable for POSIX shells (Git on Windows respects the
    # shebang regardless, but other tooling may not).
    try:
        mode = dst.stat().st_mode
        dst.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except Exception:
        pass
    return f"installed {name}"


def _check_one(name: str) -> tuple[bool, str]:
    src = _read(SRC_DIR / name)
    dst = _read(DST_DIR / name)
    if src is None:
        return False, f"missing canonical hook: {SRC_DIR / name}"
    if dst is None:
        return False, f"hook NOT installed: {DST_DIR / name}"
    if src.replace("\r\n", "\n") != dst.replace("\r\n", "\n"):
        return False, f"hook out of date: {DST_DIR / name}"
    return True, f"{name} OK"


def main() -> int:
    check_only = "--check" in sys.argv
    if check_only:
        all_ok = True
        for h in HOOKS:
            ok, msg = _check_one(h)
            print(("[OK]   " if ok else "[FAIL] ") + msg)
            all_ok = all_ok and ok
        if not all_ok:
            print("\nRun `python scripts/install_hooks.py` to install/refresh.")
            return 1
        return 0

    for h in HOOKS:
        msg = _install_one(h)
        print(f"  {msg} -> {DST_DIR / h}")
    print(
        "\nDone. The pre-commit hook will now run on every `git commit`.\n"
        "Skip occasionally with `git commit --no-verify`."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
