"""Quick status check for AI Shorts Factory."""
import sqlite3
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "ai_shorts_factory.db"
conn = sqlite3.connect(str(DB))
c = conn.cursor()

print("=" * 60)
print("  AI SHORTS FACTORY -- STATUS REPORT")
print("=" * 60)

# Tasks by status
print("\n[TASKS BY STATUS]")
c.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status ORDER BY COUNT(*) DESC")
for status, cnt in c.fetchall():
    print(f"  {status:20s}: {cnt}")
c.execute("SELECT COUNT(*) FROM tasks")
print(f"  {'TOTAL':20s}: {c.fetchone()[0]}")

# Videos by status
print("\n[VIDEOS BY STATUS]")
c.execute("SELECT status, COUNT(*) FROM videos GROUP BY status ORDER BY COUNT(*) DESC")
for status, cnt in c.fetchall():
    print(f"  {status:20s}: {cnt}")
c.execute("SELECT COUNT(*) FROM videos")
print(f"  {'TOTAL':20s}: {c.fetchone()[0]}")

# Last 10 videos
print("\n[LAST 10 VIDEOS]")
c.execute("SELECT id, status, topic, created_at FROM videos ORDER BY id DESC LIMIT 10")
for vid, status, topic, created in c.fetchall():
    ts = (created or "?")[:19]
    t = (topic or "")[:55]
    print(f"  #{vid:>4d} | {status:12s} | {ts} | {t}")

# Last 5 published
print("\n[LAST PUBLISHED]")
c.execute("""
    SELECT id, topic, published_at, views, avg_view_pct, ctr
    FROM videos WHERE status='published' 
    ORDER BY published_at DESC LIMIT 5
""")
rows = c.fetchall()
if rows:
    for vid, topic, pub, views, avp, ctr in rows:
        t = (topic or "")[:40]
        v = views or 0
        a = f"{avp:.0f}%" if avp else "?"
        ct = f"{ctr:.1f}%" if ctr else "?"
        print(f"  #{vid:>4d} | {(pub or '?')[:10]} | {v:>6d} views | ret {a:>4s} | ctr {ct:>5s} | {t}")
else:
    print("  (none)")

# Pipeline health
print("\n[PIPELINE HEALTH]")
c.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('pending','running')")
active = c.fetchone()[0]
c.execute("SELECT COUNT(*) FROM tasks WHERE status='failed'")
failed = c.fetchone()[0]
c.execute("SELECT COUNT(*) FROM videos WHERE status IN ('generating','composing','rendering')")
in_progress = c.fetchone()[0]
c.execute("SELECT COUNT(*) FROM videos WHERE status='ready'")
ready = c.fetchone()[0]
print(f"  Active tasks:     {active}")
print(f"  Failed tasks:     {failed}")
print(f"  Videos in-flight: {in_progress}")
print(f"  Ready to publish: {ready}")

# Last 5 tasks
print("\n[LAST 5 TASKS]")
c.execute("SELECT id, task_type, status, video_id, created_at FROM tasks ORDER BY id DESC LIMIT 5")
for tid, ttype, status, vid, created in c.fetchall():
    ts = (created or "?")[:19]
    print(f"  #{tid:>4d} | {ttype:15s} | {status:12s} | video #{vid or 0:>4d} | {ts}")

conn.close()
print("\n" + "=" * 60)
