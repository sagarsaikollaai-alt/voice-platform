"""The website: sign-in, the client dashboard, test calls, and notices from Meta, Google and Razorpay."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

from dotenv import load_dotenv
from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from livekit import api
from pydantic import BaseModel, Field, ValidationError

from engine.config import AgentConfig, list_agents, load_agent
from engine.providers import missing_settings
from engine.receptionist import LANGUAGE_NAMES, VOICE_LANGUAGES
from engine.store import Store
from hub import accounts, brain, channels, flow, leads, money, world
from hub import db as database
from hub.accounts import Problem

load_dotenv()
WEB = Path(__file__).resolve().parent
WORKER = "receptionist"  # must match AGENT_NAME in engine/worker.py
GST = 18  # percent, added to top-ups by clients in India


@asynccontextmanager
async def lifespan(_):
    task = asyncio.create_task(flow.loop())
    yield
    task.cancel()


app = FastAPI(title="Voice platform", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.exception_handler(Problem)
def show_problem(_, e: Problem):
    return JSONResponse({"detail": str(e)}, 400)


@app.exception_handler(KeyError)
def not_found(_, e: KeyError):
    return JSONResponse({"detail": "Not found."}, 404)


@app.middleware("http")
async def guard(request: Request, call_next):
    # A browser names the page a request came from. Refuse changes sent by other websites.
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and not request.url.path.startswith("/hooks/"):
        if urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "This request came from another website."}, 403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


# Sign-in


def signed_in(session: str = Cookie(default="")) -> dict:
    user = accounts.session_user(session) if session else None
    if not user:
        raise HTTPException(401, "Sign in first.")
    return user


def owner(user: dict = Depends(signed_in)) -> dict:
    if not user["owner"]:
        raise HTTPException(403, "Only the platform owner can do this.")
    return user


class Credentials(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)
    business: str = Field(default="", max_length=200)
    country: str = Field(default="IN", max_length=2)
    timezone: str = Field(default="Asia/Kolkata", max_length=60)
    invite: str = Field(default="", max_length=100)


def _start(response: Response, user_id: int) -> dict:
    secure = os.environ.get("PUBLIC_URL", "").startswith("https://")
    response.set_cookie("session", accounts.start_session(user_id), max_age=accounts.SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=secure)  # fmt: skip
    return {"ok": True}


_tries: dict[str, list[float]] = {}


def _slow_down(key: str, limit: int) -> None:
    recent = [t for t in _tries.get(key, []) if t > time.monotonic() - 900]
    if len(recent) >= limit:
        raise HTTPException(429, "Too many tries. Wait 15 minutes.")
    if len(_tries) > 10_000:
        _tries.clear()
    _tries[key] = [*recent, time.monotonic()]


def signups_open() -> bool:
    """Clients join by invitation. On your own computer the first account, the owner's, needs none.

    Online it does, or the first stranger to find the address would own the platform.
    """
    return os.environ.get("SIGNUPS") == "open" or (not os.environ.get("PUBLIC_URL") and accounts.owner_account() is None)


@app.get("/api/invite/{token}")
def see_invite(token: str):
    found = accounts.invited(token)
    if not found:
        raise HTTPException(404, "This invitation has expired or was already used. Ask us for a new one.")
    return {"business": found["business"], "country": found["country"]}


@app.post("/api/signup")
def signup(body: Credentials, request: Request, response: Response):
    _slow_down(f"signup {request.client.host}", 20)  # each sign-up gets free credits
    if not signups_open() and not accounts.invited(body.invite):
        raise Problem("You need an invitation to join. If yours has expired, ask us for a new one.")
    started = _start(response, accounts.signup(body.email, body.password, body.business, body.country, body.timezone))
    accounts.use_invite(body.invite)
    return started


@app.post("/api/login")
def login(body: Credentials, response: Response):
    _slow_down(f"login {body.email.strip().lower()}", 10)
    return _start(response, accounts.login(body.email, body.password))


@app.post("/api/logout")
def logout(response: Response, session: str = Cookie(default="")):
    accounts.end_session(session)
    response.delete_cookie("session")
    return {"ok": True}


# Public website


def _platform_address(request: Request) -> tuple[str, bool]:
    """The clients' address, and whether this request already came to it."""
    address = os.environ.get("PUBLIC_URL", "").rstrip("/")
    return address, bool(address) and urlsplit(address).netloc == request.headers.get("host")


