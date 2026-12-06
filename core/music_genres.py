"""Genre synonyms and classification helper for background music."""
from __future__ import annotations

import re
from pathlib import Path

# Synonyms mapping for each genre.
GENRE_SYNONYMS: dict[str, list[str]] = {
    "synthwave": [
        "synthwave", "energetic", "electronic", "tech", "futuristic", "cyberpunk",
        "retro", "funk", "dubstep", "workout", "sport", "trap", "phonk", "bass",
        "signal", "pulse", "drift", "drive"
    ],
    "cinematic": [
        "cinematic", "dramatic", "epic", "trailer", "orchestral", "heavy",
        "tension", "action", "risk", "suspense", "dark"
    ],
    "corporate": [
        "corporate", "business", "presentation", "tutorial", "motivational",
        "upbeat", "inspiration", "advertising", "promo", "education", "educational",
        "commercial", "inspiring"
    ],
    "lofi": [
        "lofi", "lo-fi", "coffee", "relaxing", "lounge", "jazz", "hip hop", "hip-hop",
        "study", "intro"
    ],
    "ambient": [
        "ambient", "calm", "sad", "dreamy", "soft", "slow", "chill", "sleep",
        "relax", "peaceful", "meditation", "spring", "documentary", "quiet"
    ],
}


def genre_of(path_or_name: Path | str) -> str:
    """Detect genre keyword from path or filename based on synonym mappings.

    Returns the first matching genre, or an empty string if no match is found.
    """
    if isinstance(path_or_name, Path):
        name = path_or_name.stem
    else:
        name = Path(path_or_name).stem

    name = name.lower()
    name = re.sub(r"[_\-\s]+", " ", name)

    # Search in order: synthwave, cinematic, corporate, lofi, ambient
    for genre in ("synthwave", "cinematic", "corporate", "lofi", "ambient"):
        keywords = GENRE_SYNONYMS[genre]
        for kw in keywords:
            if kw in name:
                return genre

    return ""
