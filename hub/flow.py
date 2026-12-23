"""The automation engine: queues each task, charges for it, runs it, and follows up."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid

from . import accounts, brain, channels, leads, money, world
from . import db as database
from .accounts import Problem
from .db import now

logger = logging.getLogger("hub")
WINDOW = 24 * 3600  # WhatsApp allows free-form replies for 24 hours after the customer writes
MAX_REPLIES = 30  # AI replies covered by one chat charge


class Skip(Exception):
    """The task shouldn't run. Nothing is charged."""


def enqueue(db, account_id, kind, why, *, lead_id=None, campaign_id=None, payload=None, run_at=None, key=None) -> bool:
    cur = db.execute(
        "INSERT OR IGNORE INTO jobs (account_id, lead_id, campaign_id, kind, why, payload, run_at, unique_key, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (account_id, lead_id, campaign_id, kind, why, json.dumps(payload or {}), run_at or now(), key, now()),
    )
    return cur.rowcount == 1


def charged(account: dict) -> bool:
    """Practice messages use trial credits, but never credits bought with real money."""
    return channels.whatsapp_live(account) or not channels.payments_live()


def call_finished(call_id: str, seconds: float, result: str) -> None:
    """Called by the voice worker."""
    money.settle_call(call_id, seconds)
    with database.connect(write=True) as db:
        hold = db.execute("SELECT lead_id, job_id FROM call_holds WHERE call_id = ?", (call_id,)).fetchone()
        if hold and hold["job_id"]:
            db.execute("UPDATE jobs SET result = ? WHERE id = ?", (f"{result}, {round(seconds)} s", hold["job_id"]))
        if hold and hold["lead_id"] and seconds:
            db.execute("UPDATE leads SET status = 'contacted' WHERE id = ? AND status = 'new'", (hold["lead_id"],))
            _cancel(db, hold["lead_id"], "Spoke on the phone", False)


def _cancel(db, lead_id: int, reason: str, everything: bool) -> None:
    """Contact with a person ends their follow-ups. Asking to stop ends everything waiting."""
    db.execute(
        "UPDATE jobs SET state = 'skipped', result = ? WHERE lead_id = ? AND state IN ('pending', 'no credits')"
        " AND (? OR why = 'Follow-up' OR kind = 'reply')",
        (reason, lead_id, everything),
    )


def stop_contact(call_id: str) -> None:
    """Someone asked during a call not to be contacted again."""
    with database.connect(write=True) as db:
        hold = db.execute("SELECT lead_id FROM call_holds WHERE call_id = ?", (call_id,)).fetchone()
        if hold and hold["lead_id"]:
            db.execute("UPDATE leads SET opted_out = 1 WHERE id = ?", (hold["lead_id"],))
            _cancel(db, hold["lead_id"], "Asked to stop", True)


# Things that happen


def new_lead(account_id: int, lead_id: int) -> None:
    """A person just filled in an ad form: answer at once, then follow up."""
    settings = accounts.get(account_id)["settings"]
    with database.connect(write=True) as db:
        if settings["instant_whatsapp"]:
            enqueue(db, account_id, "template", "New lead", lead_id=lead_id, payload={"template": settings["instant_template"]}, key=f"hello:{lead_id}")
        if settings["instant_call"]:
            enqueue(db, account_id, "call", "New lead", lead_id=lead_id, run_at=now() + 30, key=f"hello-call:{lead_id}")
    add_follow_ups(account_id, [lead_id], "new")


def add_follow_ups(account_id: int, lead_ids: list[int], batch: str, start: int | None = None) -> None:
    steps = accounts.get(account_id)["settings"]["follow_ups"]
    with database.connect(write=True) as db:
        for lead_id in lead_ids:
            for i, step in enumerate(steps):
                enqueue(db, account_id, "template", "Follow-up", lead_id=lead_id, payload={"template": step["template"]},
                        run_at=(start or now()) + round(step["hours"] * 3600), key=f"follow:{batch}:{lead_id}:{i}")  # fmt: skip


