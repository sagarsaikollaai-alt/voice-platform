"""Everything outside this computer: WhatsApp, Meta lead ads, and Razorpay."""

from __future__ import annotations

import hashlib
import hmac
import os

import httpx

from .accounts import Problem, unseal

GRAPH = "https://graph.facebook.com/" + (os.environ.get("META_API_VERSION") or "v23.0")
RAZORPAY = "https://api.razorpay.com/v1"


class SendFailed(Exception):
    def __init__(self, reason: str, retry: bool = False):
        super().__init__(reason)
        self.retry = retry  # only when we know nothing was sent


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20)


def signed_by(secret: str, body: bytes, signature: str) -> bool:
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(secret) and hmac.compare_digest(expected.encode(), signature.encode())


async def graph(method: str, path: str, token: str, **kwargs) -> dict:
    try:
        async with client() as http:
            r = await http.request(method, f"{GRAPH}/{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise SendFailed("Couldn't reach Meta.", retry=True) from None
    except httpx.HTTPError:
        raise SendFailed("Meta didn't confirm in time, so it may have been sent. Not sent again.") from None
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.is_success and isinstance(body, dict):
        return body
    error = body.get("error", {}) if isinstance(body, dict) else {}
    reason = error.get("error_user_msg") or (error.get("error_data") or {}).get("details") or error.get("message")
    raise SendFailed(f"Meta: {reason or r.status_code}"[:300], retry=r.status_code == 429)


# WhatsApp


def whatsapp_live(account: dict) -> bool:
    return bool(account["wa_phone_id"] and account["wa_token"])


def fill(body: str, name: str) -> str:
    return body.replace("{{1}}", name or "there")


async def send_whatsapp(account: dict, phone: str, *, text: str = "", template: dict | None = None, name: str = "") -> str:
    """Returns Meta's message id."""
    message = {"messaging_product": "whatsapp", "to": phone.lstrip("+")}
    if template:
        content = {"name": template["name"], "language": {"code": template["language"]}}
        if "{{1}}" in template["body"]:
            content["components"] = [{"type": "body", "parameters": [{"type": "text", "text": name or "there"}]}]
        message |= {"type": "template", "template": content}
    else:
        message |= {"type": "text", "text": {"body": text[:4096]}}
    result = await graph("POST", f"{account['wa_phone_id']}/messages", unseal(account["wa_token"]), json=message)
    return result["messages"][0]["id"]


async def check_whatsapp(phone_id: str, waba_id: str, token: str) -> str:
    """Proves this client controls the number, then turns on incoming messages."""
    if not phone_id.isdigit() or not waba_id.isdigit():
        raise Problem("The phone number ID and account ID are both long numbers.")
    try:
        numbers = await graph("GET", f"{waba_id}/phone_numbers", token, params={"fields": "id,display_phone_number", "limit": 100})
        match = next((n for n in numbers.get("data", []) if n["id"] == phone_id), None)
        if not match:
            raise Problem("That phone number ID isn't in that WhatsApp account.")
        await graph("POST", f"{waba_id}/subscribed_apps", token)
    except SendFailed as e:
        raise Problem(str(e)) from None
    return match.get("display_phone_number", "")


async def submit_template(account: dict, template: dict) -> str:
    body = {"type": "BODY", "text": template["body"]}
    if "{{1}}" in template["body"]:
        body["example"] = {"body_text": [["Asha"]]}
    result = await graph(
        "POST", f"{account['wa_waba_id']}/message_templates", unseal(account["wa_token"]),
        json={"name": template["name"], "language": template["language"], "category": template["category"].upper(), "components": [body]},
    )  # fmt: skip
    return str(result.get("status", "PENDING")).lower()


async def template_statuses(account: dict) -> dict[str, tuple[str, str]]:
    result = await graph("GET", f"{account['wa_waba_id']}/message_templates", unseal(account["wa_token"]),
                         params={"fields": "name,status,category", "limit": 200})  # fmt: skip
    return {t["name"]: (t["status"].lower(), t.get("category", "").lower()) for t in result.get("data", [])}


# Meta lead ads


async def check_page(page_id: str, token: str) -> None:
    if not page_id.isdigit():
        raise Problem("The Page ID is a long number.")
    try:
        # Reading lead forms needs a token for this very page.
        await graph("GET", f"{page_id}/leadgen_forms", token, params={"limit": 1})
        await graph("POST", f"{page_id}/subscribed_apps", token, params={"subscribed_fields": "leadgen"})
    except SendFailed as e:
        raise Problem(str(e)) from None


async def fetch_meta_lead(account: dict, leadgen_id: str) -> dict:
    data = await graph("GET", str(int(leadgen_id)), unseal(account["page_token"]), params={"fields": "field_data,campaign_name,ad_name"})
    fields = {f["name"]: ", ".join(map(str, f.get("values", []))) for f in data.get("field_data", [])}
    if data.get("campaign_name"):
        fields["ad campaign"] = data["campaign_name"]
    return fields


# Razorpay


def payments_live() -> bool:
    return bool(os.environ.get("RAZORPAY_KEY_ID") and os.environ.get("RAZORPAY_KEY_SECRET"))


async def razorpay(method: str, path: str, **kwargs) -> dict:
    auth = (os.environ["RAZORPAY_KEY_ID"], os.environ["RAZORPAY_KEY_SECRET"])
    try:
        async with client() as http:
            r = await http.request(method, f"{RAZORPAY}/{path}", auth=auth, **kwargs)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError):
        raise Problem("The payment service didn't answer. Try again in a minute.") from None


# Our own voice account, which every client's calls use


async def voice_credits() -> dict | None:
    """What is left on our ElevenLabs plan, or None if it can't be checked."""
    key = os.environ.get("ELEVEN_API_KEY")
    if not key:
        return None
    base = os.environ.get("ELEVEN_BASE_URL") or "https://api.elevenlabs.io/v1"
    try:
        async with client() as http:
            r = await http.get(f"{base}/user/subscription", headers={"xi-api-key": key})
        r.raise_for_status()
        plan = r.json()
        return {"left": max(0, plan["character_limit"] - plan["character_count"]), "limit": plan["character_limit"]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
