"""
Audience persona learning from comment replies (ID).

Reads the comment cache (`data/comment_replies.yaml` / commenter
mining buffers) and extracts patterns that describe HOW the audience
talks back:

  - **emoji_top**: most-used emojis in replies (drives whether persona
    should spike CTAs with 🔥 / 😂 / 💀).
  - **question_share**: % of replies that are questions (proxy for an
    audience that craves teach-style content; bumps `educational`
    format weight).
  - **agree_share / disagree_share**: detect how polarised the audience
    is — tilts toward "challenge the consensus" hook variants.
  - **avg_reply_length**: long replies → engaged audience, short replies
    → casual feed scrollers.
  - **slang_top**: top 5 informal markers ("brother", "бро", "lol",
    "лол", "💀", "fr") — useful for persona voice traits.

Output is a Markdown brief in `data/audience_persona.md` plus a YAML
snapshot the dashboard reads. Operator decides whether to merge any
suggestions into `data/persona.yaml` — we DO NOT auto-mutate persona,
because mis-learned tone drift is hard to reverse.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


SNAPSHOT_PATH = Path("data/audience_persona.yaml")
BRIEF_PATH = Path("data/audience_persona.md")
DEFAULTS = {"min_samples": 30, "max_samples": 5000}

_EMOJI_RX = re.compile(
    r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E0-\U0001F1FF]",
    re.UNICODE,
)
_QUESTION_RX = re.compile(r"[?？]\s*$", re.UNICODE)
_AGREE_TOKENS = {
    "согласен", "согласна", "точно", "да", "верно", "agree", "true", "exactly",
    "facts", "real", "yes", "yep",
}
_DISAGREE_TOKENS = {
    "нет", "не согласен", "ерунда", "бред", "disagree", "no way", "wrong",
    "false", "cap", "nope",
}
_SLANG_TOKENS = [
    "бро", "брат", "сис", "лол", "ору", "ору с", "🔥", "💀", "💯",
    "bro", "lol", "lmao", "fr", "ngl", "tbh",
]


def _load_replies(*, max_samples: int) -> list[str]:
    """Pull recent comment-reply texts from the channel's mined buffers."""
    paths = [
        Path("data/comment_replies.yaml"),
        Path("data/auto_comment_log.yaml"),
        Path("data/comment_topics.yaml"),
    ]
    out: list[str] = []
    for p in paths:
        if not p.exists():
            continue
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        # Try several common shapes.
        for key in ("replies", "comments", "items", "questions"):
            for item in (data.get(key) or []):
                if isinstance(item, dict):
                    txt = item.get("text") or item.get("body") or item.get("topic") or ""
                else:
                    txt = str(item)
                if txt:
                    out.append(str(txt))
        if isinstance(data, list):
            out.extend(str(x) for x in data if x)
        if len(out) >= max_samples:
            break
    return out[:max_samples]


def _question_share(replies: list[str]) -> float:
    if not replies:
        return 0.0
    return sum(1 for r in replies if _QUESTION_RX.search(r.strip())) / len(replies)


def _token_share(replies: list[str], tokens: set[str]) -> float:
    if not replies:
        return 0.0
    hits = 0
    for r in replies:
        low = r.lower()
        if any(t in low for t in tokens):
            hits += 1
    return hits / len(replies)


def _emoji_top(replies: list[str], k: int = 5) -> list[tuple[str, int]]:
    c: Counter = Counter()
    for r in replies:
        for m in _EMOJI_RX.findall(r):
            c[m] += 1
    return c.most_common(k)


def _slang_top(replies: list[str], k: int = 5) -> list[tuple[str, int]]:
    c: Counter = Counter()
    for r in replies:
        low = r.lower()
        for t in _SLANG_TOKENS:
            if t in low:
                c[t] += 1
    return c.most_common(k)


