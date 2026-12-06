import sqlite3, json
c = sqlite3.connect("d:/SHORTS/ai_shorts_factory.db")
cols = [d[1] for d in c.execute("PRAGMA table_info(tasks)").fetchall()]
print("Task columns:", cols)

# Last completed generates
r = c.execute("""SELECT id, status, video_id, created_at 
    FROM tasks WHERE status='completed' AND task_type='generate'
    ORDER BY id DESC LIMIT 3""").fetchall()
print("\nLast completed generates:")
for row in r:
    print("  ", row)

# Recent cancelled
r2 = c.execute("""SELECT id, config, created_at FROM tasks 
    WHERE status='cancelled' ORDER BY id DESC LIMIT 3""").fetchall()
print("\nRecent cancelled tasks:")
for row in r2:
    cfg = json.loads(row[1]) if row[1] else {}
    topic = cfg.get("topic", "?")[:60]
    print(f"  Task {row[0]}: topic='{topic}' created={row[2]}")

# Videos table
vcols = [d[1] for d in c.execute("PRAGMA table_info(videos)").fetchall()]
print("\nVideo columns:", vcols)
r3 = c.execute("""SELECT id, status, topic, created_at 
    FROM videos ORDER BY id DESC LIMIT 5""").fetchall()
print("\nRecent videos:")
for row in r3:
    print("  ", row)
