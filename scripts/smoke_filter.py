"""Smoke test: prove the semantic mismatch filter catches dev-homonym
collisions (Python/snake, Java/coffee, Ruby/gem, ...).

Usage:
    python scripts/smoke_filter.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.stock_filter import is_semantic_mismatch


CASES: list[tuple[str, list[str], bool, str]] = [
    # (query, tags, expected_mismatch, label)
    ("Python programming code", ["python", "snake", "reptile"],
     True,  "Python+snake — must REJECT"),
    ("Python programming code", ["python", "code", "developer", "screen"],
     False, "Python+code — must KEEP"),
    ("Java tutorial",           ["java", "coffee", "cup", "latte"],
     True,  "Java+coffee — must REJECT"),
    ("Ruby on Rails",           ["ruby", "gem", "jewellery"],
     True,  "Ruby+gem — must REJECT"),
    ("Rust programming",        ["rust", "metal", "corrosion"],
     True,  "Rust+metal — must REJECT"),
    ("Swift iOS app",           ["swift", "bird", "wildlife"],
     True,  "Swift+bird — must REJECT"),
    ("developer working laptop", ["developer", "office", "cat"],
     False, "Generic dev — no rule, must KEEP"),
]


def main() -> None:
    failures = 0
    for q, tags, expected, label in CASES:
        actual = is_semantic_mismatch(q, tags)
        ok = (actual == expected)
        status = "OK " if ok else "FAIL"
        verdict = "REJECT" if actual else "KEEP"
        print(f"[{status}] {label!s:<42}  -> {verdict}")
        if not ok:
            failures += 1
    print()
    if failures:
        print(f"X  {failures} cases failed — semantic filter behaviour broken")
        sys.exit(1)
    print(f"OK  {len(CASES)} cases passed — filter working as designed")


if __name__ == "__main__":
    main()
