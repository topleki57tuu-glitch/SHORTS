"""Pre-bake the bg layer into a single MP4 via one ffmpeg filtergraph pass.

Why this module exists
----------------------
The compose stage spends 90%+ of its wall-time inside moviepy's
``CompositeVideoClip.write_videofile``. Profiling showed each output frame
costs ~1s of pure-Python: per-scene ``VideoFileClip`` lookups, per-frame
``fl_image`` callbacks (color_grade, ken_burns), per-scene transition
wrappers and a half-dozen overlay layers. The encoder (libx264 ultrafast
or NVENC) sits idle waiting for the next frame.

If we collapse the entire bg construction (concat scenes + per-scene
zoompan/pan + global eq/colorchannelmixer + jump-cut sub-offsets) into a
single ffmpeg filtergraph, the result is one continuous MP4 stream that
moviepy can read sequentially (no per-frame Python). The remaining
moviepy work — karaoke + overlays + audio mix — is small.

Phase 2 perf rewrite (current file)
-----------------------------------
1. ``zoompan`` is replaced by ``crop + scale`` with ``eval=frame``.
   ``zoompan`` is famously slow (per-frame sub-pixel resampler) and ate
   most of the ffmpeg pass. The replacement matches the math of the
   moviepy ``ken_burns.transform_frame`` exactly (same MAX_ZOOM, same
   MAX_PAN_FRAC, same boundary clamping).
2. Encoder is configurable: defaults to ``config.VIDEO_ENCODER`` and
   maps to NVENC's fast preset when GPU is selected. NVENC is 3–5×
   faster on the H.264 reencode and offloads CPU.
3. Inputs are deduplicated. ``rapid_cut`` often takes 3 sub-cuts from
   the same source; previously we registered ``-i src.mp4`` 3 times
   (3 demux+decode passes). Now we register each unique source once
   and ``split`` it inside the filtergraph.

Hard-cut transitions only (the "cut" choice). Crossfade / whip / push /
zoom_punch are NOT yet handled here — caller must fall back to moviepy
on those picks. Hook_zoom (first 2.5s ease-out) is still applied via
moviepy on the already-baked bg, so the opener look is preserved.

Off by default. Flip ``BG_PREBAKE_ENABLED=True`` in ``.env`` to turn on.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from imageio_ffmpeg import get_ffmpeg_exe

from core.logger import logger


W = 1080
H = 1920
FPS = 24
MAX_Z = 1.10
PAN_FRAC = 0.08


def _ken_burns_filter(kind: str | None, duration_s: float, fps: int) -> str:
    """Build the per-clip Ken-Burns motion chain.

    Returns a comma-separated filter string ending with output sized
    exactly W×H @ ``fps``. When ``kind`` is None / unknown we still
    return the canonical normalize chain so every scene exits the
    filter at the same size+rate (concat requires identical streams).

    Implementation: instead of ``zoompan`` (slow sub-pixel resampler) we
    use ``scale`` with ``eval=frame`` (zoom) chained into a fixed-size
    ``crop`` whose x/y are animated (pan). ``crop``'s x/y expressions
    are evaluated per-frame natively. Math mirrors
    :func:`core.ken_burns.transform_frame`:

      zoom_in_center        z = 1 + 0.10·u                pan = 0
      zoom_out_center       z = 1.10 − 0.10·u             pan = 0
      pan_left              z = 1.10                      pan_x = +0.08·(1−2u)
      pan_right             z = 1.10                      pan_x = −0.08·(1−2u)
      pan_up                z = 1.10                      pan_y = +0.08·(1−2u)
      ken_burns_diagonal    z = 1 + 0.10·u                pan_x = pan_y = +0.04·(1−2u)

    where u = t / duration_s, clamped to [0,1]. Pan offsets are clamped
    to remain within the enlarged frame so ``crop`` never asks for
    out-of-bounds pixels.
    """
    base = (
        f"scale={W}:{H}:force_original_aspect_ratio=increase,"
        f"crop={W}:{H},fps={fps}"
    )
    if not kind:
        return base

    dur = max(0.05, float(duration_s))
    # u ∈ [0,1] — clamp so any post-roll frame keeps the final pose.
    # Inside `scale=...:eval=frame` argument values, single quotes are
    # used to wrap expressions so we don't need to escape commas.
    u = f"min(1,max(0,t/{dur:.4f}))"

    # zoom expression z(t) — used for the dynamic scale step.
    if kind == "zoom_in_center":
        z = f"(1.0+{MAX_Z - 1.0:.4f}*{u})"
        scale_dynamic = True
        ox = "0"
        oy = "0"
    elif kind == "zoom_out_center":
        z = f"({MAX_Z}-{MAX_Z - 1.0:.4f}*{u})"
        scale_dynamic = True
        ox = "0"
        oy = "0"
    elif kind == "pan_left":
        z = f"{MAX_Z:.4f}"
        scale_dynamic = False
        ox = f"({PAN_FRAC}*(1-2*{u}))"
        oy = "0"
    elif kind == "pan_right":
        z = f"{MAX_Z:.4f}"
        scale_dynamic = False
        ox = f"(-{PAN_FRAC}*(1-2*{u}))"
        oy = "0"
    elif kind == "pan_up":
        z = f"{MAX_Z:.4f}"
        scale_dynamic = False
        ox = "0"
        oy = f"({PAN_FRAC}*(1-2*{u}))"
    elif kind == "ken_burns_diagonal":
        z = f"(1.0+{MAX_Z - 1.0:.4f}*{u})"
        scale_dynamic = True
        ox = f"({PAN_FRAC * 0.5}*(1-2*{u}))"
        oy = f"({PAN_FRAC * 0.5}*(1-2*{u}))"
    else:
        return base

    # Step A: enlarge (scale). Static when zoom is constant — much
    # cheaper than per-frame resampling.
    if scale_dynamic:
        zoom = (
            f"scale=w='iw*{z}':h='ih*{z}':eval=frame"
        )
    else:
        zoom = f"scale=w=iw*{z}:h=ih*{z}"

    # Step B: pan crop. Output is fixed W×H. x/y reference iw/ih which,
    # after the zoom step, equal W*z(t) / H*z(t). At u=0 / u=1 the
    # offset goes fully to one extreme — we clamp the result into
    # [0, iw-W] so crop never asks for pixels outside the canvas.
    raw_x = f"((iw-{W})/2+iw*{ox})"
    raw_y = f"((ih-{H})/2+ih*{oy})"
    x_expr = f"max(0,min(iw-{W},{raw_x}))"
    y_expr = f"max(0,min(ih-{H},{raw_y}))"

    return (
        f"{base},"
        f"{zoom},"
        f"crop={W}:{H}:x='{x_expr}':y='{y_expr}',"
        f"setsar=1"
    )


def _color_grade_filter(palette: dict | None) -> str:
    """Build the colour-grade filter chain. Returns "" when no-op."""
    if not palette:
        return ""
    parts: list[str] = []
    tint = palette.get("tint") or (1.0, 1.0, 1.0)
    rr, gg, bb = (float(tint[0]), float(tint[1]), float(tint[2]))
    if abs(rr - 1.0) > 1e-3 or abs(gg - 1.0) > 1e-3 or abs(bb - 1.0) > 1e-3:
        parts.append(
            f"colorchannelmixer=rr={rr:.4f}:gg={gg:.4f}:bb={bb:.4f}"
        )
    eq_pieces: list[str] = []
    g = float(palette.get("gamma", 1.0))
    s = float(palette.get("saturation", 1.0))
    if abs(g - 1.0) > 1e-3:
        eq_pieces.append(f"gamma={g:.4f}")
    if abs(s - 1.0) > 1e-3:
        eq_pieces.append(f"saturation={s:.4f}")
    if eq_pieces:
        parts.append("eq=" + ":".join(eq_pieces))
    return ",".join(parts)


def _encoder_args(encoder: str) -> list[str]:
    """Map a logical encoder id to ffmpeg argv tail.

    The pre-baked file is a throw-away intermediate (moviepy will read &
    re-encode it), so we pick the *fastest* encode profile for each
    family, not the highest-quality.
    """
    enc = (encoder or "").strip().lower()
    if enc == "h264_nvenc":
        # NVENC. p1 = fastest preset; tune ll = low-latency (skips B-frames
        # and lookahead which would add encoder buffering for no benefit
        # on a throw-away intermediate). cq=23 gives visually-lossless
        # output at fast speeds.
        return ["-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ll",
                "-rc", "vbr", "-cq", "23", "-b:v", "0"]
    if enc == "hevc_nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p1", "-tune", "ll",
                "-rc", "vbr", "-cq", "26", "-b:v", "0"]
    if enc == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast",
                "-global_quality", "23"]
    # libx264 fallback.
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "18"]


def _build_filtergraph(
    *,
    scene_sources: list[str],
    scene_plans: list[list[tuple[float, float]]],
    ken_burns_kind: str | None,
    color_filter: str,
    fps: int,
) -> tuple[list[str], str, str]:
    """Assemble (-i list, -filter_complex, final_label).

    Sources are deduplicated: each unique file appears once in ``-i``.
    When the same source is reused for multiple cuts (rapid_cut path
    typically reuses one b-roll for 3 sub-cuts) we ``split`` it inside
    the graph so ffmpeg only demuxes/decodes the file once.
    """
    # 1. Dedupe inputs, count fanout per source.
    src_to_idx: dict[str, int] = {}
    src_fanout: dict[str, int] = {}
    for src, plan in zip(scene_sources, scene_plans):
        if src not in src_to_idx:
            src_to_idx[src] = len(src_to_idx)
            src_fanout[src] = 0
        src_fanout[src] += len(plan)

    ordered_unique = sorted(src_to_idx.keys(), key=lambda k: src_to_idx[k])
    inputs: list[str] = []
    for src in ordered_unique:
        inputs += ["-stream_loop", "-1", "-i", str(src)]

    chains: list[str] = []
    # Per-source split: produce N labelled feeds when fanout > 1.
    src_feeds: dict[str, list[str]] = {}
    for src in ordered_unique:
        n = src_fanout[src]
        idx = src_to_idx[src]
        if n == 1:
            src_feeds[src] = [f"{idx}:v"]
        else:
            labels = [f"in{idx}_{k}" for k in range(n)]
            chain = (
                f"[{idx}:v]split={n}"
                + "".join(f"[{lab}]" for lab in labels)
            )
            chains.append(chain)
            src_feeds[src] = labels

    # 2. Per-cut chain: trim → ken_burns → color grade.
    final_labels: list[str] = []
    for scene_idx, (src, plan) in enumerate(zip(scene_sources, scene_plans)):
        feeds = src_feeds[src]
        cut_labels: list[str] = []
        for offset, dur in plan:
            feed_lab = feeds.pop(0)  # consume the next split output
            ken = _ken_burns_filter(ken_burns_kind, dur, fps)
            label = f"v{scene_idx}_{len(cut_labels)}"
            chain = (
                f"[{feed_lab}]"
                f"format=yuv420p,"
                f"trim=start={float(offset):.4f}:duration={float(dur):.4f},"
                f"setpts=PTS-STARTPTS,"
                f"{ken}"
            )
            if color_filter:
                chain += "," + color_filter
            chain += f"[{label}]"
            chains.append(chain)
            cut_labels.append(label)

        if len(cut_labels) == 1:
            final_labels.append(cut_labels[0])
        else:
            scene_label = f"s{scene_idx}"
            chains.append(
                "".join(f"[{lab}]" for lab in cut_labels)
                + f"concat=n={len(cut_labels)}:v=1:a=0"
                + f"[{scene_label}]"
            )
            final_labels.append(scene_label)

    if len(final_labels) == 1:
        final_label = final_labels[0]
    else:
        final_label = "bg"
        chains.append(
            "".join(f"[{lab}]" for lab in final_labels)
            + f"concat=n={len(final_labels)}:v=1:a=0"
            + f"[{final_label}]"
        )

    return inputs, ";".join(chains), final_label


def prebake(
    *,
    scene_sources: list[str],
    scene_plans: list[list[tuple[float, float]]],
    ken_burns_kind: str | None,
    palette: dict | None,
    out_path: Path,
    fps: int = FPS,
    encoder: str | None = None,
    ass_subs: Path | None = None,
) -> Path | None:
    """Render the entire bg into ``out_path`` via one ffmpeg subprocess.

    Args
    ----
    scene_sources: one MP4 path per scene (length = N).
    scene_plans:  per-scene list of ``(offset_s, duration_s)`` jump-cuts;
                  produced by ``rapid_cut.plan_offsets``. A scene that is
                  not subdivided supplies a single-element list.
    ken_burns_kind: one of the kinds in :mod:`core.ken_burns` or None.
    palette: a :mod:`core.color_grade` palette dict or None.
    out_path: destination MP4. Parent dirs are created.
    encoder: override encoder id; when None we read ``config.VIDEO_ENCODER``.
             On NVENC failure (driver missing, codec unavailable) we
             retry once with libx264 before giving up.

    Returns ``out_path`` on success, ``None`` on any failure (caller
    falls back to the moviepy path).
    """
    if not scene_sources or len(scene_sources) != len(scene_plans):
        return None
    if any(not p for p in scene_plans):
        return None

    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Resolve encoder. Lazy import to keep the module test-friendly.
    if encoder is None:
        try:
            from config import settings as _cfg
            encoder = getattr(_cfg, "VIDEO_ENCODER", "libx264")
        except Exception:
            encoder = "libx264"

    color_filter = _color_grade_filter(palette)
    inputs, filter_complex, final_label = _build_filtergraph(
        scene_sources=scene_sources,
        scene_plans=scene_plans,
        ken_burns_kind=ken_burns_kind,
        color_filter=color_filter,
        fps=fps,
    )

    # Burn karaoke subtitles directly into the bg via libass. This
    # eliminates the heaviest moviepy layer (per-word ImageClip stack)
    # without adding a second encode pass — it's just one more node in
    # the existing filtergraph. Path needs ffmpeg-style escaping: on
    # Windows the colon in `C:\...` confuses the filter parser, and
    # backslashes are interpreted as escapes.
    if ass_subs is not None:
        try:
            ass_path_str = str(Path(ass_subs).resolve())
            # Forward slashes + escaped colon — works on both OSes.
            ass_path_ff = ass_path_str.replace("\\", "/").replace(":", "\\:")
            sub_label = "subbed"
            filter_complex = (
                filter_complex
                + f";[{final_label}]subtitles='{ass_path_ff}'[{sub_label}]"
            )
            final_label = sub_label
        except Exception as e:
            logger.warning(f"bg_prebake: ass path setup failed ({e})")

    ffmpeg = get_ffmpeg_exe()

    def _run(enc_id: str) -> tuple[int, str]:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", filter_complex,
            "-map", f"[{final_label}]",
            "-an",
            *_encoder_args(enc_id),
            "-pix_fmt", "yuv420p",
            "-r", str(int(fps)),
            str(out_path),
        ]
        try:
            r = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
            )
        except Exception as e:
            return -1, f"subprocess failed: {e}"
        return r.returncode, (r.stderr or "")

    rc, err = _run(encoder)
    if rc != 0:
        # If the user asked for hardware encoding and it failed (driver
        # / runtime issue, GPU busy, codec not actually available), fall
        # back to libx264 once instead of giving up on the whole prebake.
        if encoder != "libx264":
            logger.warning(
                f"bg_prebake: encoder='{encoder}' returncode={rc}; "
                f"retrying with libx264. tail:\n{err[-800:]}"
            )
            rc, err = _run("libx264")

    if rc != 0:
        tail = err[-1500:]
        logger.warning(
            f"bg_prebake: ffmpeg returncode={rc}\n{tail}"
        )
        return None
    return out_path
