"""Sanity-check Pexels query variant generation."""
from core.pexels_service import PexelsService

svc = PexelsService()
cases = [
    "developer coding screen modern",
    "data scientist laptop",
    "data",
    "",
    "neural network",
]
for q in cases:
    print(f"{q!r:50} -> {svc._query_variants(q)}")
