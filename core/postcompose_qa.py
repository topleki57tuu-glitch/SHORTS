"""
Post-compose QA — semantic anomaly detection with auto-recovery.

Sits between ``video_composer.compose()`` and the pre-publish
``quality_gate.validate()``.  It catches *pipeline-level* failures
that look fine to the technical gate but waste viewer attention:

  1. **Duration drift**:  ``mp4_duration`` vs ``audio_duration``
     differs by more than ``DURATION_TOLERANCE_S``.  Symptom of
     a broken atomic-rename / partial encode that left the
     container with the wrong moov atom (video_117 history).

  2. **Karaoke coverage**:  the words sidecar (or Whisper transcript)
     covers less than ``MIN_KARAOKE_COVERAGE`` of the audio runtime.
     Caused by ElevenLabs returning truncated character alignment
     (video_119 history) — the upstream ``tts_service`` validator
     already refuses to write the sidecar in that case, but a
     historical broken sidecar can still slip through on resumed
     runs, so we keep the post-check.

  3. **Frame progression**:  ratio of duplicate frames across a
     20-sample sweep above ``MAX_DUPLICATE_FRAME_RATIO``.  Symptom
     of a frozen B-roll mid-render (the classic "audio plays but
     picture is stuck" failure observed on video_117 at the 29s
     mark).  We sample more aggressively than ``quality_gate``'s
     5-frame check because the freeze can be localised.

The module exposes :func:`evaluate` returning a decision tuple

    (ok, anomalies, action)

where ``action`` is one of:

  - ``"pass"``      — publish.
  - ``"recompose"`` — delete the sidecar (when culpable) + the MP4 so
                      the pipeline's resume loop produces a fresh
                      encode with Whisper alignment.
  - ``"quarantine"``— hopeless: archive + alert.

The decision is conservative: only well-understood, recoverable
failures yield ``recompose``.  Anything else falls through to
``quarantine`` so a human can look at it.
"""
from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from core.logger import logger


# ─── Tunables ────────────────────────────────────────────────────────────────

DURATION_TOLERANCE_S = 0.6      # mp4_dur vs audio_dur — moviepy/NVENC drift
MIN_KARAOKE_COVERAGE = 0.70     # last_word_end / audio_dur — see tts_service
MAX_DUPLICATE_FRAME_RATIO = 0.55  # tighter than quality_gate's 0.60
FRAME_SAMPLES = 20              # spread across whole runtime
DUPLICATE_FRAME_DIFF_THRESHOLD = 3.0  # match quality_gate
MAX_RECOMPOSE_ATTEMPTS = 1      # never loop forever — one shot then quarantine


# ─── Data model ──────────────────────────────────────────────────────────────

@dataclass
class Anomaly:
    """One specific QA finding."""
    kind: str           # "duration_drift" / "karaoke_coverage" / "frame_freeze"
    severity: str       # "critical" / "warning"
    detail: str         # human-readable
    recoverable: bool   # True if a recompose can fix it
    metadata: dict = field(default_factory=dict)


@dataclass
class QAReport:
    """Aggregated QA verdict."""
    ok: bool
    action: str         # "pass" / "recompose" / "quarantine"
    anomalies: list[Anomaly] = field(default_factory=list)
    audio_duration_s: float = 0.0
    video_duration_s: float = 0.0
    karaoke_coverage: float = 0.0
    # Semantic VLM review fields (populated only when vlm_judge ran).
    vlm_score: float | None = None
    vlm_issues: list[str] = field(default_factory=list)
    vlm_cost_usd: float = 0.0

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "action": self.action,
            "audio_duration_s": round(self.audio_duration_s, 2),
            "video_duration_s": round(self.video_duration_s, 2),
            "karaoke_coverage": round(self.karaoke_coverage, 3),
            "vlm_score": (round(self.vlm_score, 3)
                           if self.vlm_score is not None else None),
            "vlm_issues": list(self.vlm_issues),
            "vlm_cost_usd": round(self.vlm_cost_usd, 5),
            "anomalies": [
                {"kind": a.kind, "severity": a.severity,
                 "detail": a.detail, "recoverable": a.recoverable,
                 "metadata": a.metadata}
                for a in self.anomalies
            ],
        }


