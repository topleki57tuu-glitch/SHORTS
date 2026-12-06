import sys

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

with open("logs/ai_shorts_factory.log", "r", encoding="utf-8", errors="replace") as f:
    lines = f.readlines()
    print("=== AI_SHORTS_FACTORY.LOG LAST 60 LINES ===")
    for l in lines[-60:]:
        try:
            print(l.strip())
        except Exception:
            print(l.strip().encode('ascii', errors='replace').decode('ascii'))
