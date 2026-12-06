"""CLI for toggling and inspecting dry-run mode.

Usage:
    python scripts/dry_run.py status
    python scripts/dry_run.py on
    python scripts/dry_run.py off

The toggle is persisted by writing ``DRY_RUN_PUBLISH=1`` (or 0) into
``.env``. Because ``config.settings`` reads ``.env`` on import, a fresh
``python main.py`` after toggling picks up the new state — no code
change needed. The pipeline does NOT need to be restarted mid-flight
for this to take effect on the NEXT publish task (``is_dry_run()`` is
re-evaluated on each call, not cached).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ENV_PATH = ROOT / ".env"
ENV_KEY = "DRY_RUN_PUBLISH"


def _read_env() -> dict[str, str]:
    """Tolerant .env parser. Doesn't handle quoting / continuations —
    enough for the simple ``KEY=value`` lines this codebase uses."""
    if not ENV_PATH.exists():
        return {}
    out: dict[str, str] = {}
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*?)\s*$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _set_env_key(value: str) -> None:
    """Upsert ``DRY_RUN_PUBLISH=value`` in ``.env``. Preserves all other
    lines (including comments and blanks) verbatim — we only touch the
    line that controls this setting."""
    if not ENV_PATH.exists():
        ENV_PATH.write_text(f"{ENV_KEY}={value}\n", encoding="utf-8")
        return
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    found = False
    for i, line in enumerate(lines):
        if re.match(rf"^\s*{ENV_KEY}\s*=", line):
            lines[i] = f"{ENV_KEY}={value}"
            found = True
            break
    if not found:
        lines.append(f"{ENV_KEY}={value}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def cmd_status() -> int:
    """Print current state + how many dry-run previews are on disk."""
    # Import lazily so ``--help`` works even without the full env set up.
    try:
        from core.dry_run import status_summary
        info = status_summary()
    except Exception as e:
        print(f"FAIL: could not import core.dry_run ({e})")
        return 2

    env = _read_env()
    env_value = env.get(ENV_KEY, "<unset>")

    print(f"\n=== Dry-run status ===")
    print(f"  Live setting  : {'ON' if info['enabled'] else 'OFF'}")
    print(f"  .env entry    : {ENV_KEY}={env_value}")
    print(f"  Preview dir   : {info['output_dir']}")
    if info["preview_files"]:
        print(f"  Preview files : {len(info['preview_files'])}")
        for f in info["preview_files"][:10]:
            print(f"    - {f}")
        if len(info["preview_files"]) > 10:
            print(f"    ... +{len(info['preview_files']) - 10} more")
    else:
        print(f"  Preview files : (none)")

    if env_value not in ("0", "1", "<unset>", "false", "true", "False", "True"):
        print(f"\n  ⚠ {ENV_KEY} has unexpected value {env_value!r}")
        print(f"    Recognized: 0, 1, true, false")
    return 0


def _toggle(value: str, label: str) -> int:
    _set_env_key(value)
    # Reflect immediately in the in-memory settings so any further
    # in-process call (e.g. interactive REPL) sees the new state.
    try:
        os.environ[ENV_KEY] = value
        from config import settings
        settings.DRY_RUN_PUBLISH = (value == "1")
    except Exception:
        pass
    print(f"Dry-run mode: {label}")
    print(f"  ({ENV_PATH} updated: {ENV_KEY}={value})")
    print(f"  Pipeline restart NOT required — next publish picks up the change.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Toggle dry-run mode for the YouTube publish step")
    parser.add_argument("action", choices=("status", "on", "off"))
    args = parser.parse_args()

    if args.action == "status":
        return cmd_status()
    if args.action == "on":
        return _toggle("1", "ON (uploads will be mocked)")
    return _toggle("0", "OFF (uploads will go to YouTube)")


if __name__ == "__main__":
    raise SystemExit(main())
