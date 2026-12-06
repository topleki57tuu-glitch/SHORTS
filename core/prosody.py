"""
Emotional prosody for TTS.

Gemini 2.5 TTS understands natural-language style directives prefixed to the
text. We map each of the 6 narrative beats to a different emotion so the
voice gains contour: punchy hook -> curious context -> engaged facts ->
twist reveal -> confident payoff -> intimate loop.

Example output:
  "Say the first sentence in an urgent, surprising tone, then shift to
   curious for the next, then energetic for facts, then conspiratorial for
   the twist, then confident for the payoff, then warm and intimate for
   the close:\n\n<full script>"
"""


from core.scene_align import split_beats


BEAT_STYLES = [
    ("hook",    "an urgent, surprising tone that grabs attention"),
    ("context", "a curious, conversational tone"),
    ("fact1",   "an energetic, confident tone"),
    ("twist",   "a slower, conspiratorial tone like revealing a secret"),
    ("fact2",   "a clear, authoritative tone"),
    ("loop",    "a warm, intimate tone that invites the listener to stay"),
]


def add_prosody(script: str) -> str:
    """Prefix the script with a style directive mapped to its beats.

    Falls back to a single energetic directive when the script has fewer beats.
    The script text itself is not modified (no inline SSML, since Gemini handles
    plain style hints better than SSML for this model).
    """
    if not script or not script.strip():
        return script

    beats = split_beats(script, target_n=6)
    n = min(len(beats), 6)
    if n <= 1:
        return (
            "Say this in an energetic, engaging, conversational tone, "
            "slightly faster than normal, with strong emphasis on numbers "
            "and surprising facts:\n\n" + script.strip()
        )

    # Build a natural-language directive per beat, in order.
    directives = []
    for i in range(n):
        label, style = BEAT_STYLES[i]
        directives.append(f"for the {label}, use {style}")
    joined = "; ".join(directives)
    header = (
        f"Say this in Russian with emotional contour: {joined}. "
        f"Keep pacing natural, emphasize numbers and named entities, "
        f"short pauses at paragraph breaks.\n\n"
    )
    return header + script.strip()
