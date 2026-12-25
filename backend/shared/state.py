"""B 维护的状态契约草案。"""
from typing import Literal

from pydantic import JsonValue, NonNegativeInt

from .common import AgentId, Contract, Versioned


class Record(Versioned):
    id: str
    source_type: str
    source_id: str
    content: JsonValue
    dependency_ids: list[str]
    evidence_ids: list[str]
    status: Literal["PENDING", "VERIFIED", "REJECTED", "CONFLICT", "INVALIDATED"]
    reason: str


class Claim(Record):
    pass


class Evidence(Record):
    pass


class Issue(Contract):
    id: str
    kind: str
    target_id: str
    trigger_ids: list[str]
    blocking: bool


class Progress(Contract):
    steps: NonNegativeInt = 0
    stagnant_steps: NonNegativeInt = 0
    stopped: bool = False
    requested_agent: AgentId | None = None


class DialogueState(Versioned):
    task_id: str
    goal: str
    constraints: dict[str, JsonValue]
    claims: list[Claim]
    evidence: list[Evidence]
    issues: list[Issue]
    completed_subgoals: list[str]
    progress: Progress
    budget: dict[str, NonNegativeInt]
