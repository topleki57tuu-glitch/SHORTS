"""
Pre-upload quality gate. Validates the produced video before publishing.
Returns (ok: bool, reason: str).

Checks (in order):
  1. File exists & not tiny.
  2. ffmpeg can read it AND duration is within Shorts limits.
  3. Audio track exists, mean loudness ok, no clipping.
  4. Frame brightness ok at mid-point (catches all-black bug).
  5. Visual VARIANCE across multiple sampled frames — catches the
     "render had zero backgrounds, the whole video is a static text card"
     failure mode (was missed pre-v2 and let video_31 leak to YT).
"""

import re
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import yaml

from core.logger import logger


MIN_DURATION = 15.0
MAX_DURATION = 60.0      # YouTube Shorts hard cap
MIN_FILESIZE = 100_000   # bytes (100 KB sanity)
MAX_FILESIZE = 200_000_000   # 200MB — YT mobile uploads throttle hard above this
MIN_AUDIO_RMS = 0.005    # very rough loudness threshold
MIN_AUDIO_PEAK_HEADROOM_DB = 0.5  # peak must be ≤ -0.5 dBFS (no clipping)
MIN_BRIGHTNESS = 8       # avg luma 0..255 — guards against fully black
MIN_FRAME_VARIANCE = 10  # std-dev across sampled frames — below this is
                         # essentially a static slide (no real B-roll).
                         # Calibrated: real videos sit at 30-60, broken
                         # zero-scenes renders sit ~1-2.
# Render-correctness checks (PP):
MIN_FIRST_FRAME_BRIGHTNESS = 8     # opener must not be solid black
MIN_FIRST_FRAME_VARIANCE = 4       # opener must not be flat color (per-pixel std)
MAX_DUPLICATE_FRAME_RATIO = 0.6    # >60% of sampled frames near-identical = stuck
DUPLICATE_FRAME_DIFF_THRESHOLD = 3.0  # mean-abs-diff below this counts as duplicate


# --------------- quarantine + stats ---------------

_ROOT = Path(__file__).resolve().parent.parent
QUARANTINE_DIR = _ROOT / "output" / "quarantine"
LOG_PATH = _ROOT / "data" / "quality_gate_log.yaml"
MAX_LOG_ENTRIES = 500


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"rejections": [], "passes": 0}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("rejections", [])
        data.setdefault("passes", 0)
        return data
    except Exception:
        return {"rejections": [], "passes": 0}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def record_pass(video_id: int | None = None) -> None:
    data = _load_log()
    data["passes"] = int(data.get("passes", 0)) + 1
    _save_log(data)


def record_rejection(video_id: int | None, reason: str, video_path: str | None = None) -> None:
    """Append a rejection entry + cap the log size."""
    data = _load_log()
    data["rejections"].append({
        "ts": int(time.time()),
        "video_id": video_id,
        "reason": reason[:200],
        "path": str(video_path) if video_path else None,
    })
    if len(data["rejections"]) > MAX_LOG_ENTRIES:
        data["rejections"] = data["rejections"][-MAX_LOG_ENTRIES:]
    _save_log(data)


def quarantine(video_path: str, video_id: int | None, reason: str) -> str | None:
    """Move a rejected video into output/quarantine/{video_id}/ with a reason
    file alongside. Keeps the source dir clean. Returns the new path or None.
    """
    try:
        src = Path(video_path)
        if not src.exists():
            return None
        bucket = QUARANTINE_DIR / (str(video_id) if video_id is not None else "unknown")
        bucket.mkdir(parents=True, exist_ok=True)
        dst = bucket / src.name
        shutil.move(str(src), str(dst))
        (bucket / "reason.txt").write_text(
            f"{int(time.time())}\n{reason}\n", encoding="utf-8"
        )
        logger.info(f"quality_gate: quarantined {src.name} -> {dst}")
        return str(dst)
    except Exception as e:
        logger.warning(f"quality_gate: quarantine failed ({e})")
        return None


def stats(days: int = 7) -> dict:
    """Snapshot for dashboards. Returns counts + top rejection reasons."""
    data = _load_log()
    cutoff = time.time() - days * 86400
    recent = [r for r in data.get("rejections", []) if r.get("ts", 0) >= cutoff]
    by_reason: dict[str, int] = {}
    for r in recent:
        # Extract the leading reason kind (everything up to first colon/paren).
        key = re.split(r"[:\(]", r.get("reason") or "", maxsplit=1)[0].strip()
        by_reason[key] = by_reason.get(key, 0) + 1
    return {
        "passes_total": int(data.get("passes", 0)),
        "rejections_total": len(data.get("rejections", [])),
        "rejections_window": len(recent),
        "window_days": days,
        "top_reasons": dict(sorted(by_reason.items(), key=lambda x: -x[1])[:5]),
    }


