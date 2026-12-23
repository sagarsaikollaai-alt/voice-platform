"""Bookings, messages and call logs in SQLite. Every row carries agent_id."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import DAYS, AgentConfig, Service

SLOT_STEP = timedelta(minutes=15)
MAX_DAYS_AHEAD = 90

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
  id INTEGER PRIMARY KEY, agent_id TEXT NOT NULL, call_id TEXT NOT NULL,
  service TEXT NOT NULL, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
  customer TEXT NOT NULL, phone TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS bookings_by_time ON bookings (agent_id, starts_at);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, agent_id TEXT NOT NULL, call_id TEXT NOT NULL,
  customer TEXT NOT NULL, phone TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls (
  id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, started_at TEXT NOT NULL,
  seconds REAL NOT NULL, ended_by TEXT NOT NULL, turns TEXT NOT NULL);
"""


class BookingError(Exception):
    """A reason the agent can explain to the caller."""


class Store:
    def __init__(self, path: str | os.PathLike | None = None):
        default = Path(__file__).resolve().parent.parent / "data" / "platform.db"
        self.path = Path(path or os.environ.get("DATABASE_PATH") or default)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self, *, lock: bool = False):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if lock:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if lock:
                db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    # Bookings. Times are stored as local wall-clock ISO strings.

    def _open_hours(self, cfg: AgentConfig, day: date, now: datetime):
        if day < now.date():
            raise BookingError("That date is in the past.")
        if day > now.date() + timedelta(days=MAX_DAYS_AHEAD):
            raise BookingError(f"Bookings open only {MAX_DAYS_AHEAD} days ahead.")
        span = cfg.hours[DAYS[day.weekday()]]
        if span is None:
            raise BookingError(f"{cfg.business} is closed on {day:%A}s.")
        return datetime.combine(day, span[0]), datetime.combine(day, span[1])

    def _is_free(self, db, cfg: AgentConfig, start: datetime, end: datetime) -> bool:
        rows = db.execute(
            "SELECT starts_at, ends_at FROM bookings"
            " WHERE agent_id = ? AND starts_at < ? AND ends_at > ?",
            (cfg.id, end.isoformat(), start.isoformat()),
        ).fetchall()
        # The busiest moment inside the slot is always at its start or at the
        # start of one of the overlapping bookings.
        moments = [start.isoformat()] + [r["starts_at"] for r in rows]
        busiest = max(
            sum(r["starts_at"] <= m < r["ends_at"] for r in rows)
            for m in moments
            if m >= start.isoformat()
        )
        return busiest < cfg.capacity

    def free_slots(self, cfg: AgentConfig, service: Service, day: date, now: datetime):
        """Every open start time on a day. `now` is the business's local time."""
        now = now.replace(tzinfo=None)
        opens, closes = self._open_hours(cfg, day, now)
        length = timedelta(minutes=service.minutes)
        slots, start = [], opens
        with self._db() as db:
            while start + length <= closes:
                if start > now and self._is_free(db, cfg, start, start + length):
                    slots.append(start)
                start += SLOT_STEP
        return slots

    def book(self, cfg, call_id, service: Service, start: datetime, customer, phone, now) -> dict:
        now = now.replace(tzinfo=None)
        opens, closes = self._open_hours(cfg, start.date(), now)
        end = start + timedelta(minutes=service.minutes)
        if start <= now:
            raise BookingError("That time has already passed.")
        if start < opens or end > closes:
            raise BookingError(
                f"{service.name} must fit between {opens:%H:%M} and {closes:%H:%M} that day."
            )
        # The lock covers the check and the insert, so two calls cannot take one slot.
        with self._db(lock=True) as db:
            if not self._is_free(db, cfg, start, end):
                raise BookingError("That time is already taken.")
            booking = {
                "agent_id": cfg.id, "call_id": call_id, "service": service.name,
                "starts_at": start.isoformat(), "ends_at": end.isoformat(),
                "customer": customer, "phone": phone, "created_at": now.isoformat(timespec="seconds"),
            }  # fmt: skip
            cur = db.execute(
                "INSERT INTO bookings (agent_id, call_id, service, starts_at, ends_at,"
                " customer, phone, created_at) VALUES (:agent_id, :call_id, :service,"
                " :starts_at, :ends_at, :customer, :phone, :created_at)",
                booking,
            )
            return {"id": cur.lastrowid, **booking}

    def bookings(self, agent_id: str, limit: int = 50) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM bookings WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
                (agent_id, limit),
            )
            return [dict(r) for r in rows]

    # Messages for staff

    def add_message(self, cfg, call_id, customer, phone, message, now) -> dict:
        row = {
            "agent_id": cfg.id, "call_id": call_id, "customer": customer, "phone": phone,
            "message": message, "created_at": now.replace(tzinfo=None).isoformat(timespec="seconds"),
        }  # fmt: skip
        with self._db() as db:
            cur = db.execute(
                "INSERT INTO messages (agent_id, call_id, customer, phone, message, created_at)"
                " VALUES (:agent_id, :call_id, :customer, :phone, :message, :created_at)",
                row,
            )
            return {"id": cur.lastrowid, **row}

    def messages(self, agent_id: str, limit: int = 50) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM messages WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
                (agent_id, limit),
            )
            return [dict(r) for r in rows]

    # Call logs

    def save_call(self, call_id, agent_id, started_at: datetime, seconds, ended_by, turns) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO calls VALUES (?, ?, ?, ?, ?, ?)",
                (call_id, agent_id, started_at.isoformat(timespec="seconds"),
                 round(seconds, 1), ended_by, json.dumps(turns, ensure_ascii=False)),
            )  # fmt: skip

    def calls(self, agent_id: str, limit: int = 50) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM calls WHERE agent_id = ? ORDER BY started_at DESC LIMIT ?",
                (agent_id, limit),
            )
            return [{**dict(r), "turns": json.loads(r["turns"])} for r in rows]
