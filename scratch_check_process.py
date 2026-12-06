import os
import time
import datetime
import subprocess

print("=== CHECKING PROCESSES ===")
try:
    output = subprocess.check_output("wmic process get CommandLine,ProcessId /FORMAT:LIST", shell=True).decode('utf-8', errors='replace')
    py_processes = []
    for line in output.split('\r\r\n'):
        if 'python' in line.lower() or 'main.py' in line.lower() or 'watchdog' in line.lower():
            py_processes.append(line)
    if py_processes:
        print("\n".join(py_processes[:30]))
    else:
        print("No matching python/main.py/watchdog processes found in wmic.")
except Exception as e:
    print(f"Error checking processes: {e}")

print("\n=== HEARTBEAT STATUS ===")
hb_file = "logs/heartbeat.txt"
if os.path.exists(hb_file):
    mtime = os.path.getmtime(hb_file)
    dt_mtime = datetime.datetime.fromtimestamp(mtime)
    print(f"Heartbeat path: {hb_file}")
    print(f"Last modified: {dt_mtime.strftime('%Y-%m-%d %H:%M:%S')} ({(time.time() - mtime):.1f} seconds ago)")
    with open(hb_file, 'r', encoding='utf-8', errors='ignore') as f:
        print(f"Heartbeat content: {f.read().strip()}")
else:
    print("Heartbeat file does not exist.")

def print_tail(filename, lines_count=50):
    print(f"\n=== TAIL OF {filename} ===")
    if not os.path.exists(filename):
        print("File does not exist.")
        return
    try:
        with open(filename, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            block_size = 4096
            data = b""
            if size > 0:
                seek_pos = max(0, size - block_size * 5)
                f.seek(seek_pos)
                data = f.read()
            
            lines = data.split(b'\n')
            tail_lines = lines[-lines_count:]
            for line in tail_lines:
                try:
                    print(line.decode('utf-8', errors='replace').encode('ascii', errors='replace').decode('ascii'))
                except Exception as e:
                    print(f"[Error printing line: {e}]")
    except Exception as e:
        print(f"Error reading tail of {filename}: {e}")

print_tail("logs/watchdog.log", 30)
print_tail("logs/ai_shorts_factory.log", 40)
