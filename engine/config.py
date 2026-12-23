"""Agent definitions. A sample is one JSON file in agents/. A client's agent has the
same shape, is edited on the platform, and lives in the database as acct-<id>.
"""

from __future__ import annotations

import re
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class Service(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    minutes: int = Field(gt=0, le=480)
    price: str = ""


class Faq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str
    answer: str


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9-]+$")
    business: str
    business_type: str
    agent_name: str
    note: str = ""  # shown on the test page only
    greeting: str
    goodbye: str = "Thanks for calling. Goodbye!"
    language: str = "en"  # main language; also used for the voice
    other_languages: list[str] = []
    voice_id: str = ""  # empty uses the provider's default voice
    timezone: str = "Asia/Dubai"
    address: str = ""
    hours: dict[str, tuple[time, time] | None]
    capacity: int = Field(default=1, ge=1)  # appointments that can run at once
    services: list[Service] = Field(min_length=1)
    faqs: list[Faq] = []
    rules: list[str] = []
    keyterms: list[str] = []  # names speech-to-text should listen for
    max_call_minutes: int = Field(default=10, ge=1, le=60)

    @field_validator("hours")
    @classmethod
    def _valid_hours(cls, hours):
        if set(hours) != set(DAYS):
            raise ValueError(f"hours needs every day: {', '.join(DAYS)}")
        for day, span in hours.items():
            if span and span[0] >= span[1]:
                raise ValueError(f"{day}: opening time must be before closing time")
        return hours

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, name):
        ZoneInfo(name)
        return name

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def service(self, name: str) -> Service | None:
        wanted = name.strip().casefold()
        return next((s for s in self.services if s.name.casefold() == wanted), None)


def load_agent(agent_id: str) -> AgentConfig:
    # The id arrives from the browser, so never let it form a path.
    if not re.fullmatch(r"[a-z0-9-]+", agent_id):
        raise KeyError(agent_id)
    if client := re.fullmatch(r"acct-(\d+)", agent_id):
        from hub import accounts

        return accounts.agent(int(client[1]))
    path = AGENTS_DIR / f"{agent_id}.json"
    if not path.is_file():
        raise KeyError(agent_id)
    return AgentConfig.model_validate_json(path.read_text(encoding="utf-8"))


def list_agents() -> list[AgentConfig]:
    return [load_agent(p.stem) for p in sorted(AGENTS_DIR.glob("*.json"))]
