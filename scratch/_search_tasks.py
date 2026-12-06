import re
from pathlib import Path

core_dir = Path("core")
for p in core_dir.glob("*.py"):
    try:
        content = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        continue
    # Search for SELECT or UPDATE on tasks or run_after
    if any(w in content.lower() for w in ["tasks", "pending", "run_after"]):
        print(f"File: {p}")
        for line_no, line in enumerate(content.splitlines(), 1):
            if any(w in line.lower() for w in ["select", "update", "tasks", "pending", "run_after"]):
                # Clean non-ascii
                clean_line = line.encode('ascii', errors='ignore').decode('ascii').strip()
                if clean_line:
                    print(f"  {line_no}: {clean_line}")
