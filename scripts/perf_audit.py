"""Performance audit: where the pipeline spends time, memory, and money.

Pulls data from:
  - render_report column on videos (per-video timings + flags)
  - videos table (status / created_at / published_at)
  - logs/ai_shorts_factory.log (recent errors, slow operations)
  - logs/heartbeat.txt (current process)

Outputs a single human-readable summary — no graphs, no DB writes.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "ai_shorts_factory.db"
LOG = ROOT / "logs" / "ai_shorts_factory.log"
HB = ROOT / "logs" / "heartbeat.txt"


def fmt_secs(s: float | None) -> str:
    if s is None:
        return "n/a"
    if s < 1:
        return f"{s*1000:.0f}ms"
    if s < 60:
        return f"{s:.1f}s"
    m = int(s // 60); ss = int(s % 60)
    return f"{m}m{ss:02d}s"


def percentiles(values: list[float], ps=(50, 90, 95, 99)) -> dict[int, float]:
    if not values:
        return {p: float("nan") for p in ps}
    s = sorted(values)
    out = {}
    for p in ps:
        k = max(0, min(len(s) - 1, int(round((p / 100) * (len(s) - 1)))))
        out[p] = s[k]
    return out


def main() -> int:
    print("=" * 70)
    print("PERFORMANCE AUDIT — ai_shorts_factory")
    print("=" * 70)

    # -- 1. Current process state ---------------------------------------
    print("\n[1] LIVE PROCESS")
    if HB.exists():
        lines = HB.read_text(encoding="utf-8").strip().splitlines()
        ts = int(lines[0]) if lines and lines[0].isdigit() else 0
        pid = lines[1].strip() if len(lines) > 1 else "?"
        age = int(time.time() - ts)
        print(f"  Pipeline PID: {pid}")
        print(f"  Heartbeat age: {age}s ({'ALIVE' if age < 120 else 'STALE'})")
        # Try psutil for richer info
        try:
            import psutil  # type: ignore
            p = psutil.Process(int(pid))
            mem = p.memory_info().rss / (1024 ** 2)
            cpu = p.cpu_percent(interval=0.5)
            print(f"  RSS: {mem:.0f} MB    CPU%: {cpu:.0f}    "
                  f"threads: {p.num_threads()}    "
                  f"uptime: {fmt_secs(time.time() - p.create_time())}")
            # Children
            kids = p.children(recursive=True)
            if kids:
                tot = sum(k.memory_info().rss for k in kids) / (1024 ** 2)
                print(f"  Child procs: {len(kids)}    aggregate RSS: {tot:.0f} MB")
        except Exception as e:
            print(f"  (psutil probe skipped: {e})")
    else:
        print("  No heartbeat file — pipeline not running with new heartbeat code.")

    # -- 2. Throughput --------------------------------------------------
    print("\n[2] THROUGHPUT (last 30 days)")
    con = sqlite3.connect(str(DB))
    rows = con.execute("""
        SELECT id, status, created_at, updated_at, published_at, render_report
        FROM videos
        WHERE created_at >= datetime('now', '-30 days')
        ORDER BY id
    """).fetchall()
    by_status: Counter[str] = Counter()
    pub_per_day: Counter[str] = Counter()
    for vid, status, created, updated, published, _ in rows:
        by_status[status] += 1
        if published:
            day = (published or "")[:10]
            pub_per_day[day] += 1
    print(f"  Total rows in window: {len(rows)}")
    for st, n in by_status.most_common():
        print(f"    {st}: {n}")
    if pub_per_day:
        days = sorted(pub_per_day.keys())[-7:]
        print(f"  Published per day (last 7 days):")
        for d in days:
            print(f"    {d}: {pub_per_day[d]}")
        avg7 = sum(pub_per_day[d] for d in days) / max(1, len(days))
        print(f"    7-day avg: {avg7:.1f}/day")

    # -- 3a. Step-timer stats (the source of truth for stage durations) -
    print("\n[3a] STAGE TIMINGS — from core.step_timer (last 7d)")
    try:
        from core.step_timer import stats as _step_stats
        s = _step_stats(since_days=7)
        if s:
            items = sorted(s.items(), key=lambda kv: kv[1]["total"], reverse=True)
            print(f"  {'stage':<32} {'n':>4}  {'p50':>8} {'p95':>8} {'total':>10}")
            for nm, m in items:
                print(f"  {nm:<32} {m['n']:>4}  "
                      f"{fmt_secs(m['p50']):>8} {fmt_secs(m['p95']):>8} "
                      f"{fmt_secs(m['total']):>10}")
            # Highlight the dominant stage.
            top = items[0]
            tot_all = sum(v["total"] for v in s.values())
            pct = 100 * top[1]["total"] / max(1e-9, tot_all)
            print(f"\n  → Dominant stage: `{top[0]}` ({pct:.0f}% of total).")
        else:
            print("  (data/step_timings.yaml empty)")
    except Exception as e:
        print(f"  (step_timer load failed: {e})")

    # -- 3b. Per-video render-report stage breakdown -------------------
    print("\n[3b] PER-VIDEO STAGE TIMINGS (from render_report)")
    stage_times: dict[str, list[float]] = defaultdict(list)
    music_modes: Counter[str] = Counter()
    music_tracks: Counter[str] = Counter()
    durations: list[float] = []
    word_counts: list[int] = []
    fails: list[tuple[int, str]] = []
    for vid, status, created, updated, published, rep in rows:
        if not rep:
            continue
        try:
            d = json.loads(rep)
        except Exception:
            continue
        for k, v in d.items():
            if k.endswith("_secs") and isinstance(v, (int, float)):
                stage_times[k].append(float(v))
        if "video_duration" in d and isinstance(d["video_duration"], (int, float)):
            durations.append(float(d["video_duration"]))
        if "word_count" in d and isinstance(d["word_count"], (int, float)):
            word_counts.append(int(d["word_count"]))
        if "music_mix_mode" in d:
            music_modes[d["music_mix_mode"]] += 1
        if d.get("music_track"):
            music_tracks[d["music_track"]] += 1
        if status == "failed" or d.get("music_mix_error"):
            fails.append((vid, d.get("music_mix_error", "") or status))

    if stage_times:
        print(f"  {'stage':<35} {'n':>4}  {'p50':>8} {'p90':>8} {'p95':>8} {'p99':>8}")
        for k in sorted(stage_times):
            vs = stage_times[k]
            ps = percentiles(vs)
            print(f"  {k:<35} {len(vs):>4}  "
                  f"{fmt_secs(ps[50]):>8} {fmt_secs(ps[90]):>8} "
                  f"{fmt_secs(ps[95]):>8} {fmt_secs(ps[99]):>8}")
    else:
        print("  (no *_secs metrics in render_report; only summary fields)")

    if durations:
        print(f"\n  Video durations: n={len(durations)} "
              f"p50={fmt_secs(percentiles(durations)[50])} "
              f"p95={fmt_secs(percentiles(durations)[95])}")
    if word_counts:
        print(f"  Word counts:     n={len(word_counts)} "
              f"p50={int(percentiles(word_counts)[50])} "
              f"p95={int(percentiles(word_counts)[95])}")

    # -- 4. Music-mix sanity check (after the SFX bug) -----------------
    print("\n[4] MUSIC MIXING (post-SFX-fix sanity)")
    print(f"  music_mix_mode distribution:")
    for mode, n in music_modes.most_common():
        print(f"    {mode}: {n}")
    if music_tracks:
        print(f"  Top music tracks (last 30d):")
        for t, n in music_tracks.most_common(8):
            print(f"    {n:>3}  {t}")

    # -- 5. Recent errors ------------------------------------------------
    print("\n[5] RECENT ERRORS (last 24h)")
    if LOG.exists():
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        errors: Counter[str] = Counter()
        try:
            for line in LOG.read_text(encoding="utf-8", errors="ignore").splitlines()[-50000:]:
                if "| ERROR " not in line and "| WARNING " not in line:
                    continue
                m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
                if not m:
                    continue
                # Crude bucket: collapse digits / paths / IDs.
                msg = re.sub(r"video_\d+", "video_N", line.split(" - ", 1)[-1])
                msg = re.sub(r"\d+\.\d+s", "Ts", msg)
                msg = re.sub(r"\d+(?:\.\d+)?", "N", msg)
                key = msg[:120]
                errors[key] += 1
            print(f"  Top warning/error patterns:")
            for k, n in errors.most_common(8):
                print(f"    {n:>4}  {k.strip()}")
        except Exception as e:
            print(f"  (log scan failed: {e})")
    else:
        print("  log file missing")

    # -- 6. Disk hygiene -------------------------------------------------
    print("\n[6] DISK USAGE")
    for sub in ["output/audio", "output/videos", "output/pexels", "output/pixabay", "output/thumbnails", "logs"]:
        d = ROOT / sub
        if not d.exists():
            continue
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        n = sum(1 for f in d.rglob("*") if f.is_file())
        print(f"  {sub:<22} {n:>5} files   {size/(1024**2):>8.0f} MB")

    con.close()
    print("\n" + "=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
