#!/usr/bin/env python3
"""Quick metrics analysis for optimization planning"""
import sqlite3
from datetime import datetime, timedelta

conn = sqlite3.connect("ai_shorts_factory.db")
cursor = conn.cursor()

# Recent performance (last 30 days)
cursor.execute("""
    SELECT
        COUNT(*) as count,
        AVG(views) as avg_views,
        AVG(retention_avg) as avg_retention,
        AVG(subscribers_gained) as avg_subs,
        MAX(views) as max_views,
        MIN(views) as min_views
    FROM videos
    WHERE status='published'
    AND published_at > datetime('now', '-30 days')
""")
recent = cursor.fetchone()

# Top performers
cursor.execute("""
    SELECT id, title, views, retention_avg, subscribers_gained, published_at
    FROM videos
    WHERE status='published'
    ORDER BY views DESC
    LIMIT 5
""")
top = cursor.fetchall()

# Recent videos
cursor.execute("""
    SELECT id, title, views, retention_avg, subscribers_gained, published_at
    FROM videos
    WHERE status='published'
    ORDER BY published_at DESC
    LIMIT 10
""")
recent_vids = cursor.fetchall()

print("=== RECENT 30 DAYS ===")
if recent[0]:
    print(f"Videos: {recent[0]}")
    print(f"Avg Views: {recent[1]:.1f}")
    print(f"Avg Retention: {recent[2]:.1f}%")
    print(f"Avg Subs/video: {recent[3]:.1f}")
    print(f"Range: {recent[5]:.0f} - {recent[4]:.0f} views")
else:
    print("No videos in last 30 days")

print("\n=== TOP 5 PERFORMERS ===")
for v in top:
    print(f"#{v[0]}: {v[1][:50]} | {v[2]} views | {v[3]:.1f}% ret | +{v[4]} subs")

print("\n=== RECENT 10 VIDEOS ===")
for v in recent_vids:
    print(f"#{v[0]}: {v[1][:50]} | {v[2]} views | {v[3]:.1f}% ret | +{v[4]} subs")

conn.close()
