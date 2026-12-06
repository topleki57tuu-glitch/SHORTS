import sqlite3
import os

db_path = 'ai_shorts_factory.db'
if os.path.exists(db_path):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("UPDATE tasks SET status='failed' WHERE status IN ('in_progress', 'pending');")
    conn.commit()
    print(f"Updated tasks to failed. Rows affected: {cur.rowcount}")
    conn.close()