@app.get("/")
def site(request: Request):
    address, on_platform = _platform_address(request)
    if on_platform:
        return RedirectResponse("/app", 303)
    brand, contact = escape(os.environ.get("BRAND") or "Brightlume Voice"), os.environ.get("CONTACT_EMAIL", "")
    html = (WEB / "site.html").read_text(encoding="utf-8").replace("{{brand}}", brand)
    html = html.replace("{{languages}}", "".join(f"<li>{name}</li>" for name in sorted(VOICE_LANGUAGES.values())))
    html = html.replace("{{app}}", escape(f"{address}/app"))
    return HTMLResponse(html.replace("{{contact}}", f'<a href="mailto:{escape(contact)}">{escape(contact)}</a>' if contact else ""))


@app.get("/api/public")
def public_facts():
    clips = sorted((WEB / "static" / "voices").glob("*.mp3"))
    return {
        "countries": sorted(world.COUNTRIES), "signups": signups_open(),
        "clips": [{"name": c.stem.lstrip("0123456789 "), "url": f"/static/voices/{quote(c.name)}"} for c in clips],
    }  # fmt: skip


class Enquiry(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    business: str = Field(min_length=1, max_length=80)
    phone: str = Field(max_length=40)
    email: str = Field(default="", max_length=200)
    need: str = Field(default="", max_length=500)
    agreed: bool = False


@app.post("/api/enquiry")
def enquiry(body: Enquiry, request: Request):
    """Someone on the website wants to work with us. They become a lead in the owner's own account."""
    if not body.agreed:
        raise Problem("Tick the box so we may contact you.")
    if not body.phone.strip().startswith(("+", "00")):
        raise Problem("Start your number with + and your country code, such as +44.")
    if not leads.clean_phone(body.phone):
        raise Problem("Check your phone number. It doesn't look complete.")
    account_id = accounts.owner_account()
    if not account_id:
        raise Problem("We can't take enquiries just yet. Please try again later.")
    _slow_down(f"enquiry {request.client.host}", 5)
    fields = {"full_name": body.name, "phone_number": body.phone, "business": body.business, "email": body.email, "need": body.need}
    flow.save_form_lead(account_id, {k: v for k, v in fields.items() if v.strip()}, "Website")
    return {"ok": True}


# Dashboard


@app.get("/app")
def page(request: Request):
    address, on_platform = _platform_address(request)
    if address and not on_platform and request.url.hostname not in ("localhost", "127.0.0.1"):
        return RedirectResponse(f"{address}/app", 303)
    return FileResponse(WEB / "app.html")


@app.get("/api/state")
def state(user: dict = Depends(signed_in)):
    account_id = user["account_id"]
    account, store = accounts.get(account_id), Store()
    cfg = accounts.agent(account_id)
    with database.connect() as db:
        templates = [dict(r) for r in db.execute("SELECT id, name, language, category, body, status FROM templates WHERE account_id = ? ORDER BY id", (account_id,))]
        waiting = [dict(r) for r in db.execute(
            "SELECT j.id, j.kind, j.why, j.state, j.result, j.run_at, l.name, l.phone FROM jobs j LEFT JOIN leads l ON l.id = j.lead_id"
            " WHERE j.account_id = ? AND j.state IN ('pending', 'running', 'no credits', 'failed') ORDER BY j.state = 'failed', j.run_at LIMIT 50", (account_id,))]  # fmt: skip
    return {
        "email": user["email"], "owner": bool(user["owner"]), "balance": money.balance(account_id),
        "prices": {k: {"label": v["label"], "price": v["price"]} for k, v in money.prices().items()},
        "leads": leads.listing(account_id), "campaigns": flow.campaigns(account_id), "templates": templates, "tasks": waiting,
        "ledger": money.ledger(account_id), "bookings": store.bookings(cfg.id), "messages": store.messages(cfg.id), "calls": store.calls(cfg.id),
        "business": cfg.model_dump(mode="json", exclude={"id", "note"}), "settings": account["settings"],
        "live": {
            "whatsapp": channels.whatsapp_live(account), "meta": bool(account["page_id"] and account["page_token"]),
            "ai": not brain.practice(), "phone": bool(os.environ.get("SIP_OUTBOUND_TRUNK_ID")),
            "calls": not missing_settings(), "payments": channels.payments_live(),
        },
        "google": {"url": f"{os.environ.get('PUBLIC_URL', '').rstrip('/')}/hooks/google/{account_id}", "key": account["google_key"]},
        "public": bool(os.environ.get("PUBLIC_URL")),
        "usd_rate": None if account["settings"]["country"] == "IN" else world.usd_rate(),
        "countries": sorted(world.COUNTRIES), "languages": LANGUAGE_NAMES, "voice_languages": list(VOICE_LANGUAGES),
        "numbers": [n for n, owner_id in database.option("numbers", {}).items() if owner_id == account_id],
    }  # fmt: skip


@app.post("/api/leads/import")
async def import_leads(request: Request, filename: str, agreed: bool = False, user: dict = Depends(signed_in)):
    if not agreed:
        raise Problem("Confirm that these people agreed to hear from the business.")
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > leads.MAX_BYTES:
            raise Problem("The file is over 5 MB. Split it into smaller files.")
    country = accounts.get(user["account_id"])["settings"]["country"]
    return await asyncio.to_thread(leads.import_file, user["account_id"], filename, data, country)


class NewLead(BaseModel):
    name: str = Field(max_length=200)
    phone: str = Field(max_length=40)
    need: str = Field(default="", max_length=300)


@app.post("/api/leads/try")
def try_lead(body: NewLead, user: dict = Depends(signed_in)):
    """Acts like a person filling in an ad form, to try the automation."""
    fields = {"full_name": body.name, "phone_number": body.phone, "need": body.need}
    lead_id = flow.save_form_lead(user["account_id"], fields, "Test ad form")
    if not lead_id:
        raise Problem("Enter a real phone number, with the country code if it's outside your country.")
    return {"id": lead_id}


@app.get("/api/leads/{lead_id}")
def lead_chat(lead_id: int, user: dict = Depends(signed_in)):
    lead = leads.get(user["account_id"], lead_id)
    with database.connect() as db:
        chat = [dict(r) for r in db.execute("SELECT id, direction, author, body, status, at FROM chat WHERE lead_id = ? ORDER BY id DESC LIMIT 200", (lead_id,))][::-1]
    open_until = (lead["last_in"] or 0) + flow.WINDOW
    return {"lead": lead, "chat": chat, "can_write": open_until > database.now() and not lead["opted_out"]}


class LeadChange(BaseModel):
    ai_on: bool | None = None
    needs_staff: bool | None = None
    opted_out: bool | None = None


@app.post("/api/leads/{lead_id}")
def change_lead(lead_id: int, body: LeadChange, user: dict = Depends(signed_in)):
    leads.get(user["account_id"], lead_id)
    changes = body.model_dump(exclude_none=True)
    if changes.get("opted_out") is False:
        raise Problem("Only the customer can opt back in.")
    if changes:
        leads.change(lead_id, **changes)
    return {"ok": True}


@app.delete("/api/leads/{lead_id}")
def delete_lead(lead_id: int, user: dict = Depends(signed_in)):
    leads.get(user["account_id"], lead_id)
    with database.connect(write=True) as db:
        db.execute("DELETE FROM leads WHERE id = ?", (lead_id,))
    return {"ok": True}


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@app.post("/api/leads/{lead_id}/send")
async def staff_reply(lead_id: int, body: Text, user: dict = Depends(signed_in)):
    lead, account = leads.get(user["account_id"], lead_id), accounts.get(user["account_id"])
    if lead["opted_out"]:
        raise Problem("This person asked not to be contacted.")
    if (lead["last_in"] or 0) < database.now() - flow.WINDOW:
        raise Problem("WhatsApp only allows free replies for 24 hours after the customer writes. Send an approved message instead.")
    ref = f"staff:{uuid.uuid4().hex}"
    try:
        if flow.charged(account):
            money.charge(account["id"], "utility", "Staff reply", ref, lead["phone"])
        external = await channels.send_whatsapp(account, lead["phone"], text=body.text) if channels.whatsapp_live(account) else None
    except money.NoCredits:
        raise Problem("Not enough credits. Buy credits first.") from None
    except channels.SendFailed as e:
        money.refund(ref, "Returned: message not sent")
        raise Problem(str(e)) from None
    flow._log_sent(lead, "staff", body.text, external, None)
    leads.change(lead_id, needs_staff=0)
    return {"ok": True}


@app.post("/api/leads/{lead_id}/pretend")
def pretend_customer(lead_id: int, body: Text, user: dict = Depends(signed_in)):
    """Practice mode only: write as the customer, to see how the AI answers."""
    lead = leads.get(user["account_id"], lead_id)
    if channels.whatsapp_live(accounts.get(user["account_id"])):
        raise Problem("WhatsApp is connected, so real messages arrive here instead.")
    flow.incoming(user["account_id"], lead["phone"], lead["name"], body.text, f"practice-{uuid.uuid4().hex}")
    return {"ok": True}


class Campaign(BaseModel):
    name: str = Field(max_length=200)
    channel: str
    lead_ids: list[int] = Field(max_length=5000)
    template: str = ""
    follow_up: bool = False
    agreed: bool = False


@app.post("/api/campaigns")
def new_campaign(body: Campaign, user: dict = Depends(signed_in)):
    return flow.start_campaign(user["account_id"], **body.model_dump())


@app.post("/api/campaigns/{campaign_id}/stop")
def stop_campaign(campaign_id: int, user: dict = Depends(signed_in)):
    flow.stop_campaign(user["account_id"], campaign_id)
    return {"ok": True}


class Template(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9_]{1,60}$")
    language: str = Field(pattern=r"^[a-z]{2}(_[A-Z]{2})?$")
    category: str = Field(pattern=r"^(marketing|utility)$")
    body: str = Field(min_length=1, max_length=1024)


@app.post("/api/templates")
def save_template(body: Template, user: dict = Depends(signed_in)):
    if set(re.findall(r"\{\{.*?\}\}", body.body)) - {"{{1}}"}:
        raise Problem("Use only {{1}}, which becomes the person's name.")
    with database.connect(write=True) as db:
        db.execute(
            "INSERT INTO templates (account_id, name, language, category, body) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (account_id, name) DO UPDATE SET language = excluded.language, category = excluded.category,"
            " body = excluded.body, status = 'not submitted'",
            (user["account_id"], body.name, body.language, body.category, body.body),
        )
    return {"ok": True}


@app.post("/api/templates/{name}/submit")
async def submit_template(name: str, user: dict = Depends(signed_in)):
    account = accounts.get(user["account_id"])
    template = flow.find_template(account["id"], name)
    if not channels.whatsapp_live(account):
        raise Problem("Connect WhatsApp in Settings first.")
    try:
        status = await channels.submit_template(account, template)
    except channels.SendFailed as e:
        raise Problem(str(e)) from None
    with database.connect(write=True) as db:
        db.execute("UPDATE templates SET status = ? WHERE id = ?", (status, template["id"]))
    return {"status": status}


@app.post("/api/templates-refresh")
async def refresh_templates(user: dict = Depends(signed_in)):
    account = accounts.get(user["account_id"])
    if not channels.whatsapp_live(account):
        raise Problem("Connect WhatsApp in Settings first.")
    try:
        found = await channels.template_statuses(account)
    except channels.SendFailed as e:
        raise Problem(str(e)) from None
    with database.connect(write=True) as db:
        for name, (status, category) in found.items():
            # Meta can move a message to the dearer category, which changes its price.
            db.execute("UPDATE templates SET status = ?, category = CASE WHEN ? IN ('marketing', 'utility') THEN ? ELSE category END"
                       " WHERE account_id = ? AND name = ?", (status, category, category, account["id"], name))  # fmt: skip
    return {"ok": True}


class FollowUp(BaseModel):
    hours: float = Field(gt=0, le=720)
    template: str


class Settings(BaseModel):
    instant_whatsapp: bool
    instant_template: str
    instant_call: bool
    follow_ups: list[FollowUp] = Field(max_length=5)
    call_from: int = Field(ge=8, le=20)
    call_to: int = Field(ge=9, le=21)
    country: str = Field(pattern=r"^[A-Z]{2}$")


@app.post("/api/settings")
def save_settings(body: Settings, user: dict = Depends(signed_in)):
    if body.country not in world.COUNTRIES:
        raise Problem("Choose your country.")
    if body.call_from >= body.call_to:
        raise Problem("Calling hours must end after they start.")
    for name in {body.instant_template, *(f.template for f in body.follow_ups)}:
        flow.find_template(user["account_id"], name)
    accounts.update(user["account_id"], settings=body.model_dump_json())
    return {"ok": True}


@app.post("/api/business")
async def save_business(request: Request, user: dict = Depends(signed_in)):
    current = accounts.agent(user["account_id"]).model_dump(mode="json")
    try:
        changes = await request.json()
        merged = {**current, **changes, "id": current["id"], "note": ""}
        for text in ("greeting", "goodbye"):  # a renamed AI or business introduces itself by the new name
            for name in ("agent_name", "business"):
                if changes.get(name) and merged.get(text) == current[text]:
                    renamed = re.sub(rf"\b{re.escape(current[name])}\b", lambda _, new=str(changes[name]): new, current[text])
                    merged[text] = current[text] = renamed
        cfg = AgentConfig.model_validate(merged)
    except (ValidationError, ValueError, TypeError) as e:
        first = e.errors()[0] if isinstance(e, ValidationError) else {"loc": [], "msg": "check the form"}
        raise Problem(f"{' '.join(map(str, first['loc']))}: {first['msg']}") from None
    if cfg.language not in VOICE_LANGUAGES or not set(cfg.other_languages) <= set(LANGUAGE_NAMES):
        raise Problem("Choose languages from the list.")
    if len(cfg.model_dump_json()) > 30_000:
        raise Problem("That's too much text. Shorten the questions or rules.")
    accounts.update(user["account_id"], business=cfg.model_dump_json())
    return {"ok": True}


class WhatsApp(BaseModel):
    phone_id: str = Field(max_length=40)
    waba_id: str = Field(max_length=40)
    token: str = Field(max_length=1000)


@app.post("/api/connect/whatsapp")
async def connect_whatsapp(body: WhatsApp, user: dict = Depends(signed_in)):
    number = await channels.check_whatsapp(body.phone_id.strip(), body.waba_id.strip(), body.token.strip())
    accounts.update(user["account_id"], wa_phone_id=body.phone_id.strip(), wa_waba_id=body.waba_id.strip(), wa_token=accounts.seal(body.token.strip()))
    return {"number": number}


class MetaPage(BaseModel):
    page_id: str = Field(max_length=40)
    token: str = Field(max_length=1000)


@app.post("/api/connect/meta")
async def connect_meta(body: MetaPage, user: dict = Depends(signed_in)):
    await channels.check_page(body.page_id.strip(), body.token.strip())
    accounts.update(user["account_id"], page_id=body.page_id.strip(), page_token=accounts.seal(body.token.strip()))
    return {"ok": True}


@app.post("/api/disconnect/{what}")
def disconnect(what: str, user: dict = Depends(signed_in)):
    columns = {"whatsapp": ("wa_phone_id", "wa_waba_id", "wa_token"), "meta": ("page_id", "page_token")}[what]
    accounts.update(user["account_id"], **dict.fromkeys(columns))
    return {"ok": True}


# Buying credits


class TopUp(BaseModel):
    amount: int = Field(ge=5, le=100_000)  # rupees in India, US dollars elsewhere


@app.post("/api/topup")
async def top_up(body: TopUp, user: dict = Depends(signed_in)):
    if not channels.payments_live():
        raise Problem("Online payment isn't set up yet. Ask us to add credits.")
    if accounts.get(user["account_id"])["settings"]["country"] == "IN":
        if body.amount < 100:
            raise Problem("Buy at least ₹100.")
        currency, credit = "INR", body.amount * 100
        total = credit + credit * GST // 100
    else:
        if body.amount > 2000:
            raise Problem("Buy at most $2,000 at a time.")
        currency, credit, total = "USD", round(body.amount * world.usd_rate() * 100), body.amount * 100
    order = await channels.razorpay("POST", "orders", json={"amount": total, "currency": currency, "receipt": f"acct{user['account_id']}-{uuid.uuid4().hex[:12]}"})
    with database.connect(write=True) as db:
        db.execute("INSERT INTO orders (id, account_id, credit, total, at) VALUES (?, ?, ?, ?, ?)", (order["id"], user["account_id"], credit, total, database.now()))
    return {"order": order["id"], "key": os.environ["RAZORPAY_KEY_ID"], "total": total, "currency": currency}


def paid(order_id: str, amount: int) -> bool:
    with database.connect(write=True) as db:
        order = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order or amount != order["total"]:
            return False
        db.execute("UPDATE orders SET paid = 1 WHERE id = ?", (order_id,))
    money.add_credit(order["account_id"], order["credit"], "Credits bought", f"order:{order_id}")
    return True


class Payment(BaseModel):
    order_id: str = Field(pattern=r"^order_\w+$")
    payment_id: str = Field(pattern=r"^pay_\w+$")
    signature: str


@app.post("/api/topup/confirm")
async def confirm_payment(body: Payment, user: dict = Depends(signed_in)):
    if not channels.signed_by(os.environ.get("RAZORPAY_KEY_SECRET", ""), f"{body.order_id}|{body.payment_id}".encode(), body.signature):
        raise Problem("That payment couldn't be checked.")
    payment = await channels.razorpay("GET", f"payments/{body.payment_id}")
    done = payment.get("status") == "captured" and payment.get("order_id") == body.order_id
    return {"added": done and paid(body.order_id, payment["amount"])}


# Platform owner


@app.get("/api/owner")
async def owner_view(_: dict = Depends(owner)):
    with database.connect() as db:
        clients = [dict(r) for r in db.execute(
            "SELECT a.id, u.email, json_extract(a.business, '$.business') AS business, a.wa_token IS NOT NULL AS whatsapp,"
            " (SELECT COUNT(*) FROM leads WHERE account_id = a.id) AS leads,"
            " (SELECT COALESCE(SUM(paise), 0) FROM ledger WHERE account_id = a.id) AS balance,"
            " (SELECT COALESCE(-SUM(paise), 0) FROM ledger WHERE account_id = a.id AND task != 'topup') AS used"
            " FROM accounts a JOIN users u ON u.account_id = a.id ORDER BY a.id")]  # fmt: skip
        tasks = [dict(r) for r in db.execute(
            "SELECT task, COALESCE(-SUM(paise), 0) AS charged, SUM(cost) AS cost FROM ledger WHERE task != 'topup' AND at > ? GROUP BY task", (database.now() - 30 * 86400,))]  # fmt: skip
    return {"clients": clients, "tasks": tasks, "prices": money.prices(), "trial": database.option("trial", money.TRIAL), "usd_rate": world.usd_rate(), "numbers": database.option("numbers", {}),
            "money": money.summary(), "voice": await channels.voice_credits(), "voice_key": bool(os.environ.get("ELEVEN_API_KEY"))}  # fmt: skip


class Prices(BaseModel):
    prices: dict[str, dict[str, int]]
    trial: int = Field(ge=0, le=100_000)
    usd_rate: float = Field(default=world.USD_RATE, ge=10, le=1000)


@app.post("/api/owner/prices")
def save_prices(body: Prices, _: dict = Depends(owner)):
    clean = {}
    for name, p in body.prices.items():
        if name not in money.DEFAULT_PRICES or not all(0 <= p.get(k, -1) <= 1_000_000 for k in ("price", "cost")):
            raise Problem("Enter prices from 0 upwards.")
        clean[name] = {"price": p["price"], "cost": p["cost"]}
    database.set_option("prices", clean)
    database.set_option("trial", body.trial)
    database.set_option("usd_rate", body.usd_rate)
    return {"ok": True}


class Number(BaseModel):
    phone: str = Field(max_length=40)
    account_id: int | None = None  # empty takes the number away


@app.post("/api/owner/number")
def give_number(body: Number, _: dict = Depends(owner)):
    phone = leads.clean_phone(body.phone)
    if not phone:
        raise Problem("Enter the full number with its country code, such as +1 415 555 0123.")
    numbers = database.option("numbers", {})
    if body.account_id is None:
        numbers.pop(phone, None)
    else:
        accounts.get(body.account_id)
        numbers[phone] = body.account_id
    database.set_option("numbers", numbers)
    return {"phone": phone}


class Invitation(BaseModel):
    business: str = Field(max_length=200)
    country: str = Field(max_length=2)


@app.post("/api/owner/invite")
def invite_client(body: Invitation, request: Request, _: dict = Depends(owner)):
    token = accounts.invite(body.business, body.country)
    address = os.environ.get("PUBLIC_URL", "").rstrip("/") or str(request.base_url).rstrip("/")
    return {"link": f"{address}/app#join={token}", "days": accounts.INVITE_DAYS}


class Gift(BaseModel):
    account_id: int
    rupees: int = Field(ge=1, le=1_000_000)
    note: str = Field(default="", max_length=100)


@app.post("/api/owner/credit")
def give_credit(body: Gift, _: dict = Depends(owner)):
    accounts.get(body.account_id)
    money.add_credit(body.account_id, body.rupees * 100, body.note or "Added by the platform", f"manual:{uuid.uuid4().hex}")
    return {"ok": True}


# Notices from other companies. Each one proves who sent it before we read it.


@app.get("/hooks/meta")
def meta_check(request: Request):
    q, expected = request.query_params, os.environ.get("META_VERIFY_TOKEN", "")
    if expected and hmac.compare_digest(q.get("hub.verify_token", "").encode(), expected.encode()):
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


def _account_by(column: str, value) -> int | None:
    assert column in ("wa_phone_id", "page_id")
    with database.connect() as db:
        row = db.execute(f"SELECT id FROM accounts WHERE {column} = ?", (str(value),)).fetchone()
    return row["id"] if row else None


@app.post("/hooks/meta")
async def meta_notice(request: Request):
    body = await request.body()
    if not channels.signed_by(os.environ.get("META_APP_SECRET", ""), body, request.headers.get("x-hub-signature-256", "").removeprefix("sha256=")):
        raise HTTPException(403, "Bad signature.")
    for entry in json.loads(body).get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if change.get("field") == "messages":
                await asyncio.to_thread(_whatsapp_notice, value)
            elif change.get("field") == "leadgen" and (account_id := _account_by("page_id", value.get("page_id"))):
                with database.connect(write=True) as db:
                    lead = str(int(value["leadgen_id"]))
                    flow.enqueue(db, account_id, "meta_lead", "Meta ad", payload={"leadgen_id": lead}, key=f"meta:{lead}")
    return {"ok": True}


def _whatsapp_notice(value: dict) -> None:
    account_id = _account_by("wa_phone_id", value.get("metadata", {}).get("phone_number_id"))
    if not account_id:
        return
    names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
    for m in value.get("messages", []):
        kind = m.get("type")
        text = {
            "text": lambda: m["text"]["body"],
            "button": lambda: m["button"]["text"],
            "interactive": lambda: next(v["title"] for v in m["interactive"].values() if isinstance(v, dict)),
        }.get(kind, lambda: f"[The customer sent something we can't read here: {kind}]")()
        if kind != "reaction" and (phone := leads.clean_phone("+" + m["from"])):
            flow.incoming(account_id, phone, names.get(m["from"], ""), text, m["id"])
    for s in value.get("statuses", []):
        error = (s.get("errors") or [{}])[0]
        flow.delivery(s["id"], s["status"], error.get("title", ""))


@app.post("/hooks/google/{account_id}")
async def google_lead(account_id: int, request: Request):
    data = await request.json()
    key = accounts.get(account_id)["google_key"]
    if not hmac.compare_digest(str(data.get("google_key", "")).encode(), key.encode()):
        raise HTTPException(403, "Wrong key.")
    fields = {f.get("column_id") or f.get("column_name", ""): f.get("string_value", "") for f in data.get("user_column_data", [])}
    test = bool(data.get("is_test"))
    await asyncio.to_thread(flow.save_form_lead, account_id, fields, "Google Ads test" if test else "Google Ads", not test)
    return {}


@app.post("/hooks/razorpay")
async def razorpay_notice(request: Request):
    body = await request.body()
    if not channels.signed_by(os.environ.get("RAZORPAY_WEBHOOK_SECRET", ""), body, request.headers.get("x-razorpay-signature", "")):
        raise HTTPException(403, "Bad signature.")
    event = json.loads(body)
    if event.get("event") == "payment.captured":
        payment = event["payload"]["payment"]["entity"]
        await asyncio.to_thread(paid, payment.get("order_id") or "", payment["amount"])
    return {"ok": True}


# Browser test calls. A client can call their own agent; the owner can also call the samples.


def callable_agent(agent_id: str, user: dict = Depends(signed_in)) -> AgentConfig:
    if agent_id != f"acct-{user['account_id']}" and (not user["owner"] or agent_id.startswith("acct-")):
        raise HTTPException(404, "No such agent.")
    try:
        return load_agent(agent_id)
    except KeyError:
        raise HTTPException(404, "No such agent.") from None


@app.get("/call")
def call_page():
    return FileResponse(WEB / "call.html")


@app.get("/api/agents")
def agents(user: dict = Depends(signed_in)):
    mine = [accounts.agent(user["account_id"])] + (list_agents() if user["owner"] else [])
    return {
        "missing": missing_settings(),
        "agents": [
            {"id": a.id, "business": a.business, "type": a.business_type, "name": a.agent_name, "note": a.note, "services": [s.name for s in a.services]}
            for a in mine
        ],
    }  # fmt: skip


@app.post("/api/agents/{agent_id}/calls")
def start_call(agent: AgentConfig = Depends(callable_agent), user: dict = Depends(signed_in)):
    if missing := missing_settings():
        raise HTTPException(503, "Add these to .env and restart: " + ", ".join(missing))
    room, minutes = f"{agent.id}-{uuid.uuid4().hex[:12]}", agent.max_call_minutes
    if agent.id == f"acct-{user['account_id']}":
        try:
            minutes = money.hold_call(room, user["account_id"], minutes)
        except money.NoCredits:
            raise Problem("Not enough credits for a call. Buy credits first.") from None
    metadata = json.dumps({"agent_id": agent.id, "minutes": minutes})
    token = (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity("caller")
        .with_ttl(timedelta(minutes=5))  # time to join; it does not cut a call short
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .with_room_config(api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name=WORKER, metadata=metadata)]))
        .to_jwt()
    )
    return {"url": os.environ["LIVEKIT_URL"], "token": token, "call_id": room}


