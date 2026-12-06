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

print("=== ai_shorts_factory.log ===")
print(tail("logs/ai_shorts_factory.log", 30).decode('ascii', 'ignore'))
print("\n=== main_run.err ===")
print(tail("logs/main_run.err", 30).decode('ascii', 'ignore'))
print("\n=== faulthandler.log ===")
print(tail("logs/faulthandler.log", 30).decode('ascii', 'ignore'))
