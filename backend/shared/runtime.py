"""C 维护的事件与执行契约草案。"""
from typing import Literal

from pydantic import ConfigDict, JsonValue, NonNegativeInt

from .common import Action, AgentId, Contract, Versioned
from .decisions import ControlDecision, ScheduleDecision
from .state import DialogueState


class DialogueEvent(Versioned):
    event_id: str
    run_id: str
    task_id: str
    type: Literal[
        "USER_INPUT", "USER_CONSTRAINT_CHANGED", "USER_STOP", "AGENT_RESULT",
        "TOOL_RESULT", "AGENT_ERROR", "AGENT_REPORT", "NO_CANDIDATE", "BUDGET_EXHAUSTED",
    ]
    source: str
    payload: dict[str, JsonValue]
    related_ids: list[str]


class AgentRequest(Versioned):
    request_id: str
    run_id: str
    task_id: str
    session_id: str
    agent_id: AgentId
    action: Action
    target_id: str | None
    context: dict[str, JsonValue]


class AgentResult(Versioned):
    result_id: str
    request_id: str
    agent_id: AgentId
    artifact_type: str | None
    artifact: dict[str, JsonValue] | None
    proposed_claims: list[JsonValue]
    references: list[str]
    collaboration_request: dict[str, JsonValue] | None
    tool_result_ids: list[str]
    error: str | None
    disposition: Literal["ready", "refuted", "needs_evidence", "report_only"] = "ready"
    report: dict[str, JsonValue] | None = None


class ToolResult(Contract):
    tool_result_id: str
    request_id: str
    tool_name: str
    arguments: dict[str, JsonValue]
    result: JsonValue
    error: str | None
    source_event_id: str


class Usage(Contract):
    model_config = ConfigDict(protected_namespaces=('model_validate', 'model_dump'))
    model_request_id: str
    provider: str
    model: str
    input_tokens: NonNegativeInt | None
    output_tokens: NonNegativeInt | None
    latency: float
    status: str


class SessionSnapshot(Contract):
    run_id: str
    state: DialogueState
    control_decision: ControlDecision
    last_schedule: ScheduleDecision | None
    messages: list[dict[str, JsonValue]]
    usage_summary: dict[str, JsonValue]

