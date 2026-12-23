"""Runs real agent sessions in text mode, with a scripted brain."""

import asyncio
from datetime import datetime

import pytest
from livekit.agents import AgentSession

from engine.config import load_agent
from engine.receptionist import Receptionist, build_instructions
from engine.store import Store
from tests.fakes import FakeLLM

NOW = datetime(2026, 12, 23, 9, 0)
BOOK = {"service": "Haircut", "day": "2026-12-24", "time": "16:00", "customer_name": "Aisha Khan", "phone": "+971 50 123 4567"}  # fmt: skip


@pytest.fixture
async def call(tmp_path):
    store, events, sessions = Store(tmp_path / "t.db"), [], []

    async def notify(event):
        events.append(event)

    async def begin(script, delay=0.0):
        session = AgentSession(llm=FakeLLM(script, delay), vad=None, turn_handling={"turn_detection": None})
        await session.start(Receptionist(load_agent("salon"), store, "c1", notify, lambda: NOW))
        sessions.append(session)
        return session

    begin.store, begin.events = store, events
    yield begin
    for s in sessions:
        await s.aclose()


def outputs(result):
    return [e.item for e in result.events if e.type == "function_call_output"]


async def test_booking_is_saved_and_shown(call):
    s = await call({"yes": ("book_appointment", BOOK)})
    r = await s.run(user_input="yes please")
    assert not outputs(r)[0].is_error
    [b] = call.store.bookings("salon")
    assert (b["starts_at"], b["phone"], b["customer"]) == ("2026-12-24T16:00:00", "+971501234567", "Aisha Khan")
    assert call.events[0]["type"] == "booking"


@pytest.mark.parametrize(
    "change", [{"service": "Massage"}, {"day": "tomorrow"}, {"time": "4pm"}, {"phone": "123"}, {"customer_name": " "}, {"day": "2026-12-27"}]
)  # fmt: skip
async def test_bad_booking_is_refused(call, change):
    s = await call({"yes": ("book_appointment", {**BOOK, **change})})
    r = await s.run(user_input="yes")
    assert outputs(r)[0].is_error
    assert call.store.bookings("salon") == [] and call.events == []


async def test_brain_knows_about_a_booking_it_was_interrupted_confirming(call):
    s = await call({"yes": ("book_appointment", BOOK), "wait": "Sure."}, delay=1)
    s.generate_reply(user_input="yes")
    await asyncio.sleep(0.4)
    await s.interrupt()  # would raise if booking blocked interruptions
    await s.run(user_input="wait")
    assert any(i.type == "function_call_output" and i.output.startswith("Booked") for i in s.llm.seen[-1])
    assert len(call.store.bookings("salon")) == 1


async def test_availability(call):
    s = await call({"free": ("check_availability", {"service": "haircut", "day": "2026-12-24"})})
    out = outputs(await s.run(user_input="are you free"))[0].output
    assert "Thursday" in out and "10:00" in out and "20:15" in out


async def test_message(call):
    s = await call({"manager": ("take_message", {"customer_name": "Ravi", "phone": "0509998877", "message": "Bridal package"})})  # fmt: skip
    await s.run(user_input="ask the manager to call")
    assert call.store.messages("salon")[0]["message"] == "Bridal package"


async def test_end_call_says_goodbye_and_closes(call):
    s = await call({"bye": ("end_call", {})})
    closed = asyncio.Event()
    s.on("close", lambda ev: closed.set())
    s.generate_reply(user_input="bye")
    await asyncio.wait_for(closed.wait(), 10)
    said = [i.text_content for i in s.history.items if i.type == "message" and i.role == "assistant"]
    assert said[-1] == load_agent("salon").goodbye


def test_instructions_hold_the_facts():
    text = build_instructions(load_agent("salon"), NOW)
    for fact in ("Palm Studio Salon", "Haircut: 45 minutes, 120 dirhams", "sun: closed", "Thursday 24 December: 2026-12-24", "Arabic, Hindi"):  # fmt: skip
        assert fact in text
