"""Debug why publish tasks are not executing."""
import sqlite3
from pathlib import Path

DB = "ai_shorts_factory.db"
conn = sqlite3.connect(DB)
c = conn.cursor()

print("=== PENDING PUBLISH TASKS ===")
rows = c.execute("""
    SELECT t.id, t.task_type, t.status, t.video_id, t.created_at, t.run_after, 
           t.error_message, t.retry_count
    FROM tasks t 
    WHERE t.status = 'pending' AND t.task_type = 'publish'
    ORDER BY t.id
""").fetchall()
for r in rows:
    print(f"  task#{r[0]} | video#{r[3]} | status={r[2]} | retries={r[7]}")
    print(f"    created:  {r[4]}")
    print(f"    run_after: {r[5]}")
    print(f"    error: {r[6]}")
    print()

print("=== ALL PENDING TASKS ===")
rows = c.execute("""
    SELECT id, task_type, status, video_id, run_after, retry_count, error_message
    FROM tasks WHERE status = 'pending'
    ORDER BY id
""").fetchall()
for r in rows:
    print(f"  task#{r[0]} | {r[1]:15s} | video#{r[3]} | run_after={r[4]} | retries={r[5]} | err={r[6]}")

print("\n=== RECENT FAILED PUBLISH TASKS ===")
rows = c.execute("""
    SELECT id, video_id, error_message, created_at, completed_at, retry_count
    FROM tasks WHERE task_type = 'publish' AND status = 'failed'
    ORDER BY id DESC LIMIT 5
""").fetchall()
for r in rows:
    print(f"  task#{r[0]} | video#{r[1]} | retries={r[5]}")
    print(f"    created: {r[3]} | completed: {r[4]}")
    print(f"    error: {(r[2] or '')[:120]}")
    print()

print("=== VIDEO STATUS FOR PENDING PUBLISHES ===")
for r in c.execute("SELECT video_id FROM tasks WHERE status='pending' AND task_type='publish'").fetchall():
    vid = r[0]
    v = c.execute("SELECT id, status, video_path, topic FROM videos WHERE id=?", (vid,)).fetchone()
    if v:
        vp = v[2] or "(none)"
        exists = Path(vp).exists() if vp != "(none)" else False
        print(f"  video#{v[0]} | status={v[1]} | file_exists={exists}")
        print(f"    path: {vp}")
        print(f"    topic: {(v[3] or '')[:70]}")
    else:
        print(f"  video#{vid} - NOT FOUND IN DB!")

print("\n=== DRY RUN STATUS ===")
try:
    dr = c.execute("SELECT key, value FROM settings WHERE key LIKE '%dry%'").fetchall()
    for k, v in dr:
        print(f"  {k} = {v}")
except:
    print("  (no settings table or no dry_run key)")

# Check config for dry_run
try:
    import importlib.util
    spec = importlib.util.spec_from_file_location("config", "config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    print(f"  config.DRY_RUN = {getattr(mod, 'DRY_RUN', 'NOT SET')}")
    print(f"  config.PUBLISH_ENABLED = {getattr(mod, 'PUBLISH_ENABLED', 'NOT SET')}")
    print(f"  config.YOUTUBE_PUBLISH_ENABLED = {getattr(mod, 'YOUTUBE_PUBLISH_ENABLED', 'NOT SET')}")
except Exception as e:
    print(f"  config check error: {e}")

conn.close()
