"""Pre-flight check for AI Shorts Factory."""
import os
import json
import importlib
from config import settings

print("=== AI Shorts Factory: pre-flight check ===\n")

# 1. LLM key
k = settings.LLM_API_KEY or ""
ok_key = k.startswith("sk-") and len(k) > 20
print(f"[{'OK' if ok_key else 'FAIL'}] LLM_API_KEY: {'set (...' + k[-4:] + ')' if ok_key else 'placeholder/empty'}")
print(f"[OK] LLM_PROVIDER: {settings.LLM_PROVIDER}")
print(f"[OK] LLM_MODEL: {settings.LLM_MODEL}")

# 2. client_secret
if os.path.exists("client_secret.json"):
    d = json.load(open("client_secret.json"))
    valid = "installed" in d or "web" in d
    print(f"[{'OK' if valid else 'FAIL'}] client_secret.json: {'valid' if valid else 'invalid format'}")
else:
    print("[FAIL] client_secret.json: missing")

# 3. ffmpeg
import imageio_ffmpeg
ff = imageio_ffmpeg.get_ffmpeg_exe()
print(f"[{'OK' if os.path.exists(ff) else 'FAIL'}] ffmpeg: {ff}")

# 4. topics queue
import yaml
tq = yaml.safe_load(open("prompts/topics_queue.yaml"))
n = len(tq.get("topics", []))
print(f"[{'OK' if n > 0 else 'FAIL'}] topics queue: {n} topics")

# 5. dependencies
mods = ["edge_tts", "moviepy.editor", "googleapiclient.discovery",
        "apscheduler.schedulers.asyncio", "sqlalchemy", "openai"]
for m in mods:
    try:
        importlib.import_module(m)
        print(f"[OK] import {m}")
    except Exception as e:
        print(f"[FAIL] import {m}: {e}")

# 6. db
from core.db import init_db
init_db()
print("[OK] database init")

print("\n=== Ready to run: python main.py ===")