# ─── Probes ──────────────────────────────────────────────────────────────────

def _ffprobe_duration(path: Path) -> float | None:
    """Best-effort duration via ffmpeg stderr (no extra deps)."""
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        proc = subprocess.run(
            [ff, "-hide_banner", "-i", str(path)],
            capture_output=True, text=True,
            encoding="utf-8", errors="ignore", timeout=20,
        )
        import re
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", proc.stderr)
        if not m:
            return None
        h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        return h * 3600 + mi * 60 + s
    except Exception as e:
        logger.debug(f"postcompose_qa: ffprobe duration failed for {path}: {e}")
        return None


def _karaoke_coverage(audio_path: Path, audio_dur: float) -> float:
    """Fraction of audio actually covered by word timings.

    Reads the ``video_<id>.words.json`` sidecar produced by ``tts_service``;
    falls back to 1.0 when no sidecar exists (Whisper path — covers
    full audio by construction).  ``audio_dur`` must already be known.
    """
    if audio_dur <= 0:
        return 0.0
    sidecar = audio_path.with_suffix(".words.json")
    if not sidecar.exists():
        # Sidecar absent => Whisper transcribed the whole audio in pipeline,
        # which always returns full coverage. Trust it.
        return 1.0
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        words = data.get("words") or []
        if not words:
            return 0.0
        last_end = float(words[-1].get("end") or 0.0)
        return min(1.0, max(0.0, last_end / audio_dur))
    except Exception as e:
        logger.warning(f"postcompose_qa: sidecar read failed ({e}); coverage unknown")
        return 1.0  # don't punish video for unreadable sidecar — Whisper will redo


def _duplicate_frame_ratio(video_path: Path, duration: float) -> float | None:
    """Fraction of consecutive frame pairs that look identical.

    Samples ``FRAME_SAMPLES`` evenly across the full runtime then
    measures the mean-abs-diff between adjacent samples.  Returns
    ``None`` on probe failure (caller treats unknown as ok).
    """
    if duration <= 1.0:
        return None
    try:
        from moviepy.editor import VideoFileClip
    except Exception as e:
        logger.debug(f"postcompose_qa: moviepy unavailable ({e})")
        return None

    try:
        clip = VideoFileClip(str(video_path))
    except Exception as e:
        logger.warning(f"postcompose_qa: cannot open mp4 for freeze probe: {e}")
        return None
    try:
        ts = np.linspace(0.05, max(0.05, duration - 0.1), FRAME_SAMPLES)
        frames = []
        for t in ts:
            try:
                f = clip.get_frame(float(t))
                frames.append(np.asarray(f, dtype=np.float32))
            except Exception:
                continue
        if len(frames) < 2:
            return None
        pairs = 0
        dups = 0
        for a, b in zip(frames, frames[1:]):
            if a.shape != b.shape:
                continue
            diff = float(np.mean(np.abs(a - b)))
            pairs += 1
            if diff < DUPLICATE_FRAME_DIFF_THRESHOLD:
                dups += 1
        return (dups / pairs) if pairs else None
    finally:
        try:
            clip.close()
        except Exception:
            pass


# ─── Public API ──────────────────────────────────────────────────────────────

