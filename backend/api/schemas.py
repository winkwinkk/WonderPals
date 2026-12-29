"""C-owned HTTP inputs; clients never submit trusted state or evidence."""
from typing import Literal

from pydantic import Field

from backend.shared.common import Action, Contract, Policy
from backend.shared.runtime import AgentResult, SessionSnapshot


class CreateSession(Contract):
    policy: Policy = "dynamic"
    dynamic_strategy: Literal["S1", "S2"] = "S1"
    max_steps: int = Field(default=12, ge=1, le=100, strict=True)


class CreatedSession(Contract):
    session_id: str
    policy: Policy
    dynamic_strategy: Literal["S1", "S2"]
    snapshot: SessionSnapshot


class RunAgent(Contract):
    text: str = Field(max_length=12000)
    action: Action | None = None
    claim: str | None = Field(default=None, max_length=12000)


class AgentRunResponse(Contract):
    session_id: str
    request_id: str
    result: AgentResult
    snapshot: SessionSnapshot
