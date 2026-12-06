import os

filename = "logs/faulthandler.log"
print(f"File size: {os.path.getsize(filename)} bytes")

with open(filename, "r", encoding="utf-8", errors="replace") as f:
    lines = f.readlines()
    print("=== LAST 80 LINES OF FAULTHANDLER.LOG ===")
    for l in lines[-80:]:
        print(l.strip())
