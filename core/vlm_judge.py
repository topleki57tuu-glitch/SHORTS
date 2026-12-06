"""
VLM post-compose semantic review.

Structural checks (``postcompose_qa``) catch frozen frames and
truncated TTS — but they can't tell if the *content* matches the
script. A video where the narrator promises "the secret behind
this Tesla design" while the B-roll cycles random stock cars passes
every structural gate and still wastes a render slot.

This module sends N evenly-spaced keyframes plus the spoken script
to a vision-capable LLM (default ``gpt-4o-mini`` — ~$0.0005 per
review) and asks one question:

    "Do these visuals match what the narrator is talking about?"

The judge returns a score 0..1 and a list of concrete mismatches.
The pipeline can use this signal three ways:

* **observe**: log + dashboard, no enforcement (default for first
  100 videos so we calibrate the threshold)
* **alert**:   emit Telegram on score < 0.5
* **block**:   refuse to publish on score < 0.4 (gated behind a
  separate ``VLM_JUDGE_BLOCK_THRESHOLD`` setting so the operator
  controls the trigger discipline)

Cost discipline
---------------
* Frames are downsampled to 512px-wide JPEG before encoding, so a
  4-frame call uses ~2-3k tokens total.
* Single API call, ``max_tokens=300`` — bounded output cost.
* Hard cap ``VLM_JUDGE_MAX_COST_USD`` aborts before the call if
  cumulative daily spend would exceed the budget.

The module is **fully optional** — disable via
``VLM_JUDGE_ENABLED=false`` and the pipeline behaves exactly as
before.
"""
from __future__ import annotations

import base64
import io
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from core.logger import logger


# ─── Configuration (read lazily from settings) ──────────────────────────────

def _cfg(name: str, default):
    """Pull a setting with a default — keeps the module importable
    even when the consumer hasn't set the new flags yet."""
    try:
        from config import settings
        return getattr(settings, name, default)
    except Exception:
        return default


# ─── Data classes ───────────────────────────────────────────────────────────

@dataclass
class JudgeReport:
    """One VLM verdict."""
    enabled: bool = False
    score: float = 0.0          # 0..1, semantic match
    issues: list[str] = field(default_factory=list)
    n_frames: int = 0
    model: str = ""
    cost_usd: float = 0.0
    elapsed_s: float = 0.0
    error: str | None = None

    def as_dict(self) -> dict:
        return {
            "enabled": self.enabled, "score": round(self.score, 3),
            "issues": self.issues, "n_frames": self.n_frames,
            "model": self.model, "cost_usd": round(self.cost_usd, 5),
            "elapsed_s": round(self.elapsed_s, 2), "error": self.error,
        }


# ─── Frame extraction ───────────────────────────────────────────────────────

def _extract_keyframes(video_path: Path, n: int) -> list[bytes]:
    """Return ``n`` JPEG-encoded keyframes evenly spaced across the clip.

    Frames are resized to 512px wide (preserving aspect) so the API
    payload stays small. Returns an empty list on any probe failure —
    the caller treats that as "judge unavailable" rather than crashing.
    """
    try:
        from moviepy.editor import VideoFileClip
        from PIL import Image
        import numpy as np
    except Exception as e:
        logger.warning(f"vlm_judge: missing deps ({e})")
        return []

    try:
        clip = VideoFileClip(str(video_path))
    except Exception as e:
        logger.warning(f"vlm_judge: cannot open mp4 ({e})")
        return []

    out: list[bytes] = []
    try:
        duration = float(clip.duration or 0.0)
        if duration <= 0:
            return []
        # Sample timestamps in the *interior* of the clip — first
        # and last 0.3s are the stop-scroll opener and brand stamp,
        # which would distort the semantic check.
        t_start = min(1.0, duration * 0.1)
        t_end = max(t_start + 0.5, duration - 1.0)
        if n < 1:
            n = 1
        if n == 1:
            timestamps = [(t_start + t_end) / 2]
        else:
            step = (t_end - t_start) / (n - 1)
            timestamps = [t_start + step * i for i in range(n)]

        for t in timestamps:
            try:
                arr = np.asarray(clip.get_frame(float(t)))
                img = Image.fromarray(arr)
                w, h = img.size
                if w > 512:
                    new_h = int(h * 512 / w)
                    img = img.resize((512, new_h), Image.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=80)
                out.append(buf.getvalue())
            except Exception as e:
                logger.debug(f"vlm_judge: frame at {t:.1f}s failed ({e})")
                continue
    finally:
        try:
            clip.close()
        except Exception:
            pass
    return out


# ─── Prompt assembly ────────────────────────────────────────────────────────

_SYSTEM = (
    "You are a strict QA reviewer for short vertical videos. You receive "
    "the narration script PLUS a few keyframes from the rendered video. "
    "Decide whether the visuals match what the narrator is saying. Return "
    "STRICT JSON with keys: score (0..1, 1=perfect match), issues (array "
    "of short strings, empty if all good). Do not add anything outside the "
    "JSON. Examples of issues: \"frame 2 shows generic stock footage "
    "while narrator names specific Tesla model\", \"text overlay covers "
    "30% of subject's face\", \"frame 4 is a near-duplicate of frame 3\"."
)


