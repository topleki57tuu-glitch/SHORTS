import sqlite3, json

conn = sqlite3.connect("ai_shorts_factory.db")
c = conn.cursor()

# All pending tasks
c.execute("SELECT id, task_type, video_id, status, run_after FROM tasks WHERE status='pending'")
rows = c.fetchall()
for r in rows:
    print(json.dumps({"id": r[0], "type": r[1], "vid": r[2], "status": r[3], "run_after": r[4]}))

print("\n--- SKIPPED generation count ---")
c.execute("SELECT COUNT(*) FROM tasks WHERE status='pending' AND task_type='publish'")
print(f"Pending publishes: {c.fetchone()[0]}")
c.execute("SELECT COUNT(*) FROM tasks WHERE status='pending' AND task_type='generate'")
print(f"Pending generates: {c.fetchone()[0]}")

conn.close()
