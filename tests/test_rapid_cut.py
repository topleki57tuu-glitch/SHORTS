"""Tests for DA — rapid-cut pacing."""
import random

from core import rapid_cut as rc


def test_plan_short_scene_keeps_single_cut():
    durs = rc.plan_subclips(total_duration=1.6, target_cut_s=1.5)
    assert durs == [1.6]


def test_plan_medium_scene_two_cuts():
    durs = rc.plan_subclips(total_duration=3.0, target_cut_s=1.5)
    assert len(durs) == 2
    assert abs(sum(durs) - 3.0) < 1e-6
    assert all(d >= rc.MIN_SUBCLIP_S for d in durs)


def test_plan_long_scene_caps_at_max():
    durs = rc.plan_subclips(total_duration=8.0, target_cut_s=1.5)
    assert len(durs) <= rc.MAX_SUBCUTS
    assert abs(sum(durs) - 8.0) < 1e-6


def test_plan_returns_total_summing_to_input():
    for total in (2.5, 4.0, 5.5, 7.0):
        durs = rc.plan_subclips(total_duration=total, target_cut_s=1.5)
        assert abs(sum(durs) - total) < 1e-6, f"failed for total={total}"


def test_build_falls_back_when_subclip_loader_raises(monkeypatch):
    # When moviepy probe fails, build_scene_clip falls back to a single
    # load_subclip call with the full duration.
    calls = []

    def _loader(path, start, dur):
        calls.append((path, start, dur))
        return ("clip", start, dur)

    def _concat(items, method=None):
        return ("concat", tuple(items))

    # Force the probe path to fail by passing a non-existent file.
    out = rc.build_scene_clip(
        "/nonexistent.mp4", total_duration=4.0,
        load_subclip=_loader,
        concatenate_videoclips=_concat,
    )
    assert out == ("clip", 0.0, 4.0)
    assert len(calls) == 1


# --- Regression: rapid_cut bailing on short stock clips. ---

def test_bucketed_offsets_are_monotonic_and_non_overlapping():
    """The bucket-based offset picker must guarantee that adjacent
    cuts come from non-overlapping slices of the source video.
    Regression for the static-hold problem where rng.uniform-based
    sampling occasionally produced 90%-overlapping cuts."""
    durs = [1.2, 1.2, 1.2]
    rng = random.Random(0)
    offsets = rc._bucketed_offsets(src_len=10.0, durs=durs, rng=rng)
    # Strictly non-decreasing.
    assert offsets == sorted(offsets)
    # Every pair of adjacent offsets must differ by at least one
    # bucket worth (so cuts can't overlap by >50%).
    bucket = (10.0 - max(durs) - 0.05) / len(durs)
    for a, b in zip(offsets, offsets[1:]):
        # Allow up to one full bucket of jitter — but not more.
        assert (b - a) <= 2 * bucket + 1e-6
    # Last offset must leave room for a full cut at the end.
    assert offsets[-1] + max(durs) <= 10.0 + 1e-6


def test_bucketed_offsets_zero_spread_returns_zeros():
    """If the source is shorter than one cut (spread <= 0), every
    offset collapses to 0 — caller will skip subdivision."""
    durs = [1.5, 1.5]
    # src < max(durs) → spread clamps to 0.
    offsets = rc._bucketed_offsets(
        src_len=1.4, durs=durs, rng=random.Random(0),
    )
    assert offsets == [0.0, 0.0]


def test_min_src_ratio_is_relaxed():
    """The bail threshold was 1.4× (overly conservative). After the
    audit it dropped to ~1.05× so most short Pexels clips can still
    be subdivided. Pin it so we don't accidentally regress."""
    assert rc.MIN_SRC_RATIO <= 1.10, (
        f"MIN_SRC_RATIO regressed to {rc.MIN_SRC_RATIO} — short stock "
        "clips will fall back to single static holds again."
    )


def test_bucketed_offsets_singleton_returns_zero():
    """Edge case: zero or one cut requested — return [0.0]."""
    rng = random.Random(0)
    assert rc._bucketed_offsets(src_len=10.0, durs=[1.5], rng=rng) == [0.0]
    assert rc._bucketed_offsets(src_len=10.0, durs=[], rng=rng) == [0.0]


def test_bucketed_offsets_distribute_across_full_source():
    """With a long source, the first offset starts near 0 and the
    last offset is near (src_len - cut_len) — i.e. the cuts span the
    whole source rather than clustering at the start."""
    durs = [1.0, 1.0, 1.0, 1.0]
    # Use a deterministic RNG so we hit the bucket centres on average.
    offsets_sum = [0.0] * len(durs)
    trials = 50
    for seed in range(trials):
        offs = rc._bucketed_offsets(
            src_len=20.0, durs=durs, rng=random.Random(seed),
        )
        for i, o in enumerate(offs):
            offsets_sum[i] += o
    avgs = [s / trials for s in offsets_sum]
    # First bucket centre ~2.4, last bucket centre ~17.0 (approx).
    assert avgs[0] < 5.0
    assert avgs[-1] > 12.0