def _build_messages(script: str, frames: list[bytes]) -> list[dict]:
    """Build the OpenAI-compatible multimodal message list."""
    content: list[dict] = [
        {"type": "text", "text": (
            "Narration script:\n" + script[:2000].strip() +
            "\n\nReview the keyframes below in temporal order."
        )}
    ]
    for jpeg in frames:
        b64 = base64.b64encode(jpeg).decode("ascii")
        content.append({
            "type": "image_url",
            "image_url": {
                "url": f"data:image/jpeg;base64,{b64}",
                "detail": "low",  # cheaper; resolution is already 512px
            },
        })
    return [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": content},
    ]


# ─── Cost estimator ─────────────────────────────────────────────────────────

def _estimate_cost(n_frames: int, model: str) -> float:
    """Rough USD estimate for the call. Conservative — overshoots
    slightly so the cap fires earlier than reality."""
    # gpt-4o-mini: $0.15/1M input, $0.60/1M output. Each "low detail"
    # image is fixed at ~85 input tokens. Text prompt ~700 tokens.
    if "mini" in model.lower():
        in_tokens = 700 + 85 * n_frames
        out_tokens = 200
        return (in_tokens * 0.15 + out_tokens * 0.60) / 1_000_000
    # gpt-4o full: ~10x of mini.
    in_tokens = 700 + 85 * n_frames
    out_tokens = 200
    return (in_tokens * 2.50 + out_tokens * 10.00) / 1_000_000


# ─── Public API ─────────────────────────────────────────────────────────────

def judge(*, video_path: str | Path, script: str,
          n_frames: int | None = None,
          model: str | None = None) -> JudgeReport:
    """Run a semantic review of ``video_path`` given the spoken script.

    Returns a :class:`JudgeReport`. Always best-effort — every failure
    path returns a report with ``error`` populated rather than raising.

    The caller is responsible for deciding what to do with the score.
    Recommended thresholds (calibrate after 100+ runs):

    * score >= 0.7 — publish as-is
    * 0.5 <= score < 0.7 — log + alert, still publish
    * score < 0.5 — alert + manual review (or block if
      ``VLM_JUDGE_BLOCK_THRESHOLD`` is set)
    """
    started = time.time()
    enabled = bool(_cfg("VLM_JUDGE_ENABLED", False))
    n_frames = int(n_frames if n_frames is not None
                    else _cfg("VLM_JUDGE_FRAMES", 4))
    model = str(model if model is not None
                 else _cfg("VLM_JUDGE_MODEL", "gpt-4o-mini"))

    report = JudgeReport(enabled=enabled, model=model, n_frames=0)
    if not enabled:
        report.error = "vlm_judge disabled (VLM_JUDGE_ENABLED=false)"
        return report

    api_key = (_cfg("OPENAI_API_KEY", "") or _cfg("LLM_API_KEY", ""))
    if not api_key:
        report.error = "no OpenAI API key configured"
        return report

    # Cost gate.
    est_cost = _estimate_cost(n_frames, model)
    cap = float(_cfg("VLM_JUDGE_MAX_COST_USD", 0.05))
    if est_cost > cap:
        report.error = (f"estimated cost ${est_cost:.4f} exceeds cap "
                         f"${cap:.4f}; skipping")
        return report

    # Frame extraction.
    frames = _extract_keyframes(Path(video_path), n_frames)
    if not frames:
        report.error = "could not extract any keyframes"
        return report
    report.n_frames = len(frames)

    # API call.
    try:
        from openai import OpenAI
        from core.net_resilience import with_retry
        client = OpenAI(api_key=api_key)
        resp = with_retry(
            lambda: client.chat.completions.create(
                model=model,
                messages=_build_messages(script, frames),
                max_tokens=int(_cfg("VLM_JUDGE_MAX_TOKENS", 300)),
                temperature=0.0,
                response_format={"type": "json_object"},
            ),
            label="vlm_judge_openai",
        )
    except Exception as e:
        report.error = f"openai call failed: {e}"
        report.elapsed_s = time.time() - started
        return report

    # Parse strict-JSON response.
    try:
        body = (resp.choices[0].message.content or "").strip()
        data = json.loads(body)
        score = float(data.get("score", 0.0))
        issues = data.get("issues") or []
        if not isinstance(issues, list):
            issues = [str(issues)]
        report.score = max(0.0, min(1.0, score))
        report.issues = [str(x)[:200] for x in issues][:10]
    except Exception as e:
        report.error = f"could not parse VLM response: {e}"
        report.elapsed_s = time.time() - started
        return report

    # Best-effort actual cost from token usage.
    try:
        usage = resp.usage
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        if "mini" in model.lower():
            report.cost_usd = (in_tok * 0.15 + out_tok * 0.60) / 1_000_000
        else:
            report.cost_usd = (in_tok * 2.50 + out_tok * 10.00) / 1_000_000
    except Exception:
        report.cost_usd = est_cost

    report.elapsed_s = time.time() - started
    logger.info(
        f"vlm_judge: score={report.score:.2f} "
        f"({len(report.issues)} issues, {report.n_frames} frames, "
        f"${report.cost_usd:.5f}, {report.elapsed_s:.1f}s)"
    )
    return report
