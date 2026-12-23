"""The platform's tables. They share one SQLite file with bookings and call logs."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DEFAULT = Path(__file__).resolve().parent.parent / "data" / "platform.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY, business TEXT NOT NULL, settings TEXT NOT NULL,
  google_key TEXT NOT NULL, wa_phone_id TEXT UNIQUE, wa_waba_id TEXT, wa_token TEXT,
  page_id TEXT UNIQUE, page_token TEXT, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, email TEXT NOT NULL UNIQUE,
  password TEXT NOT NULL, owner INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users, expires_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS options (name TEXT PRIMARY KEY, value TEXT NOT NULL);
-- Money is whole paise. The balance is always the sum of these rows.
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, paise INTEGER NOT NULL,
  cost INTEGER NOT NULL DEFAULT 0, task TEXT NOT NULL, note TEXT NOT NULL,
  ref TEXT NOT NULL UNIQUE, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ledger_by_account ON ledger (account_id, id);
CREATE TABLE IF NOT EXISTS orders (
  id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, credit INTEGER NOT NULL,
  total INTEGER NOT NULL, paid INTEGER NOT NULL DEFAULT 0, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, phone TEXT NOT NULL,
  name TEXT NOT NULL, source TEXT NOT NULL, details TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'new', opted_out INTEGER NOT NULL DEFAULT 0,
  needs_staff INTEGER NOT NULL DEFAULT 0, ai_on INTEGER NOT NULL DEFAULT 1,
  last_in INTEGER, chat_from INTEGER, created_at INTEGER NOT NULL, UNIQUE (account_id, phone));
CREATE TABLE IF NOT EXISTS chat (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, lead_id INTEGER NOT NULL REFERENCES leads ON DELETE CASCADE,
  direction TEXT NOT NULL, author TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL,
  external_id TEXT UNIQUE, job_id INTEGER, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS chat_by_lead ON chat (lead_id, id);
CREATE TABLE IF NOT EXISTS templates (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, name TEXT NOT NULL,
  language TEXT NOT NULL, category TEXT NOT NULL, body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'not submitted', UNIQUE (account_id, name));
CREATE TABLE IF NOT EXISTS campaigns (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, name TEXT NOT NULL,
  channel TEXT NOT NULL, stopped INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts,
  lead_id INTEGER REFERENCES leads ON DELETE CASCADE, campaign_id INTEGER, kind TEXT NOT NULL,
  why TEXT NOT NULL, payload TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'pending',
  result TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, run_at INTEGER NOT NULL,
  unique_key TEXT UNIQUE, created_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs (state, run_at);
CREATE INDEX IF NOT EXISTS jobs_by_lead ON jobs (lead_id, state);
CREATE TABLE IF NOT EXISTS call_holds (
  call_id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, lead_id INTEGER, job_id INTEGER,
  minutes INTEGER NOT NULL, rate INTEGER NOT NULL, settled INTEGER NOT NULL DEFAULT 0, at INTEGER NOT NULL);
"""
_ready: set[str] = set()


def path() -> Path:
    return Path(os.environ.get("DATABASE_PATH") or DEFAULT)


@contextmanager
def connect(*, write: bool = False):
    """`write=True` takes the write lock first, so a check and its update are one step."""
    where = path()
    if str(where) not in _ready or not where.exists():
        where.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(where, timeout=10) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        db.close()
        _ready.add(str(where))
    db = sqlite3.connect(where, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        if write:
            db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def now() -> int:
    return int(time.time())


def option(name: str, default):
    with connect() as db:
        row = db.execute("SELECT value FROM options WHERE name = ?", (name,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_option(name: str, value) -> None:
    with connect(write=True) as db:
        db.execute("INSERT OR REPLACE INTO options VALUES (?, ?)", (name, json.dumps(value)))
