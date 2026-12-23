"""Checks what we send to Claude, using a local stand-in for its API."""

import json

import pytest
from aiohttp import web
from livekit.agents import AgentSession

from engine.config import load_agent
from engine.providers import build_llm
from engine.receptionist import Receptionist
from engine.store import Store


@pytest.fixture
async def claude():
    seen = []

    async def messages(request):
        seen.append(await request.json())
        events = [
            {"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Sure."}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 2}},
            {"type": "message_stop"},
        ]  # fmt: skip
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return web.Response(text=body, content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/v1/messages", messages)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", seen
    await runner.cleanup()


async def test_request_suits_haiku(claude, tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    url, seen = claude
    brain = build_llm(api_key="test", base_url=url)
    async with AgentSession(llm=brain, vad=None, turn_handling={"turn_detection": None}) as s:
        await s.start(Receptionist(load_agent("salon"), Store(tmp_path / "t.db"), "c"))
        r = await s.run(user_input="Hi")
        assert "Sure." in [e.item.text_content for e in r.events if e.type == "message"]
        # The agent speaking first is what leaves an assistant message at the end.
        await s.generate_reply()
    for body in seen:
        assert body["model"] == "claude-haiku-5-5"
        assert body["thinking"] == {"type": "disabled"}
        assert body["output_config"] == {"effort": "low"}
        assert body["messages"][-1]["role"] == "user"
        assert not {"temperature", "top_p", "top_k"} & body.keys()
        assert {t["name"] for t in body["tools"]} == {"check_availability", "book_appointment", "take_message", "end_call"}  # fmt: skip
        assert "cache_control" in body["system"][-1]
    assert len(seen) == 2
