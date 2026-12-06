import os
import time
import datetime
import subprocess

print("=== CHECKING PROCESSES ===")
try:
    output = subprocess.check_output("wmic process where \"name='python.exe'\" get CommandLine,ProcessId /FORMAT:LIST", shell=True).decode('utf-8', errors='replace')
    py_processes = []
    current_block = []
    for line in output.split('\r\r\n'):
        if line.strip():
            current_block.append(line.strip())
        else:
            if current_block:
                block_str = " | ".join(current_block)
                if 'main.py' in block_str.lower() or 'watchdog' in block_str.lower():
                    py_processes.append(block_str)
                current_block = []
    if py_processes:
        print("\n".join(py_processes))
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
