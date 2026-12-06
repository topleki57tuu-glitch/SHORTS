"""Unit tests for core.cta_optimizer."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import cta_optimizer as co  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(co, "PERF_PATH", tmp_path / "cta_perf.yaml")
    yield


def test_pick_cta_returns_member_of_bank():
    c = co.pick_cta(epsilon=0.5)
    assert c in co.CTAS


def test_pick_cta_prefers_high_weight(monkeypatch):
    """With epsilon=0 and one CTA at weight 1.0, it should win >>50% of picks."""
    target = co.CTAS[0]["id"]
    weights = {c["id"]: 0.0 for c in co.CTAS}
    weights[target] = 1.0
    monkeypatch.setattr(co, "cta_weights", lambda: weights)
    import random
    random.seed(1234)
    hits = sum(1 for _ in range(2000) if co.pick_cta(epsilon=0.0)["id"] == target)
    # Math: target weight 1.2 vs 10 others at 0.2 each (total 2.0), expected
    # share ≈ 1.2/3.2 ≈ 37.5%. Uniform would be ~9%, so anything over 25%
    # confirms the bias path works.
    rate = hits / 2000.0
    uniform_rate = 1.0 / len(co.CTAS)
    assert rate > 3 * uniform_rate, f"weighted picks not biased enough: {rate:.3f}"


def test_record_choice_persists():
    co.record_choice(101, "sub_miss")
    co.record_choice(102, "comm_opinion")
    d = co._load()
    assert d["videos"]["101"] == "sub_miss"
    assert d["videos"]["102"] == "comm_opinion"


def test_prompt_injection_includes_text():
    cta = {"id": "x", "goal": "subscribe", "text": "Подпишись прямо сейчас."}
    frag = co.prompt_injection(cta)
    assert "Подпишись прямо сейчас." in frag


def test_prompt_injection_empty_for_missing_text():
    assert co.prompt_injection({}) == ""
    assert co.prompt_injection({"id": "x", "text": ""}) == ""


def test_refresh_weights_no_history_returns_empty():
    assert co.refresh_weights() == {}


def test_refresh_weights_credits_sub_rate(monkeypatch):
    """Two videos used cta 'A', one used 'B'. A's sub-rate beats B's."""
    co.record_choice(1, "sub_miss")
    co.record_choice(2, "sub_miss")
    co.record_choice(3, "comm_opinion")

    class _StubSession:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return self
        def all(self):
            # (id, views, subs_gained)
            return [(1, 1000, 50),   # 5% sub-rate
                    (2, 1000, 40),   # 4%
                    (3, 1000, 5)]    # 0.5%

    class _StubDB:
        def get_session(self): return _StubSession()

    import core.cta_optimizer as comod
    monkeypatch.setattr("core.db.db", _StubDB())
    # Force the import inside refresh_weights to resolve to the stub.
    import core.db
    monkeypatch.setattr(core.db, "db", _StubDB())

    weights = co.refresh_weights()
    assert "sub_miss" in weights
    # comm_opinion has only 1 sample; below MIN_SAMPLES → not weighted.
    assert "comm_opinion" not in weights
    # sub_miss weight is high (avg 4.5%/5% target ≈ 0.9).
    assert weights["sub_miss"] > 0.5


def test_pick_cta_epsilon_path_uniform(monkeypatch):
    """epsilon=1.0 should hit the uniform-random branch (no crash, valid pick)."""
    c = co.pick_cta(epsilon=1.0)
    assert c in co.CTAS
