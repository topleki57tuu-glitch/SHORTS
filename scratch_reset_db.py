import os
import sqlite3

db_path = "ai_shorts_factory.db"

if os.path.exists(db_path):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    
    # Check current state before update
    cur.execute("SELECT id, status FROM videos WHERE status='GENERATING';")
    stuck_videos = cur.fetchall()
    print(f"Found {len(stuck_videos)} stuck videos: {stuck_videos}")
    
    # Update state
    cur.execute("UPDATE videos SET status='FAILED' WHERE status='GENERATING';")
    conn.commit()
    print(f"Updated {cur.rowcount} rows.")
    
    # Check current state after update
    cur.execute("SELECT id, status FROM videos ORDER BY id DESC LIMIT 5;")
    rows = cur.fetchall()
    print("Latest 5 videos in DB after update:")
    for row in rows:
        print(f"ID: {row[0]}, Status: {row[1]}")
        
    conn.close()
else:
    print("DB not found")
