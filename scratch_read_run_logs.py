import os
import sys

# Configure stdout to use utf-8
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

def print_tail(filename, lines_count=40):
    print(f"\n=== TAIL OF {filename} ===")
    if not os.path.exists(filename):
        print("File does not exist.")
        return
    with open(filename, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
        for l in lines[-lines_count:]:
            try:
                # encode-decode to replace non-encodable chars if needed, or print directly
                print(l.strip())
            except Exception as e:
                # fallback print
                print(l.strip().encode('ascii', errors='replace').decode('ascii'))

print_tail("logs/main_run.log")
print_tail("logs/main_run.err")
print_tail("logs/autostart.log")
