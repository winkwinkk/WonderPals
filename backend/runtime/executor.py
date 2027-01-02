"""Explicit mock runtime; never calls a model or tool."""
from uuid import uuid4
import subprocess
import time

from backend.agents.clever.agent import build_prompts, parse_card
from backend.agents.clever.output import CleverOutputError, RETRY_FORMAT, response_text

from backend.shared.runtime import AgentRequest, AgentResult, DialogueEvent
from .logger import JsonlLogger


class MockExecutor:
    """Implements the existing Runtime protocol.

    Supply a scripted AgentResult to emulate a role-specific artifact or failure.
    Routing identity always comes from the request. No evidence is verified here.
    """

    def __init__(self, logger: JsonlLogger, scripted_result: AgentResult | None = None):
        self.logger = logger
        self._script = scripted_result.model_copy(deep=True) if scripted_result else None

    def log_event(self, event: DialogueEvent) -> None:
        self.logger.log_event(event)

    def execute_agent(self, request: AgentRequest) -> AgentResult:
        if self._script is None:
            result = AgentResult(
                result_id=str(uuid4()), request_id=request.request_id,
                agent_id=request.agent_id, version=request.version,
                artifact_type="mock", artifact={"mock": True, "action": request.action,
                    "message": "模拟执行产物，仅用于接口联调，不是数学结论。"},
                proposed_claims=[], references=[], collaboration_request=None,
                tool_result_ids=[], error=None,
            )
        else:
            data = self._script.model_dump(mode="json")
            data.update(result_id=str(uuid4()), request_id=request.request_id,
                        agent_id=request.agent_id, version=request.version,
                        tool_result_ids=[])
            if data["artifact"] is not None:
                data["artifact"]["mock"] = True
            data["artifact_type"] = "mock"
            result = AgentResult.model_validate(data)
        self.log_event(DialogueEvent(
            event_id=str(uuid4()), run_id=request.run_id, task_id=request.task_id,
            version=request.version, type="AGENT_ERROR" if result.error else "AGENT_RESULT",
            source="mock", related_ids=[request.request_id, result.result_id],
            payload={"mock": True, "session_id": request.session_id,
                     "request": request.model_dump(mode="json"),
                     "result": result.model_dump(mode="json"),
                     "usage": {"input_tokens": None, "output_tokens": None,
                               "model_requests": 0}},
        ))
        return result


class DshExecutor:
    """Real clever runtime using existing AgentRequest/AgentResult contracts."""

    def __init__(self, adapter, logger: JsonlLogger):
        self.adapter = adapter
        self.logger = logger

    def log_event(self, event: DialogueEvent) -> None:
        self.logger.log_event(event)

    def execute_agent(self, request: AgentRequest) -> AgentResult:
        started = time.monotonic()
        result = AgentResult(result_id=str(uuid4()), request_id=request.request_id,
                             agent_id=request.agent_id, version=request.version,
                             artifact_type=None, artifact=None, proposed_claims=[],
                             references=[], collaboration_request=None, tool_result_ids=[], error=None)
        response = None
        responses, diagnostics = [], []
        try:
            system, user = build_prompts(request)
            state = request.context.get("state", {})
            source_ids = [r["id"] for bucket in ("claims", "evidence")
                          for r in state.get(bucket, [])
                          if r.get("version") == request.version and r.get("status") == "VERIFIED"]
            for attempt in (1, 2):
                response = self.adapter.run(system, user, agent_id=request.agent_id)
                if isinstance(response, dict):
                    responses.append(response)
                try:
                    card = parse_card(response_text(response), request, source_ids=source_ids)
                except CleverOutputError as exc:
                    diagnostics.append({"attempt": attempt, "stage": exc.stage})
                    if not exc.retryable or attempt == 2:
                        raise
                    system += "\n" + RETRY_FORMAT
                else:
                    diagnostics.append({"attempt": attempt, "stage": "accepted"})
                    break
            result.artifact_type = "explanation_card"
            result.artifact = card.model_dump(mode="json")
            result.references = card.references
            if card.final_answer:
                result.proposed_claims = [{"content": card.final_answer, "references": card.references}]
            if card.collaboration_request:
                result.collaboration_request = {"message": card.collaboration_request,
                                                "pending_checks": card.pending_checks}
        except subprocess.TimeoutExpired:
            result.error = "DSH 请求超时；未自动重试，请查询日志后决定下一步"
        except Exception as exc:
            # Return a bounded classification. Raw provider/validation messages may contain credentials.
            result.error = f"DSH 执行或讲解卡校验失败：{type(exc).__name__}"
        events = [e for row in responses if isinstance(row.get("events"), list)
                  for e in row["events"] if isinstance(e, dict)]
        attempts = [e for e in events if e.get("type") in ("assistant/message", "assistant/attempt")]
        usages = [e.get("usage") for e in attempts]
        def total(key):
            values = [u.get(key) if isinstance(u, dict) else None for u in usages]
            return sum(values) if values and all(type(v) is int and v >= 0 for v in values) else None
        usage = {"model_requests": len(attempts) if attempts else None,
                 "input_tokens": total("inputTokens"), "output_tokens": total("outputTokens"),
                 "latency_seconds": time.monotonic() - started}
        self.log_event(DialogueEvent(
            event_id=str(uuid4()), run_id=request.run_id, task_id=request.task_id,
            version=request.version, type="AGENT_ERROR" if result.error else "AGENT_RESULT",
            source="dsh", related_ids=[request.request_id, result.result_id],
            payload={"session_id": request.session_id,
                     "dsh_session_id": response.get("session_id") if isinstance(response, dict) else None,
                     "result": result.model_dump(mode="json"), "usage": usage,
                     "runtime_events": events,
                     "clever_diagnostics": diagnostics,
                     "raw_response": response.get("final_response") if isinstance(response, dict) else None},
        ))
        return result
