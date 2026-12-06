import sqlite3

c = sqlite3.connect("d:/SHORTS/ai_shorts_factory.db")
r = c.execute("""SELECT id, topic, status, video_path, external_id, published_at 
                 FROM videos 
                 WHERE id >= 200 
                 ORDER BY id DESC""").fetchall()

for row in r:
    print(f"Video ID: {row[0]}")
    print(f"  Topic: {row[1]}")
    print(f"  Status: {row[2]}")
    print(f"  Path: {row[3]}")
    print(f"  External ID: {row[4]}")
    print(f"  Published At: {row[5]}")
    print("-" * 50)
c.close()