def incoming(account_id: int, phone: str, name: str, text: str, external_id: str) -> None:
    """A WhatsApp message from a customer. Repeated notices for one message do nothing."""
    lead_id, _ = leads.save(account_id, phone, "", "WhatsApp")
    lead = leads.get(account_id, lead_id)
    if name and not lead["name"]:
        leads.change(lead_id, name=name[:80])
    with database.connect(write=True) as db:
        added = db.execute(
            "INSERT OR IGNORE INTO chat (account_id, lead_id, direction, author, body, status, external_id, at)"
            " VALUES (?, ?, 'in', 'customer', ?, 'received', ?, ?)",
            (account_id, lead_id, text[:4000], external_id, now()),
        ).rowcount
        if not added:
            return
        stop = leads.wants_to_stop(text)
        _cancel(db, lead_id, "Asked to stop" if stop else "Customer replied", stop)
        status = "replied" if lead["status"] in ("new", "contacted") else lead["status"]
        db.execute("UPDATE leads SET last_in = ?, status = ?, opted_out = MAX(opted_out, ?) WHERE id = ?", (now(), status, stop, lead_id))
        if not stop and lead["ai_on"] and not lead["opted_out"]:
            # A short pause joins messages sent one after another into one reply.
            enqueue(db, account_id, "reply", "AI reply", lead_id=lead_id, run_at=now() + 2, key=f"reply:{external_id}")


def delivery(external_id: str, status: str, reason: str) -> None:
    order = ["sent", "delivered", "read"]
    with database.connect(write=True) as db:
        row = db.execute("SELECT id, status, job_id FROM chat WHERE external_id = ? AND direction = 'out'", (external_id,)).fetchone()
        if not row or status not in (*order, "failed") or row["status"] == "failed":
            return
        if status in order and row["status"] in order and order.index(status) <= order.index(row["status"]):
            return
        db.execute("UPDATE chat SET status = ? WHERE id = ?", (status, row["id"]))
        if status == "failed" and row["job_id"]:
            db.execute("UPDATE jobs SET state = 'failed', result = ? WHERE id = ?", (reason[:300] or "Not delivered", row["job_id"]))
    if status == "failed" and row["job_id"]:
        money.refund(f"job:{row['job_id']}", "Returned: message not delivered")


def start_campaign(account_id: int, name: str, channel: str, lead_ids: list[int], template: str, follow_up: bool, agreed: bool) -> dict:
    if not agreed:
        raise Problem("Confirm that these people agreed to hear from the business.")
    if channel not in ("whatsapp", "call"):
        raise Problem("Choose WhatsApp or AI calls.")
    if channel == "whatsapp":
        find_template(account_id, template)
    with database.connect(write=True) as db:
        allowed = {r["id"] for r in db.execute("SELECT id FROM leads WHERE account_id = ? AND opted_out = 0", (account_id,))}
        chosen = [i for i in dict.fromkeys(lead_ids) if i in allowed]
        if not chosen:
            raise Problem("Choose at least one lead who hasn't opted out.")
        campaign_id = db.execute(
            "INSERT INTO campaigns (account_id, name, channel, created_at) VALUES (?, ?, ?, ?)",
            (account_id, " ".join(name.split())[:80] or "Campaign", channel, now()),
        ).lastrowid
        for lead_id in chosen:
            enqueue(db, account_id, "template" if channel == "whatsapp" else "call", "Campaign", lead_id=lead_id,
                    campaign_id=campaign_id, payload={"template": template}, key=f"campaign:{campaign_id}:{lead_id}")  # fmt: skip
    if follow_up:
        add_follow_ups(account_id, chosen, f"campaign{campaign_id}")
    return {"id": campaign_id, "leads": len(chosen)}


