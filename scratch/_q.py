import sqlite3
c = sqlite3.connect('ai_shorts_factory.db').cursor()

print("=== LAST 5 PUBLISHED ===")
rows = c.execute("SELECT id, published_at, views, avg_view_pct, ctr FROM videos WHERE status='PUBLISHED' ORDER BY published_at DESC LIMIT 5").fetchall()
for r in rows:
    print(r)

print("\n=== 3 PENDING TASKS ===")
rows = c.execute("SELECT id, task_type, video_id, created_at, run_after FROM tasks WHERE status='pending'").fetchall()
for r in rows:
    print(r)

print("\n=== LAST 3 FAILED ===")
rows = c.execute("SELECT id, task_type, video_id, error_message, created_at FROM tasks WHERE status='failed' ORDER BY id DESC LIMIT 3").fetchall()
for r in rows:
    vid = r[0]
    err = (r[3] or "")[:80]
    print(f"  task#{vid} | {r[1]} | video#{r[2]} | {r[4][:19] if r[4] else '?'} | {err}")

print("\n=== LOGS (pipeline.log tail) ===")
import pathlib
log = pathlib.Path("logs/factory.log")
if log.exists():
    lines = log.read_text(encoding="utf-8", errors="replace").strip().split("\n")
    for l in lines[-10:]:
        print(l[:120])
