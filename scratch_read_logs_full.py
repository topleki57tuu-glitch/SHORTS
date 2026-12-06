import os

def print_tail(filename, lines_count=40):
    print(f"\n=== TAIL OF {filename} ===")
    if not os.path.exists(filename):
        print("File does not exist.")
        return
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
                print(line.decode('utf-8', errors='replace').strip())
            except Exception as e:
                print(f"[Error printing line: {e}]")

print_tail("logs/watchdog.log")
print_tail("logs/stderr.log")
print_tail("pipeline.log")
print_tail("logs/ai_shorts_factory.log", 30)