def stop_campaign(account_id: int, campaign_id: int) -> None:
    with database.connect(write=True) as db:
        if not db.execute("UPDATE campaigns SET stopped = 1 WHERE id = ? AND account_id = ?", (campaign_id, account_id)).rowcount:
            raise KeyError(campaign_id)
        db.execute(
            "UPDATE jobs SET state = 'skipped', result = 'Campaign stopped' WHERE account_id = ? AND state IN ('pending', 'no credits')"
            " AND (campaign_id = ? OR unique_key LIKE ?)",
            (account_id, campaign_id, f"follow:campaign{campaign_id}:%"),
        )


def campaigns(account_id: int) -> list[dict]:
    with database.connect() as db:
        found = [dict(r) for r in db.execute("SELECT * FROM campaigns WHERE account_id = ? ORDER BY id DESC LIMIT 50", (account_id,))]
        for c in found:
            c["counts"] = {r[0]: r[1] for r in db.execute("SELECT state, COUNT(*) FROM jobs WHERE campaign_id = ? GROUP BY state", (c["id"],))}
            c["replied"] = db.execute(
                "SELECT COUNT(DISTINCT j.lead_id) FROM jobs j JOIN chat m ON m.lead_id = j.lead_id AND m.direction = 'in' AND m.at >= ?"
                " WHERE j.campaign_id = ?", (c["created_at"], c["id"])).fetchone()[0]  # fmt: skip
            row = db.execute("SELECT result FROM jobs WHERE campaign_id = ? AND state IN ('failed', 'skipped', 'no credits') AND result != '' ORDER BY id DESC LIMIT 1", (c["id"],)).fetchone()
            c["problem"] = row["result"] if row else ""
    return found


def find_template(account_id: int, name: str) -> dict:
    with database.connect() as db:
        row = db.execute("SELECT * FROM templates WHERE account_id = ? AND name = ?", (account_id, name)).fetchone()
    if not row:
        raise Problem(f"There is no message called “{name}”.")
    return dict(row)


# Running tasks


def _log_sent(lead: dict, author: str, body: str, external_id: str | None, job_id: int | None) -> None:
    with database.connect(write=True) as db:
        db.execute(
            "INSERT INTO chat (account_id, lead_id, direction, author, body, status, external_id, job_id, at) VALUES (?,?,'out',?,?,?,?,?,?)",
            (lead["account_id"], lead["id"], author, body, "sent" if external_id else "practice", external_id, job_id, now()),
        )
        db.execute("UPDATE leads SET status = 'contacted' WHERE id = ? AND status = 'new'", (lead["id"],))


async def _send_template(job, account, lead) -> str:
    template = find_template(account["id"], job["payload"]["template"])
    if template["category"] == "marketing" and world.country_of(lead["phone"]) == "US":
        raise Skip("Meta doesn't deliver marketing messages to US numbers. Use an AI call instead")
    if charged(account):
        money.charge(account["id"], template["category"], f"{job['why']}: {template['name']}", f"job:{job['id']}", lead["phone"])
    external = None
    if channels.whatsapp_live(account):
        external = await channels.send_whatsapp(account, lead["phone"], template=template, name=lead["name"])
    _log_sent(lead, "campaign", channels.fill(template["body"], lead["name"]), external, job["id"])
    return "Sent" if external else "Practice: not really sent"


