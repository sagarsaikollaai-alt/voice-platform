"""Joins a call, runs the receptionist, and saves the call log."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime

from dotenv import load_dotenv
from livekit import api
from livekit.agents import AgentServer, AgentSession, JobContext, cli, inference, room_io

from hub import flow

from .config import load_agent
from .providers import build_providers
from .receptionist import Receptionist
from .store import Store

load_dotenv()
logger = logging.getLogger("receptionist")

AGENT_NAME = "receptionist"  # the web server asks for this name
# Above this share of CPU the worker turns new calls away to protect live ones.
server = AgentServer(
    # LiveKit refuses a call, without retrying, if more arrive at once than are on standby.
    num_idle_processes=3,
    load_threshold=float(os.environ.get("MAX_LOAD") or 0.7),
    host="127.0.0.1",  # its health check needs no access from other computers
)


async def dial(ctx: JobContext, job: dict) -> bool:
    """Ring a customer's phone. False if nobody answers."""
    await ctx.connect()
    try:
        await ctx.api.sip.create_sip_participant(
            api.CreateSIPParticipantRequest(
                sip_trunk_id=job["trunk"], sip_call_to=job["phone"], room_name=ctx.room.name,
                participant_identity="caller", participant_name=job["name"], wait_until_answered=True,
            )
        )  # fmt: skip
        return True
    except Exception as e:
        logger.info("the call wasn't answered: %s", e)
        return False


@server.rtc_session(agent_name=AGENT_NAME)
async def handle_call(ctx: JobContext) -> None:
    job = json.loads(ctx.job.metadata)
    if job.get("inbound"):
        await ctx.connect()
        caller = await ctx.wait_for_participant()
        attributes = caller.attributes
        found = flow.answer(ctx.room.name, attributes.get("sip.trunkPhoneNumber", ""), attributes.get("sip.phoneNumber", ""))
        if not found:
            await ctx.delete_room()
            return
        account_id, job["minutes"], job["caller"] = found
        job["agent_id"] = f"acct-{account_id}"
    cfg = load_agent(job["agent_id"])
    store = Store()
    call_id = ctx.room.name
    started_at, clock = datetime.now(cfg.tz), time.monotonic()
    turns: list[dict] = []
    tasks: set[asyncio.Task] = set()
    ended_by = "caller"

    if job.get("phone") and not await dial(ctx, job):
        store.save_call(call_id, cfg.id, started_at, 0, "no answer", [])
        flow.call_finished(call_id, 0, "No answer")
        ctx.shutdown()
        return
    clock = time.monotonic()  # ringing isn't charged

    session = AgentSession(
        **build_providers(cfg),
        turn_handling={
            # Runs on this machine, so audio goes to no extra company.
            "turn_detection": inference.TurnDetector(version="v1-mini"),
            "interruption": {"mode": "vad"},
        },
        user_away_timeout=12.0,
    )

    async def notify(event: dict) -> None:
        """Show an event on the test page. Never let this break the call."""
        try:
            await ctx.room.local_participant.publish_data(
                json.dumps(event, ensure_ascii=False), topic="call"
            )
        except Exception:
            logger.warning("could not send event to the page", exc_info=True)

    def background(coro) -> None:
        task = asyncio.create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def hang_up(reason: str) -> None:
        nonlocal ended_by
        ended_by = reason
        session.shutdown()

    @session.on("conversation_item_added")
    def _on_item(ev) -> None:
        text = getattr(ev.item, "text_content", None)
        if not text or ev.item.role not in ("user", "assistant"):
            return
        latency = (ev.item.metrics or {}).get("e2e_latency")
        turn = {
            "role": ev.item.role,
            "text": text,
            "interrupted": ev.item.interrupted,
            "reply_ms": round(latency * 1000) if latency else None,
        }
        turns.append(turn)
        background(notify({"type": "turn", **turn}))

    away_count = 0

    @session.on("user_state_changed")
    def _on_user_state(ev) -> None:
        nonlocal away_count
        if ev.new_state == "speaking":
            away_count = 0
        elif ev.new_state == "away":
            away_count += 1
            background(_check_in(away_count))

    async def _check_in(count: int) -> None:
        # Also covers the rare turn where the brain returns nothing.
        if count == 1:
            await session.say("Are you still there?")
            await asyncio.sleep(12)
            if away_count == 1 and session.user_state != "speaking":
                await _check_in(2)
        elif count == 2:
            await session.say("I'll let you go for now. Please call back any time. Goodbye!")
            hang_up("silence")

    @session.on("error")
    def _on_error(ev) -> None:
        logger.error("provider error: %s", ev.error)
        if not getattr(ev.error, "recoverable", False):
            background(notify({"type": "error", "text": "A voice or AI service failed. See the worker log."}))

    async def _time_limit() -> None:
        await asyncio.sleep(min(cfg.max_call_minutes, job.get("minutes", 60)) * 60)
        await session.say("I'm sorry, we've reached the time limit for this call. Goodbye!")
        hang_up("time limit")

    @session.on("close")
    def _on_close(ev) -> None:
        nonlocal ended_by
        if ended_by == "caller" and ev.reason.value != "participant_disconnected":
            ended_by = "error" if ev.error else "agent"

    async def _finish() -> None:
        for task in list(tasks):
            task.cancel()
        seconds = time.monotonic() - clock
        store.save_call(call_id, cfg.id, started_at, seconds, ended_by, turns)
        # Don't charge for a call where our voice never worked.
        spoke = any(t["role"] == "assistant" for t in turns)
        flow.call_finished(call_id, seconds if spoke else 0, f"Call ended by {ended_by}")

    ctx.add_shutdown_callback(_finish)
    await session.start(
        agent=Receptionist(cfg, store, call_id, notify, calling=job if job.get("phone") else None),
        room=ctx.room,
        room_options=room_io.RoomOptions(delete_room_on_close=True),
        record=False,
    )
    background(_time_limit())


if __name__ == "__main__":
    cli.run_app(server)