def analyse(replies: list[str] | None = None) -> dict:
    """Compute persona signals. Returns the snapshot dict."""
    samples = replies if replies is not None else _load_replies(
        max_samples=DEFAULTS["max_samples"]
    )
    if len(samples) < DEFAULTS["min_samples"] and replies is None:
        logger.debug(f"audience_persona: only {len(samples)} samples; skipping")
        return {"insufficient_data": True, "n": len(samples)}
    avg_len = (sum(len(r) for r in samples) / len(samples)) if samples else 0.0
    snap = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "n_samples": len(samples),
        "avg_reply_length": round(avg_len, 1),
        "question_share": round(_question_share(samples), 4),
        "agree_share": round(_token_share(samples, _AGREE_TOKENS), 4),
        "disagree_share": round(_token_share(samples, _DISAGREE_TOKENS), 4),
        "emoji_top": _emoji_top(samples),
        "slang_top": _slang_top(samples),
    }
    return snap


def _suggest(snap: dict) -> list[str]:
    """Heuristic recommendations for persona.yaml — operator-reviewed."""
    out: list[str] = []
    if snap.get("question_share", 0) > 0.30:
        out.append(
            "Audience asks lots of questions → bias `format_type` toward "
            "`educational` and bump `cta_optimizer` 'questions' weights."
        )
    if snap.get("disagree_share", 0) > 0.10:
        out.append(
            "Polarised audience → 'challenge-consensus' hooks and explicit "
            "agree/disagree CTAs perform well."
        )
    if snap.get("avg_reply_length", 0) > 80:
        out.append(
            "Long replies → audience is engaged; safe to push 30-45s "
            "long-form Shorts and Part-2 cliffhangers."
        )
    elif snap.get("avg_reply_length", 0) and snap["avg_reply_length"] < 25:
        out.append(
            "Short replies → casual scrollers; keep scripts ≤22s and use "
            "1.5-2.0s hooks (`HOOK_LENGTH_BUCKETS=[15,18]`)."
        )
    top_emoji = snap.get("emoji_top") or []
    if top_emoji:
        emojis = " ".join(e for e, _ in top_emoji[:3])
        out.append(
            f"Top emojis: {emojis} — mirror them in CTAs and pinned reply "
            "seeds for parasocial reinforcement."
        )
    return out


def render_brief(snap: dict, *, suggestions: list[str]) -> str:
    if snap.get("insufficient_data"):
        return f"# Audience Persona\n\nOnly {snap.get('n', 0)} samples — need more replies.\n"
    lines = ["# Audience Persona", ""]
    lines.append(f"_Based on {snap['n_samples']} replies, generated {snap['generated_at']}_")
    lines.append("")
    lines.append("## Signals")
    lines.append(f"- **Avg reply length**: {snap['avg_reply_length']} chars")
    lines.append(f"- **Question share**: {snap['question_share']*100:.1f}%")
    lines.append(f"- **Agree / Disagree**: {snap['agree_share']*100:.1f}% / {snap['disagree_share']*100:.1f}%")
    if snap["emoji_top"]:
        lines.append("- **Top emojis**: " + ", ".join(f"{e} ({n})" for e, n in snap["emoji_top"]))
    if snap["slang_top"]:
        lines.append("- **Top slang**: " + ", ".join(f"`{t}` ({n})" for t, n in snap["slang_top"]))
    if suggestions:
        lines.append("")
        lines.append("## Suggested persona tweaks")
        lines.extend(f"- {s}" for s in suggestions)
    return "\n".join(lines)


def run() -> dict:
    if not getattr(settings, "AUDIENCE_PERSONA_ENABLED", True):
        return {}
    snap = analyse()
    suggestions = _suggest(snap)
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(yaml.safe_dump(snap, allow_unicode=True), encoding="utf-8")
    BRIEF_PATH.write_text(render_brief(snap, suggestions=suggestions), encoding="utf-8")
    logger.info(f"audience_persona: snapshot from {snap.get('n_samples', 0)} samples")
    return snap


__all__ = ["analyse", "render_brief", "run"]
