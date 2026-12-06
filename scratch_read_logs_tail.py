with open("logs/watchdog.log", "r", encoding="utf-8", errors="replace") as f:
    lines = f.readlines()
    print("=== WATCHDOG.LOG LAST 30 LINES ===")
    for l in lines[-30:]:
        print(l.strip())

with open("logs/stderr.log", "r", encoding="utf-8", errors="replace") as f:
    lines = f.readlines()
    print("\n=== STDERR.LOG LAST 30 LINES ===")
    for l in lines[-30:]:
        print(l.strip())
