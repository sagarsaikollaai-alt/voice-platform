"""Leads: reading Excel and CSV files, tidy phone numbers, and opt-outs."""

from __future__ import annotations

import csv
import io
import json
import re

import phonenumbers

from . import db as database
from .accounts import Problem
from .db import now

MAX_BYTES, MAX_ROWS = 5_000_000, 5000
PHONE_NAMES = ("phone", "phone number", "phone_number", "mobile", "mobile number", "mobile no", "whatsapp",
               "whatsapp number", "contact", "contact number", "number", "tel", "telephone")  # fmt: skip
NAME_NAMES = ("name", "full name", "full_name", "customer name", "customer", "lead name", "first name", "first_name")
STOP_WORDS = {"stop", "unsubscribe", "opt out", "optout", "stop messages", "band karo", "बंद करो", "إيقاف", "توقف"}


def clean_phone(raw, country: str = "IN") -> str | None:
    """+E.164, or None if it can't be a real number."""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)  # Excel stores long numbers as decimals
    text = re.sub(r"[^\d+]", "", str(raw or ""))
    if text.startswith("00"):
        text = "+" + text[2:]
    for candidate in (text, "+" + text.lstrip("+")):  # the second handles 9198... without a plus
        try:
            number = phonenumbers.parse(candidate, country)
        except phonenumbers.NumberParseException:
            continue
        if phonenumbers.is_valid_number(number):
            return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
    return None


def read_table(filename: str, data: bytes) -> list[list]:
    if len(data) > MAX_BYTES:
        raise Problem("The file is over 5 MB. Split it into smaller files.")
    if filename.lower().endswith(".xlsx"):
        import openpyxl

        try:
            sheet = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets[0]
            rows = []
            for row in sheet.iter_rows(max_row=MAX_ROWS + 2, max_col=30, values_only=True):
                rows.append(list(row))
        except Exception:
            raise Problem("That Excel file can't be read. Save it again as .xlsx or .csv.") from None
    elif filename.lower().endswith(".csv"):
        text = None
        for encoding in ("utf-8-sig", "cp1252"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise Problem("That CSV file can't be read. Save it as CSV UTF-8.")
        try:
            dialect = csv.Sniffer().sniff(text[:4000], ",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = [row[:30] for _, row in zip(range(MAX_ROWS + 2), csv.reader(io.StringIO(text), dialect))]
    else:
        raise Problem("Upload an Excel .xlsx file or a .csv file.")
    rows = [r for r in rows if any(str(c or "").strip() for c in r)]
    if len(rows) < 2:
        raise Problem("The file needs a heading row and at least one lead.")
    if len(rows) > MAX_ROWS + 1:
        raise Problem(f"Upload at most {MAX_ROWS} leads at a time.")
    return rows


def _pick(headings: list[str], names: tuple[str, ...]) -> int | None:
    return next((headings.index(n) for n in names if n in headings), None)


def import_file(account_id: int, filename: str, data: bytes, country: str) -> dict:
    rows = read_table(filename, data)
    headings = [" ".join(str(h or "").lower().replace(".", " ").split()) for h in rows[0]]
    phone_at, name_at = _pick(headings, PHONE_NAMES), _pick(headings, NAME_NAMES)
    if phone_at is None:
        raise Problem("No phone column found. Name the heading “Phone” and upload again.")
    added, ids, bad = 0, [], []
    for line, row in enumerate(rows[1:], start=2):
        row = row + [None] * (len(headings) - len(row))
        phone = clean_phone(row[phone_at], country)
        if not phone:
            bad.append(line)
            continue
        name = str(row[name_at] or "") if name_at is not None else ""
        details = {
            str(rows[0][i])[:40]: str(row[i])[:300]
            for i in range(len(headings))
            if i not in (phone_at, name_at) and headings[i] and row[i] not in (None, "")
        }
        lead_id, new = save(account_id, phone, name, f"File: {filename[:60]}", details)
        ids.append(lead_id)
        added += new
    return {"added": added, "updated": len(set(ids)) - added, "skipped_rows": bad[:20], "skipped": len(bad), "lead_ids": sorted(set(ids))}


def save(account_id: int, phone: str, name: str, source: str, details: dict | None = None) -> tuple[int, bool]:
    """Add a lead, or add details to the one with this number. Never undoes an opt-out."""
    name = " ".join(name.split())[:80]
    with database.connect(write=True) as db:
        old = db.execute("SELECT * FROM leads WHERE account_id = ? AND phone = ?", (account_id, phone)).fetchone()
        if old:
            merged = {**json.loads(old["details"]), **(details or {})}
            db.execute("UPDATE leads SET name = ?, details = ? WHERE id = ?",
                       (name or old["name"], json.dumps(merged, ensure_ascii=False), old["id"]))  # fmt: skip
            return old["id"], False
        cur = db.execute(
            "INSERT INTO leads (account_id, phone, name, source, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (account_id, phone, name, source, json.dumps(details or {}, ensure_ascii=False), now()),
        )
        return cur.lastrowid, True


def _row(row) -> dict:
    return {**dict(row), "details": json.loads(row["details"])}


def get(account_id: int, lead_id: int) -> dict:
    """Always asks for the account too, so one client can't open another's lead."""
    with database.connect() as db:
        row = db.execute("SELECT * FROM leads WHERE id = ? AND account_id = ?", (lead_id, account_id)).fetchone()
    if not row:
        raise KeyError(lead_id)
    return _row(row)


def listing(account_id: int, limit: int = 5000) -> list[dict]:
    with database.connect() as db:
        rows = db.execute(
            "SELECT l.*, (SELECT body FROM chat WHERE lead_id = l.id ORDER BY id DESC LIMIT 1) AS last_text,"
            " (SELECT at FROM chat WHERE lead_id = l.id ORDER BY id DESC LIMIT 1) AS last_at"
            " FROM leads l WHERE account_id = ? ORDER BY COALESCE(last_at, created_at) DESC, id DESC LIMIT ?",
            (account_id, limit),
        ).fetchall()
    return [_row(r) for r in rows]


def change(lead_id: int, **columns) -> None:
    assert set(columns) <= {"name", "details", "status", "opted_out", "needs_staff", "ai_on", "last_in", "chat_from"}
    names = ", ".join(f"{c} = ?" for c in columns)
    with database.connect(write=True) as db:
        db.execute(f"UPDATE leads SET {names} WHERE id = ?", (*columns.values(), lead_id))


def wants_to_stop(text: str) -> bool:
    return " ".join(re.sub(r"[.!,]", " ", text.lower()).split()) in STOP_WORDS
