import os
import sys

# Configure stdout to use utf-8
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

filename = "logs/ai_shorts_factory.log"
if os.path.exists(filename):
    mtime = os.path.getmtime(filename)
    import datetime
    dt_mtime = datetime.datetime.fromtimestamp(mtime)
    print(f"Log last modified: {dt_mtime} ({(datetime.datetime.now() - dt_mtime).total_seconds() / 3600:.2f} hours ago)")
    
    # Read the last 200 lines, skip lines with "fetch_retention" or "youtube_analytics" to see other events
    print("=== NON-ANALYTICS TAIL ===")
    with open(filename, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
        printed = 0
        for l in reversed(lines):
            if "youtube_analytics" not in l and "fetch_retention" not in l:
                print(l.strip())
                printed += 1
                if printed >= 40:
                    break
else:
    print("Log doesn't exist")
