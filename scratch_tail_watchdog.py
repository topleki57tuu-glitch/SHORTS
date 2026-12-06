import os

def tail(filepath, lines=50):
    if not os.path.exists(filepath):
        return b"File not found"
    with open(filepath, 'rb') as f:
        f.seek(0, 2)
        block_end_byte = f.tell()
        lines_to_go = lines
        block_number = -1
        blocks = []
        while lines_to_go > 0 and block_end_byte > 0:
            if (block_end_byte - 2048 > 0):
                f.seek(block_number*2048, 2)
                blocks.append(f.read(2048))
            else:
                f.seek(0,0)
                blocks.append(f.read(block_end_byte))
            lines_found = blocks[-1].count(b'\n')
            lines_to_go -= lines_found
            block_end_byte -= 2048
            block_number -= 1
        all_read_text = b''.join(reversed(blocks))
        return b'\n'.join(all_read_text.splitlines()[-lines:])

print("=== watchdog.log ===")
print(tail("logs/watchdog.log", 40).decode('ascii', 'ignore'))
