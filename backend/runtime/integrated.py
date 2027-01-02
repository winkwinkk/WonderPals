"""Three-role structured routing over C's DSH adapter and real math MCP."""
import json
from collections.abc import Mapping
from threading import Lock
from uuid import uuid4

from backend.agents.clever import structured as clever
from backend.agents.clever import trusted as clever_trusted
from backend.agents.clever.output import CleverOutputError, RETRY_FORMAT, response_text
from backend.agents.mischief import execution as mischief
from backend.agents.role_model import agent as role_model
from backend.agents.role_model.verify import RETRY_TEACHING_FORMAT, VerifyReportError, prepare_verify
from backend.knowledge.evidence import TrustedReceipt, record_id
from backend.shared.runtime import AgentResult, DialogueEvent, ToolResult
from .model_input import project_current_conditions


class IntegratedRuntime:
    """Structured role responses allow one bounded model format retry.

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

    def _mischief_reply(self, phase, schema, prompts, retry_prompt, run_model, diagnostics):
        system, user = prompts
        retries_left = not any(entry["attempt"] == 2 for entry in diagnostics)
        for attempt in range(1, 3 if retries_left else 2):
            detail = {"phase": phase, "attempt": attempt}
            try:
                response = run_model(system, user, agent_id="mischief")
            except Exception:
                diagnostics.append({**detail, "stage": "model_execution"})
                raise
            raw = response.get("final_response") if isinstance(response, Mapping) else None
            if isinstance(raw, str):
                detail["output_chars"] = len(raw)
            try:
                parsed, metadata = mischief.decode_reply(response, schema)
            except mischief.MischiefOutputError as exc:
                diagnostics.append({**detail, "stage": exc.stage, **exc.details})
                if attempt == 2 or not retries_left or not exc.retryable:
                    raise
                system += "\n" + retry_prompt
            else:
                diagnostics.append({**detail, "stage": "accepted", **metadata})
                return parsed

    def _mischief(self, request, result, run_model, diagnostics):
        state = mischief.current_state(request)
        plan = self._mischief_reply("candidate_plan", mischief.CandidatePlan, mischief.planning_prompts(request),
                                    mischief.PLAN_RETRY, run_model, diagnostics)
        if not plan.candidates:
            result.disposition = "report_only"
            result.report = {"explanation": plan.reason, "pending_checks": ["尚无两组候选，不能据此判断猜想成立。"]}
            return
        observations = []
        for candidate in plan.candidates:
            event, receipt = self._tool(request, "rectangle_metrics", candidate.model_dump())
            if receipt.error is not None or event.payload.get("is_error") is True:
                diagnostics.append({"phase": "math_tools", "attempt": 0, "stage": "metrics_error"})
                result.disposition = "needs_evidence"
                result.report = {"explanation": "候选计算未成功，暂不能建立反例，请检查条件或等待工具恢复。"}
                return
            observations.append((event, receipt))
        arguments = mischief.counterexample_arguments(plan, state.constraints["perimeter"])
        event, verified = self._tool(request, "verify_same_perimeter_counterexample", arguments)
        if verified.error is not None or event.payload.get("is_error") is True:
            diagnostics.append({"phase": "math_tools", "attempt": 0, "stage": "counterexample_tool_error"})
            result.disposition = "needs_evidence"
            result.report = {"explanation": "反例核验工具未成功，暂不能确认反例。"}
            return
        observations.append((event, verified))
        try:
            trusted = []
            for event, receipt in observations:
                capture = self.tools.capture(event)
                if capture is None:
                    raise ValueError("Missing trusted T2 capture")
                trusted.append(TrustedReceipt(capture, receipt,
                    record_id(capture.scope, "receipt", capture.version, capture.call_id)))
            facts = mischief.prepare_challenge(request, plan, tuple(trusted))
        except ValueError:
            diagnostics.append({"phase": "math_tools", "attempt": 0, "stage": "receipt_mismatch"})
            raise
        if facts is None:
            diagnostics.append({"phase": "math_tools", "attempt": 0, "stage": "no_counterexample"})
            result.disposition = "report_only"
            result.report = {"explanation": "两组候选未通过同周长反例核验，不能据此推翻或确认猜想。",
                             "reason": verified.result["reason"]}
            return
        teaching = self._mischief_reply("challenge_teaching", mischief.ChallengeTeaching, facts.teaching_prompts(),
                                        mischief.TEACHING_RETRY, run_model, diagnostics)
        card = facts.build_card(request, teaching)
        result.report = card.model_dump(mode="json")
        result.artifact_type, result.artifact = "challenge", card.model_dump(mode="json")
        result.references = card.references
        result.tool_result_ids = [r.tool_result_id for r in facts.receipts]
        result.collaboration_request = {"kind": "PEER_REVIEW", "message": card.collaboration_request}

    def _verify_role_model(self, request, run_model, diagnostics):
        stage = "request_context"
        try:
            plan = role_model.plan_tool_call(request)
            stage = "tool_execution"
            event, receipt = self._tool(request, plan.name, plan.arguments, plan.unit)
            stage = "receipt_mismatch"
            capture = self.tools.capture(event)
            if capture is None:
                raise VerifyReportError(stage)
            trusted = TrustedReceipt(capture, receipt,
                record_id(capture.scope, "receipt", capture.version, capture.call_id))
            context = prepare_verify(request, trusted)
        except Exception as exc:
            diagnostics.append({"attempt": 0, "stage": exc.stage if isinstance(exc, VerifyReportError) else stage})
            raise
        if context.verdict == "needs_evidence":
            diagnostics.append({"attempt": 0, "stage": "needs_evidence"})
            return context.finish(None)

        system, user = context.build_prompts()
        for attempt in (1, 2):
            try:
                response = run_model(system, user, agent_id="role_model")
            except Exception:
                diagnostics.append({"attempt": attempt, "stage": "model_execution"})
                raise
            raw = response.get("final_response") if isinstance(response, Mapping) else None
            detail = {"attempt": attempt}
            if isinstance(raw, str):
                detail["output_chars"] = len(raw)
            try:
                outcome = context.finish(response)
            except VerifyReportError as exc:
                diagnostics.append({**detail, "stage": exc.stage, **exc.details})
                if attempt == 2 or not exc.retryable:
                    raise
                system += "\n" + RETRY_TEACHING_FORMAT
            else:
                diagnostics.append({**detail, "stage": "accepted", "markdown_fence": raw.strip().startswith("```")})
                return outcome

    def _clever(self, request, result, run_model, diagnostics):
        name, arguments = clever.tool_plan(request)
        state = clever.current_state(request)
        event, receipt = self._tool(request, name, arguments, unit=state.constraints.get("unit"))
        if receipt.error is not None or event.payload.get("is_error") is True:
            result.disposition = "needs_evidence"
            result.report = {"explanation": "本次工具未能给出有效结果，请检查题目条件。"}
            return
        capture = self.tools.capture(event)
        if capture is None:
            raise ValueError("Missing trusted clever capture")
        facts = clever_trusted.prepare(request, TrustedReceipt(capture, receipt,
            record_id(capture.scope, "receipt", capture.version, capture.call_id)))
        system, user = facts.prompts()
        for attempt in (1, 2):
            response = run_model(system, user, agent_id="clever")
            try:
                card, projection = facts.finish(response_text(response))
            except CleverOutputError as exc:
                diagnostics.append({"attempt": attempt, "stage": exc.stage})
                if not exc.retryable or attempt == 2:
                    raise
                system += "\n" + RETRY_FORMAT
            else:
                diagnostics.append({"attempt": attempt, "stage": "accepted"})
                result.report = card.model_dump(mode="json", exclude={"business"})
                if projection is None:
                    result.disposition = "report_only"
                else:
                    result.artifact_type, result.artifact = projection
                    result.references = card.references
                    result.tool_result_ids = card.tool_result_ids
                return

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
        clever_diagnostics = [] if request.agent_id == "clever" else None
        verify_diagnostics = [] if request.agent_id == "role_model" and request.action == "VERIFY" else None
        mischief_diagnostics = [] if request.agent_id == "mischief" and request.action == "CHALLENGE" else None
        def run_model(system, user, *, agent_id):
            system, user = project_current_conditions(system, user, request)
            response = self.adapter.run(system, user, agent_id=agent_id)
            if isinstance(response, dict) and isinstance(response.get("events"), list):
                responses.append({"events": [e for e in response["events"] if isinstance(e, dict)]})
            return response
        try:
            if mischief_diagnostics is not None:
                self._mischief(request, result, run_model, mischief_diagnostics)
            elif request.agent_id == "clever":
                self._clever(request, result, run_model, clever_diagnostics)
            elif request.agent_id == "role_model":
                if verify_diagnostics is not None:
                    outcome = self._verify_role_model(request, run_model, verify_diagnostics)
                else:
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
        if callable(getattr(type(self.tools), "take_model_events", None)):
            responses.append({"events": self.tools.take_model_events(request.request_id)})
        attempts = [e for response in responses for e in response.get("events", [])
                    if e.get("type") in {"assistant/message", "assistant/attempt"}]
        def total(key):
            values = [e["usage"].get(key) if isinstance(e.get("usage"), dict) else None for e in attempts]
            return sum(values) if values and all(type(v) is int and v >= 0 for v in values) else None
        self.log_event(DialogueEvent(event_id=uuid4().hex, run_id=request.run_id, task_id=request.task_id,
            version=request.version, type="AGENT_ERROR" if result.error else "AGENT_REPORT",
            source="runtime.dsh", related_ids=[request.request_id],
            payload={"result_id": result.result_id, "disposition": result.disposition,
                     "report": result.report, "error": result.error,
                     **({"verify_diagnostics": verify_diagnostics} if verify_diagnostics is not None else {}),
                     **({"mischief_diagnostics": mischief_diagnostics} if mischief_diagnostics is not None else {}),
                     **({"clever_diagnostics": clever_diagnostics} if clever_diagnostics is not None else {}),
                     **({"runtime_events": [event for row in responses for event in row.get("events", [])]}
                        if callable(getattr(type(self.tools), "take_model_events", None)) else {}),
                     "usage": {"model_requests": len(attempts) if attempts else None,
                               "input_tokens": total("inputTokens"), "output_tokens": total("outputTokens")}}))
        return result
