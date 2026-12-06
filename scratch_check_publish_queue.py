from core.db import db
from core.models import Task, Video
import datetime

with db.get_session() as s:
    print("=== PENDING / FUTURE PUBLISH TASKS ===")
    tasks = s.query(Task).filter(Task.task_type == "publish").order_by(Task.id.desc()).limit(20).all()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    for t in tasks:
        v = s.query(Video).filter(Video.id == t.video_id).first()
        topic = (v.topic if v else "No Video")[:40]
        run_after_str = t.run_after.strftime("%Y-%m-%d %H:%M:%S UTC") if t.run_after else "NOW"
        is_ready = "READY" if (not t.run_after or t.run_after <= now) else "WAITING"
        try:
            print(f"Task ID: {t.id} | Video: {t.video_id} ({topic}) | Status: {t.status} | RunAfter: {run_after_str} ({is_ready}) | Retries: {t.retry_count} | Err: {t.error_message}".encode('ascii', errors='replace').decode('ascii'))
        except Exception as e:
            print(f"Task ID: {t.id} error: {e}")

    print("\n=== SYSTEM CURRENT TIME ===")
    print("UTC Time:  ", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    print("Local Time:", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
