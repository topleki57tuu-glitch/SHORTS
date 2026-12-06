# Scratch script to analyze faulthandler.log for crashes.
import re
from pathlib import Path

log_path = Path("logs/faulthandler.log")
if not log_path.exists():
    print("logs/faulthandler.log does not exist!")
    exit(1)

content = log_path.read_text(errors='ignore')

# Find all "new run" patterns
new_runs = list(re.finditer(r'=== ([\d\-\s\:]+) pid=\d+ new run ===', content))
print(f"Total new runs found: {len(new_runs)}")

for i, run in enumerate(new_runs):
    start_idx = run.start()
    end_idx = new_runs[i+1].start() if i+1 < len(new_runs) else len(content)
    
    chunk = content[start_idx:end_idx]
    
    # Check if there is a traceback (i.e. if the run didn't just end cleanly/restart, but crashed)
    # A crash would typically be indicated by "Fatal Python error:" or "Stack dump" without a regular t+ dump
    # Or just check if the last dump in this chunk contains something interesting.
    dumps = list(re.finditer(r'--- t\+(\d+)s ([\d\:\s]*) all-threads stack dump ---', chunk))
    
    # If there are no regular dumps but it ended, or if the last dump was right before the new run
    print(f"Run {i+1} at {run.group(1)}:")
    print(f"  Length: {len(chunk)} chars")
    if dumps:
        last_dump = dumps[-1]
        print(f"  Last normal dump: t+{last_dump.group(1)}s")
        # Let's print the stack of the thread that crashed (the one that shows in faulthandler just before the run ends)
        # Wait, if there is a fatal crash, faulthandler prints a stack trace. Let's see if "Fatal Python error" is in this chunk.
        fatal_match = re.search(r'Fatal Python error:.*', chunk, re.IGNORECASE)
        if fatal_match:
            print(f"  FATAL ERROR found: {fatal_match.group(0)}")
        else:
            # Print the very end of the chunk (last 10 lines) to see what it contains
            lines = chunk.strip().split('\n')
            last_lines = "\n".join(lines[-15:])
            print("  End of run log:")
            print("---")
            print(last_lines)
            print("---")
    else:
        print("  No stack dumps in this run.")
