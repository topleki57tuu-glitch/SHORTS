import os
import re

log_path = "d:/SHORTS/logs/ai_shorts_factory.log"
if os.path.exists(log_path):
    print(f"Reading {log_path}...")
    with open(log_path, 'r', encoding='utf-8', errors='ignore') as f:
        content = f.read()
    
    # Let's find matches for YouTube uploads
    matches = re.findall(r'.*youtube.*', content, re.IGNORECASE)
    print(f"Found {len(matches)} lines mentioning 'youtube':")
    for m in matches[-30:]:
        print("  ", m.strip())
else:
    print("Log file not found.")
