"""Starts the platform and the call worker together. Ctrl+C stops both."""

import argparse
import os
import signal
import subprocess
import sys
import time

from dotenv import load_dotenv

load_dotenv()
from engine.providers import missing_settings  # noqa: E402
from hub import accounts, db  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", default="8000")
parser.add_argument("--owner-link", action="store_true", help="show the link that creates the first account, then stop")
args = parser.parse_args()

if args.owner_link:
    if accounts.owner_account():
        print("The owner account already exists. Sign in as usual.")
    else:
        address = os.environ.get("PUBLIC_URL", "").rstrip("/") or f"http://localhost:{args.port}"
        print(f"Create your owner account within {accounts.INVITE_DAYS} days. Don't share this link:")
        print(f"{address}/app#join={accounts.invite('My business', 'IN')}")
    sys.exit()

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
signal.signal(signal.SIGTERM, lambda *_: sys.exit())  # a server stops us this way; go through the clean-up below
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
