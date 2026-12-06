"""One-shot system health check.

A daily go/no-go for the pipeline. Wraps everything we usually probe
into a single command with a clean OK/WARN/FAIL summary at the end.

Telegram alerts: pass ``--alert`` to DM the configured
``TELEGRAM_OWNER_CHAT_ID`` whenever there are FAIL items. Pass
``--alert-on-warn`` to also include WARN. Reuses the existing
``core.health_alert._send_alert`` plumbing — same bot, same chat —
so it composes cleanly with the in-process scheduler health monitor
without double-spamming.

What it checks:
  - Pipeline process alive + heartbeat fresh
  - DB has no zombies stuck in GENERATING
  - assets/music has no SFX-sized files (license + sfx-vs-music guard)
  - LICENSES.md is in sync with assets/
  - Recent log error patterns are below noise floor
  - Disk usage isn't ballooning (post-upload cleanup actually ran)
  - Step-timer data is fresh (last entry < 1 day old)

Each check returns one line:
  [OK]   description
  [WARN] description: details
  [FAIL] description: details

Exit code: 0 if all OK, 1 if any WARN, 2 if any FAIL.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Windows defaults stdout to cp1251 which can't encode the emoji glyphs
# we use in alerts / status lines, crashing the whole script. Reconfigure
# to UTF-8 explicitly on Python 3.7+ where this method is available.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DB = ROOT / "ai_shorts_factory.db"
LOG = ROOT / "logs" / "ai_shorts_factory.log"
HB = ROOT / "logs" / "heartbeat.txt"


# ANSI colours — keep optional; degrade silently on Windows terminals
# that don't enable VT processing.
def _c(level: str) -> str:
    return {"OK": "\033[32m", "WARN": "\033[33m", "FAIL": "\033[31m"}.get(level, "")
_RESET = "\033[0m"

results: list[tuple[str, str, str]] = []  # (level, name, detail)


def add(level: str, name: str, detail: str = "") -> None:
    results.append((level, name, detail))


# -----------------------------------------------------------------------------

def check_heartbeat() -> None:
    if not HB.exists():
        add("FAIL", "heartbeat", "logs/heartbeat.txt missing — pipeline not running with fresh code")
        return
    lines = HB.read_text(encoding="utf-8").strip().splitlines()
    pid = lines[1].strip() if len(lines) > 1 else "?"
    age = int(time.time() - HB.stat().st_mtime)
    if age > 120:
        add("FAIL", "heartbeat", f"stale (age={age}s, PID={pid})")
    elif age > 60:
        add("WARN", "heartbeat", f"slow (age={age}s, PID={pid})")
    else:
        add("OK", "heartbeat", f"PID={pid}, age={age}s")


def check_zombies() -> None:
    if not DB.exists():
        add("WARN", "zombies", "DB not found"); return
    con = sqlite3.connect(str(DB))
    rows = con.execute(
        "SELECT id, updated_at FROM videos WHERE status='GENERATING'"
    ).fetchall()
    con.close()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=2)
    cutoff_naive = cutoff.replace(tzinfo=None)
    stale = []
    for vid, upd in rows:
        if not upd:
            continue
        try:
            dt = datetime.fromisoformat(upd.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.replace(tzinfo=None)
            if dt < cutoff_naive:
                stale.append(vid)
        except Exception:
            continue
    if stale:
        add("WARN", "zombies", f"{len(stale)} stale GENERATING videos: {stale[:5]}")
    else:
        add("OK", "zombies", f"none (in-flight: {len(rows)})")


def check_music_sfx_separation() -> None:
    music_dir = ROOT / "assets" / "music"
    if not music_dir.exists():
        add("WARN", "music_dir", "assets/music missing"); return
    too_small = [
        f.name for f in music_dir.iterdir()
        if f.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")
        and f.stat().st_size < 500_000
    ]
    if too_small:
        add("FAIL", "music_sfx_separation",
            f"{len(too_small)} SFX-sized files in assets/music/ — move to sfx/: {too_small[:3]}")
    else:
        add("OK", "music_sfx_separation", "all music files >= 500 KB")


def check_licenses() -> None:
    md = ROOT / "assets" / "LICENSES.md"
    if not md.exists():
        add("FAIL", "licenses", "LICENSES.md missing"); return
    text = md.read_text(encoding="utf-8")
    files = []
    for sub in ("music", "sfx"):
        d = ROOT / "assets" / sub
        if not d.exists():
            continue
        files += [p.name for p in d.iterdir()
                  if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")]
    missing = [f for f in files if f not in text]
    unfilled = text.count("<FILL IN>")
    if missing:
        add("WARN", "licenses",
            f"{len(missing)} files lack a row: {missing[:3]} — run `python scripts/refresh_licenses.py`")
    elif unfilled:
        add("WARN", "licenses", f"{unfilled} <FILL IN> placeholders left")
    else:
        add("OK", "licenses", f"{len(files)} audio files documented")


def check_log_errors() -> None:
    if not LOG.exists():
        add("WARN", "log_errors", "log file missing"); return
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    cutoff_str = cutoff.strftime("%Y-%m-%d %H:%M:%S")
    errors = 0
    warnings = 0
    try:
        for line in LOG.read_text(encoding="utf-8", errors="ignore").splitlines()[-50000:]:
            m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
            if not m or m.group(1) < cutoff_str:
                continue
            if "| ERROR " in line:
                errors += 1
            elif "| WARNING " in line:
                warnings += 1
    except Exception as e:
        add("WARN", "log_errors", f"scan failed: {e}"); return
    if errors > 50:
        add("FAIL", "log_errors", f"{errors} ERROR lines in last 24h")
    elif errors > 10 or warnings > 200:
        add("WARN", "log_errors", f"{errors} errors, {warnings} warnings in 24h")
    else:
        add("OK", "log_errors", f"{errors} errors, {warnings} warnings in 24h")


def check_disk_usage() -> None:
    total = 0
    sizes = {}
    for sub in ("output/videos", "output/pexels", "output/audio", "output/thumbnails"):
        d = ROOT / sub
        if not d.exists():
            continue
        sz = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        sizes[sub] = sz
        total += sz
    total_gb = total / (1024 ** 3)
    detail = ", ".join(f"{k}={v // (1024 ** 2)}MB" for k, v in sizes.items())
    if total_gb > 10:
        add("WARN", "disk_usage", f"{total_gb:.1f} GB ({detail}) — try `python scripts/cleanup_published.py`")
    else:
        add("OK", "disk_usage", f"{total_gb:.1f} GB ({detail})")


def check_step_timer_freshness() -> None:
    p = ROOT / "data" / "step_timings.yaml"
    if not p.exists():
        add("WARN", "step_timer", "data/step_timings.yaml missing — no perf data")
        return
    age_h = (time.time() - p.stat().st_mtime) / 3600
    if age_h > 48:
        add("WARN", "step_timer", f"stale ({age_h:.1f}h) — pipeline may not have rendered recently")
    else:
        add("OK", "step_timer", f"updated {age_h:.1f}h ago")


def check_schema_drift() -> None:
    """Compare live DB columns against the SQLAlchemy models. A
    missing column means the pipeline is silently null-reading a
    field that the latest code expects to exist — usually because
    ``core/db._lightweight_migrations`` wasn't updated in lockstep
    with a new model field. Caught here it's a 30-second fix; caught
    in prod after a week of bad data, it isn't.
    """
    if not DB.exists():
        add("WARN", "schema_drift", "DB not found"); return
    try:
        from core.schema_drift import check_drift
    except Exception as e:
        add("WARN", "schema_drift", f"module unavailable ({e})")
        return
    rep = check_drift()
    if rep["ok"]:
        extras = len(rep["extra_columns"])
        msg = "models match live DB"
        if extras:
            msg += f" ({extras} legacy column(s) in DB, ok)"
        add("OK", "schema_drift", msg)
        return
    bits = []
    if rep["missing_tables"]:
        bits.append(f"missing tables: {', '.join(rep['missing_tables'])}")
    if rep["missing_columns"]:
        cols = ", ".join(f"{t}.{c}" for t, c in rep["missing_columns"][:5])
        more = f" (+{len(rep['missing_columns']) - 5} more)" if len(rep['missing_columns']) > 5 else ""
        bits.append(f"missing columns: {cols}{more}")
    add("WARN", "schema_drift", "; ".join(bits))


def check_throughput_24h() -> None:
    if not DB.exists():
        return
    con = sqlite3.connect(str(DB))
    n = con.execute(
        "SELECT COUNT(*) FROM videos WHERE published_at >= datetime('now', '-24 hours')"
    ).fetchone()[0]
    con.close()
    if n == 0:
        add("WARN", "throughput", "0 videos published in last 24h — pipeline may be stuck")
    elif n < 2:
        add("WARN", "throughput", f"only {n} published in 24h (target: 4-6)")
    else:
        add("OK", "throughput", f"{n} videos published in last 24h")


# -----------------------------------------------------------------------------

def _maybe_send_telegram_alert(alert_on_warn: bool) -> bool:
    """Send a single Telegram message summarising any FAIL/WARN findings.

    Returns True if a message was actually sent, False otherwise.
    No-ops silently when ``TELEGRAM_OWNER_CHAT_ID`` is empty (the same
    safety the rest of the codebase uses) so this script remains usable
    on machines that haven't been wired up to a Telegram bot.

    We deliberately do NOT touch ``data/health_state.yaml`` so the
    in-process ``health_alert.run_once`` scheduler keeps its own
    transition tracking; this CLI message is one-shot, on demand.
    """
    bad = [(level, name, detail) for level, name, detail in results if level == "FAIL"]
    if alert_on_warn:
        bad += [(l, n, d) for l, n, d in results if l == "WARN"]
    if not bad:
        return False
    try:
        from core.health_alert import _send_alert  # type: ignore
    except Exception as e:
        print(f"\n  (alert) could not import health_alert: {e}")
        return False
    host = ""
    try:
        import socket
        host = socket.gethostname()
    except Exception:
        pass
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    header = f"🛠 <b>system_check</b> on <code>{host}</code> at {when}"
    lines = [header]
    for level, name, detail in bad:
        emoji = "❌" if level == "FAIL" else "⚠️"
        # Keep each line under Telegram's per-line readability sweet spot.
        d = (detail or "").strip()
        lines.append(f"{emoji} <b>{name}</b>: {d[:280]}")
    text = "\n".join(lines)
    ok = _send_alert(text)
    # Use ASCII-safe markers — Windows console defaults to cp1251 which
    # can't encode the checkmark glyph and crashes the entire run.
    status = "sent OK" if ok else "NOT sent (TELEGRAM_OWNER_CHAT_ID empty or send failed)"
    try:
        print(f"\n  Telegram alert: {status}")
    except UnicodeEncodeError:
        print(f"\n  Telegram alert: {status.encode('ascii', 'replace').decode()}")
    return ok


def main() -> int:
    alert = "--alert" in sys.argv or "--alert-on-warn" in sys.argv
    alert_on_warn = "--alert-on-warn" in sys.argv

    print(f"\n=== System check @ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===\n")

    for fn in (
        check_heartbeat,
        check_zombies,
        check_music_sfx_separation,
        check_licenses,
        check_schema_drift,
        check_throughput_24h,
        check_step_timer_freshness,
        check_log_errors,
        check_disk_usage,
    ):
        try:
            fn()
        except Exception as e:
            add("FAIL", fn.__name__, f"check itself crashed: {e}")

    width = max(len(name) for _, name, _ in results)
    fails = warns = oks = 0
    for level, name, detail in results:
        col = _c(level)
        print(f"  {col}[{level:<4}]{_RESET} {name:<{width}}  {detail}")
        if level == "FAIL":
            fails += 1
        elif level == "WARN":
            warns += 1
        else:
            oks += 1

    print(f"\n  Summary: {oks} OK, {warns} WARN, {fails} FAIL")

    if alert:
        _maybe_send_telegram_alert(alert_on_warn=alert_on_warn)

    if fails:
        return 2
    if warns:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