async def _reply(job, account, lead) -> str:
    if not lead["ai_on"]:
        raise Skip("AI is off for this chat")
    if not lead["last_in"] or lead["last_in"] < now() - WINDOW:
        raise Skip("WhatsApp's 24-hour reply window has closed")
    start = lead["chat_from"]
    if not start or start < now() - WINDOW:
        start = now()
        if charged(account):
            money.charge(account["id"], "chat", f"AI chat with {lead['name'] or lead['phone']}", f"chat:{lead['id']}:{start}", lead["phone"])
        leads.change(lead["id"], chat_from=start)
        lead["chat_from"] = start
    with database.connect() as db:
        used = db.execute("SELECT COUNT(*) FROM chat WHERE lead_id = ? AND author = 'ai' AND at >= ?", (lead["id"], start)).fetchone()[0]
    if used >= MAX_REPLIES:
        leads.change(lead["id"], needs_staff=1)
        raise Skip(f"Reached {MAX_REPLIES} AI replies in 24 hours, so staff need to answer")
    try:
        text = await brain.reply(accounts.agent(account["id"]), lead)
        if not text:
            raise Skip("Nothing to answer")
        external = await channels.send_whatsapp(account, lead["phone"], text=text) if channels.whatsapp_live(account) else None
    except Exception:
        if not used:  # the first reply failed, so the chat hasn't been used
            leads.change(lead["id"], chat_from=None)
            money.refund(f"chat:{lead['id']}:{start}", "Returned: the AI couldn't reply")
        raise
    _log_sent(lead, "ai", text, external, None)
    return "Replied"


async def _call(job, account, lead) -> str:
    cfg = accounts.agent(account["id"])
    trunk = os.environ.get("SIP_OUTBOUND_TRUNK_ID")
    if not trunk:
        raise Skip("No phone line is connected yet")
    from livekit import api

    call_id = f"{cfg.id}-{uuid.uuid4().hex[:12]}"
    minutes = money.hold_call(call_id, account["id"], cfg.max_call_minutes, lead["id"], job["id"], lead["phone"])
    metadata = {"agent_id": cfg.id, "minutes": minutes, "phone": lead["phone"], "name": lead["name"], "trunk": trunk}
    try:
        async with api.LiveKitAPI() as lk:
            await lk.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(agent_name="receptionist", room=call_id, metadata=json.dumps(metadata))
            )
    except Exception:
        money.settle_call(call_id, 0)
        raise channels.SendFailed("The call service didn't answer.") from None
    return "Calling"


async def _meta_lead(job, account, lead) -> str:
    fields = await channels.fetch_meta_lead(account, job["payload"]["leadgen_id"])
    save_form_lead(account["id"], fields, "Meta ad")
    return "Lead saved"


HANDLERS = {"template": _send_template, "reply": _reply, "call": _call, "meta_lead": _meta_lead}


def save_form_lead(account_id: int, fields: dict, source: str, automate: bool = True) -> int | None:
    lower = {str(k).lower().replace("_", " "): (k, str(v)) for k, v in fields.items() if v}
    phone_key = next((k for k in ("phone number", "phone", "whatsapp number", "mobile", "work phone number", "work phone") if k in lower), None)
    country = accounts.get(account_id)["settings"]["country"]
    phone = leads.clean_phone(lower[phone_key][1], country) if phone_key else None
    if not phone:
        logger.warning("a %s lead had no usable phone number", source)
        return None
    name = next((lower[k][1] for k in ("full name", "name") if k in lower), "")
    name = name or " ".join(lower[k][1] for k in ("first name", "last name") if k in lower)
    details = {k[:40]: v[:300] for low, (k, v) in lower.items() if low != phone_key and low not in ("full name", "name")}
    lead_id, _ = leads.save(account_id, phone, name, source, details)
    if automate:
        new_lead(account_id, lead_id)
    return lead_id


def _finish(job_id: int, state: str, result: str, run_at: int | None = None) -> None:
    with database.connect(write=True) as db:
        db.execute("UPDATE jobs SET state = ?, result = ?, run_at = COALESCE(?, run_at) WHERE id = ?", (state, result[:300], run_at, job_id))


def _next_calling_time(account: dict, phone: str) -> int | None:
    """None if calling is allowed now where the person is, or when it next is. Applies to calls we start."""
    s = account["settings"]
    return world.next_time(phone, s["call_from"], s["call_to"], accounts.agent(account["id"]).tz, now())


