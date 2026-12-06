"""
Channel persona layer.

Injects a *persistent character* into every generated script: opener
phrases, recurring opinions, personality traits, banned-phrase guardrails.
Without this, AI-generated Shorts read like a faceless feed; with it, the
viewer recognises a recurring narrator across videos and the channel
develops a parasocial bond — the single strongest retention multiplier
(MrBeast, Veritasium, Tom Scott all win on personality, not topic).

The persona lives in `data/persona.yaml`. We ship a sane default template
on first import so the user can edit it instead of starting from blank.

YAML shape:
  enabled: true
  name: "Армен"                      # narrator first name (optional)
  voice_traits:
    - "честный, иногда самокритичный"
    - "иронично-разговорный"
    - "коротко и без воды"
  opener_phrases:                    # one is randomly chosen if hook lacks one
    - "Слушайте,"
    - "Короче,"
    - "Окей, факт:"
  closer_phrases:                    # at most one per video, optional
    - "это уж точно знают не все"
    - "если поняли — вы из 5%"
  signature_opinions:                # opinions to reuse when relevant
    - "Cursor сильнее Copilot для рефакторинга"
    - "промпт-инжиниринг переоценен"
    - "локальные LLM ещё не догнали API"
  banned_phrases:                    # never write these
    - "В этом видео"
    - "Сегодня мы поговорим о"
    - "Поехали!"
    - "Привет, друзья"
    - "Не забудь поставить лайк"
"""
from __future__ import annotations

from pathlib import Path

import yaml

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
PERSONA_PATH = _ROOT / "data" / "persona.yaml"


_DEFAULT_PERSONA = {
    "enabled": True,
    "name": "",
    "voice_traits": [
        "разговорный, без академизма",
        "честный — может признать что сам не уверен",
        "коротко и плотно, без воды",
    ],
    "opener_phrases": [
        "Слушайте,",
        "Короче,",
        "Окей, факт:",
        "Сейчас взорву мозг:",
    ],
    "closer_phrases": [
        "и это знают не все",
        "если поняли — вы из 5%",
    ],
    "signature_opinions": [],
    "banned_phrases": [
        "В этом видео",
        "Сегодня мы поговорим о",
        "Поехали!",
        "Привет, друзья",
        "Не забудь поставить лайк",
        "Дорогие друзья",
        "Уважаемые зрители",
    ],
}


def _ensure_default_exists() -> None:
    """Write the default template once so users can edit instead of starting blank."""
    if PERSONA_PATH.exists():
        return
    try:
        PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(PERSONA_PATH, "w", encoding="utf-8") as f:
            yaml.safe_dump(_DEFAULT_PERSONA, f, allow_unicode=True, sort_keys=False)
        logger.info(f"persona: wrote default template to {PERSONA_PATH}")
    except Exception as e:
        logger.debug(f"persona: cannot write default ({e})")


def load_persona() -> dict:
    """Read the persona YAML, falling back to the in-memory default."""
    _ensure_default_exists()
    if not PERSONA_PATH.exists():
        return dict(_DEFAULT_PERSONA)
    try:
        with open(PERSONA_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
    except Exception as e:
        logger.warning(f"persona: load failed, using default ({e})")
        return dict(_DEFAULT_PERSONA)
    # Fill in any missing keys from default — keeps the user's overrides
    # but doesn't crash if they trimmed the file.
    out = dict(_DEFAULT_PERSONA)
    out.update({k: v for k, v in d.items() if v is not None})
    return out


def prompt_fragment() -> str:
    """Render a system-prompt addendum that pins the persona for this script.

    Returns "" when the persona is disabled (either via settings or the
    YAML's own `enabled: false`). Designed to slot into generator.py
    next to the language / hook / dangerzones fragments.
    """
    if not getattr(settings, "PERSONA_ENABLED", True):
        return ""
    p = load_persona()
    if not p.get("enabled", True):
        return ""

    parts: list[str] = ["\n\n# CHANNEL PERSONA"]
    name = (p.get("name") or "").strip()
    if name:
        parts.append(f"Ведущий канала — {name}. Пиши от его лица.")

    traits = [t.strip() for t in (p.get("voice_traits") or []) if t and str(t).strip()]
    if traits:
        parts.append("Голос/манера: " + "; ".join(traits) + ".")

    openers = [o.strip() for o in (p.get("opener_phrases") or []) if o and str(o).strip()]
    if openers:
        sample = ", ".join(f"«{o}»" for o in openers[:5])
        parts.append(
            "Начни сценарий ОДНОЙ из фраз-зацепок (или близкой по духу): "
            + sample + "."
        )

    closers = [c.strip() for c in (p.get("closer_phrases") or []) if c and str(c).strip()]
    if closers:
        sample = ", ".join(f"«{c}»" for c in closers[:5])
        parts.append("Ближе к концу можно добавить характерное: " + sample + ".")

    opinions = [o.strip() for o in (p.get("signature_opinions") or []) if o and str(o).strip()]
    if opinions:
        sample = "; ".join(opinions[:5])
        parts.append(
            "Если тема пересекается со следующими УБЕЖДЕНИЯМИ ведущего, "
            "встрой их естественно: " + sample + "."
        )

    banned = [b.strip() for b in (p.get("banned_phrases") or []) if b and str(b).strip()]
    if banned:
        sample = ", ".join(f"«{b}»" for b in banned[:10])
        parts.append("ЗАПРЕЩЕНО использовать клише: " + sample + ".")

    parts.append(
        "Этот персонаж должен звучать ОДИНАКОВО в каждом видео — "
        "узнаваемость голоса важнее новизны формулировок."
    )
    return "\n".join(parts)


def validate_script(script: str) -> list[str]:
    """Return a list of soft warnings — banned phrases detected, etc.

    Pipeline can log these but should NOT fail on them; the LLM occasionally
    slips, and a single banned-phrase hit is better than a re-render.
    """
    if not script:
        return []
    p = load_persona()
    if not p.get("enabled", True):
        return []
    warnings: list[str] = []
    s = script.lower()
    for phrase in (p.get("banned_phrases") or []):
        if phrase and phrase.strip().lower() in s:
            warnings.append(f"banned phrase detected: '{phrase}'")
    return warnings
