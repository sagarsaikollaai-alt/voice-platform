"""Serves the test page, starts calls, and lists bookings and call logs."""

from __future__ import annotations

import json
import os
import re
import secrets
import uuid
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from livekit import api

from engine.config import AgentConfig, list_agents, load_agent
from engine.providers import missing_settings
from engine.store import Store

load_dotenv()
WEB = Path(__file__).resolve().parent
app = FastAPI(title="Voice platform", docs_url=None, redoc_url=None, openapi_url=None)
store = Store()
WORKER = "receptionist"  # must match AGENT_NAME in engine/worker.py


def check_access(x_access_code: str = Header(default="")) -> None:
    code = os.environ.get("ACCESS_CODE", "")
    if code and not secrets.compare_digest(x_access_code.encode(), code.encode()):
        raise HTTPException(401, "Enter the access code.")


def get_agent(agent_id: str) -> AgentConfig:
    try:
        return load_agent(agent_id)
    except KeyError:
        raise HTTPException(404, "No such agent.") from None


@app.get("/")
def page():
    return FileResponse(WEB / "index.html")


@app.get("/api/agents", dependencies=[Depends(check_access)])
def agents():
    return {
        "missing": missing_settings(),
        "agents": [
            {
                "id": a.id, "business": a.business, "type": a.business_type,
                "name": a.agent_name, "note": a.note,
                "services": [s.name for s in a.services],
            }
            for a in list_agents()
        ],
    }  # fmt: skip


@app.post("/api/agents/{agent_id}/calls", dependencies=[Depends(check_access)])
def start_call(agent: AgentConfig = Depends(get_agent)):
    if missing := missing_settings():
        raise HTTPException(503, "Add these to .env and restart: " + ", ".join(missing))
    room = f"{agent.id}-{uuid.uuid4().hex[:12]}"
    token = (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity("caller")
        .with_ttl(timedelta(minutes=5))  # time to join; it does not cut a call short
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .with_room_config(
            api.RoomConfiguration(
                agents=[
                    api.RoomAgentDispatch(
                        agent_name=WORKER, metadata=json.dumps({"agent_id": agent.id})
                    )
                ]
            )
        )
        .to_jwt()
    )
    return {"url": os.environ["LIVEKIT_URL"], "token": token, "call_id": room}


@app.post("/api/agents/{agent_id}/calls/{call_id}/ring", dependencies=[Depends(check_access)])
async def ring_again(call_id: str, agent: AgentConfig = Depends(get_agent)):
    """Send an agent to a call nobody answered. LiveKit doesn't retry a refused call itself."""
    if not re.fullmatch(re.escape(agent.id) + "-[0-9a-f]{12}", call_id):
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
        await lk.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name=WORKER, room=call_id, metadata=json.dumps({"agent_id": agent.id})
            )
        )
    return {"rang": True}


@app.get("/api/agents/{agent_id}/activity", dependencies=[Depends(check_access)])
def activity(agent: AgentConfig = Depends(get_agent)):
    return {
        "bookings": store.bookings(agent.id),
        "messages": store.messages(agent.id),
        "calls": store.calls(agent.id),
    }


app.mount("/vendor", StaticFiles(directory=WEB / "vendor"), name="vendor")
