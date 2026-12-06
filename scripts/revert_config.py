"""
Manual rollback helper for :mod:`core.regression_guard`.

When the guard flags a retention regression, the operator runs this
script to see *exactly* which settings drifted between the two
cohorts and get a ready-to-paste ``.env`` override that restores
the previous values.

Why manual instead of automatic?
--------------------------------
Auto-reverting on a noisy retention signal is dangerous — three
cohorts of bad luck can look identical to a real regression. The
guard *reports*; this script *executes* the revert when a human
agrees with the diagnosis.

Usage
-----
    python scripts/revert_config.py                # show diagnosis only
    python scripts/revert_config.py --env          # also print .env diff
    python scripts/revert_config.py --apply        # write to .env.rollback

The ``--apply`` mode never touches ``.env`` directly — it writes a
sibling file ``.env.rollback`` for the operator to inspect and rename.
We never auto-mutate ``config.py``; settings come from env vars at
import time.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


# Make ``core`` importable when the script runs from the project root.
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

# ``encoding`` matters on Windows pwsh — without forcing utf-8 here the
# Cyrillic output in some snapshots crashes the stdio writer.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]


from core import config_journal, regression_guard  # noqa: E402


def _fmt_value(v) -> str:
    """Render a setting value the same way an env var would consume it."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return str(v)


def _env_diff(prev: dict, curr: dict) -> list[tuple[str, str, str]]:
    """Return ``[(key, current_value, previous_value), ...]`` for changed keys."""
    keys = sorted(set(prev) | set(curr))
    out: list[tuple[str, str, str]] = []
    for k in keys:
        a, b = prev.get(k), curr.get(k)
        if a == b:
            continue
        out.append((k, _fmt_value(b), _fmt_value(a)))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", action="store_true",
                        help="print env-var diff for the regressed keys")
    parser.add_argument("--apply", action="store_true",
                        help="also write a .env.rollback file (does NOT touch .env)")
    args = parser.parse_args()

    diff = config_journal.diff_last_two()
    if not diff:
        print("config_journal: not enough history yet — nothing to revert.")
        return 0

    print("=" * 70)
    print("CONFIG DIFF (current vs previous)")
    print("=" * 70)
    changes = _env_diff(diff["prev_snapshot"], diff["curr_snapshot"])
    if not changes:
        print("No tracked settings changed between cohorts. "
              "Regression may be due to a non-config factor (model "
              "update, niche shift, external trend).")
        return 0
    for key, cur_v, prev_v in changes:
        print(f"  {key:<35} {cur_v!s:<15}  <- previous: {prev_v!s}")

    print()
    report = regression_guard.evaluate()
    print("=" * 70)
    print("REGRESSION GUARD VERDICT")
    print("=" * 70)
    print(f"  ok:         {report.ok}")
    print(f"  drop ratio: {report.drop_ratio*100:.1f}%")
    print(f"  detail:     {report.detail}")
    if report.previous and report.current:
        print(f"  previous:   hash={report.previous.hash}  "
              f"mean={report.previous.mean:.1f}%  "
              f"n={len(report.previous.measured)}")
        print(f"  current:    hash={report.current.hash}  "
              f"mean={report.current.mean:.1f}%  "
              f"n={len(report.current.measured)}")

    if not args.env and not args.apply:
        print()
        print("Run with --env to see env-var overrides; "
              "--apply to also write .env.rollback")
        return 0

    env_lines = [f"{k}={prev_v}" for k, _cur, prev_v in changes]
    print()
    print("=" * 70)
    print(".ENV ROLLBACK OVERRIDES")
    print("=" * 70)
    for line in env_lines:
        print(line)

    if args.apply:
        target = _ROOT / ".env.rollback"
        target.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
        print()
        print(f"Wrote {target}")
        print("Inspect, then `mv .env.rollback .env` to activate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
