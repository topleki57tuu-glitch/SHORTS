"""
Scenario Generator for AI Shorts Factory
Generates video scripts using LLM
"""

from typing import Any
from core.llm_service import llm_service
from core.prompt_loader import prompt_loader
from core.logger import logger
from config import settings


# Measured TTS pace for the active providers, in words-per-minute of
# the finished audio (after AUDIO_SPEED adjustment). We use these to
# translate the configured VIDEO_TARGET_DURATION_S into a word budget
# the LLM is told to respect. Empirically derived from the last batch
# of generated clips — Gemini Kore/Aoede in RU at speed=1.05× clocks
# in around 120 wpm, English voices are a touch faster.
_TTS_WPM = {"ru": 120, "en": 145}


def _length_window(lang: str) -> tuple[int, int, int, int]:
    """Return (min_s, max_s, min_words, max_words) for the active lang.

    Driven by ``VIDEO_TARGET_DURATION_S`` (default 30s) — the window is
    ``[target − 5, target + 3]`` seconds so the LLM has room to round
    out a sentence without ballooning past the Shorts retention sweet
    spot. Word budget is computed from the measured TTS pace, with a
    ±10% safety band on each side.
    """
    target = float(getattr(settings, "VIDEO_TARGET_DURATION_S", 30.0))
    min_s = max(15, int(round(target - 5)))
    max_s = max(min_s + 5, int(round(target + 3)))
    wpm = _TTS_WPM.get((lang or "en").lower(), 130)
    min_words = max(30, int(round(min_s * wpm / 60 * 0.90)))
    max_words = int(round(max_s * wpm / 60 * 1.10))
    return min_s, max_s, min_words, max_words


def _lang_instruction(lang: str) -> str:
    """Build the language instruction with a tight length window.

    The previous static "30-60 seconds of speech" rubric let the LLM
    drift to the long end every time → output landed at ~84 words
    (≈41s on RU Gemini), well past the 30s Shorts target. We now feed
    the model an explicit second-AND-word window derived from
    ``VIDEO_TARGET_DURATION_S``.
    """
    min_s, max_s, min_w, max_w = _length_window(lang)
    if lang == "ru":
        return (
            "Пиши ТОЛЬКО на русском языке. Никаких английских слов кроме "
            "общепринятых терминов. Не используй markdown, скобки сцен "
            "типа [Hook], звёздочки. Только готовый текст для озвучки "
            f"одним абзацем. Длина: {min_s}-{max_s} секунд речи, что "
            f"примерно {min_w}-{max_w} слов. Будь конкретным и убери "
            "воду — короткие плотные предложения, без перечисления "
            "очевидного."
        )
    return (
        "Write ONLY in English. No markdown, no [stage directions], no "
        f"asterisks. Plain narration text only, {min_s}-{max_s} seconds "
        f"of speech (~{min_w}-{max_w} words). Be specific and tight — "
        "short dense sentences, no filler, no restating the obvious."
    )


class _LangInstructionsProxy:
    """Backwards-compatible accessor: ``LANG_INSTRUCTIONS['ru']`` now
    returns the freshly-built instruction string that respects the
    current ``VIDEO_TARGET_DURATION_S`` setting. Kept as a proxy (not a
    pre-computed dict) so test cases that monkeypatch the target
    duration at runtime see the new window immediately.
    """

    def __getitem__(self, key: str) -> str:
        return _lang_instruction(key)

    def get(self, key: str, default: str = "") -> str:
        try:
            return self[key]
        except KeyError:
            return default


LANG_INSTRUCTIONS = _LangInstructionsProxy()


