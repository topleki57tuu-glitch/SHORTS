"""Unit tests for core.hook_duel."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import hook_duel  # noqa: E402


def test_splice_hook_replaces_first_sentence():
    s = "Старый хук. Остальной скрипт идёт тут. И ещё."
    out = hook_duel.splice_hook(s, "Новый хук.")
    assert out.startswith("Новый хук.")
    assert "Остальной скрипт" in out
    assert "Старый хук" not in out


def test_splice_hook_handles_single_sentence():
    out = hook_duel.splice_hook("Одна фраза.", "Другая фраза.")
    assert out == "Другая фраза."


def test_splice_hook_no_op_on_empty_inputs():
    assert hook_duel.splice_hook("", "x") == ""
    assert hook_duel.splice_hook("Текст.", "") == "Текст."


def test_pick_distinct_formulas_returns_unique():
    fs = hook_duel._pick_distinct_formulas(3)
    ids = [f.get("id") for f in fs]
    assert len(ids) == 3
    assert len(set(ids)) == 3


def test_pick_distinct_formulas_caps_at_pool_size():
    fs = hook_duel._pick_distinct_formulas(10_000)
    from core import hook_formulas
    assert len(fs) == len(hook_formulas.FORMULAS)


def test_record_persists(monkeypatch, tmp_path):
    monkeypatch.setattr(hook_duel, "LOG_PATH", tmp_path / "hd_log.yaml")
    hook_duel._record(
        video_id=42,
        candidates=[
            {"formula_id": "a", "hook": "h1", "score": 7.0},
            {"formula_id": "b", "hook": "h2", "score": 9.0},
        ],
        winner_idx=1,
    )
    import yaml
    data = yaml.safe_load((tmp_path / "hd_log.yaml").read_text(encoding="utf-8"))
    assert len(data["duels"]) == 1
    assert data["duels"][0]["winner_idx"] == 1
    assert data["duels"][0]["video_id"] == 42


@pytest.mark.asyncio
async def test_duel_returns_none_when_n_lt_2():
    out = await hook_duel.duel("topic", n=1)
    assert out is None


@pytest.mark.asyncio
async def test_duel_picks_highest_score(monkeypatch, tmp_path):
    monkeypatch.setattr(hook_duel, "LOG_PATH", tmp_path / "log.yaml")

    # Stub generation so each formula returns a deterministic hook.
    async def _gen(topic, formula):
        return f"{formula['id']}-hook."

    # Stub scorer so formula 'shock_stat' wins.
    async def _score(h):
        if "shock_stat" in h:
            return {"ok": True, "avg": 9.5}
        return {"ok": True, "avg": 5.0}

    monkeypatch.setattr(hook_duel, "_generate_one_hook", _gen)
    import core.hook_judge as hj
    monkeypatch.setattr(hj, "score_hook", _score)

    # Force the formula pool to a known pair containing shock_stat.
    from core import hook_formulas
    monkeypatch.setattr(
        hook_duel, "_pick_distinct_formulas",
        lambda n: [
            next(f for f in hook_formulas.FORMULAS if f["id"] == "shock_stat"),
            next(f for f in hook_formulas.FORMULAS if f["id"] == "warning"),
        ],
    )

    out = await hook_duel.duel("any topic", n=2, video_id=1)
    assert out is not None
    assert out["formula_id"] == "shock_stat"
    assert out["score"] == 9.5
    assert len(out["candidates"]) == 2


@pytest.mark.asyncio
async def test_duel_and_splice_no_op_on_failure(monkeypatch):
    async def _bad(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(hook_duel, "duel", _bad)
    s = "Original. Body."
    out, w = await hook_duel.duel_and_splice(s, topic="t", n=2)
    assert out == s
    assert w is None
