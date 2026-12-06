"""Smoke test: render a Carbon-style code card + scrim and save as PNGs.

Usage:
    python scripts/smoke_card.py

Opens nothing automatically — just writes `smoke_card.png` and
`smoke_scrim.png` to the project root for you to inspect.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Make the project root importable when running as a script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.code_render import render_code_card
from core.code_card_overlays import _build_scrim_image


def main() -> None:
    code = "for i, item in enumerate(items):\n    print(i, item)"
    card = render_code_card(code, lang="python")
    card.save("smoke_card.png")
    print(f"wrote smoke_card.png ({card.size[0]}x{card.size[1]})")

    scrim = _build_scrim_image(card.size)
    scrim.save("smoke_scrim.png")
    print(f"wrote smoke_scrim.png ({scrim.size[0]}x{scrim.size[1]})")
    print("\nOpen both files and verify:")
    print(" - smoke_card.png:  Carbon-style snippet, traffic-light dots, syntax colors")
    print(" - smoke_scrim.png: soft dark halo, transparent edges, larger than the card")


if __name__ == "__main__":
    main()
