import sys

filename = "d:/SHORTS/logs/ai_shorts_factory.log"
lines_count = 150

with open(filename, 'rb') as f:
    f.seek(0, 2)
    size = f.tell()
    block_size = 4096
    data = b""
    if size > 0:
        seek_pos = max(0, size - block_size * 10)
        f.seek(seek_pos)
        data = f.read()

lines = data.split(b'\n')
tail_lines = lines[-lines_count:]
for line in tail_lines:
    try:
        print(line.decode('utf-8', errors='replace').encode('ascii', errors='replace').decode('ascii'))
    except Exception as e:
        print(f"[Error printing line: {e}]")
