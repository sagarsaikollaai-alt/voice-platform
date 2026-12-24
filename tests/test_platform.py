"""The platform: money, separate clients, automation, and notices from other companies."""

import hashlib
import hmac
import io
import json
import threading
import time

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

from engine.receptionist import Receptionist, build_instructions
from hub import accounts, brain, channels, flow, leads, money, world
from hub import db as database
from web import server


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "t.db"))
    for name in ("ANTHROPIC_API_KEY", "PROVIDERS", "PUBLIC_URL", "SIGNUPS", "SECRET_KEY", "SIP_OUTBOUND_TRUNK_ID", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SIGNUPS", "open")
    monkeypatch.setenv("META_APP_SECRET", "app-secret")
    monkeypatch.setenv("META_VERIFY_TOKEN", "verify-me")
    server._tries.clear()


def join(email, business="Glow Salon"):
    client = TestClient(server.app)
    assert client.post("/api/signup", json={"email": email, "password": "long enough", "business": business}).status_code == 200
    return client


@pytest.fixture
def owner():
    return join("owner@example.com", "Owner Co")


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        t = int(time.time())

        def __call__(self):
            return self.t

    clock = Clock()
    for module in (database, flow, money, leads, accounts):
        monkeypatch.setattr(module, "now", clock)
    return clock


@pytest.fixture
def web(monkeypatch):
    """Stands in for Meta and Razorpay. Returns the requests it received."""

    class Web:
        def __init__(self):
            self.sent, self.answers, self.n = [], {}, 0

        def handle(self, request):
            self.sent.append(request)
            for part, answer in self.answers.items():
                if part in str(request.url):
                    return answer(request) if callable(answer) else httpx.Response(200, json=answer)
            self.n += 1
            return httpx.Response(200, json={"messages": [{"id": f"wamid.{self.n}"}]})

        def messages(self):
            return [json.loads(r.content) for r in self.sent if r.url.path.endswith("/messages")]

    web = Web()
    monkeypatch.setattr(channels, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(web.handle)))
    return web


def go_live(account_id=1, phone_id="111"):
    accounts.update(account_id, wa_phone_id=phone_id, wa_waba_id="222", wa_token=accounts.seal("token"))


async def work():
    while await flow.run_due():
        pass


def signed(client, path, data, secret="app-secret", header="x-hub-signature-256", prefix="sha256="):
    body = json.dumps(data).encode()
    return client.post(path, content=body, headers={header: prefix + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()})


def whatsapp_message(text, number="919876543210", phone_id="111", mid="wamid.in1"):
    value = {"metadata": {"phone_number_id": phone_id}, "contacts": [{"wa_id": number, "profile": {"name": "Asha"}}],
             "messages": [{"from": number, "id": mid, "type": "text", "text": {"body": text}}]}  # fmt: skip
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": value}]}]}


def chat(lead_id=1):
    with database.connect() as db:
        return [(r["author"], r["status"], r["body"]) for r in db.execute("SELECT * FROM chat WHERE lead_id = ? ORDER BY id", (lead_id,))]


def jobs(where="1"):
    with database.connect() as db:
        return [dict(r) for r in db.execute(f"SELECT * FROM jobs WHERE {where} ORDER BY id")]


# Money


