"""Clients, sign-in, and each client's business details and connections."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet

from engine.config import AgentConfig

from . import db as database
from . import world
from . import money
from .db import now

SESSION_DAYS = 14
DEFAULT_SETTINGS = {
    "instant_whatsapp": True, "instant_template": "welcome_lead", "instant_call": False,
    "follow_ups": [{"hours": 24, "template": "follow_up_1"}, {"hours": 72, "template": "follow_up_2"}],
    "call_from": 10, "call_to": 18, "country": "IN",
}  # fmt: skip
STARTER_TEMPLATES = [
    ("welcome_lead", "Hi {{1}}, thanks for your interest in %s! I'm the AI assistant here. What can I help you with? Reply STOP to opt out."),
    ("follow_up_1", "Hi {{1}}, just checking in from %s. Would you like to book a time or ask a question? Reply STOP to opt out."),
    ("follow_up_2", "Hi {{1}}, this is our last message about your enquiry with %s. Reply any time and we'll help. Reply STOP to opt out."),
]


class Problem(Exception):
    """A mistake to show to the person using the page."""


# Access tokens are encrypted, so a copied database alone doesn't expose them.


def _cipher() -> Fernet:
    if key := os.environ.get("SECRET_KEY"):
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))
    file = database.path().parent / "secret.key"
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
        except FileExistsError:
            pass
    return Fernet(file.read_bytes())


def seal(text: str) -> str:
    return _cipher().encrypt(text.encode()).decode()


def unseal(text: str | None) -> str:
    return _cipher().decrypt(text.encode()).decode() if text else ""


def _hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def _matches(password: str, stored: str) -> bool:
    return hmac.compare_digest(_hash(password, bytes.fromhex(stored.split(":")[0])), stored)


def signup(email: str, password: str, business: str, country: str = "IN", timezone: str = "Asia/Kolkata") -> int:
    email, business = email.strip().lower(), " ".join(business.split())[:80]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise Problem("Enter a valid email address.")
    if not 8 <= len(password) <= 200:
        raise Problem("Use a password of at least 8 characters.")
    if not business:
        raise Problem("Enter the business name.")
    if country not in world.COUNTRIES:
        raise Problem("Choose your country.")
    try:
        ZoneInfo(timezone)
    except (KeyError, ValueError, OSError):
        timezone = "UTC"
    stored = _hash(password)
    with database.connect(write=True) as db:
        if db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise Problem("That email already has an account. Sign in instead.")
        first = not db.execute("SELECT 1 FROM users").fetchone()
        account_id = db.execute(
            "INSERT INTO accounts (business, settings, google_key, created_at) VALUES ('{}', ?, ?, ?)",
            (json.dumps({**DEFAULT_SETTINGS, "country": country}), secrets.token_urlsafe(24), now()),
        ).lastrowid
        db.execute(
            "UPDATE accounts SET business = ? WHERE id = ?",
            (starter_business(account_id, business, country, timezone).model_dump_json(), account_id),
        )
        # Whoever sets the platform up signs up first and owns it.
        user_id = db.execute(
            "INSERT INTO users (account_id, email, password, owner) VALUES (?, ?, ?, ?)",
            (account_id, email, stored, first),
        ).lastrowid
        for name, body in STARTER_TEMPLATES:
            db.execute(
                "INSERT INTO templates (account_id, name, language, category, body) VALUES (?, ?, 'en', 'marketing', ?)",
                (account_id, name, body % business),
            )
    trial = database.option("trial", money.TRIAL)
    if trial:
        money.add_credit(account_id, trial, "Free trial credits", f"trial:{account_id}")
    return user_id


def starter_business(account_id: int, name: str, country: str, timezone: str) -> AgentConfig:
    week = {d: ("10:00", "19:00") for d in ("mon", "tue", "wed", "thu", "fri", "sat")}
    return AgentConfig(
        id=f"acct-{account_id}", business=name, business_type="local business", agent_name="Maya",
        greeting=f"Hi, thanks for calling {name}! I'm Maya, the AI assistant, and this call is transcribed. How can I help?",
        goodbye=f"Thanks for calling {name}. Goodbye!", other_languages=["hi"] if country == "IN" else [], voice_id="cgSgspJ2msm6clMCkdW9",
        timezone=timezone, hours={**week, "sun": None}, services=[{"name": "Consultation", "minutes": 30}],
        max_call_minutes=money.MAX_CALL_MINUTES,
    )  # fmt: skip


_NOBODY = _hash("nobody")


def login(email: str, password: str) -> int:
    with database.connect() as db:
        row = db.execute("SELECT id, password FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
    # Always do the slow check, so timing doesn't reveal which emails exist.
    if not _matches(password[:200], row["password"] if row else _NOBODY) or not row:
        raise Problem("The email or password is wrong.")
    return row["id"]


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with database.connect(write=True) as db:
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
        db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (_digest(token), user_id, now() + SESSION_DAYS * 86400))
    return token


def end_session(token: str) -> None:
    with database.connect(write=True) as db:
        db.execute("DELETE FROM sessions WHERE token = ?", (_digest(token),))


def session_user(token: str) -> dict | None:
    with database.connect() as db:
        row = db.execute(
            "SELECT u.id, u.account_id, u.email, u.owner FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token = ? AND s.expires_at > ?",
            (_digest(token), now()),
        ).fetchone()
    return dict(row) if row else None


def get(account_id: int) -> dict:
    with database.connect() as db:
        row = db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not row:
        raise KeyError(account_id)
    return {**dict(row), "settings": {**DEFAULT_SETTINGS, **json.loads(row["settings"])}}


def agent(account_id: int) -> AgentConfig:
    return AgentConfig.model_validate_json(get(account_id)["business"])


def update(account_id: int, **columns) -> None:
    allowed = {"business", "settings", "wa_phone_id", "wa_waba_id", "wa_token", "page_id", "page_token"}
    assert set(columns) <= allowed
    names = ", ".join(f"{c} = ?" for c in columns)
    try:
        with database.connect(write=True) as db:
            db.execute(f"UPDATE accounts SET {names} WHERE id = ?", (*columns.values(), account_id))
    except database.sqlite3.IntegrityError:
        raise Problem("That number or page is already connected to another client.") from None


# Invitations: clients can't sign up on their own, the owner sends each one a link

INVITE_DAYS = 7


def _invite_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite(business: str, country: str) -> str:
    business = " ".join(business.split())[:80]
    if not business:
        raise Problem("Enter the business name.")
    if country not in world.COUNTRIES:
        raise Problem("Choose the client's country.")
    token = secrets.token_urlsafe(24)
    waiting = {k: v for k, v in database.option("invites", {}).items() if v["until"] > now()}
    waiting[_invite_key(token)] = {"business": business, "country": country, "until": now() + INVITE_DAYS * 86400}
    database.set_option("invites", waiting)
    return token


def invited(token: str) -> dict | None:
    found = database.option("invites", {}).get(_invite_key(token))
    return found if found and found["until"] > now() else None


def use_invite(token: str) -> None:
    waiting = database.option("invites", {})
    waiting.pop(_invite_key(token), None)
    database.set_option("invites", waiting)


def owner_account() -> int | None:
    with database.connect() as db:
        row = db.execute("SELECT account_id FROM users WHERE owner = 1 ORDER BY id LIMIT 1").fetchone()
    return row["account_id"] if row else None
