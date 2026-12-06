import os
import sqlite3

db_path = "ai_shorts_factory.db"

if os.path.exists(db_path):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(videos);")
    rows = cur.fetchall()
    print("Videos table schema:")
    for row in rows:
        print(row)
    
    cur.execute("SELECT id, status, updated_at FROM videos ORDER BY id DESC LIMIT 10;")
    rows = cur.fetchall()
    print("\nLatest 10 videos in DB:")
    for row in rows:
        print(f"ID: {row[0]}, Status: {row[1]}, Updated: {row[2]}")
    conn.close()
else:
    print("DB not found")
