"""Copies the database safely while the platform runs. Usage: backup.py <data folder> <backup folder>"""

import shutil
import sqlite3
import sys
from datetime import date
from pathlib import Path

KEEP = 14
data, backups = Path(sys.argv[1]), Path(sys.argv[2])
target = backups / f"{date.today():%Y-%m-%d}"
target.mkdir(mode=0o700, exist_ok=True)
source, copy = sqlite3.connect(data / "platform.db"), sqlite3.connect(target / "platform.db")
source.backup(copy)
copy.close()
source.close()
if (data / "secret.key").exists():
    shutil.copy2(data / "secret.key", target / "secret.key")
for old in sorted(p for p in backups.glob("????-??-??") if p.is_dir())[:-KEEP]:
    shutil.rmtree(old)
