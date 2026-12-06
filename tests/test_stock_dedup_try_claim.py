"""
Tests for ``stock_dedup.try_claim`` — the atomic check-and-mark used by
``pexels_service`` to keep two parallel B-roll fetches from racing on
the same top result.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_store(tmp_path, monkeypatch):
    """Redirect the JSON store to a per-test temp file so tests don't
    leak state into the real ``output/stock_used.json``."""
    import core.stock_dedup as sd

    monkeypatch.setattr(sd, "_STORE_PATH", tmp_path / "stock_used.json")
    yield


def test_try_claim_picks_only_fresh_id():
    from core.stock_dedup import try_claim, mark_used

    mark_used("pexels", 100)  # 100 is used
    claimed = try_claim("pexels", [100, 200], shuffle=False)
    assert claimed == 200


def test_try_claim_marks_winner_as_used():
    """A successful claim must mark the chosen ID — subsequent claims
    for the same ID must return None."""
    from core.stock_dedup import try_claim

    first = try_claim("pexels", [42], shuffle=False)
    assert first == 42
    again = try_claim("pexels", [42], shuffle=False)
    assert again is None


def test_try_claim_returns_none_when_all_used():
    from core.stock_dedup import try_claim, mark_used

    mark_used("pexels", 1)
    mark_used("pexels", 2)
    assert try_claim("pexels", [1, 2], shuffle=False) is None


def test_try_claim_handles_empty_and_nones():
    from core.stock_dedup import try_claim

    assert try_claim("pexels", []) is None
    assert try_claim("pexels", [None, None]) is None
    assert try_claim("pexels", [None, 99], shuffle=False) == 99


def test_parallel_claims_never_collide():
    """Eight threads claim from the same 8-id pool. Each thread must
    walk away with a DIFFERENT id — proves the lock is actually
    serialising the check+mark."""
    from core.stock_dedup import try_claim

    pool = [10, 20, 30, 40, 50, 60, 70, 80]
    results: list = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()  # release all at once for maximum contention
        results.append(try_claim("pexels", list(pool), shuffle=True))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # Every thread must have claimed something (8 ids, 8 threads).
    assert None not in results, "every thread should pick an id"
    # No id picked twice.
    assert len(set(results)) == 8, f"duplicate claims observed: {results}"
    # All claims are from the pool.
    assert set(results).issubset(set(pool))


def test_parallel_claims_exhausts_pool_then_returns_none():
    """If the pool has fewer ids than threads, the extra threads
    must get None rather than re-claim someone else's id."""
    from core.stock_dedup import try_claim

    pool = [1, 2, 3]  # only 3 ids
    results: list = []
    barrier = threading.Barrier(6)

    def worker():
        barrier.wait()
        results.append(try_claim("pexels", list(pool), shuffle=True))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(None) == 3
    claimed_ids = [r for r in results if r is not None]
    assert sorted(claimed_ids) == [1, 2, 3]