@app.post("/api/agents/{agent_id}/calls/{call_id}/ring")
async def ring_again(call_id: str, agent: AgentConfig = Depends(callable_agent)):
    """Send an agent to a call nobody answered. LiveKit doesn't retry a refused call itself."""
    if not re.fullmatch(re.escape(agent.id) + "-[0-9a-f]{12}", call_id):
        raise HTTPException(404, "No such call.")
    with database.connect() as db:
        hold = db.execute("SELECT minutes, settled FROM call_holds WHERE call_id = ?", (call_id,)).fetchone()
    if agent.id.startswith("acct-") and (not hold or hold["settled"]):
        raise HTTPException(404, "No such call.")
    async with api.LiveKitAPI() as lk:
        rooms = await lk.room.list_rooms(api.ListRoomsRequest(names=[call_id]))
        if not rooms.rooms:
            raise HTTPException(404, "No such call.")
        people = await lk.room.list_participants(api.ListParticipantsRequest(room=call_id))
        if any(p.kind == api.ParticipantInfo.Kind.AGENT for p in people.participants):
            return {"rang": False}
        waiting = await lk.agent_dispatch.list_dispatch(call_id)
        if any(
            job.state.status in (api.JobStatus.JS_PENDING, api.JobStatus.JS_RUNNING)
            for d in waiting
            for job in d.state.jobs
        ):
            return {"rang": False}  # an agent is on its way
        metadata = json.dumps({"agent_id": agent.id, "minutes": hold["minutes"] if hold else agent.max_call_minutes})
        await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(agent_name=WORKER, room=call_id, metadata=metadata))
    return {"rang": True}


@app.get("/api/agents/{agent_id}/activity")
def activity(agent: AgentConfig = Depends(callable_agent)):
    store = Store()
    return {"bookings": store.bookings(agent.id), "messages": store.messages(agent.id), "calls": store.calls(agent.id)}


app.mount("/vendor", StaticFiles(directory=WEB / "vendor"), name="vendor")
app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")
