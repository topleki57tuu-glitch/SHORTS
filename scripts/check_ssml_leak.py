"""Find SSML-tag leaks across scripts, words sidecars and audio."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Video

# 1) DB scripts containing SSML fragments
print("=== Scripts with raw SSML / tag fragments ===")
with db.get_session() as s:
    rows = (
        s.query(Video.id, Video.script, Video.audio_path, Video.video_path)
        .filter(Video.id.in_([97, 98]))
        .all()
    )
for vid, script, ap, vp in rows:
    has_break = script and ("<break" in script or 'ms"/>' in script or "ms\"/>" in script)
    print(f"\nVideo {vid}: has_ssml_in_script={has_break}, audio={ap}")
    if script:
        snippet = script[:300].replace("\n", " ")
        print(f"  script start: {snippet!r}")
        if has_break:
            # Show context around break
            idx = script.find("<break") if "<break" in script else script.find('ms"/>')
            print(f"  AROUND tag: {script[max(0, idx-60):idx+60]!r}")

# 2) Words sidecars
print("\n=== Word sidecars ===")
for vid in (97, 98):
    sc = Path(f"output/audio/video_{vid}.words.json")
    if not sc.exists():
        print(f"  video_{vid}.words.json: missing")
        continue
    try:
        data = json.loads(sc.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  video_{vid}.words.json: parse error {e}")
        continue
    words = data if isinstance(data, list) else data.get("words", [])
    bad = [w for w in words if any(c in str(w.get("word", "")) for c in ("<", ">", '"/', "ms\""))]
    print(f"  video_{vid}.words.json: {len(words)} words, {len(bad)} suspicious")
    for w in bad[:8]:
        print(f"    -> {w}")
