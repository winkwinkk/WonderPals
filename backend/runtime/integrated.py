"""Three-role structured routing over C's DSH adapter and real math MCP."""
import json
from threading import Lock
from uuid import uuid4

from backend.agents.clever import structured as clever
from backend.agents.mischief import execution as mischief
from backend.agents.role_model import agent as role_model
from backend.knowledge.evidence import TrustedReceipt, record_id
from backend.shared.runtime import AgentResult, DialogueEvent, ToolResult


class IntegratedRuntime:
    """No retry or mock fallback. Other roles can be injected explicitly.

    Tools run in this trusted Python boundary before the DSH text request;
    this does not claim the DSH model autonomously called an MCP tool.
    Engine drains tools once and commits them with the result/report.
    """
    def __init__(self, adapter, logger, tools, *, delegates=None):
        self.adapter, self.logger, self.tools = adapter, logger, tools
        self.delegates = dict(delegates or {})
        self._queued, self._lock = {}, Lock()

    def log_event(self, event):
        self.logger.log_event(event)

    def take_tool_events(self, request_id):
        with self._lock:
            return self._queued.pop(request_id, [])

    def _tool(self, request, name, arguments, unit=None):
        event = self.tools.call(request, name, arguments, unit=unit)
        with self._lock:
            self._queued.setdefault(request.request_id, []).append(event)
        return event, ToolResult.model_validate(event.payload["receipt"], strict=True)

    def _mischief(self, request, result, run_model):
        state = mischief.current_state(request)
        system, user = mischief.planning_prompts(request)
        response = run_model(system, user, agent_id="mischief")
        plan = mischief.CandidatePlan.model_validate_json(response["final_response"], strict=True)
        if not plan.candidates:
            result.disposition = "report_only"
            result.report = {"explanation": plan.reason, "pending_checks": ["尚无两组候选，不能据此判断猜想成立。"]}
            return
        receipts = []
        for candidate in plan.candidates:
            _, receipt = self._tool(request, "rectangle_metrics", candidate.model_dump())
            receipts.append(receipt)
            if receipt.error:
                result.disposition = "needs_evidence"
                result.report = {"explanation": "候选计算未成功，暂不能建立反例，请检查条件或等待工具恢复。"}
                return
        first, second = plan.candidates
        arguments = {"first_length": first.length, "first_width": first.width,
            "second_length": second.length, "second_width": second.width,
            "target_perimeter": state.constraints["perimeter"]}
        _, verified = self._tool(request, "verify_same_perimeter_counterexample", arguments)
        receipts.append(verified)
        if verified.error:
            result.disposition = "needs_evidence"
            result.report = {"explanation": "反例核验工具未成功，暂不能确认反例。"}
            return
        if verified.result["is_counterexample"] is not True:
            result.disposition = "report_only"
            result.report = {"explanation": "两组候选未通过同周长反例核验，不能据此推翻或确认猜想。",
                             "reason": verified.result["reason"]}
            return
        system, user = mischief.final_prompts(request, receipts)
        response = run_model(system, user, agent_id="mischief")
        card = mischief.parse_challenge(response["final_response"], request, receipts)
        result.report = card.model_dump(mode="json")
        if not card.candidates:
            result.disposition = "report_only"
            return
        result.artifact_type, result.artifact = "challenge", card.model_dump(mode="json")
        result.references = card.references
        result.tool_result_ids = [r.tool_result_id for r in receipts]
        if card.collaboration_request:
            result.collaboration_request = {"kind": "PEER_REVIEW", "message": card.collaboration_request}

    def execute_agent(self, request):
        if request.agent_id in self.delegates:
            delegate = self.delegates[request.agent_id]
            try:
                return delegate.execute_agent(request)
            finally:
                # Preserve even partial tool results if the delegated executor fails.
                if callable(getattr(type(delegate), "take_tool_events", None)):
                    events = delegate.take_tool_events(request.request_id)
                    with self._lock:
                        self._queued.setdefault(request.request_id, []).extend(e.model_copy(deep=True) for e in events)
        result = AgentResult(result_id=uuid4().hex, request_id=request.request_id,
            agent_id=request.agent_id, version=request.version, artifact_type=None, artifact=None,
            proposed_claims=[], references=[], tool_result_ids=[], collaboration_request=None, error=None)
        responses = []
        def run_model(system, user, *, agent_id):
            response = self.adapter.run(system, user, agent_id=agent_id)
            responses.append(response)
            return response
        try:
            if request.agent_id == "mischief":
                self._mischief(request, result, run_model)
            elif request.agent_id == "clever":
                name, arguments = clever.tool_plan(request)
                event, receipt = self._tool(request, name, arguments)
                if receipt.error:
                    result.disposition = "needs_evidence"
                    result.report = {"explanation": "本次工具未能给出有效结果，请检查题目条件。"}
                else:
                    system, user = clever.build_prompts(request, [receipt])
                    response = run_model(system, user, agent_id="clever")
                    card, projection = clever.parse_card(response["final_response"], request, [receipt])
                    result.report = card.model_dump(mode="json", exclude={"business"})
                    if projection is None:
                        result.disposition = "report_only"
                    else:
                        result.artifact_type, result.artifact = projection
                        result.references = card.references
                        result.tool_result_ids = card.tool_result_ids
            elif request.agent_id == "role_model":
                plan = role_model.plan_tool_call(request)
                event, receipt = self._tool(request, plan.name, plan.arguments, plan.unit)
                capture = self.tools.capture(event)
                if capture is None:
                    raise ValueError("Missing trusted tool capture")
                trusted = TrustedReceipt(capture, receipt,
                    record_id(capture.scope, "receipt", capture.version, capture.call_id))
                system, user = role_model.build_prompts(request)
                data = json.loads(user)
                data["runtime_receipts"] = [receipt.model_dump(mode="json")]
                response = run_model(system, json.dumps(data, ensure_ascii=False), agent_id="role_model")
                outcome = role_model.parse_report(response["final_response"], request, [trusted])
                result.report = outcome.report.model_dump(mode="json", exclude={"self_check"})
                result.disposition = outcome.disposition
                if outcome.artifact is not None:
                    projection = outcome.artifact
                    result.artifact_type, result.artifact = projection.artifact_type, projection.artifact
                    result.references = list(projection.references)
                    result.tool_result_ids = list(projection.tool_result_ids)
            else:
                raise ValueError("No executor registered for role")
        except Exception as exc:
            result.error = "角色执行或结构化校验失败：" + type(exc).__name__
        attempts = [e for response in responses for e in response.get("events", [])
                    if e.get("type") in {"assistant/message", "assistant/attempt"}]
        def total(key):
            values = [(e.get("usage") or {}).get(key) for e in attempts]
            return sum(values) if values and all(type(v) is int and v >= 0 for v in values) else None
        self.log_event(DialogueEvent(event_id=uuid4().hex, run_id=request.run_id, task_id=request.task_id,
            version=request.version, type="AGENT_ERROR" if result.error else "AGENT_REPORT",
            source="runtime.dsh", related_ids=[request.request_id],
            payload={"result_id": result.result_id, "disposition": result.disposition,
                     "report": result.report, "error": result.error,
                     "usage": {"model_requests": len(attempts) if attempts else None,
                               "input_tokens": total("inputTokens"), "output_tokens": total("outputTokens")}}))
        return result
