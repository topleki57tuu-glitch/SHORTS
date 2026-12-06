"""
QA audit of the last N rendered videos.

For every recent MP4 in `output/videos`, probes via ffmpeg (no ffprobe needed)
and reports:
  - duration, resolution, video/audio codecs, bitrate, audio loudness summary
  - whether SRT captions exist and how many cues
  - thumbnail file size & resolution (primary 'a.jpg')
  - script length / words count from the DB row
  - metadata title / hashtags / description length

Run:
    python scripts/qa_audit.py [N]      (default N=10)
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.db import db
from core.models import Video


FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def probe(path: Path) -> dict:
    """Run `ffmpeg -i FILE` and parse the stderr metadata block."""
    out = {"path": str(path), "size_mb": round(path.stat().st_size / 1_048_576, 2)}
    try:
        proc = subprocess.run(
            [FFMPEG, "-hide_banner", "-i", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
        )
        err = proc.stderr
    except Exception as e:
        out["error"] = f"ffmpeg failed: {e}"
        return out

    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", err)
    if m:
        h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        out["duration_s"] = round(h * 3600 + mi * 60 + s, 2)
    m = re.search(r"bitrate:\s*(\d+)\s*kb/s", err)
    if m:
        out["bitrate_kbps"] = int(m.group(1))

    # Video stream.
    m = re.search(r"Stream.*?: Video: (\w+).*?,.*?(\d{2,4})x(\d{2,4})", err)
    if m:
        out["video_codec"] = m.group(1)
        out["width"] = int(m.group(2))
        out["height"] = int(m.group(3))
    m = re.search(r"Video:[^\n]*?(\d+(?:\.\d+)?)\s*fps", err)
    if m:
        out["fps"] = float(m.group(1))

    # Audio stream.
    m = re.search(r"Stream.*?: Audio: (\w+).*?,\s*(\d+)\s*Hz.*?,\s*([^,]+)", err)
    if m:
        out["audio_codec"] = m.group(1)
        out["audio_sr"] = int(m.group(2))
        out["audio_channels"] = m.group(3).strip()
    return out


def audio_loudness(path: Path) -> dict:
    """Use ffmpeg's `volumedetect` to estimate mean/peak dB for the audio."""
    try:
        proc = subprocess.run(
            [FFMPEG, "-hide_banner", "-i", str(path), "-af", "volumedetect",
             "-vn", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
        )
        err = proc.stderr
        mp = re.search(r"mean_volume:\s*(-?\d+\.?\d*)\s*dB", err)
        pk = re.search(r"max_volume:\s*(-?\d+\.?\d*)\s*dB", err)
        return {
            "mean_db": float(mp.group(1)) if mp else None,
            "peak_db": float(pk.group(1)) if pk else None,
        }
    except Exception:
        return {"mean_db": None, "peak_db": None}


def srt_info(video_id: int) -> dict:
    # Pipeline writes SRT next to the WAV under output/audio/, not /captions/.
    srt = ROOT / "output" / "audio" / f"video_{video_id}.srt"
    if not srt.exists():
        srt = ROOT / "output" / "captions" / f"video_{video_id}.srt"
    if not srt.exists():
        return {"srt": False}
    txt = srt.read_text(encoding="utf-8", errors="ignore")
    cues = re.findall(r"\n\d+\n[\d:,]+ --> [\d:,]+", "\n" + txt)
    return {"srt": True, "cues": len(cues), "bytes": srt.stat().st_size}


def thumb_info(video_id: int) -> dict:
    p = ROOT / "output" / "thumbnails" / str(video_id) / "a.jpg"
    if not p.exists():
        # Legacy single-thumbnail location.
        p = ROOT / "output" / "thumbnails" / f"thumb_{video_id}.jpg"
    if not p.exists():
        return {"thumb": False}
    try:
        with Image.open(p) as im:
            w, h = im.size
        return {"thumb": True, "w": w, "h": h,
                "kb": round(p.stat().st_size / 1024, 1)}
    except Exception as e:
        return {"thumb": True, "error": str(e)}


def fmt_row(label: str, value) -> str:
    return f"    {label:<14} {value}"


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    videos_dir = ROOT / "output" / "videos"
    if not videos_dir.exists():
        print(f"No videos dir at {videos_dir}")
        return

    files = sorted(videos_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    files = files[:n]
    if not files:
        print("No MP4s found.")
        return

    # Pull DB rows in one go.
    with db.get_session() as s:
        rows = s.query(Video).all()
        by_id = {v.id: {
            "topic": v.topic or "",
            "script": v.script or "",
            "external_id": v.external_id,
            "views": v.views or 0,
            "format_type": v.format_type or "",
            "status": getattr(v, "status", None),
        } for v in rows}

    issues_global = []
    print(f"\n=== QA audit: {len(files)} most recent videos ===\n")
    for f in files:
        vid_match = re.search(r"video_(\d+)", f.name)
        vid = int(vid_match.group(1)) if vid_match else None
        meta = by_id.get(vid, {})
        info = probe(f)
        aud = audio_loudness(f)
        srt = srt_info(vid) if vid else {"srt": False}
        thumb = thumb_info(vid) if vid else {"thumb": False}

        print(f"-- {f.name}  (video_id={vid})")
        print(fmt_row("Topic:", meta.get("topic", "")[:90]))
        print(fmt_row("External:", meta.get("external_id") or "(unpublished)"))
        if "duration_s" in info:
            print(fmt_row("Duration:", f"{info['duration_s']}s"))
        if "width" in info:
            print(fmt_row("Resolution:", f"{info['width']}x{info['height']} @ {info.get('fps','?')}fps"))
        print(fmt_row("Codec:", f"v={info.get('video_codec','?')}  a={info.get('audio_codec','?')}@{info.get('audio_sr','?')}Hz"))
        print(fmt_row("Bitrate:", f"{info.get('bitrate_kbps','?')} kb/s   ({info['size_mb']} MB)"))
        print(fmt_row("Audio:", f"mean={aud['mean_db']}dB  peak={aud['peak_db']}dB"))
        print(fmt_row("SRT:", f"{srt.get('cues','-')} cues" if srt.get("srt") else "MISSING"))
        if thumb.get("thumb"):
            print(fmt_row("Thumb:", f"{thumb.get('w','?')}x{thumb.get('h','?')}  {thumb.get('kb','?')}KB"))
        else:
            print(fmt_row("Thumb:", "MISSING"))
        script_words = len((meta.get("script", "") or "").split())
        print(fmt_row("Script:", f"{script_words} words"))

        # Per-video defects
        issues = []
        d = info.get("duration_s") or 0
        if d <= 0:
            issues.append("zero/unknown duration")
        elif d > 60:
            issues.append(f"too long for Shorts ({d}s > 60)")
        elif d < 8:
            issues.append(f"very short ({d}s)")
        if info.get("width") and (info["width"], info["height"]) != (1080, 1920):
            issues.append(f"non-Shorts aspect {info['width']}x{info['height']}")
        if aud["mean_db"] is not None and aud["mean_db"] < -30:
            issues.append(f"audio very quiet (mean={aud['mean_db']}dB)")
        if aud["peak_db"] is not None and aud["peak_db"] > -0.5:
            issues.append(f"audio likely clipping (peak={aud['peak_db']}dB)")
        if not srt.get("srt"):
            issues.append("missing SRT captions")
        elif srt.get("cues", 0) < 3:
            issues.append(f"SRT has only {srt.get('cues')} cues")
        if not thumb.get("thumb"):
            issues.append("missing thumbnail")
        elif thumb.get("w") and (thumb["w"], thumb["h"]) != (1080, 1920):
            issues.append(f"non-Shorts thumb {thumb['w']}x{thumb['h']}")
        if script_words and script_words < 25:
            issues.append(f"script very short ({script_words} words)")

        if issues:
            print(fmt_row("ISSUES:", "; ".join(issues)))
            issues_global.append((f.name, issues))
        print()

    # Aggregate.
    print("=== SUMMARY ===")
    print(f"Videos audited: {len(files)}")
    print(f"Videos with issues: {len(issues_global)}")
    if issues_global:
        print("\nDefects by frequency:")
        freq: dict[str, int] = {}
        for _, iss in issues_global:
            for x in iss:
                key = re.sub(r"\([^)]*\)", "()", x).strip()
                freq[key] = freq.get(key, 0) + 1
        for k, v in sorted(freq.items(), key=lambda kv: -kv[1]):
            print(f"  {v:3d}x  {k}")


if __name__ == "__main__":
    main()