def test_credits_cannot_be_overspent_at_the_same_moment(owner):
    accounts_start = money.balance(1)
    assert accounts_start == 10000
    results = []

    def spend(i):
        try:
            money.charge(1, "chat", "x", f"t{i}")
            results.append(True)
        except money.NoCredits:
            results.append(False)

    threads = [threading.Thread(target=spend, args=(i,)) for i in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 10 and money.balance(1) == 0


def test_repeats_never_charge_or_refund_twice(owner):
    for _ in range(3):
        money.charge(1, "marketing", "x", "job:9")
    assert money.balance(1) == 9800
    for _ in range(3):
        money.refund("job:9", "back")
    assert money.balance(1) == 10000


@pytest.mark.parametrize("seconds,charged", [(0, 0), (5, 1000), (60, 1000), (61, 2000), (9999, 5000)])
def test_a_call_is_charged_by_the_started_minute(owner, seconds, charged):
    assert money.hold_call("c", 1, 10) == 5 and money.balance(1) == 5000
    money.settle_call("c", seconds)
    money.settle_call("c", seconds)
    assert money.balance(1) == 10000 - charged


def test_a_call_is_limited_by_the_balance_and_lost_calls_are_returned(owner, clock):
    money.charge(1, "chat", "x", "a")
    database.set_option("prices", {"call": {"price": 4000, "cost": 260}})
    assert money.hold_call("c", 1, 5) == 2 and money.balance(1) == 1000
    with pytest.raises(money.NoCredits):
        money.hold_call("d", 1, 5)
    clock.t += 3600
    money.release_lost_calls()
    assert money.balance(1) == 9000


async def test_running_out_stops_tasks_and_a_top_up_resumes_them(owner, web):
    go_live()
    money.charge(1, "chat", "x", "x1")
    with database.connect(write=True) as db:
        money._add(db, 1, -8900, "chat", "spent", "x2")
    for i in range(3):
        leads.save(1, f"+91987654321{i}", "", "t")
    flow.start_campaign(1, "c", "whatsapp", [1, 2, 3], "welcome_lead", False, True)
    await work()
    assert money.balance(1) == 100 and web.messages() == [] and {j["state"] for j in jobs()} == {"no credits"}
    owner.post("/api/owner/credit", json={"account_id": 1, "rupees": 100})
    await work()
    assert len(web.messages()) == 3 and money.balance(1) == 100 + 10000 - 600


# Separate clients


def test_a_client_cannot_reach_another_clients_data(owner):
    other = join("two@example.com", "Two Co")
    lead_id, _ = leads.save(1, "+919876543210", "Secret", "t")
    campaign = flow.start_campaign(1, "c", "whatsapp", [lead_id], "welcome_lead", False, True)["id"]
    for method, path, body in [
        ("GET", f"/api/leads/{lead_id}", None), ("POST", f"/api/leads/{lead_id}", {"ai_on": False}), ("DELETE", f"/api/leads/{lead_id}", None),
        ("POST", f"/api/leads/{lead_id}/send", {"text": "x"}), ("POST", f"/api/leads/{lead_id}/pretend", {"text": "x"}),
        ("POST", f"/api/campaigns/{campaign}/stop", {}), ("GET", "/api/agents/acct-1/activity", None), ("POST", "/api/agents/acct-1/calls", None),
        ("POST", "/api/agents/salon/calls", None),
    ]:  # fmt: skip
        assert other.request(method, path, json=body).status_code == 404, path
    for path in ("/api/owner", "/api/owner/credit", "/api/owner/prices"):
        assert other.request("GET" if path == "/api/owner" else "POST", path, json={"account_id": 2, "rupees": 9, "prices": {}, "trial": 0}).status_code == 403
    r = other.post("/api/campaigns", json={"name": "x", "channel": "whatsapp", "lead_ids": [lead_id], "template": "welcome_lead", "agreed": True})
    assert r.status_code == 400
    assert "Secret" not in other.get("/api/state").text and other.get("/api/state").json()["leads"] == []


def test_two_clients_cannot_connect_the_same_number(owner):
    join("two@example.com")
    go_live(1)
    with pytest.raises(accounts.Problem):
        go_live(2)


def test_connecting_needs_a_token_that_controls_the_number(owner, web):
    web.answers["phone_numbers"] = {"data": [{"id": "999", "display_phone_number": "+91 1"}]}
    body = {"phone_id": "111", "waba_id": "222", "token": "tok-secret"}
    assert owner.post("/api/connect/whatsapp", json=body).status_code == 400
    assert not channels.whatsapp_live(accounts.get(1))
    assert owner.post("/api/connect/whatsapp", json={**body, "phone_id": "999"}).json() == {"number": "+91 1"}
    assert "tok-secret" not in owner.get("/api/state").text and "tok-secret" not in accounts.get(1)["wa_token"]


# Sign-in


def test_sign_in(owner):
    assert owner.get("/api/state").json()["owner"] is True
    other = join("two@example.com")
    assert other.get("/api/state").json()["owner"] is False
    other.post("/api/logout")
    assert other.get("/api/state").status_code == 401
    bad = {"email": "two@example.com", "password": "wrong password"}
    assert [other.post("/api/login", json=bad).status_code for _ in range(11)] == [400] * 10 + [429]


def test_other_websites_cannot_send_changes(owner):
    r = owner.post("/api/logout", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and owner.get("/api/state").status_code == 200


# Leads


def excel(rows):
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


def test_excel_upload(owner):
    rows = [["Name", "Mobile No.", "Budget"], ["Asha", 9876543210, 5000], ["Ravi", "+91 98765 43211", None], ["Asha K", "09876543210", 6000], ["Bad", "123", 1]]
    r = owner.post("/api/leads/import?filename=a.xlsx&agreed=true", content=excel(rows)).json()
    assert (r["added"], r["updated"], r["skipped"], r["skipped_rows"]) == (2, 0, 1, [5])
    found = {x["phone"]: x for x in owner.get("/api/state").json()["leads"]}
    assert found["+919876543210"]["name"] == "Asha K" and found["+919876543210"]["details"] == {"Budget": "6000"}


@pytest.mark.parametrize("name,data", [("a.csv", b"\xef\xbb\xbfName;Phone\nAsha;9876543210\n"), ("a.csv", b"phone\n919876543210\n")])
def test_csv_upload(owner, name, data):
    assert owner.post(f"/api/leads/import?filename={name}&agreed=true", content=data).json()["added"] == 1


@pytest.mark.parametrize("name,data,agreed", [("a.xlsx", b"junk", True), ("a.pdf", b"x", True), ("a.csv", b"Name,City\nA,B", True), ("a.csv", b"Phone\n9876543210", False)])
def test_bad_uploads_are_explained(owner, name, data, agreed):
    r = owner.post(f"/api/leads/import?filename={name}&agreed={agreed}", content=data)
    assert r.status_code == 400 and len(r.json()["detail"]) > 20


# Automation


async def test_ad_lead_to_booking_in_practice_mode(owner, clock):
    owner.post("/api/leads/try", json={"name": "Asha", "phone": "9876543210", "need": "Haircut"})
    await work()
    assert chat()[0][:2] == ("campaign", "practice") and "Hi Asha" in chat()[0][2]
    assert len(jobs("state = 'pending' AND why = 'Follow-up'")) == 2
    owner.post("/api/leads/1/pretend", json={"text": "yes please book"})
    clock.t += 3
    await work()
    state = owner.get("/api/state").json()
    assert state["bookings"][0]["phone"] == "+919876543210" and state["leads"][0]["status"] == "booked"
    assert {j["result"] for j in jobs("why = 'Follow-up'")} == {"Customer replied"}
    assert state["balance"] == 10000 - 200 - 1000


async def test_follow_ups_go_out_on_time_and_only_once(owner, web, clock):
    go_live()
    flow.save_form_lead(1, {"PHONE_NUMBER": "+919876543210", "FULL_NAME": "Asha"}, "Google Ads")
    flow.save_form_lead(1, {"PHONE_NUMBER": "+919876543210", "FULL_NAME": "Asha"}, "Google Ads")
    names = lambda: [m["template"]["name"] for m in web.messages()]  # noqa: E731
    await work()
    assert names() == ["welcome_lead"]
    clock.t += 23 * 3600
    await work()
    assert len(names()) == 1
    clock.t += 2 * 3600
    await work()
    clock.t += 48 * 3600
    await work()
    assert names() == ["welcome_lead", "follow_up_1", "follow_up_2"]
    first = web.messages()[0]
    assert first["to"] == "919876543210" and first["template"]["components"][0]["parameters"][0]["text"] == "Asha"


async def test_stop_ends_all_contact(owner, web, clock):
    go_live()
    flow.save_form_lead(1, {"phone_number": "9876543210"}, "Meta ad")
    await work()
    assert signed(owner, "/hooks/meta", whatsapp_message("STOP.")).status_code == 200
    clock.t += 100 * 3600
    await work()
    assert len(web.messages()) == 1
    r = owner.post("/api/campaigns", json={"name": "x", "channel": "whatsapp", "lead_ids": [1], "template": "welcome_lead", "agreed": True})
    assert r.status_code == 400
    assert owner.post("/api/leads/1", json={"opted_out": False}).status_code == 400
    leads.save(1, "+919876543210", "Again", "File")
    assert leads.get(1, 1)["opted_out"] == 1


async def test_a_real_whatsapp_chat_is_answered_once_and_charged_once(owner, web, clock):
    go_live()
    for _ in range(3):  # Meta repeats notices
        signed(owner, "/hooks/meta", whatsapp_message("What is the price?"))
    clock.t += 3
    await work()
    signed(owner, "/hooks/meta", whatsapp_message("ok", mid="wamid.in2"))
    signed(owner, "/hooks/meta", whatsapp_message("thanks", mid="wamid.in3"))
    clock.t += 3
    await work()
    assert [m["type"] for m in web.messages()] == ["text", "text"]
    assert money.balance(1) == 9000 and leads.get(1, 1)["name"] == "Asha"


async def test_failed_messages_return_the_credits(owner, web):
    go_live()
    leads.save(1, "+919876543210", "A", "t")
    web.answers["messages"] = lambda r: httpx.Response(400, json={"error": {"message": "Template not approved"}})
    flow.start_campaign(1, "c", "whatsapp", [1], "welcome_lead", False, True)
    await work()
    assert money.balance(1) == 10000 and "not approved" in flow.campaigns(1)[0]["problem"] and chat() == []


async def test_undelivered_messages_return_the_credits(owner, web):
    go_live()
    leads.save(1, "+919876543210", "A", "t")
    flow.start_campaign(1, "c", "whatsapp", [1], "welcome_lead", False, True)
    await work()
    assert money.balance(1) == 9800
    for status in ("delivered", "sent", "failed", "failed"):
        value = {"metadata": {"phone_number_id": "111"}, "statuses": [{"id": "wamid.1", "status": status, "errors": [{"title": "Number not on WhatsApp"}]}]}
        signed(owner, "/hooks/meta", {"entry": [{"changes": [{"field": "messages", "value": value}]}]})
    assert money.balance(1) == 10000 and chat()[0][1] == "failed"


async def test_timeouts_are_not_sent_twice_but_busy_is_retried(owner, web, clock):
    go_live()
    leads.save(1, "+919876543210", "A", "t")

    def timeout(request):
        raise httpx.ReadTimeout("slow")

    web.answers["messages"] = timeout
    flow.start_campaign(1, "c", "whatsapp", [1], "welcome_lead", False, True)
    await work()
    assert jobs()[0]["state"] == "failed" and len(web.messages()) == 1
    web.answers["messages"] = lambda r: httpx.Response(429, json={"error": {"message": "busy"}})
    flow.start_campaign(1, "d", "whatsapp", [1], "welcome_lead", False, True)
    await work()
    assert jobs()[1]["state"] == "pending"
    web.answers.clear()
    clock.t += 3600
    await work()
    assert jobs()[1]["state"] == "done" and money.balance(1) == 9800


async def test_stopping_a_campaign_stops_its_follow_ups(owner, web, clock):
    go_live()
    leads.save(1, "+919876543210", "A", "t")
    c = flow.start_campaign(1, "c", "whatsapp", [1], "welcome_lead", True, True)["id"]
    await work()
    owner.post(f"/api/campaigns/{c}/stop", json={})
    clock.t += 100 * 3600
    await work()
    assert len(web.messages()) == 1


async def test_calls_wait_for_calling_hours_and_need_a_phone_line(owner, clock, monkeypatch):
    leads.save(1, "+919876543210", "A", "t")
    monkeypatch.setattr(flow, "_next_calling_time", lambda a, p: clock.t + 500)
    flow.start_campaign(1, "c", "call", [1], "", False, True)
    await work()
    assert jobs()[0]["state"] == "pending" and jobs()[0]["run_at"] == clock.t + 500


async def test_phone_calls_hold_credits_and_settle_when_they_end(owner, monkeypatch):
    leads.save(1, "+919876543210", "Asha", "t")
    monkeypatch.setenv("SIP_OUTBOUND_TRUNK_ID", "ST_x")
    monkeypatch.setattr(flow, "_next_calling_time", lambda a, p: None)
    sent = []

    class FakeLiveKit:
        agent_dispatch = property(lambda self: self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def create_dispatch(self, r):
            sent.append(r)

    from livekit import api

    monkeypatch.setattr(api, "LiveKitAPI", FakeLiveKit)
    flow.start_campaign(1, "c", "call", [1], "", True, True)
    await work()
    data = json.loads(sent[0].metadata)
    assert data["phone"] == "+919876543210" and data["minutes"] == 5 and money.balance(1) == 5000
    flow.call_finished(sent[0].room, 70, "Call ended by agent")
    assert money.balance(1) == 8000 and jobs()[0]["result"] == "Call ended by agent, 70 s"
    assert {j["result"] for j in jobs("why = 'Follow-up'")} == {"Spoke on the phone"}
    flow.stop_contact(sent[0].room)
    assert leads.get(1, 1)["opted_out"] == 1


def test_restart_does_not_repeat_a_half_done_task(owner):
    leads.save(1, "+919876543210", "A", "t")
    flow.start_campaign(1, "c", "whatsapp", [1], "welcome_lead", False, True)
    with database.connect(write=True) as db:
        db.execute("UPDATE jobs SET state = 'running'")
    money.charge(1, "marketing", "x", "job:1")
    flow.recover()
    assert jobs()[0]["state"] == "failed" and money.balance(1) == 10000


# Notices


def test_notices_must_prove_who_sent_them(owner):
    assert owner.get("/hooks/meta?hub.verify_token=verify-me&hub.challenge=42").text == "42"
    assert owner.get("/hooks/meta?hub.verify_token=no&hub.challenge=42").status_code == 403
    assert signed(owner, "/hooks/meta", whatsapp_message("hi"), secret="wrong").status_code == 403
    assert signed(owner, "/hooks/razorpay", {}, secret="", header="x-razorpay-signature", prefix="").status_code == 403
    assert owner.post("/hooks/google/1", json={"google_key": "wrong"}).status_code == 403


def test_meta_notices_are_refused_when_no_secret_is_set(owner, monkeypatch):
    monkeypatch.delenv("META_APP_SECRET")
    assert signed(owner, "/hooks/meta", whatsapp_message("hi"), secret="").status_code == 403


async def test_meta_and_google_leads_arrive(owner, web):
    go_live()
    accounts.update(1, page_id="777", page_token=accounts.seal("page"))
    web.answers["/555"] = {"campaign_name": "Diwali", "field_data": [{"name": "full_name", "values": ["Asha"]}, {"name": "phone_number", "values": ["+919876543210"]}, {"name": "budget", "values": ["5000"]}]}
    notice = {"object": "page", "entry": [{"changes": [{"field": "leadgen", "value": {"leadgen_id": "555", "page_id": "777"}}]}]}
    signed(owner, "/hooks/meta", notice)
    signed(owner, "/hooks/meta", notice)
    await work()
    lead = leads.get(1, 1)
    assert lead["name"] == "Asha" and lead["details"] == {"budget": "5000", "ad campaign": "Diwali"} and len(web.messages()) == 1
    form = {"google_key": accounts.get(1)["google_key"], "user_column_data": [{"column_id": "FULL_NAME", "string_value": "Ravi"}, {"column_id": "PHONE_NUMBER", "string_value": "+919876543211"}]}
    assert owner.post("/hooks/google/1", json={**form, "is_test": True}).status_code == 200
    await work()
    assert len(web.messages()) == 1 and leads.get(1, 2)["name"] == "Ravi"
    owner.post("/hooks/google/1", json=form)
    await work()
    assert len(web.messages()) == 2


def test_paying_adds_credits_once(owner, web, monkeypatch):
    for k, v in (("RAZORPAY_KEY_ID", "id"), ("RAZORPAY_KEY_SECRET", "sec"), ("RAZORPAY_WEBHOOK_SECRET", "hook")):
        monkeypatch.setenv(k, v)
    web.answers["/orders"] = {"id": "order_1"}
    web.answers["/payments/"] = {"status": "captured", "order_id": "order_1", "amount": 118000}
    assert owner.post("/api/topup", json={"amount": 1000}).json()["total"] == 118000
    good = hmac.new(b"sec", b"order_1|pay_1", hashlib.sha256).hexdigest()
    body = {"order_id": "order_1", "payment_id": "pay_1", "signature": good}
    assert owner.post("/api/topup/confirm", json={**body, "signature": "0" * 64}).status_code == 400
    assert owner.post("/api/topup/confirm", json=body).json() == {"added": True}
    owner.post("/api/topup/confirm", json=body)

    def notice(amount):
        event = {"event": "payment.captured", "payload": {"payment": {"entity": {"order_id": "order_1", "amount": amount}}}}
        assert signed(owner, "/hooks/razorpay", event, "hook", "x-razorpay-signature", "").status_code == 200

    notice(118000)
    notice(100)
    assert money.balance(1) == 10000 + 100000


# The AI


def test_history_always_starts_and_ends_with_the_customer(owner):
    lead_id, _ = leads.save(1, "+919876543210", "A", "t")
    lead = leads.get(1, lead_id)
    flow._log_sent(lead, "campaign", "Hi A", None, None)
    flow.incoming(1, lead["phone"], "", "hello", "m1")
    flow.incoming(1, lead["phone"], "", "price?", "m2")
    assert brain.history(lead_id) == [{"role": "user", "content": "[We first sent: Hi A]\n\nhello\nprice?"}]


async def test_claude_chat_uses_tools_and_hands_over_refusals(owner, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    from anthropic.types import TextBlock, ToolUseBlock

    asked = []

    class Answer:
        def __init__(self, reason, *content):
            self.stop_reason, self.content = reason, list(content)

    answers = [
        Answer("tool_use", ToolUseBlock(type="tool_use", id="t1", name="save_details", input={"details": [{"label": "name", "value": "Asha"}, {"label": "budget", "value": "5000"}]})),
        Answer("end_turn", TextBlock(type="text", text="Got it, Asha!")),
        Answer("refusal"),
    ]

    class FakeClaude:
        def __init__(self, **_):
            self.messages = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def create(self, **request):
            asked.append(json.loads(json.dumps(request, default=lambda b: b.model_dump())))
            return answers.pop(0)

    monkeypatch.setattr(brain, "AsyncAnthropic", FakeClaude)
    lead_id, _ = leads.save(1, "+919876543210", "", "t")
    flow.incoming(1, "+919876543210", "", "I'm Asha, budget 5000", "m1")
    assert await brain.reply(accounts.agent(1), leads.get(1, lead_id)) == "Got it, Asha!"
    lead = leads.get(1, lead_id)
    assert lead["name"] == "Asha" and lead["details"]["budget"] == "5000"
    assert [m["role"] for m in asked[1]["messages"]] == ["user", "assistant", "user"]
    assert "colleague" in await brain.reply(accounts.agent(1), lead) and leads.get(1, lead_id)["needs_staff"] == 1


def test_only_calls_we_start_get_outbound_instructions(owner):
    from datetime import datetime

    cfg = accounts.agent(1)
    calling = {"name": "Asha", "phone": "+919876543210"}
    assert "You called Asha on +919876543210" in build_instructions(cfg, datetime.now(cfg.tz), calling)
    tools = lambda agent: {t.info.name for t in agent.tools}  # noqa: E731
    assert "stop_contact" in tools(Receptionist(cfg, None, "c", calling=calling))
    assert "stop_contact" not in tools(Receptionist(cfg, None, "c"))
    assert "You called" not in build_instructions(cfg, datetime.now(cfg.tz))


def test_settings_and_business_are_checked(owner):
    settings = owner.get("/api/state").json()["settings"]
    assert owner.post("/api/settings", json={**settings, "call_from": 18, "call_to": 10}).status_code == 400
    assert owner.post("/api/settings", json={**settings, "instant_template": "nope"}).status_code == 400
    assert owner.post("/api/settings", json=settings).status_code == 200
    assert owner.post("/api/business", json={"services": []}).status_code == 400
    assert owner.post("/api/business", json={"id": "acct-9", "agent_name": "Riya"}).status_code == 200
    assert (accounts.agent(1).id, accounts.agent(1).agent_name) == ("acct-1", "Riya")
    assert "I'm Riya" in accounts.agent(1).greeting
    assert owner.post("/api/templates", json={"name": "a", "language": "en", "category": "utility", "body": "Hi {{2}}"}).status_code == 400


def test_a_full_size_file_can_all_be_contacted(owner):
    rows = "Phone\n" + "\n".join(str(9000000000 + i) for i in range(5000))
    assert owner.post("/api/leads/import?filename=a.csv&agreed=true", content=rows.encode()).json()["added"] == 5000
    ids = [x["id"] for x in owner.get("/api/state").json()["leads"]]
    body = {"name": "Big", "channel": "whatsapp", "lead_ids": ids, "template": "welcome_lead", "agreed": True}
    assert owner.post("/api/campaigns", json=body).json()["leads"] == 5000


# Other countries


def test_calling_hours_follow_the_persons_clock():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    kolkata, california = ZoneInfo("Asia/Kolkata"), ZoneInfo("America/Los_Angeles")
    noon_in_india = int(datetime(2026, 12, 23, 12, tzinfo=kolkata).timestamp())
    assert world.next_time("+919876543210", 10, 18, kolkata, noon_in_india) is None
    later = datetime.fromtimestamp(world.next_time("+14155550123", 10, 18, kolkata, noon_in_india), california)
    assert (later.day, later.hour, later.minute) == (23, 10, 0)
    for phone in ("+61412345678", "+79161234567", "+5511987654321", "nonsense"):  # wide countries still get a time
        at = world.next_time(phone, 10, 18, kolkata, noon_in_india)
        assert at is None or 0 < at - noon_in_india <= 2 * 86400


@pytest.mark.parametrize("country", [*world.WHATSAPP, "AU", "NG", None])
def test_no_country_is_sold_at_a_loss(owner, country):
    for task in money.DEFAULT_PRICES:
        rate = money.rate_for(task, country)
        assert rate["price"] > rate["cost"] * 1.4, task


async def test_messages_abroad_cost_more_and_us_marketing_is_not_sent(owner, web):
    go_live()
    leads.save(1, "+4915112345678", "Jonas", "t")
    leads.save(1, "+14155550123", "Dana", "t")
    leads.save(1, "+14165550123", "Kim", "t")  # Canada shares +1 but does receive them
    flow.start_campaign(1, "c", "whatsapp", [1], "welcome_lead", False, True)
    await work()
    german = 10000 - money.balance(1)
    assert german == money.rate_for("marketing", "DE")["price"] > 2000
    flow.start_campaign(1, "c", "whatsapp", [2, 3], "welcome_lead", False, True)
    await work()
    assert [m["to"] for m in web.messages()] == ["4915112345678", "14165550123"]
    assert "US numbers" in jobs("lead_id = 2")[0]["result"]


def test_signing_up_from_another_country(owner):
    client = TestClient(server.app)
    body = {"email": "uk@example.com", "password": "long enough", "business": "Leeds Dental", "country": "GB", "timezone": "Europe/London"}
    assert client.post("/api/signup", json={**body, "country": "XX"}).status_code == 400
    assert client.post("/api/signup", json=body).status_code == 200
    state = client.get("/api/state").json()
    assert state["usd_rate"] == 90 and state["business"]["timezone"] == "Europe/London"
    assert client.post("/api/leads/try", json={"name": "A", "phone": "07911 123456"}).status_code == 200
    assert client.get("/api/state").json()["leads"][0]["phone"] == "+447911123456"


def test_clients_abroad_pay_in_dollars_without_gst(web, monkeypatch, owner):
    for k, v in (("RAZORPAY_KEY_ID", "id"), ("RAZORPAY_KEY_SECRET", "sec")):
        monkeypatch.setenv(k, v)
    settings = owner.get("/api/state").json()["settings"]
    owner.post("/api/settings", json={**settings, "country": "GB"})
    web.answers["/orders"] = {"id": "order_9"}
    assert owner.post("/api/topup", json={"amount": 25}).json()["total"] == 2500
    assert json.loads(web.sent[0].content)["currency"] == "USD"
    assert server.paid("order_9", 2500) and money.balance(1) == 10000 + 25 * 90 * 100


def test_incoming_calls_reach_the_right_client(owner):
    join("two@example.com", "Two Co")
    assert owner.post("/api/owner/number", json={"phone": "+44 20 7946 0958", "account_id": 2}).json() == {"phone": "+442079460958"}
    account_id, minutes, caller = flow.answer("in-1", "+442079460958", "+447911123456")
    assert (account_id, minutes, caller["phone"]) == (2, 5, "+447911123456") and money.balance(2) == 5000
    flow.call_finished("in-1", 61, "Call ended by caller")
    assert money.balance(2) == 8000 and money.balance(1) == 10000
    assert flow.answer("in-2", "+442079460959", "+447911123456") is None
    assert flow.answer("in-3", "+442079460958", "anonymous")[2]["phone"] == ""  # hidden numbers still get answered


def test_the_website_shows_the_brand_and_sells_nothing(owner, monkeypatch):
    monkeypatch.setenv("BRAND", "<Acme> & Co")
    page = TestClient(server.app).get("/").text
    assert "&lt;Acme&gt; &amp; Co" in page and "{{" not in page and "₹" not in page
    assert set(TestClient(server.app).get("/api/public").json()) == {"countries", "signups", "clips"}


def test_an_enquiry_becomes_the_owners_lead(owner):
    join("two@example.com", "Two Co")
    visitor = TestClient(server.app)
    body = {"name": "Dana", "business": "Dana Dental", "phone": "+44 7911 123456", "need": "Missed calls", "agreed": True}
    assert visitor.post("/api/enquiry", json={**body, "agreed": False}).status_code == 400
    assert visitor.post("/api/enquiry", json={**body, "phone": "07911 123456"}).status_code == 400
    assert visitor.post("/api/enquiry", json=body).json() == {"ok": True}
    [lead] = leads.listing(1)
    assert (lead["phone"], lead["name"], lead["source"]) == ("+447911123456", "Dana", "Website") and not leads.listing(2)
    assert lead["details"]["business"] == "Dana Dental"
    for _ in range(4):
        visitor.post("/api/enquiry", json=body)
    assert visitor.post("/api/enquiry", json=body).status_code == 429


def test_clients_join_only_by_invitation(monkeypatch, clock):
    monkeypatch.delenv("SIGNUPS")
    owner, stranger = join("owner@example.com", "Owner Co"), TestClient(server.app)  # the first account needs no invitation
    body = {"email": "new@example.com", "password": "long enough", "business": "Dana Dental", "country": "GB"}
    assert stranger.post("/api/signup", json=body).status_code == 400
    link = owner.post("/api/owner/invite", json={"business": "Dana Dental", "country": "GB"}).json()["link"]
    token = link.split("#join=")[1]
    assert token not in json.dumps(database.option("invites", {}))
    assert stranger.get(f"/api/invite/{token}").json() == {"business": "Dana Dental", "country": "GB"}
    clock.t += 8 * 86400
    assert stranger.post("/api/signup", json={**body, "invite": token}).status_code == 400
    clock.t -= 8 * 86400
    assert stranger.post("/api/signup", json={**body, "invite": token}).status_code == 200
    assert stranger.post("/api/owner/invite", json={"business": "x", "country": "GB"}).status_code == 403
    assert TestClient(server.app).post("/api/signup", json={**body, "email": "c@example.com", "invite": token}).status_code == 400


def test_the_website_and_platform_have_their_own_addresses(owner, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://app.example.com")
    platform = TestClient(server.app, base_url="https://app.example.com", follow_redirects=False)
    website = TestClient(server.app, base_url="https://www.example.com", follow_redirects=False)
    assert platform.get("/").headers["location"] == "/app" and platform.get("/app").status_code == 200
    assert 'href="https://app.example.com/app"' in website.get("/").text
    assert website.get("/app").headers["location"] == "https://app.example.com/app"


# The owner's money


async def test_owner_sees_what_to_keep_for_the_apis(owner, web, monkeypatch):
    monkeypatch.setenv("ELEVEN_API_KEY", "k")
    web.answers["/user/subscription"] = {"character_count": 90, "character_limit": 100}
    with database.connect(write=True) as db:
        db.execute("INSERT INTO orders (id, account_id, credit, total, at) VALUES ('o1', 1, 100000, 118000, 1), ('o2', 1, 225000, 2500, 1), ('o3', 1, 5, 5, 1)")
    assert server.paid("o1", 118000) and server.paid("o2", 2500)
    money.charge(1, "chat", "x", "a")
    seen = owner.get("/api/owner").json()
    m = seen["money"]
    assert seen["voice"] == {"left": 10, "limit": 100}
    assert (m["received"], m["gst"], m["spent"], m["unused"]) == (343000, 18000, 155, 10000 + 325000 - 1000)
    assert m["reserve"] == round(m["unused"] * 0.53)
    assert m["yours"] == m["received"] - m["gst"] - m["fees"] - m["spent"] - m["reserve"] > 0


async def test_a_chat_the_ai_cannot_answer_goes_to_staff(owner, monkeypatch):
    async def out_of_credit(*_):
        raise RuntimeError("credit balance is too low")

    monkeypatch.setattr(brain, "reply", out_of_credit)
    flow.incoming(1, "+919876543210", "", "hello", "m1")
    with database.connect(write=True) as db:
        db.execute("UPDATE jobs SET run_at = 0")
    await work()
    assert leads.get(1, 1)["needs_staff"] == 1 and money.balance(1) == 10000


# Hosting


def test_online_the_first_visitor_cannot_take_the_platform(monkeypatch):
    monkeypatch.delenv("SIGNUPS")
    monkeypatch.setenv("PUBLIC_URL", "http://testserver")
    body = {"email": "a@example.com", "password": "long enough", "business": "Mine"}
    client = TestClient(server.app)
    assert client.post("/api/signup", json=body).status_code == 400
    assert client.post("/api/signup", json={**body, "invite": accounts.invite("Mine", "IN")}).status_code == 200
    assert client.get("/api/owner").status_code == 200


def test_backup_can_be_opened_and_old_ones_go(owner, tmp_path):
    import sqlite3
    import subprocess
    import sys

    data, backups = tmp_path / "data", tmp_path / "backups"
    data.mkdir()
    backups.mkdir()
    (data / "platform.db").write_bytes(b"")
    with sqlite3.connect(tmp_path / "t.db") as source, sqlite3.connect(data / "platform.db") as copy:
        source.backup(copy)
    (data / "secret.key").write_text("k")
    for day in range(1, 21):
        (backups / f"2020-01-{day:02}").mkdir()
    subprocess.run([sys.executable, "deploy/backup.py", data, backups], check=True)
    kept = sorted(p.name for p in backups.iterdir())
    assert len(kept) == 14 and kept[0] == "2020-01-08"
    with sqlite3.connect(backups / kept[-1] / "platform.db") as db:
        assert db.execute("SELECT email FROM users").fetchone() == ("owner@example.com",)
    assert (backups / kept[-1] / "secret.key").read_text() == "k"
