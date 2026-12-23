import base64
import json

import pytest
from fastapi.testclient import TestClient
from livekit import api

from engine.store import Store
from engine.worker import AGENT_NAME
from web import server


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "ANTHROPIC_API_KEY", "ELEVEN_API_KEY"):
        monkeypatch.setenv(name, "ws://localhost:7880" if name == "LIVEKIT_URL" else "x" * 40)
    for name in ("ACCESS_CODE", "STT_PROVIDER", "PROVIDERS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server, "store", Store(tmp_path / "t.db"))
    return TestClient(server.app)


def test_call_token_is_for_one_room_and_agent(client):
    r = client.post("/api/agents/salon/calls").json()
    part = r["token"].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    assert claims["video"]["room"] == r["call_id"] and not claims["video"].get("roomAdmin")
    [dispatch] = claims["roomConfig"]["agents"]
    assert json.loads(dispatch["metadata"]) == {"agent_id": "salon"}


def test_unknown_agent(client):
    assert client.post("/api/agents/nope/calls").status_code == 404


def test_missing_key_is_named_not_shown(client, monkeypatch):
    monkeypatch.delenv("ELEVEN_API_KEY")
    r = client.post("/api/agents/salon/calls")
    assert r.status_code == 503 and "ELEVEN_API_KEY" in r.text and "xxxx" not in r.text


def test_access_code_guards_everything_but_the_page(client, monkeypatch):
    monkeypatch.setenv("ACCESS_CODE", "s3cret")
    assert client.get("/").status_code == 200
    for method, path in [("GET", "/api/agents"), ("POST", "/api/agents/salon/calls"), ("GET", "/api/agents/salon/activity")]:
        assert client.request(method, path).status_code == 401
        assert client.request(method, path, headers={"X-Access-Code": "s3cret"}).status_code == 200


def test_ring_again_rejects_other_rooms(client):
    for call_id in ("other-0123456789ab", "salon-short", "real-estate-0123456789ab"):
        assert client.post(f"/api/agents/salon/calls/{call_id}/ring").status_code == 404


@pytest.mark.parametrize("agents,jobs,rang", [(0, [], True), (1, [], False), (0, ["JS_RUNNING"], False), (0, ["JS_PENDING"], False), (0, ["JS_FAILED"], True)])
def test_ring_again_never_sends_a_second_agent(client, monkeypatch, agents, jobs, rang):
    sent = []

    class FakeLiveKit:
        def __init__(self):
            self.room = self.agent_dispatch = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def list_rooms(self, _):
            return api.ListRoomsResponse(rooms=[api.Room(name="x")])

        async def list_participants(self, _):
            kind = api.ParticipantInfo.Kind.AGENT
            return api.ListParticipantsResponse(participants=[api.ParticipantInfo(kind=kind)] * agents)

        async def list_dispatch(self, _):
            found = [api.Job(state=api.JobState(status=getattr(api.JobStatus, j))) for j in jobs]
            return [api.AgentDispatch(state=api.AgentDispatchState(jobs=found))]

        async def create_dispatch(self, request):
            sent.append(request)

    monkeypatch.setattr(server.api, "LiveKitAPI", FakeLiveKit)
    r = client.post("/api/agents/salon/calls/salon-0123456789ab/ring")
    assert r.json() == {"rang": rang} and len(sent) == rang


def test_page_and_worker_use_the_same_name():
    assert server.WORKER == AGENT_NAME