def clamp_script_length(script: str, lang: str | None = None) -> str:
    """Trim ``script`` to the upper bound of the per-language word budget.

    The LLM mostly respects the window we inject via ``LANG_INSTRUCTIONS``
    but every batch contains a stubborn outlier that overshoots by 30-60%.
    Letting those ship turns a 30s Short into a 45s one and craters
    retention. We post-process: if the script's word count is **above
    115% of ``max_words``**, drop trailing sentences until it fits the
    upper bound exactly. Punctuation-aware so the cut never lands
    mid-clause.

    No-op when the script is already within budget. Always preserves at
    least the first sentence, even if it alone is over budget — the
    upstream LLM grading layer would have caught a 1-sentence runaway.
    """
    import re as _re
    if not script or not script.strip():
        return script
    _lang = (lang or getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
    _, _, _, max_words = _length_window(_lang)
    words = script.split()
    if len(words) <= int(max_words * 1.15):
        return script
    # Split on terminal punctuation but keep delimiters with each
    # sentence so we can rejoin without losing them.
    sentences = _re.split(r"(?<=[.!?…])\s+", script.strip())
    if len(sentences) <= 1:
        # Single sentence already over budget — leave it alone, the
        # script_judge / hook_judge pass will have a chance to flag it.
        logger.warning(
            f"clamp_script_length: single-sentence script {len(words)} words "
            f"exceeds budget {max_words}; keeping as-is"
        )
        return script
    kept: list[str] = []
    running = 0
    for sent in sentences:
        sw = len(sent.split())
        # Always keep at least one sentence even if it overshoots.
        if not kept:
            kept.append(sent)
            running += sw
            continue
        if running + sw > max_words:
            break
        kept.append(sent)
        running += sw
    out = " ".join(kept).strip()
    if out != script.strip():
        logger.info(
            f"clamp_script_length: trimmed {len(words)}→{running} words "
            f"(budget {max_words}, lang={_lang})"
        )
    return out


class ScenarioGenerator:
    """Generate video scenarios using LLM"""
    
    def __init__(self):
        self.llm = llm_service
    
    async def generate_scenario(
        self,
        topic: str,
        format_type: str = "educational",
        hook_style: str = "curiosity",
        content_type: str = "fact",
        cta_type: str = "follow"
    ) -> str:
        """
        Generate a video scenario
        
        Args:
            topic: Video topic
            format_type: educational, entertainment, tutorial
            hook_style: question, shocking, relatable, etc.
            content_type: fact, list, comparison, etc.
            cta_type: follow, save, share, etc.
            
        Returns:
            Generated script
        """
        logger.info(f"Generating {format_type} scenario for: {topic}")
        
        # Get template. Topic configs are LLM-generated and sometimes put a
        # content_type value (e.g. "comparison") into format_type, which has
        # no template. Degrade to the default format instead of hard-failing
        # the whole generation — a sane script still gets produced.
        template = prompt_loader.get_scenario_template(format_type)
        if not template:
            logger.warning(
                f"Unknown format type '{format_type}'; "
                f"falling back to 'educational'"
            )
            format_type = "educational"
            template = prompt_loader.get_scenario_template(format_type)
            if not template:
                logger.error(f"No template found for format: {format_type}")
                raise ValueError(f"Unknown format type: {format_type}")
        
        # Format template with parameters
        prompt = prompt_loader.format_template(
            template,
            topic=topic,
            hook_style=hook_style,
            content_type=content_type,
            cta_type=cta_type
        )
        
        # Get system prompt + inject language instruction + hook formula
        base_sys = prompt_loader.get_system_prompt('generator') or ""
        lang_inst = LANG_INSTRUCTIONS.get(settings.CONTENT_LANGUAGE, LANG_INSTRUCTIONS["en"])
        # Niche tone addendum (if a niche is active).
        niche_addendum = ""
        try:
            import yaml as _yaml
            from pathlib import Path as _P
            _ap = _P(__file__).resolve().parent.parent / "data" / "active_niche.yaml"
            if _ap.exists():
                _nd = _yaml.safe_load(open(_ap, encoding="utf-8")) or {}
                niche_addendum = (_nd.get("tone_addendum") or "").strip()
        except Exception:
            pass
        if niche_addendum:
            lang_inst = f"{lang_inst}\n\n{niche_addendum}"
        formula = None
        try:
            from core.hook_formulas import pick_formula, prompt_injection
            formula = pick_formula()
            hook_inst = prompt_injection(formula)
            logger.info(f"Hook formula: {formula['id']} ({formula['name']})")
        except Exception as e:
            logger.warning(f"hook formula pick failed ({e})")
            hook_inst = ""
        # Stash for caller (pipeline) to record video_id <-> formula mapping.
        self.last_formula_id = formula["id"] if formula else None

        # Dialog mode: occasionally produce a two-speaker script for variety.
        # Output gets [A]: / [B]: tags that tts_service routes to two voices.
        dialog_inst = ""
        try:
            import random as _r
            if (
                getattr(settings, "DIALOG_TTS_ENABLED", True)
                and _r.random() < float(getattr(settings, "DIALOG_PROBABILITY", 0.0))
            ):
                dialog_inst = (
                    "\n\n# DIALOG MODE\n"
                    "Сделай сценарий как короткий диалог двух собеседников: "
                    "[A] задаёт вопрос/выдвигает тезис, [B] отвечает / дополняет / опровергает. "
                    "Каждую реплику начинай с тега ровно в формате `[A]:` или `[B]:` "
                    "в начале строки, чередуй их 4-8 раз. "
                    "Хук в первой реплике [A]. Концовка с CTA — у [B]. "
                    "Реплики короткие, разговорные."
                )
                logger.info("Dialog mode enabled for this script")
        except Exception as e:
            logger.warning(f"dialog mode toggle failed: {e}")

        # Multi-source factual grounding — fetch real snippets from web +
        # distill into 5-7 fact bullets. Drops hallucination + makes scripts
        # concrete (numbers/years/names). Cached 24h per topic.
        research_inst = ""
        try:
            from core.research import prompt_fragment as _research_frag
            research_inst = await _research_frag(topic)
            if research_inst:
                logger.info("Research grounding facts attached")
        except Exception as e:
            logger.debug(f"research grounding skipped ({e})")

        # Story-arc mode — probabilistically swap the default fact-list
        # template for a narrative arc (setup → tension → reveal → payoff).
        # Demonstrably stronger retention; we keep variety via probability.
        story_inst = ""
        try:
            from core.story_arc import maybe_prompt_fragment as _story_frag
            story_inst = _story_frag()
            if story_inst:
                logger.info("Story-arc mode enabled for this script")
        except Exception as e:
            logger.debug(f"story-arc injection skipped ({e})")

        # Channel persona — recurring narrator voice/traits/banned phrases.
        # Drives parasocial recognition across videos. Silent if disabled.
        persona_inst = ""
        try:
            from core.persona import prompt_fragment as _persona_frag
            persona_inst = _persona_frag()
        except Exception as e:
            logger.debug(f"persona injection skipped ({e})")

        # Retention danger-zones — learned from per-second YT Analytics.
        # Tells the LLM where viewers historically bail on THIS channel so it
        # plants a cliffhanger / sharp turn at those seconds. Silent no-op
        # for cold-start channels or when analytics scope is missing.
        dangerzones_inst = ""
        try:
            from core.retention_curve import dangerzones_prompt_fragment
            dangerzones_inst = dangerzones_prompt_fragment()
        except Exception as e:
            logger.debug(f"retention_curve injection skipped ({e})")

        # Dynamic CTA: pick a CTA phrase via bandit and force the script to
        # end with it exactly. Falls back to the static cta_type prompt path
        # when disabled. Stashed on self for the pipeline to record.
        cta_inst = ""
        self.last_cta_id = None
        try:
            if getattr(settings, "CTA_OPTIMIZER_ENABLED", True):
                from core.cta_optimizer import pick_cta, prompt_injection as _cta_frag
                cta = pick_cta(epsilon=float(getattr(settings, "CTA_EPSILON", 0.15)))
                cta_inst = _cta_frag(cta)
                self.last_cta_id = cta.get("id")
                logger.info(f"CTA picked: {self.last_cta_id} ({cta.get('goal')})")
        except Exception as e:
            logger.debug(f"cta_optimizer skipped ({e})")

        # CB — viral hook template enforcer. Picks a proven Shorts template
        # (POV / Wait for it / Nobody talks about…) and bakes its instruction
        # into the LLM system prompt. Records the choice for retention bandit.
        viral_inst = ""
        self.last_viral_template_id = None
        try:
            if getattr(settings, "VIRAL_TEMPLATES_ENABLED", True):
                from core.viral_templates import (
                    pick_template as _vt_pick,
                    prompt_fragment as _vt_frag,
                )
                _lang = getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru"
                tmpl = _vt_pick(
                    epsilon=float(getattr(settings, "VIRAL_TEMPLATES_EPSILON", 0.30)),
                    lang=_lang,
                )
                if tmpl:
                    viral_inst = _vt_frag(tmpl)
                    self.last_viral_template_id = tmpl.get("id")
                    logger.info(
                        f"Viral template: {tmpl.get('id')} ({tmpl.get('name')})"
                    )
        except Exception as e:
            logger.debug(f"viral_templates inject skipped ({e})")

        # DD — cliffhanger structure: force N mini-zacepkas across the script.
        cliff_inst = ""
        try:
            if getattr(settings, "CLIFFHANGER_ENABLED", True):
                from core.cliffhanger import prompt_fragment as _cliff_frag
                _tgt_dur = float(getattr(settings, "VIDEO_TARGET_DURATION_S", 30.0))
                _sp = float(getattr(settings, "CLIFFHANGER_SPACING_S", 7.0))
                cliff_inst = _cliff_frag(target_duration_s=_tgt_dur, spacing_s=_sp)
        except Exception as e:
            logger.debug(f"cliffhanger inject skipped ({e})")

        # DG — mid-hook reset phrase at ~T+8s for ≥22s scripts.
        mid_inst = ""
        try:
            if getattr(settings, "MID_HOOK_ENABLED", True):
                from core.mid_hook import prompt_fragment as _mid_frag
                _tgt_dur = float(getattr(settings, "VIDEO_TARGET_DURATION_S", 30.0))
                mid_inst = _mid_frag(target_duration_s=_tgt_dur)
        except Exception as e:
            logger.debug(f"mid_hook inject skipped ({e})")

        # IF — hindsight hook few-shot examples. Splices the channel's own
        # top-retention opening sentences into the system prompt so the
        # LLM mirrors structures that have empirically held our viewers.
        hindsight_inst = ""
        try:
            if getattr(settings, "HINDSIGHT_HOOKS_ENABLED", True):
                from core.hindsight_hooks import prompt_fragment as _hh_frag
                hindsight_inst = _hh_frag()
        except Exception as e:
            logger.debug(f"hindsight_hooks inject skipped ({e})")

        # HB — A/B hook-length bandit. Picks a target hook duration
        # bucket and constrains the LLM to keep the first sentence at
        # that length. Stored on self.last_hook_bucket for retention
        # crediting later.
        hook_len_inst = ""
        self.last_hook_bucket = None
        try:
            if getattr(settings, "AB_HOOK_LENGTH_ENABLED", True):
                from core.ab_hook_length import (
                    pick as _hl_pick, prompt_fragment as _hl_frag,
                )
                bucket = _hl_pick(
                    epsilon=float(getattr(settings, "HOOK_LENGTH_EPSILON", 0.25))
                )
                hook_len_inst = _hl_frag(bucket)
                self.last_hook_bucket = bucket
                logger.info(f"hook_length picked: {bucket/10:.1f}s bucket={bucket}")
        except Exception as e:
            logger.debug(f"ab_hook_length inject skipped ({e})")

        # GB — comment-bait phrase appended as the very last line. Records
        # the chosen bait id on `self.last_bait_id` for the pipeline to
        # credit replies later.
        bait_inst = ""
        self.last_bait_id = None
        try:
            if getattr(settings, "COMMENT_BAIT_ENABLED", True):
                from core.comment_bait import (
                    pick as _bait_pick, prompt_fragment as _bait_frag,
                )
                _lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
                _tgt_dur = float(getattr(settings, "VIDEO_TARGET_DURATION_S", 30.0))
                bait = _bait_pick(
                    duration_s=_tgt_dur, lang=_lang,
                    epsilon=float(getattr(settings, "COMMENT_BAIT_EPSILON", 0.25)),
                )
                if bait:
                    bait_inst = _bait_frag(bait)
                    self.last_bait_id = bait.get("id")
                    logger.info(f"comment_bait picked: {self.last_bait_id}")
        except Exception as e:
            logger.debug(f"comment_bait inject skipped ({e})")

        # ZA — Quiz inject. Probability-gated directive that asks the LLM
        # to embed a parseable ``Угадай:/Вопрос:/Quiz:`` block in the
        # script middle. Without this fragment the regex-based
        # ``quiz_card.extract_quiz`` almost never finds a match (videos
        # 117 and 119 produced 0 quizzes despite QUIZ_CARDS_ENABLED).
        quiz_inst = ""
        try:
            from core.quiz_inject import maybe_prompt_fragment as _quiz_frag
            quiz_inst = _quiz_frag()
            if quiz_inst:
                logger.info("quiz_inject: directive attached to system prompt")
        except Exception as e:
            logger.debug(f"quiz_inject skipped ({e})")

        system_prompt = (
            f"{base_sys}\n\n{lang_inst}{hook_inst}{viral_inst}{dialog_inst}"
            f"{story_inst}{persona_inst}{research_inst}{dangerzones_inst}"
            f"{cta_inst}{cliff_inst}{mid_inst}{hindsight_inst}"
            f"{hook_len_inst}{bait_inst}{quiz_inst}"
        )

        # Generate with LLM
        script = await self.llm.generate(prompt, system_prompt)

        # Persona post-check — soft warnings only, never blocks.
        try:
            from core.persona import validate_script as _persona_check
            for warn in _persona_check(script):
                logger.warning(f"persona: {warn}")
        except Exception:
            pass

        # DD / DG — soft post-checks on cliffhangers + mid-hook reset.
        try:
            _tgt_dur = float(getattr(settings, "VIDEO_TARGET_DURATION_S", 30.0))
            if getattr(settings, "CLIFFHANGER_ENABLED", True):
                from core.cliffhanger import log_validation as _cl_log
                _cl_log(script, target_duration_s=_tgt_dur)
            if getattr(settings, "MID_HOOK_ENABLED", True):
                from core.mid_hook import log_validation as _mh_log
                _mh_log(script, target_duration_s=_tgt_dur)
        except Exception as e:
            logger.debug(f"DD/DG validation skipped ({e})")

        # ZA — soft post-check that the LLM actually obeyed the quiz
        # directive when one was injected. WARN if a quiz was requested
        # but the model produced an unparseable shape; that's the signal
        # to tweak ``quiz_inject`` few-shot examples or model temperature.
        if quiz_inst:
            try:
                from core.quiz_inject import log_validation as _quiz_log
                _quiz_log(script)
            except Exception as e:
                logger.debug(f"quiz_inject validation skipped ({e})")

        # BD — Reveal Delay: ensure payoff lands in last 30%; reorder if not.
        try:
            from config import settings as _s
            if getattr(_s, "REVEAL_DELAY_ENABLED", True):
                from core.reveal_delay import fix as _rd_fix
                new_s, changed, info = _rd_fix(script)
                if changed:
                    script = new_s
                    logger.info(f"reveal_delay: {info}")
        except Exception as e:
            logger.warning(f"reveal_delay skipped ({e})")

        # BB — Micro Conflicts: inject 2-3 tension connectors between flat beats.
        try:
            from config import settings as _s
            if getattr(_s, "MICRO_CONFLICTS_ENABLED", True):
                from core.micro_conflicts import inject as _mc_inject
                script, _n = _mc_inject(
                    script,
                    max_injections=int(getattr(
                        _s, "MICRO_CONFLICTS_MAX_INJECTIONS", 3
                    )),
                )
        except Exception as e:
            logger.warning(f"micro_conflicts skipped ({e})")

        # BA — Open Loop opener: prepend curiosity gap if the LLM didn't.
        try:
            from config import settings as _s
            if getattr(_s, "OPEN_LOOP_ENABLED", True):
                from core.open_loop import ensure_open_loop as _ol_ensure
                script = _ol_ensure(script)
        except Exception as e:
            logger.warning(f"open_loop skipped ({e})")

        logger.info(f"Generated script for topic: {topic}")
        return script
    
    async def generate_with_config(self, config: dict[str, Any]) -> str:
        """
        Generate scenario from configuration dict
        
        Args:
            config: Dictionary with generation parameters
            
        Returns:
            Generated script
        """
        return await self.generate_scenario(
            topic=config.get('topic', ''),
            format_type=config.get('format_type', 'educational'),
            hook_style=config.get('hook_style', 'curiosity'),
            content_type=config.get('content_type', 'fact'),
            cta_type=config.get('cta_type', 'follow')
        )
    
    async def close(self):
        """Close LLM service"""
        await self.llm.close()
