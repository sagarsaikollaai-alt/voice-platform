"""Starts the platform and the call worker together. Ctrl+C stops both."""

import argparse
import os
import subprocess
import sys
import time

from dotenv import load_dotenv

load_dotenv()
from engine.providers import missing_settings  # noqa: E402
from hub import db  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", default="8000")
args = parser.parse_args()

if args.host not in ("127.0.0.1", "localhost"):
    if not os.environ.get("PUBLIC_URL", "").startswith("https://"):
        sys.exit("Set PUBLIC_URL in .env to your https:// address before opening the platform to others.")
    with db.connect() as database:
        if not database.execute("SELECT 1 FROM users").fetchone():
            sys.exit("Run it on this computer first and sign up. The first account owns the platform.")

commands = [[sys.executable, "-m", "uvicorn", "web.server:app", "--host", args.host, "--port", args.port]]
if missing := missing_settings():
    print("Voice calls are off until you add these to .env:", ", ".join(missing))
else:
    commands.append([sys.executable, "-m", "engine.worker", "start"])

# A laptop is often busy with other things; don't refuse a test call over it.
os.environ.setdefault("MAX_LOAD", "0.99")
print(f"Platform: http://localhost:{args.port}")
processes = [subprocess.Popen(c) for c in commands]
try:
    while all(p.poll() is None for p in processes):
        time.sleep(0.5)
except KeyboardInterrupt:
    pass
finally:
    for p in processes:
        if p.poll() is None:
            p.terminate()
    for p in processes:
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
