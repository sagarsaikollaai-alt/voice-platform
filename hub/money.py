"""The credit wallet. Clients pay first; every task takes credits before it runs."""

from __future__ import annotations

import math

from . import db as database
from . import world
from .db import now, option

# Paise. `price` is what the client pays and `cost` is our estimate of what the
# task costs us in India (December 2026, before GST). The owner can change both.
DEFAULT_PRICES = {
    "marketing": {"label": "WhatsApp marketing message", "price": 200, "cost": 106},
    "utility": {"label": "WhatsApp update or staff reply", "price": 50, "cost": 13},
    "chat": {"label": "AI WhatsApp chat (24 hours, up to 30 replies)", "price": 1000, "cost": 155},
    "call": {"label": "AI call, per minute", "price": 1000, "cost": 260},
}
TRIAL = 10000
MAX_CALL_MINUTES = 5


class NoCredits(Exception):
    pass


def prices() -> dict:
    saved = option("prices", {})
    return {k: {**v, **saved.get(k, {})} for k, v in DEFAULT_PRICES.items()}


def rate_for(task: str, country: str | None = "IN") -> dict:
    """The price for someone in a country. Dearer countries cost the client more, never us."""
    base = prices()[task]
    extra = world.extra_cost(task, country)
    return {**base, "price": base["price"] + extra * world.MARKUP, "cost": base["cost"] + extra}


def _balance(db, account_id: int) -> int:
    return db.execute(
        "SELECT COALESCE(SUM(paise), 0) FROM ledger WHERE account_id = ?", (account_id,)
    ).fetchone()[0]


def balance(account_id: int) -> int:
    with database.connect() as db:
        return _balance(db, account_id)


def _add(db, account_id, paise, task, note, ref, cost=0) -> bool:
    """The unique ref makes repeats harmless, such as a payment notice sent twice."""
    cur = db.execute(
        "INSERT OR IGNORE INTO ledger (account_id, paise, cost, task, note, ref, at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (account_id, paise, cost, task, note, ref, now()),
    )
    return cur.rowcount == 1


def add_credit(account_id: int, paise: int, note: str, ref: str) -> bool:
    if paise <= 0:
        raise ValueError("Credit must be more than zero.")
    with database.connect(write=True) as db:
        added = _add(db, account_id, paise, "topup", note, ref)
        if added:  # carry on with work that stopped for lack of credits
            db.execute(
                "UPDATE jobs SET state = 'pending', result = '' WHERE account_id = ?"
                " AND state = 'no credits' AND created_at > ?",
                (account_id, now() - 86400),
            )
        return added


def charge(account_id: int, task: str, note: str, ref: str, phone: str = "") -> None:
    rate = rate_for(task, world.country_of(phone) if phone else "IN")
    with database.connect(write=True) as db:
        if db.execute("SELECT 1 FROM ledger WHERE ref = ?", (ref,)).fetchone():
            return
        if _balance(db, account_id) < rate["price"]:
            raise NoCredits
        _add(db, account_id, -rate["price"], task, note, ref, rate["cost"])


def refund(ref: str, note: str) -> None:
    with database.connect(write=True) as db:
        row = db.execute("SELECT * FROM ledger WHERE ref = ? AND paise < 0", (ref,)).fetchone()
        if row:
            _add(db, row["account_id"], -row["paise"], row["task"], note, f"refund:{ref}", -row["cost"])


# Calls: take the most the call could cost, then give back what it didn't use.


def hold_call(call_id: str, account_id: int, limit: int, lead_id=None, job_id=None, phone: str = "") -> int:
    """Returns how many minutes the call may last. `phone` is a phone we dial, which costs more in some countries."""
    rate = rate_for("call", world.country_of(phone) if phone else "IN")
    with database.connect(write=True) as db:
        minutes = min(limit, MAX_CALL_MINUTES)
        if rate["price"]:
            minutes = min(minutes, _balance(db, account_id) // rate["price"])
        if minutes < 1:
            raise NoCredits
        _add(db, account_id, -minutes * rate["price"], "call", f"Held for a call, up to {minutes} min", f"hold:{call_id}")
        db.execute(
            "INSERT INTO call_holds (call_id, account_id, lead_id, job_id, minutes, rate, at) VALUES (?,?,?,?,?,?,?)",
            (call_id, account_id, lead_id, job_id, minutes, rate["price"], now()),
        )
        return minutes


def settle_call(call_id: str, seconds: float) -> None:
    with database.connect(write=True) as db:
        hold = db.execute("SELECT * FROM call_holds WHERE call_id = ? AND settled = 0", (call_id,)).fetchone()
        if not hold:
            return
        # Only calls we start for a task are dialled, and so have a phone cost.
        lead = db.execute("SELECT phone FROM leads WHERE id = ?", (hold["lead_id"],)).fetchone() if hold["job_id"] else None
        cost = rate_for("call", world.country_of(lead["phone"]) if lead else "IN")["cost"]
        used = min(math.ceil(seconds / 60), hold["minutes"])
        _add(
            db, hold["account_id"], (hold["minutes"] - used) * hold["rate"], "call",
            f"Call used {used} min, rest returned", f"settle:{call_id}", used * cost,
        )  # fmt: skip
        db.execute("UPDATE call_holds SET settled = 1 WHERE call_id = ?", (call_id,))


def release_lost_calls() -> None:
    """Give credits back for calls that never connected or whose log was lost."""
    with database.connect() as db:
        lost = db.execute(
            "SELECT call_id FROM call_holds WHERE settled = 0 AND at < ?",
            (now() - (MAX_CALL_MINUTES + 10) * 60,),
        ).fetchall()
    for row in lost:
        settle_call(row["call_id"], 0)


def ledger(account_id: int, limit: int = 100) -> list[dict]:
    with database.connect() as db:
        rows = db.execute(
            "SELECT id, paise, task, note, at FROM ledger WHERE account_id = ? ORDER BY id DESC LIMIT ?",
            (account_id, limit),
        )
        return [dict(r) for r in rows]


GATEWAY_FEE = 0.0236  # Razorpay's usual 2% plus GST; international cards cost more


def summary() -> dict:
    """The owner's view: what clients paid, what must stay aside for the APIs, and what is left."""
    with database.connect() as db:
        orders = db.execute("SELECT credit, total FROM orders WHERE paid = 1").fetchall()
        unused = db.execute("SELECT COALESCE(SUM(paise), 0) FROM ledger").fetchone()[0]
        spent = db.execute("SELECT COALESCE(SUM(cost), 0) FROM ledger").fetchone()[0]
    sold = sum(o["credit"] for o in orders)
    gst = sum(o["total"] - o["credit"] for o in orders if o["total"] > o["credit"])  # dollar orders have none
    fees = round((sold + gst) * GATEWAY_FEE)
    # Clients choose how to spend, so plan for the task that leaves us least.
    worst = max((p["cost"] / p["price"] for p in prices().values() if p["price"]), default=0)
    reserve = round(max(unused, 0) * worst)
    return {
        "received": sold + gst, "gst": gst, "fees": fees, "spent": spent, "unused": unused, "reserve": reserve,
        "yours": sold - fees - spent - reserve,
    }  # fmt: skip
