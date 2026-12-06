"""Quick DB fix: reset stuck task 266, clear DRYRUN external_id on video 142."""
import sys
sys.stdout.reconfigure(encoding='utf-8')

from core.db import db
from core.models import Video, Task

with db.get_session() as s:
    # 1) Reset stuck generate task 266 for video 146
    task = s.get(Task, 266)
    if task and task.status == "in_progress":
        task.status = "pending"
        task.error_message = (task.error_message or "") + " | reset by quick fix"
        print(f"Task 266: reset in_progress -> pending")
    else:
        print(f"Task 266: status={task.status if task else 'NOT FOUND'}, skipping")

    # 2) Clear DRYRUN external_id on video 142
    video = s.get(Video, 142)
    if video and video.external_id and video.external_id.startswith("DRYRUN-"):
        old_id = video.external_id
        video.external_id = None
        video.status = video.status  # keep current status
        print(f"Video 142: cleared external_id={old_id} -> None")
    else:
        print(f"Video 142: external_id={video.external_id if video else 'NOT FOUND'}, skipping")

    s.commit()
    print("DB changes committed.")
