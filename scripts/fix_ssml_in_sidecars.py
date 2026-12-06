"""One-shot cleanup: remove SSML-tag fragments from all existing
``output/audio/video_*.words.json`` sidecars.

Pure data-fix: the new parsing in ``tts_service._group_chars_to_words``
prevents fresh writes, but already-written sidecars from past renders
still feed garbage tokens (e.g. ``0ms"/>``) into the karaoke layer when
the pipeline resumes / re-composes those videos.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Tag-fragment shapes (same as core.tts_service._group_chars_to_words).
_TAG_LIKE = re.compile(r'[<>]|/>|^\d+ms"|"\s*/?\s*>?$')
_DIGIT_ONLY = re.compile(r"^\d+$")
_VIDEO_ID = re.compile(r"video_(\d+)")


def _load_scripts() -> dict[int, str]:
    """Map video_id -> original script. Empty dict if DB unreachable."""
    db_path = Path("ai_shorts_factory.db")
    if not db_path.exists():
        return {}
    try:
        con = sqlite3.connect(str(db_path))
        rows = con.execute("SELECT id, script FROM videos").fetchall()
        con.close()
        return {vid: (script or "") for vid, script in rows}
    except Exception as e:
        print(f"  WARN: couldn't read scripts from DB ({e}); whitelist disabled")
        return {}


scripts = _load_scripts()
audio_dir = Path("output/audio")
sidecars = sorted(audio_dir.glob("video_*.words.json"))
print(f"Scanning {len(sidecars)} sidecars in {audio_dir}\n")

total_cleaned = 0
files_changed = 0
for sc in sidecars:
    try:
        data = json.loads(sc.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  SKIP {sc.name}: parse error ({e})")
        continue

    if isinstance(data, list):
        words = data
        wrap = False
    else:
        words = data.get("words", [])
        wrap = True

    # Build script-digit whitelist for this video (if known).
    m = _VIDEO_ID.search(sc.name)
    src = scripts.get(int(m.group(1))) if m else None
    src_digits = set(re.findall(r"\d+", src)) if src else set()

    before = len(words)
    cleaned = []
    for w in words:
        ws = str(w.get("word", ""))
        if _TAG_LIKE.search(ws):
            continue
        # Drop digit-only tokens absent from source script (SSML residue).
        if src is not None and _DIGIT_ONLY.match(ws) and ws not in src_digits:
            continue
        cleaned.append(w)
    removed = before - len(cleaned)
    if removed == 0:
        continue

    if wrap:
        data["words"] = cleaned
        out = data
    else:
        out = cleaned

    sc.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    files_changed += 1
    total_cleaned += removed
    print(f"  FIXED {sc.name}: removed {removed} bogus token(s)")

print(f"\nDone. {files_changed} sidecar(s) updated, {total_cleaned} bogus tokens removed.")
