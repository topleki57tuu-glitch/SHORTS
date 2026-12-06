"""Compare ``core/models.py`` to the live SQLite schema. Exit 1 on drift.

Use cases:

  - Daily ``system_check.py`` invokes ``core.schema_drift.check_drift``
    indirectly and reports drift as a first-class WARN status.
  - Pre-deploy verification: run this from CI / pre-commit to catch
    "I added a model field but forgot to update _lightweight_migrations"
    BEFORE pushing to prod.
  - Post-mortem: ``--history`` dumps the audit log so you can see
    when each column was added (without git-blaming ``core/db.py``).

Exit codes:
  0   no drift, no missing tables
  1   drift detected (missing columns / tables)
  2   internal error (bad DB path, etc.)

Usage:
  python scripts/db_schema_check.py
  python scripts/db_schema_check.py --history 20
  python scripts/db_schema_check.py --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect schema drift between models.py and live DB")
    parser.add_argument("--history", type=int, default=0, metavar="N",
                        help="Also print the last N audit-log entries")
    parser.add_argument("--json", action="store_true",
                        help="Machine-readable output (for CI / dashboards)")
    args = parser.parse_args()

    try:
        from core.schema_drift import check_drift, migration_history
    except Exception as e:  # pragma: no cover — surfaces import-time bugs
        print(f"FAIL: could not import schema_drift module ({e})")
        return 2

    report = check_drift()

    if args.json:
        out = {"drift": report}
        if args.history:
            out["history"] = migration_history(limit=args.history)
        print(json.dumps(out, indent=2, default=str))
        return 0 if report["ok"] else 1

    # Human-readable output.
    if report["ok"]:
        print("OK: live schema matches core/models.py")
    else:
        print("DRIFT detected:")
        for tbl in report["missing_tables"]:
            print(f"  missing TABLE: {tbl}")
        for tbl, col in report["missing_columns"]:
            print(f"  missing COLUMN: {tbl}.{col}")
    if report["extra_columns"]:
        print("Extra columns in live DB (no model field; usually safe):")
        for tbl, col in report["extra_columns"]:
            print(f"  {tbl}.{col}")

    if args.history:
        rows = migration_history(limit=args.history)
        if rows:
            print(f"\nLast {len(rows)} audit-log entries:")
            for r in rows:
                print(f"  [{r['applied_at']}] {r['table']}.{r['column']}  "
                      f"({r['ddl']}, src={r['source']})")
        else:
            print("\nNo audit-log entries yet (table empty or never created).")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
