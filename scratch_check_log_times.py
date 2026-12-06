import os
import datetime

print("=== LOGS FILES MODIFICATION TIMES ===")
for root, dirs, files in os.walk("logs"):
    for file in files:
        filepath = os.path.join(root, file)
        mtime = os.path.getmtime(filepath)
        dt = datetime.datetime.fromtimestamp(mtime)
        size = os.path.getsize(filepath)
        print(f"{filepath:35} | Size: {size:10} bytes | Modified: {dt.strftime('%Y-%m-%d %H:%M:%S')}")
