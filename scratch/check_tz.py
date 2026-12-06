import sqlite3
from datetime import datetime, timezone

conn = sqlite3.connect("ai_shorts_factory.db")
c = conn.cursor()

c.execute("SELECT id, run_after FROM tasks WHERE status='pending'")
rows = c.fetchall()

now_utc = datetime.now(timezone.utc)
print(f"Current UTC time: {now_utc}")
print(f"Current local time: {datetime.now()}")
print()

for r in rows:
    tid = r[0]
    run_after_str = r[1]
    # Parse as naive datetime (no tz)
    ra = datetime.fromisoformat(run_after_str)
    # The pipeline uses datetime.now(timezone.utc) for comparison
    # but run_after is stored as naive datetime — does the ORM comparison treat it as UTC?
    print(f"Task {tid}: run_after={run_after_str}")
    
    # Compare naive-to-naive (local)
    naive_now = datetime.now()
    print(f"  naive now ({naive_now}) > run_after ({ra}) ? => {naive_now > ra}")

    # Compare aware-to-aware (UTC)
    ra_utc = ra.replace(tzinfo=timezone.utc)
    print(f"  UTC now ({now_utc}) > run_after_utc ({ra_utc}) ? => {now_utc > ra_utc}")
    print()

conn.close()
