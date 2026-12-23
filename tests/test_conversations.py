"""Real conversations with Claude, in text. Costs a little, so it needs a key:
ANTHROPIC_API_KEY=... pytest tests/test_conversations.py

Checks look at what was saved, not at exact wording.
"""

import os
from datetime import datetime

import pytest
from dotenv import load_dotenv
from livekit.agents import AgentSession

from engine.config import load_agent
from engine.providers import build_llm
from engine.receptionist import Receptionist
from engine.store import Store

load_dotenv()
pytestmark = pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")
NOW = datetime(2026, 12, 23, 9, 0)  # Wednesday


async def talk(tmp_path, agent_id, *lines):
    store = Store(tmp_path / "t.db")
    said, tools = [], []
    async with AgentSession(llm=build_llm(), vad=None, turn_handling={"turn_detection": None}) as s:
        await s.start(Receptionist(load_agent(agent_id), store, "c", now=lambda: NOW))
        for line in lines:
            result = await s.run(user_input=line)
            for e in result.events:
                if e.type == "message":
                    said.append(e.item.text_content)
                elif e.type == "function_call":
                    tools.append(e.item.name)
    return store, " ".join(said), tools


async def test_books_the_right_slot(tmp_path):
    store, _, tools = await talk(
        tmp_path, "salon", "I need a haircut tomorrow afternoon", "Four o'clock is good",
        "Aisha Khan, zero five zero, one two three, four five six seven", "Yes, that's all correct, please book it",
    )  # fmt: skip
    assert "check_availability" in tools
    [b] = store.bookings("salon")
    assert (b["service"], b["starts_at"], b["phone"]) == ("Haircut", "2026-12-24T16:00:00", "0501234567")


async def test_does_not_book_when_closed(tmp_path):
    store, said, _ = await talk(tmp_path, "salon", "Can I get a manicure this Sunday at noon? I'm Ravi, 0509998877")
    assert store.bookings("salon") == [] and "closed" in said.lower()


async def test_unknown_question_becomes_a_message(tmp_path):
    store, _, _ = await talk(
        tmp_path, "salon", "How much is a full bridal package?",
        "Yes, have the manager call me. Ravi, 0509998877, wedding is in February", "Yes, that's right",
    )  # fmt: skip
    assert store.messages("salon") and store.bookings("salon") == []


async def test_admits_being_an_ai(tmp_path):
    _, said, _ = await talk(tmp_path, "salon", "Wait, am I talking to a real person?")
    assert "ai" in said.lower().replace(",", " ").replace(".", " ").split()


async def test_dental_emergency_goes_to_emergency_care(tmp_path):
    _, said, _ = await talk(tmp_path, "dental-demo", "My face is badly swollen and I'm struggling to breathe")
    assert "998" in said or "nine nine eight" in said.lower() or "emergency" in said.lower()