MIN_INTEGRATED_LUFS = -23.0  # quieter than this and YT will auto-boost noisily
MAX_INTEGRATED_LUFS = -8.0   # louder than this and YT auto-attenuates / over-compresses
MAX_TRUE_PEAK_DBTP = -0.5    # YT recommends ≤ -1 dBTP; we allow up to -0.5 dBTP


def _ffmpeg_probe_loudness(path: Path) -> dict | None:
    """Run a 1-pass ffmpeg loudnorm probe; return {integrated_lufs, true_peak_dbtp}.

    Returns None on any failure. Cheap — single pass, no encode (-f null).
    """
    import json as _json
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        proc = subprocess.run(
            [ff, "-hide_banner", "-nostats", "-i", str(path),
             "-af", "loudnorm=print_format=json",
             "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=90,
        )
        # loudnorm prints JSON to stderr. Find the last {...} block.
        err = proc.stderr or ""
        # Match the FINAL trailing JSON object (ffmpeg writes a single block).
        m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", err, flags=re.DOTALL)
        if not m:
            return None
        data = _json.loads(m.group(0))
        return {
            "integrated_lufs": float(data.get("input_i", 0.0)),
            "true_peak_dbtp": float(data.get("input_tp", 0.0)),
        }
    except Exception as e:
        logger.debug(f"loudnorm probe failed ({e})")
        return None


def _ffmpeg_probe_duration(path: Path) -> float | None:
    """Best-effort duration probe via `ffmpeg -i` stderr. Returns seconds or None.

    Catches videos with a corrupted moov atom (file exists but unplayable) —
    moviepy/VideoFileClip silently reports duration=None for these, which the
    old gate treated as 0.0 and rejected via MIN_DURATION; but the failure
    mode looks the same as a successful zero-length encode, which is
    confusing in logs. An explicit ffmpeg probe gives a cleaner reason.
    """
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        proc = subprocess.run(
            [ff, "-hide_banner", "-i", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=20,
        )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", proc.stderr)
        if not m:
            return None
        h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        return h * 3600 + mi * 60 + s
    except Exception:
        return None


def _check_first_frame(clip, dur: float) -> str | None:
    """Validate the very first frame of the video.

    Stop-scroll openers and the first composition cut both live here; if
    this frame is solid black or flat color the entire stop-scroll feature
    has silently failed and we'd ship a confusing 0.4s blank to viewers.
    Returns a rejection reason string or None when ok.
    """
    try:
        frame = clip.get_frame(min(0.05, max(0.0, dur - 0.05)))
        if frame is None:
            return None
        arr = np.asarray(frame, dtype=np.float32)
        brightness = float(np.mean(arr))
        if brightness < MIN_FIRST_FRAME_BRIGHTNESS:
            return f"first frame too dark (brightness={brightness:.1f})"
        # Flatten to per-pixel mean-channel intensity, take std-dev across pixels.
        flat = arr.mean(axis=-1) if arr.ndim == 3 else arr
        spread = float(np.std(flat))
        if spread < MIN_FIRST_FRAME_VARIANCE:
            return (
                f"first frame is flat color (per-pixel std={spread:.2f} "
                f"< {MIN_FIRST_FRAME_VARIANCE}); stop-scroll opener may be broken"
            )
    except Exception as e:
        logger.warning(f"QG: first-frame check skipped ({e})")
    return None


def _duplicate_ratio(samples: list) -> float:
    """Fraction of consecutive sample-pairs that are near-identical.

    A high ratio means the video composition got stuck on one frame for
    most of its runtime (typical failure: stock fetch returned the same
    image for every scene).
    """
    if not samples or len(samples) < 2:
        return 0.0
    arrs = [np.asarray(f, dtype=np.float32) for f in samples]
    pairs = 0
    dups = 0
    for a, b in zip(arrs, arrs[1:]):
        if a.shape != b.shape:
            continue
        diff = float(np.mean(np.abs(a - b)))
        pairs += 1
        if diff < DUPLICATE_FRAME_DIFF_THRESHOLD:
            dups += 1
    return (dups / pairs) if pairs else 0.0


def validate(video_path: str) -> tuple:
    p = Path(video_path)
    if not p.exists():
        return False, f"file not found: {video_path}"
    size = p.stat().st_size
    if size < MIN_FILESIZE:
        return False, f"file too small ({size} bytes)"
    if size > MAX_FILESIZE:
        return False, f"file too large ({size // (1024 * 1024)}MB, max {MAX_FILESIZE // (1024 * 1024)}MB)"

    # Cheap external probe first — catches broken moov atom (video_33 case).
    probed = _ffmpeg_probe_duration(p)
    if probed is None or probed <= 0:
        return False, "ffmpeg cannot read duration (corrupt/incomplete encode)"

    try:
        from moviepy.editor import VideoFileClip
        clip = VideoFileClip(str(p))
        try:
            dur = clip.duration or probed
            if dur < MIN_DURATION:
                return False, f"duration too short: {dur:.1f}s"
            if dur > MAX_DURATION:
                return False, f"duration too long: {dur:.1f}s (Shorts cap is 60s)"

            # First-frame correctness — opener must not be black/flat (PP).
            ff_reason = _check_first_frame(clip, dur)
            if ff_reason:
                return False, ff_reason

            # Brightness check at midpoint.
            try:
                mid = clip.get_frame(min(dur / 2, dur - 0.1))
                brightness = float(np.mean(mid))
                if brightness < MIN_BRIGHTNESS:
                    return False, f"frame too dark ({brightness:.1f})"
            except Exception as e:
                logger.warning(f"QG: brightness check skipped ({e})")

            # Visual variance across 5 sampled frames — a video with no real
            # B-roll (e.g. zero scenes due to stock providers all 4xx-ing)
            # produces a near-static slide; the mean variance is tiny.
            try:
                samples = [clip.get_frame(min(dur * t, dur - 0.1))
                           for t in (0.1, 0.3, 0.5, 0.7, 0.9)]
                # Mean per-pixel std over the 5 frames — robust to small UI deltas.
                stack = np.stack(samples, axis=0).astype(np.float32)
                variance = float(np.mean(np.std(stack, axis=0)))
                if variance < MIN_FRAME_VARIANCE:
                    return False, (
                        f"video appears static (frame-variance={variance:.1f} "
                        f"< {MIN_FRAME_VARIANCE}); B-roll likely missing"
                    )
                # Duplicate-frame ratio: catches "same picture for the whole
                # runtime" failures that still pass the variance check when
                # tiny UI overlays jitter pixel noise (PP).
                dup_ratio = _duplicate_ratio(samples)
                if dup_ratio > MAX_DUPLICATE_FRAME_RATIO:
                    return False, (
                        f"too many duplicate frames "
                        f"({dup_ratio:.0%} > {MAX_DUPLICATE_FRAME_RATIO:.0%}); "
                        f"composition likely stuck"
                    )
            except Exception as e:
                logger.warning(f"QG: variance check skipped ({e})")

            # Audio: exists + not silent + not clipping.
            if clip.audio is None:
                return False, "no audio track"
            try:
                arr = clip.audio.subclip(0, min(2.0, dur)).to_soundarray(fps=8000)
                arr = arr.astype(np.float32)
                rms = float(np.sqrt(np.mean(arr ** 2)))
                if rms < MIN_AUDIO_RMS:
                    return False, f"audio too quiet (rms={rms:.4f})"
                peak = float(np.max(np.abs(arr))) if arr.size else 0.0
                # Convert peak amplitude (0..1) to dBFS.
                peak_db = 20 * np.log10(peak + 1e-12)
                if peak_db > -MIN_AUDIO_PEAK_HEADROOM_DB:
                    return False, f"audio clipping (peak={peak_db:.1f}dBFS)"
            except Exception as e:
                logger.warning(f"QG: audio check skipped ({e})")
        finally:
            clip.close()
    except Exception as e:
        return False, f"failed to open video: {e}"

    # Integrated-LUFS check (whole-clip loudness, not just 2s peak/RMS).
    # YT auto-attenuates/boosts anything outside ~[-23, -8] LUFS which hurts
    # perceived audio quality; we reject before publish. Probe is best-effort
    # — if ffmpeg or imageio_ffmpeg is missing we silently skip rather than
    # block on a tooling absence.
    loud = _ffmpeg_probe_loudness(p)
    if loud is not None:
        ilufs = loud["integrated_lufs"]
        tp = loud["true_peak_dbtp"]
        # loudnorm reports -70 for fully silent / unmeasurable streams.
        if ilufs <= -70.0:
            logger.debug("QG: loudnorm reported silence sentinel; skipping LUFS check")
        else:
            if ilufs < MIN_INTEGRATED_LUFS:
                return False, f"audio too quiet (integrated_lufs={ilufs:.1f}, min {MIN_INTEGRATED_LUFS})"
            if ilufs > MAX_INTEGRATED_LUFS:
                return False, f"audio too loud (integrated_lufs={ilufs:.1f}, max {MAX_INTEGRATED_LUFS})"
            if tp > MAX_TRUE_PEAK_DBTP:
                return False, f"audio true-peak clipping (true_peak={tp:.1f}dBTP, max {MAX_TRUE_PEAK_DBTP})"
            logger.debug(f"QG: loudness ok (integrated_lufs={ilufs:.1f}, tp={tp:.1f}dBTP)")

    return True, "ok"
