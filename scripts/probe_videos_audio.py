"""Probe final mp4 audio + intermediate ducked/music WAVs for videos."""
from __future__ import annotations

import json
import math
import struct
import subprocess
import wave
from pathlib import Path


def probe_mp4(p: Path):
    if not p.exists():
        return None
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(p)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return {"error": result.stderr.strip()}
    return json.loads(result.stdout)


def wav_rms(p: Path, head_secs: float = 0.0) -> tuple[float, float]:
    """(duration, RMS over middle 5s)."""
    if not p.exists():
        return (0.0, -1.0)
    with wave.open(str(p), "rb") as w:
        n = w.getnframes()
        fr = w.getframerate()
        dur = n / fr
        # middle 5 seconds
        start = max(0, int(n / 2) - fr * 2)
        w.setpos(start)
        data = w.readframes(min(n - start, fr * 5))
        if w.getsampwidth() != 2:
            return (dur, -1.0)
        samples = struct.unpack(f"{len(data)//2}h", data)
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0
        return (dur, rms)


for vid in [102, 101, 100, 99, 98]:
    print(f"\n=== video_{vid} ===")
    # Final mp4
    mp4 = Path(f"output/videos/video_{vid}.mp4")
    if mp4.exists():
        size_mb = mp4.stat().st_size / (1024 * 1024)
        print(f"  mp4: exists, size={size_mb:.1f} MB")
    else:
        print("  mp4: MISSING")

    # Intermediate WAVs
    for suffix in ["", "_narration", "_music", "_ducked", "_mixed"]:
        p = Path(f"output/audio/video_{vid}{suffix}.wav")
        if p.exists():
            d, r = wav_rms(p)
            print(f"  {p.name}: dur={d:.2f}s rms={r:.0f}")
