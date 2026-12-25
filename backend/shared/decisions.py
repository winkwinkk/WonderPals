from typing import Literal, Self

from pydantic import model_validator

from .common import Action, AgentId, Versioned


class ScheduleDecision(Versioned):
    agent_id: AgentId | None
    action: Action | Literal["NO_CANDIDATE"]
    target_id: str | None
    trigger_ids: list[str]
    reason: str

    @model_validator(mode="after")
    def validate_agent(self) -> Self:
        if (self.agent_id is None) != (self.action == "NO_CANDIDATE"):
            raise ValueError("仅 NO_CANDIDATE 必须且只能使用空 agent_id")
        return self


class ControlDecision(Versioned):
    status: Literal["CONTINUE", "COMPLETED", "WAIT_USER", "PAUSED", "STOPPED"]
    reason: str
    pending_issue_ids: list[str]
    evidence_ids: list[str]
