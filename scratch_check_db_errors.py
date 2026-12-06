import os
import sqlite3

db_path = "ai_shorts_factory.db"

if os.path.exists(db_path):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("SELECT id, status, error_message FROM videos ORDER BY id DESC LIMIT 10;")
    rows = cur.fetchall()
    print("Latest 10 videos in DB:")
    for row in rows:
        print(f"ID: {row[0]}, Status: {row[1]}, Error: {row[2]}")
    conn.close()
else:
    print("DB not found")
