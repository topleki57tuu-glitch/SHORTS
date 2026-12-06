"""
Emoji bursts for karaoke subtitles.

Picks a small set of words in a sentence to decorate with a relevant emoji.
Mapping is intentionally narrow — overdoing it looks spammy.

Returns: dict[word_index] -> emoji string (1 char, color emoji).
"""

import random
import re


_KEYWORD_EMOJI = [
    (r"\b(deep|глубок|нейрос|искусств|ai|ии)\w*\b", "🧠"),
    (r"\b(скорост|быстр|fast|speed)\w*\b", "⚡"),
    (r"\b(ошибк|баг|провал|fail)\w*\b", "❌"),
    (r"\b(деньг|рубл|доллар|money|тысяч|миллион)\w*\b", "💰"),
    (r"\b(врем|секунд|минут|год|years?)\w*\b", "⏱"),
    (r"\b(секрет|тайн|скрыт)\w*\b", "🤫"),
    (r"\b(огон|пожар|горяч|fire|hot)\w*\b", "🔥"),
    (r"\b(внимани|стой|остановис|warning)\w*\b", "🚨"),
    (r"\b(ум|умн|гени|мозг|smart)\w*\b", "🧠"),
    (r"\b(сердц|любл|love)\w*\b", "❤"),
    (r"\b(ракет|космос|spacex|rocket)\w*\b", "🚀"),
    (r"\b(войн|битв|удар|сраж)\w*\b", "⚔"),
    (r"\b(книг|чита|read|book)\w*\b", "📚"),
    (r"\b(програм|код|python|java|cod)\w*\b", "💻"),
    (r"\b(трюк|приём|лайфхак|hack)\w*\b", "🎯"),
    (r"\b(револ|изобрет|открыт)\w*\b", "💡"),
    (r"\b(шок|невероят|удивит)\w*\b", "😱"),
]

_NUMBER_EMOJIS = ["💯", "📊", "🔢"]
_BANG_EMOJI = "‼"

# Hard cap so we don't decorate every other word.
MAX_BURSTS_PER_VIDEO = 4
MIN_GAP_WORDS = 6


def pick_emojis(words: list[dict]) -> dict[int, str]:
    """Map word_index -> emoji char. Words list comes from Whisper transcribe.

    Heuristics:
      * Strong number words (>= 2 digits OR `%`) get a number emoji.
      * Hot keyword regexes get their dedicated emoji.
      * '!' suffix or fully-uppercase short words get the BANG.
      * Limit by MAX_BURSTS_PER_VIDEO and MIN_GAP_WORDS.
    """
    out: dict[int, str] = {}
    last_idx = -10**9
    for i, w in enumerate(words):
        if len(out) >= MAX_BURSTS_PER_VIDEO:
            break
        if i - last_idx < MIN_GAP_WORDS:
            continue
        token = (w.get("word") or "").strip()
        if not token:
            continue

        emoji = None
        if re.search(r"\d{2,}|\d+\s*%", token):
            emoji = random.choice(_NUMBER_EMOJIS)
        elif token.endswith("!") or (token.isupper() and len(token) >= 3):
            emoji = _BANG_EMOJI
        else:
            for pattern, e in _KEYWORD_EMOJI:
                if re.search(pattern, token, flags=re.IGNORECASE):
                    emoji = e
                    break

        if emoji:
            out[i] = emoji
            last_idx = i

    return out