def answer(call_id: str, dialled: str, caller: str) -> tuple[int, int, dict] | None:
    """Someone rang one of our numbers. Returns the client, the minutes allowed and the caller, or None to hang up."""
    account_id = database.option("numbers", {}).get(dialled)
    if not account_id:
        logger.warning("nobody owns the number that was called")
        return None
    phone, lead_id = leads.clean_phone(caller), None
    if phone:
        lead_id, _ = leads.save(account_id, phone, "", "Phone call")
    try:
        minutes = money.hold_call(call_id, account_id, accounts.agent(account_id).max_call_minutes, lead_id)
    except money.NoCredits:
        if lead_id:
            leads.change(lead_id, needs_staff=1)
        return None
    return account_id, minutes, {"phone": phone or "", "name": leads.get(account_id, lead_id)["name"] if lead_id else ""}


def _unanswered(job: dict) -> None:
    """The AI couldn't answer, for example because an API ran out of credit. Don't leave the customer waiting."""
    if job["kind"] == "reply":
        leads.change(job["lead_id"], needs_staff=1)


async def run(job: dict) -> None:
    job["payload"] = json.loads(job["payload"])
    try:
        account = accounts.get(job["account_id"])
        lead = leads.get(job["account_id"], job["lead_id"]) if job["lead_id"] else None
        if lead and lead["opted_out"]:
            raise Skip("Asked not to be contacted")
        if job["kind"] == "call" and (later := _next_calling_time(account, lead["phone"])):
            return _finish(job["id"], "pending", "Waiting for calling hours", later)
        _finish(job["id"], "done", await HANDLERS[job["kind"]](job, account, lead))
    except money.NoCredits:
        _unanswered(job)
        _finish(job["id"], "no credits", "Not enough credits")
    except Skip as e:
        _finish(job["id"], "skipped", str(e))
    except channels.SendFailed as e:
        if e.retry and job["attempts"] < 4:
            return _finish(job["id"], "pending", str(e), now() + 30 * 2 ** job["attempts"])
        _unanswered(job)
        _finish(job["id"], "failed", str(e))
        money.refund(f"job:{job['id']}", "Returned: message not sent")
    except Problem as e:
        _finish(job["id"], "failed", str(e))
        money.refund(f"job:{job['id']}", "Returned: message not sent")
    except Exception as e:
        logger.exception("task %s failed", job["id"])
        _unanswered(job)
        _finish(job["id"], "failed", f"Something went wrong ({type(e).__name__}). See the server log.")
        money.refund(f"job:{job['id']}", "Returned: task failed")


async def run_due(limit: int = 10) -> int:
    with database.connect(write=True) as db:
        jobs = [dict(r) for r in db.execute(
            "UPDATE jobs SET state = 'running', attempts = attempts + 1 WHERE id IN"
            " (SELECT id FROM jobs WHERE state = 'pending' AND run_at <= ? ORDER BY kind = 'reply' DESC, run_at LIMIT ?) RETURNING *",
            (now(), limit))]  # fmt: skip
    await asyncio.gather(*(run(j) for j in jobs))
    return len(jobs)


def recover() -> None:
    """After a crash, don't repeat a task that may already have reached the customer."""
    with database.connect(write=True) as db:
        stuck = db.execute("UPDATE jobs SET state = 'failed', result = 'Stopped halfway. Check the chat before sending again.'"
                           " WHERE state = 'running' RETURNING id").fetchall()  # fmt: skip
    for row in stuck:
        money.refund(f"job:{row['id']}", "Returned: task stopped halfway")


async def loop() -> None:
    recover()
    last_sweep = 0
    while True:
        try:
            if now() - last_sweep > 60:
                last_sweep = now()
                money.release_lost_calls()
            worked = await run_due()
        except Exception:
            logger.exception("the task loop hit a problem")
            worked = 0
        await asyncio.sleep(0.2 if worked else 1)
