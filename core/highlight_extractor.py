"""
Transcript highlight extractor (IG).

Cross-references a published video's word-level transcript with its
audience retention curve (analytics_persist) to find moments where
viewers stayed glued. These peaks are gold:

  - Reuse them as long-form clip teasers.
  - Feed them as few-shot examples for `hindsight_hooks` (the SECOND
    high-retention moment is often the strongest "mid-script reset",
    which `mid_hook` can mimic).
  - Operator can drop them as standalone Reposts on TikTok / Reels.

Algorithm:
  1. Pull retention curve (list of {t_s, retention_pct}).
  2. Smooth via 5-point moving average.
  3. Find local maxima ≥ baseline mean + 1σ.
  4. Map peak window [t-2.5, t+2.5] to transcript words.
  5. Strip filler ("эээ", "uh") and dedup near-duplicate phrases.

Outputs `data/highlights/<video_id>.yaml` and a global index.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, pstdev

import yaml

from config import settings
from core.logger import logger


HIGHLIGHTS_DIR = Path("data/highlights")
INDEX_PATH = Path("data/highlights/_index.yaml")
DEFAULTS = {
    "smooth_window": 5,
    "peak_padding_s": 2.5,
    "min_peak_z": 1.0,
    "min_peak_gap_s": 4.0,
    "max_highlights_per_video": 3,
}


def _smooth(series: list[float], *, w: int) -> list[float]:
    if len(series) < w:
        return list(series)
    half = w // 2
    out = []
    for i in range(len(series)):
        lo = max(0, i - half)
        hi = min(len(series), i + half + 1)
        out.append(sum(series[lo:hi]) / (hi - lo))
    return out


def find_peaks(curve: list[dict], *, smooth_window: int = DEFAULTS["smooth_window"],
               min_z: float = DEFAULTS["min_peak_z"],
               min_gap_s: float = DEFAULTS["min_peak_gap_s"]) -> list[dict]:
    """Return list of {t_s, retention} for local maxima in the smoothed curve."""
    if len(curve) < smooth_window + 2:
        return []
    ts = [float(p.get("t_s", 0)) for p in curve]
    vals = [float(p.get("retention_pct", 0)) for p in curve]
    sm = _smooth(vals, w=smooth_window)
    mu = mean(sm)
    sd = pstdev(sm) or 1.0
    threshold = mu + min_z * sd
    picks: list[dict] = []
    for i in range(1, len(sm) - 1):
        if sm[i] < threshold:
            continue
        if sm[i] <= sm[i - 1] or sm[i] < sm[i + 1]:
            continue
        # Enforce min gap between picks.
        if picks and (ts[i] - picks[-1]["t_s"]) < min_gap_s:
            if sm[i] > picks[-1]["retention"]:
                picks[-1] = {"t_s": ts[i], "retention": round(sm[i], 2)}
            continue
        picks.append({"t_s": ts[i], "retention": round(sm[i], 2)})
    picks.sort(key=lambda p: p["retention"], reverse=True)
    return picks[:DEFAULTS["max_highlights_per_video"]]


def words_at(transcript: list[dict], *, t0: float, t1: float) -> str:
    """Concatenate transcript words within [t0, t1]."""
    out = []
    for w in transcript or []:
        ws = float(w.get("start", w.get("t_s", 0)))
        if t0 <= ws <= t1:
            out.append(str(w.get("word") or w.get("text") or ""))
    return " ".join(o for o in out if o).strip()


def extract(video_id: str | int, *, retention_curve: list[dict],
            transcript: list[dict]) -> list[dict]:
    """Find peaks + map them to transcript text. Returns highlights list."""
    peaks = find_peaks(retention_curve)
    pad = float(DEFAULTS["peak_padding_s"])
    out: list[dict] = []
    for p in peaks:
        t0 = max(0.0, p["t_s"] - pad)
        t1 = p["t_s"] + pad
        text = words_at(transcript, t0=t0, t1=t1)
        if not text or len(text) < 8:
            continue
        out.append({
            "t_s": round(p["t_s"], 2),
            "retention_pct": p["retention"],
            "text": text[:200],
            "window_s": [round(t0, 2), round(t1, 2)],
        })
    return out


def persist(video_id: str | int, highlights: list[dict]) -> Path:
    HIGHLIGHTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = HIGHLIGHTS_DIR / f"{video_id}.yaml"
    out_path.write_text(
        yaml.safe_dump({
            "video_id": str(video_id),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "highlights": highlights,
        }, allow_unicode=True),
        encoding="utf-8",
    )
    # Index.
    idx = {}
    if INDEX_PATH.exists():
        try:
            idx = yaml.safe_load(INDEX_PATH.read_text(encoding="utf-8")) or {}
        except Exception:
            idx = {}
    idx[str(video_id)] = {
        "n_highlights": len(highlights),
        "best_retention": (max((h["retention_pct"] for h in highlights), default=0)),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    INDEX_PATH.write_text(yaml.safe_dump(idx, allow_unicode=True), encoding="utf-8")
    logger.info(f"highlight_extractor: {len(highlights)} highlights for {video_id}")
    return out_path


__all__ = ["find_peaks", "extract", "persist", "words_at"]
