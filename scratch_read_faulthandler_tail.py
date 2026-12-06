import os

filename = "logs/faulthandler.log"
print(f"File size of {filename}: {os.path.getsize(filename)} bytes")

try:
    with open(filename, "rb") as f:
        # Seek to the end of the file and read the last 50,000 bytes
        f.seek(0, 2)
        size = f.tell()
        seek_pos = max(0, size - 50000)
        f.seek(seek_pos)
        content = f.read().decode("utf-8", errors="replace")
        
        # Split into lines and print the last 200 lines
        lines = content.splitlines()
        print("\n".join(lines[-200:]))
except Exception as e:
    print(f"Error reading {filename}: {e}")
