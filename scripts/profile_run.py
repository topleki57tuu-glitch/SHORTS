"""
Force a clean Short-generation run for tail-end pipeline profiling.

Why: when a previous run crashed mid-render, the resume short-circuit
skips `script_gen` + `tts` and reuses the saved artefacts — useful
for prod, useless for measuring per-step latency. This helper:

  1. Marks any IN_PROGRESS / GENERATING videos as FAILED so resume
     can't pick them up.
  2. Wipes any stale `pending` generate tasks pointing at those
     videos (otherwise the pipeline retries the dead video).
  3. Creates ONE fresh `generate` task with `auto_publish=False` so
     we don't burn YouTube quota during the profiling run.
  4. Prints the new task id and the topic.

After this, run `python main.py` — the pipeline will pick up the
fresh task on its next tick and you'll see a clean step_timer trace:

    python -m core.step_timer --top 15

Usage:
    python -m scripts.profile_run
    python -m scripts.profile_run --topic "Что такое RAG за 30 секунд"
"""
from __future__ import annotations

import argparse
import json

from core.db import db, init_db
from core.logger import logger
from core.models import Task, Video, VideoStatus


DEFAULT_TOPIC = "Что такое context window в LLM за 30 секунд"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--topic", default=DEFAULT_TOPIC,
                        help=f"Topic for the test Short (default: {DEFAULT_TOPIC!r})")
    parser.add_argument("--publish", action="store_true",
                        help="Publish the result to YouTube (default: keep private)")
    args = parser.parse_args()

    init_db()
    with db.get_session() as s:
        # 1. Quarantine stuck in-progress videos.
        zombies = s.query(Video).filter(
            Video.status == VideoStatus.GENERATING
        ).all()
        for v in zombies:
            v.status = VideoStatus.FAILED
            logger.info(f"profile_run: marked zombie video {v.id} ({v.topic!r}) -> FAILED")

        # 2. Wipe stale pending generate-tasks bound to those videos.
        if zombies:
            zombie_ids = {v.id for v in zombies}
            stale = s.query(Task).filter(
                Task.status == "pending",
                Task.task_type == "generate",
                Task.video_id.in_(zombie_ids),
            ).all()
            for t in stale:
                s.delete(t)
                logger.info(f"profile_run: deleted stale task {t.id}")

        # 3. Create a fresh task.
        cfg = {
            "topic": args.topic,
            "format_type": "educational",
            "hook_style": "curiosity",
            "content_type": "fact",
            "cta_type": "follow",
            "privacy": "public" if args.publish else "private",
            "auto_publish": bool(args.publish),
        }
        task = Task(task_type="generate", status="pending", config=json.dumps(cfg))
        s.add(task)
        s.commit()
        s.refresh(task)
        print(f"\n  Created fresh task #{task.id}")
        print(f"  Topic   : {args.topic}")
        print(f"  Publish : {bool(args.publish)}")
        print(f"\n  Now run:  python main.py")
        print(f"  Then  :  python -m core.step_timer --top 15\n")


if __name__ == "__main__":
    main()