def evaluate(
    *,
    video_path: str | Path,
    audio_path: str | Path,
    script: str = "",
    expect_full_coverage: bool = True,
    bucket: str | None = None,
) -> QAReport:
    """Run the full QA suite and return a verdict.

    Parameters
    ----------
    video_path : path to the freshly-rendered ``video_<id>.mp4``.
    audio_path : path to the source ``video_<id>.wav``.
    script : narration text — passed to the optional VLM judge so it
        can score whether visuals match what the narrator says.
        When empty, the VLM probe is skipped.
    expect_full_coverage : when ``False`` we skip the karaoke check
        (useful if the pipeline ran without word timings on purpose).
    """
    vp = Path(video_path)
    ap = Path(audio_path)
    report = QAReport(ok=True, action="pass")

    if not vp.exists():
        report.anomalies.append(Anomaly(
            kind="missing_file", severity="critical",
            detail=f"mp4 not found at {vp}", recoverable=False,
        ))
        report.ok = False
        report.action = "quarantine"
        return report

    # 1. Duration drift.
    audio_dur = _ffprobe_duration(ap) or 0.0
    video_dur = _ffprobe_duration(vp) or 0.0
    report.audio_duration_s = audio_dur
    report.video_duration_s = video_dur

    # mp4 includes stop-scroll opener + brand-stamp tail, so it's
    # legitimately ~2s LONGER than the source audio. Drift flag fires
    # only when mp4 is SHORTER than audio (truncated encode) or wildly
    # longer than audio + 4s (runaway concat / freeze padding).
    if audio_dur > 0 and video_dur > 0:
        if video_dur + DURATION_TOLERANCE_S < audio_dur:
            report.anomalies.append(Anomaly(
                kind="duration_drift", severity="critical",
                detail=(f"mp4 duration {video_dur:.2f}s shorter than "
                        f"audio {audio_dur:.2f}s — truncated encode"),
                recoverable=True,
                metadata={"video_dur": video_dur, "audio_dur": audio_dur},
            ))
        elif video_dur > audio_dur + 4.0:
            report.anomalies.append(Anomaly(
                kind="duration_drift", severity="warning",
                detail=(f"mp4 duration {video_dur:.2f}s much longer than "
                        f"audio {audio_dur:.2f}s + 4s pad"),
                recoverable=False,
                metadata={"video_dur": video_dur, "audio_dur": audio_dur},
            ))

    # 2. Karaoke coverage.
    if expect_full_coverage and audio_dur > 0:
        coverage = _karaoke_coverage(ap, audio_dur)
        report.karaoke_coverage = coverage
        if coverage < MIN_KARAOKE_COVERAGE:
            report.anomalies.append(Anomaly(
                kind="karaoke_coverage", severity="critical",
                detail=(f"karaoke covers only {coverage*100:.0f}% of audio "
                        f"(threshold {MIN_KARAOKE_COVERAGE*100:.0f}%) — "
                        f"likely truncated TTS alignment"),
                recoverable=True,
                metadata={"coverage": coverage,
                          "threshold": MIN_KARAOKE_COVERAGE},
            ))

    # 3. Frame progression / freeze.
    if video_dur > 1.0:
        dup_ratio = _duplicate_frame_ratio(vp, video_dur)
        if dup_ratio is not None and dup_ratio > MAX_DUPLICATE_FRAME_RATIO:
            report.anomalies.append(Anomaly(
                kind="frame_freeze", severity="critical",
                detail=(f"{dup_ratio*100:.0f}% of sampled frames are "
                        f"near-duplicates (threshold "
                        f"{MAX_DUPLICATE_FRAME_RATIO*100:.0f}%) — "
                        f"composition likely froze mid-encode"),
                recoverable=True,
                metadata={"duplicate_ratio": dup_ratio,
                          "threshold": MAX_DUPLICATE_FRAME_RATIO},
            ))

    # 4. VLM semantic review (optional, cost-gated). Triggered only
    # when:
    #   * narrator script is supplied (no script → no signal),
    #   * we already have at least one usable mp4/audio pair (avoid
    #     burning tokens on a video we'd recompose anyway),
    #   * ``VLM_JUDGE_ENABLED`` is true in settings.
    # The VLM result is *non-blocking by default*: a low score
    # surfaces as a warning anomaly, not a critical one. Operators
    # who want hard-block behaviour set ``VLM_JUDGE_BLOCK_THRESHOLD``
    # in settings; we only escalate to "critical" when score falls
    # below that threshold.
    if script:
        critical_so_far = [a for a in report.anomalies
                            if a.severity == "critical"]
        if not critical_so_far:
            try:
                from core import vlm_judge
                vlm_report = vlm_judge.judge(video_path=vp, script=script)
                if vlm_report.enabled and vlm_report.error is None:
                    report.vlm_score = vlm_report.score
                    report.vlm_issues = list(vlm_report.issues)
                    report.vlm_cost_usd = vlm_report.cost_usd
                    # Self-calibrating per-bucket threshold. Falls back
                    # to the static ``VLM_JUDGE_BLOCK_THRESHOLD`` until
                    # the bucket has accumulated enough samples — see
                    # ``core.vlm_calibrator`` for the math.
                    try:
                        from core import vlm_calibrator
                        vlm_calibrator.record_score(
                            score=vlm_report.score, bucket=bucket)
                        block_threshold = vlm_calibrator.threshold_for(bucket)
                    except Exception:
                        try:
                            from config import settings as _s
                            block_threshold = float(getattr(
                                _s, "VLM_JUDGE_BLOCK_THRESHOLD", 0.0))
                        except Exception:
                            block_threshold = 0.0
                    if vlm_report.score < block_threshold:
                        report.anomalies.append(Anomaly(
                            kind="vlm_mismatch", severity="critical",
                            detail=(f"VLM score {vlm_report.score:.2f} "
                                    f"below block threshold "
                                    f"{block_threshold:.2f}: "
                                    + "; ".join(vlm_report.issues[:3])),
                            recoverable=False,
                            metadata={"score": vlm_report.score,
                                      "issues": vlm_report.issues},
                        ))
                    elif vlm_report.score < 0.5:
                        report.anomalies.append(Anomaly(
                            kind="vlm_mismatch", severity="warning",
                            detail=(f"VLM score {vlm_report.score:.2f} "
                                    "indicates weak script-visual match: "
                                    + "; ".join(vlm_report.issues[:3])),
                            recoverable=False,
                            metadata={"score": vlm_report.score,
                                      "issues": vlm_report.issues},
                        ))
            except Exception as e:
                logger.debug(f"postcompose_qa: vlm_judge skipped ({e})")

    # ── Decision ──
    critical = [a for a in report.anomalies if a.severity == "critical"]
    if not critical:
        report.ok = True
        report.action = "pass"
    else:
        report.ok = False
        # If every critical anomaly is recoverable, schedule a recompose.
        if all(a.recoverable for a in critical):
            report.action = "recompose"
        else:
            report.action = "quarantine"

    return report


