"""
Switch the active niche.

Usage:
    python scripts/set_niche.py ai-coding
    python scripts/set_niche.py --list

Effects:
    1. Backs up current `prompts/topics_queue.yaml` to `prompts/topics_queue.<ts>.bak.yaml`.
    2. Writes the niche topics into `prompts/topics_queue.yaml`.
    3. Updates / inserts `NICHE_KEYWORDS` in `.env`.
    4. Stores the active niche slug in `data/active_niche.yaml`
       (so the generator can append a tone hint).
    5. Resets used-topic markers in the queue so the new ones get picked first.

Run pipeline restart afterwards.
"""

import argparse
import datetime as _dt
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

NICHES_DIR = ROOT / "data" / "niches"
QUEUE_PATH = ROOT / "prompts" / "topics_queue.yaml"
ACTIVE_PATH = ROOT / "data" / "active_niche.yaml"
ENV_PATH = ROOT / ".env"


def list_niches():
    NICHES_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(NICHES_DIR.glob("*.yaml"))
    if not files:
        print("No niche presets in data/niches/")
        return
    print("Available niches:")
    for f in files:
        try:
            d = yaml.safe_load(open(f, encoding="utf-8")) or {}
            print(f"  {f.stem:20}  — {d.get('name','?')}  "
                  f"({len(d.get('topics', []))} topics)")
        except Exception as e:
            print(f"  {f.stem}  (failed to read: {e})")


def update_env_keywords(keywords: list[str]):
    line = f'NICHE_KEYWORDS={",".join(keywords)}\n'
    if not ENV_PATH.exists():
        ENV_PATH.write_text(line, encoding="utf-8")
        print("  .env created with NICHE_KEYWORDS")
        return
    text = ENV_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
    found = False
    for i, ln in enumerate(text):
        if ln.strip().startswith("NICHE_KEYWORDS=") or ln.strip().startswith("NICHE_KEYWORDS ="):
            text[i] = line
            found = True
            break
    if not found:
        if text and not text[-1].endswith("\n"):
            text[-1] += "\n"
        text.append(line)
    ENV_PATH.write_text("".join(text), encoding="utf-8")
    print(f"  .env: NICHE_KEYWORDS = {', '.join(keywords)}")


def apply(slug: str):
    path = NICHES_DIR / f"{slug}.yaml"
    if not path.exists():
        print(f"Niche preset not found: {path}")
        sys.exit(1)
    data = yaml.safe_load(open(path, encoding="utf-8")) or {}
    if not data.get("topics"):
        print(f"Niche '{slug}' has no topics. Aborting.")
        sys.exit(1)

    # 1. Backup old queue.
    if QUEUE_PATH.exists():
        ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        bak = QUEUE_PATH.with_name(f"topics_queue.{ts}.bak.yaml")
        shutil.copy2(QUEUE_PATH, bak)
        print(f"  backup: {bak.name}")

    # 2. Write new queue.
    QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    out = {"topics": data["topics"]}
    with open(QUEUE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(out, f, allow_unicode=True, sort_keys=False)
    print(f"  queue: {len(data['topics'])} topics written")

    # 3. .env keywords.
    kws = data.get("niche_keywords", [])
    if kws:
        update_env_keywords(kws)

    # 4. Active niche marker.
    ACTIVE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(ACTIVE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump({
            "slug": slug,
            "name": data.get("name", slug),
            "tone_addendum": data.get("tone_addendum", ""),
            "activated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        }, f, allow_unicode=True)
    print(f"  active niche: {slug}")

    print("\nDone. Restart the pipeline (Run.bat) to pick up changes.")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("slug", nargs="?", help="niche slug (e.g. ai-coding)")
    p.add_argument("--list", action="store_true")
    args = p.parse_args()
    if args.list or not args.slug:
        list_niches()
        return
    apply(args.slug)


if __name__ == "__main__":
    main()