# ─── Recovery helpers ────────────────────────────────────────────────────────

def prepare_recompose(*, video_id: int, audio_path: str | Path,
                       video_path: str | Path,
                       anomalies: list[Anomaly]) -> dict:
    """Delete the artifacts that block a clean recompose.

    Always removes the stale MP4.  Removes the words sidecar **only**
    when at least one anomaly blames the sidecar (karaoke_coverage).
    Returning the actions taken so the caller can log them.
    """
    actions = {"removed": [], "kept": []}
    vp = Path(video_path)
    ap = Path(audio_path)

    if vp.exists():
        try:
            vp.unlink()
            actions["removed"].append(str(vp))
            logger.info(f"postcompose_qa: removed stale mp4 {vp.name}")
        except Exception as e:
            logger.warning(f"postcompose_qa: could not remove {vp}: {e}")

    sidecar_blamed = any(a.kind == "karaoke_coverage" for a in anomalies)
    sidecar = ap.with_suffix(".words.json")
    if sidecar_blamed and sidecar.exists():
        try:
            sidecar.unlink()
            actions["removed"].append(str(sidecar))
            logger.info(
                f"postcompose_qa: removed broken sidecar {sidecar.name} — "
                f"transcriber will fall back to Whisper on next compose"
            )
        except Exception as e:
            logger.warning(f"postcompose_qa: could not remove sidecar: {e}")
    elif sidecar.exists():
        actions["kept"].append(str(sidecar))

    return actions


# ─── Persistence (offline review) ────────────────────────────────────────────

_REPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "postcompose_qa"


def record(video_id: int, report: QAReport) -> None:
    """Append a QA verdict to ``data/postcompose_qa/<video_id>.json``.

    Best-effort — never raises; the QA decision must not depend on
    persistence success.
    """
    try:
        _REPORT_DIR.mkdir(parents=True, exist_ok=True)
        p = _REPORT_DIR / f"{video_id}.json"
        history = []
        if p.exists():
            try:
                history = json.loads(p.read_text(encoding="utf-8")) or []
                if not isinstance(history, list):
                    history = []
            except Exception:
                history = []
        history.append({"ts": int(time.time()), **report.as_dict()})
        # Cap to last 10 entries so a stuck recompose loop doesn't
        # bloat the file forever.
        history = history[-10:]
        p.write_text(json.dumps(history, ensure_ascii=False, indent=2),
                     encoding="utf-8")
    except Exception as e:
        logger.debug(f"postcompose_qa: record failed ({e})")
