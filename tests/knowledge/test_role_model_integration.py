"""Exercise role_model projections through the existing reducer and A decisions."""

import json
import unittest

from backend.agents.role_model.agent import parse_report, plan_tool_call
from backend.orchestration.scheduler import schedule
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentResult, DialogueEvent
from experiments.evidence_benchmark_replay import CASES, Replay
from tests.agents.test_role_model import PAIR, report_payload
from tests.knowledge.test_eiem_t2 import Replay as CounterexampleReplay


DECIMAL = {"kind": "decimal_compare", "left": "0.35", "right": "0.4", "op": "gt"}


class RoleModelIntegrationTests(unittest.TestCase):
    def _schedule_request(self, run, key, action, target=None):
        decision = schedule(run.state, "dynamic")
        self.assertEqual((decision.agent_id, decision.action), ("role_model", action))
        if target is not None:
            self.assertEqual(decision.target_id, target)
        if key not in run.context.requests:
            run.request(key, decision.agent_id, decision.action, decision.target_id)
        registered = run.context.requests[key]
        self.assertEqual(registered.target_id, decision.target_id)
        request = registered.model_copy(update={"context": {
            "state": run.state.model_dump(mode="json"), "decision": decision.model_dump(mode="json"),
        }})
        run.context.requests[key] = request
        return request

    def _submit_report(self, run, request, claim, receipt_key, *, verdict="correct", corrected=None):
        receipt = run.context.receipts[receipt_key]
        payload = report_payload(request, claim, receipt, verdict=verdict, corrected=corrected)
        outcome = parse_report(json.dumps(payload, ensure_ascii=False), request, [receipt], allow_mock=True)
        self.assertEqual(outcome.disposition, "ready")
        product = outcome.artifact
        self.assertNotIn("self_check", product.artifact)
        result = AgentResult(
            result_id=f"{receipt_key}-report", request_id=request.request_id, agent_id=request.agent_id,
            version=request.version, artifact_type=product.artifact_type, artifact=product.artifact,
            proposed_claims=[], references=list(product.references), collaboration_request=None,
            tool_result_ids=list(product.tool_result_ids), error=None,
        )
        plan = run.apply(DialogueEvent(
            event_id=f"{receipt_key}-report-event", type="AGENT_RESULT", source="role_model",
            run_id=request.run_id, task_id=request.task_id, version=request.version,
            payload=result.model_dump(mode="json"), related_ids=list(product.references),
        ))
        self.assertEqual(plan.disposition, "accepted", plan.diagnostics)
        node = run.context.judgments.records[run.context.aliases[result.result_id]]
        self.assertEqual(node.status, "VERIFIED")
        return node

    def test_t2_independent_review_and_delivery_for_the_same_card(self):
        run = CounterexampleReplay()
        run.card()
        card = run.record("k")
        request = self._schedule_request(run, "r2-rv", "VERIFY", card.id)
        plan = plan_tool_call(request)
        expected = {"first_length": 5, "first_width": 3, "second_length": 6, "second_width": 2,
                    "target_perimeter": 16}
        self.assertEqual((plan.name, plan.arguments), ("verify_same_perimeter_counterexample", expected))
        run.play("trv")
        node = self._submit_report(run, request, PAIR, "rv")
        self.assertEqual(node.dependency_ids, [card.id])
        self.assertEqual(node.evidence_ids, [run.context.receipts["rv"].evidence_id])
        self.assertNotEqual(run.context.receipts["rv"].capture.call_id, run.context.receipts["ct"].capture.call_id)
        self.assertEqual(run.state.completed_subgoals, ["valid_pair", "peer_review"])
        self.assertEqual(run.state.issues, [])
        self.assertEqual(evaluate(run.state).status, "CONTINUE")
        run.play("d2")
        self.assertEqual(evaluate(run.state).status, "COMPLETED")

    def _publish_calculation(self, run, key, perimeter, width, area, action="EXPLAIN"):
        decision = schedule(run.state, "dynamic")
        self.assertEqual((decision.agent_id, decision.action), ("clever", action))
        run.request(key, "clever", action, decision.target_id)
        args = {"length": 6, "perimeter": perimeter}
        values = {**args, "width": width, "area": area}
        run.artifact(key + "-result", key, "calculation", values, (key + "-tool",))
        run.tool(key + "-tool", key, "rectangle_from_perimeter", args,
                 {**args, "width": perimeter // 2 - 6, "area": 6 * (perimeter // 2 - 6)})
        return run.context.aliases[key + "-result"]

    def _check_calculation(self, run, target, perimeter, width, area):
        request = self._schedule_request(run, "check", "VERIFY", target)
        plan = plan_tool_call(request)
        args = {"length": 6, "perimeter": perimeter}
        self.assertEqual((plan.name, plan.arguments), ("rectangle_from_perimeter", args))
        values = {**args, "width": width, "area": area}
        run.tool("check-tool", "check", plan.name, args, values)
        node = self._submit_report(run, request, {"kind": plan.name, **values}, "check-tool")
        self.assertEqual(node.content["goal_key"], "checked")
        self.assertEqual(node.dependency_ids, [target])
        self.assertEqual(run.state.completed_subgoals, ["calculation", "checked"])
        self.assertEqual(run.state.issues, [])
        self.assertEqual(evaluate(run.state).status, "CONTINUE")

    def test_t3_new_version_verify_uses_new_conditions(self):
        run = Replay("T3", "incremental", "latency")
        case = CASES["T3"]
        run.apply(run.event("question", "USER_INPUT", "student", {"text": case["input"]}))
        old = self._publish_calculation(run, "old", 20, 4, 24)
        result = run.apply(run.event("revision", case["type"], "experiment",
                                     {"text": case["text"], "injected": True}))
        self.assertEqual(result.disposition, "accepted")
        self.assertEqual(run.state.version, 2)
        self.assertEqual(run.context.judgments.records[old].status, "INVALIDATED")
        self.assertEqual([issue.kind for issue in run.state.issues], ["STALE"])
        new = self._publish_calculation(run, "new", 24, 6, 36, action="REVISE")
        self.assertEqual([issue.kind for issue in run.state.issues], ["CHECK"])
        self._check_calculation(run, new, 24, 6, 36)
        run.deliver(new)
        self.assertEqual(evaluate(run.state).status, "COMPLETED")

    def test_t3_correction_replaces_an_incorrect_calculation(self):
        run = Replay("T3", "incremental", "latency")
        run.apply(run.event("question", "USER_INPUT", "student", {"text": CASES["T3"]["input"]}))
        wrong = self._publish_calculation(run, "wrong", 20, 5, 30)
        self.assertEqual(run.context.judgments.records[wrong].status, "REJECTED")
        self.assertEqual([issue.kind for issue in run.state.issues], ["ERROR"])
        request = self._schedule_request(run, "fix", "CORRECT", wrong)
        args = {"length": 6, "perimeter": 20}
        self.assertEqual(plan_tool_call(request).arguments, args)
        actual = {**args, "width": 4, "area": 24}
        run.tool("fix-tool", "fix", "rectangle_from_perimeter", args, actual)
        bad_claim = {"kind": "rectangle_from_perimeter", **args, "width": 5, "area": 30}
        correction = {"kind": "rectangle_from_perimeter", **actual}
        node = self._submit_report(run, request, bad_claim, "fix-tool", verdict="incorrect", corrected=correction)
        self.assertEqual(node.content["corrects"], wrong)
        self.assertEqual(run.context.judgments.records[wrong].status, "REJECTED")
        self.assertEqual([issue.kind for issue in run.state.issues], ["CHECK"])
        self._check_calculation(run, node.id, 20, 4, 24)
        run.deliver(node.id)
        self.assertEqual(evaluate(run.state).status, "COMPLETED")

    def test_t4_correction_is_verified_before_delivery(self):
        run = Replay("T4", "incremental", "latency")
        case = CASES["T4"]
        run.apply(run.event("question", "USER_INPUT", "student", {"text": case["input"]}))
        run.request("initial", "clever", "EXPLAIN", run.context.aliases["question"])
        args = {"left": "0.35", "right": "0.4"}
        run.tool("initial-tool", "initial", "compare_decimal", args, {"comparison": -1})
        run.artifact("answer", "initial", "comparison", {**DECIMAL, "op": "lt"}, ("initial-tool",))
        event = run.event("assertion", case["type"], "experiment", {"text": case["text"], "injected": True})
        run.apply(event)
        bad = next(item for item in run.state.claims if item.source_id == event.event_id)
        self.assertEqual(bad.status, "REJECTED")
        self.assertEqual([issue.kind for issue in run.state.issues], ["ERROR"])
        request = self._schedule_request(run, "correct", "CORRECT", bad.id)
        self.assertEqual(plan_tool_call(request).arguments, args)
        run.tool("correct-tool", "correct", "compare_decimal", args, {"comparison": -1})
        node = self._submit_report(run, request, DECIMAL, "correct-tool", verdict="incorrect",
                                   corrected={**DECIMAL, "op": "lt"})
        self.assertEqual(node.content["corrects"], bad.id)
        self.assertEqual(node.evidence_ids, [run.context.receipts["correct-tool"].evidence_id])
        self.assertEqual(run.state.issues, [])
        self.assertEqual(run.state.completed_subgoals, ["answer"])
        self.assertEqual(evaluate(run.state).status, "CONTINUE")
        run.deliver(node.id)
        control = evaluate(run.state)
        self.assertEqual(control.status, "COMPLETED")
        self.assertNotIn(bad.id, control.evidence_ids)

    def test_t4_verify_evidence_can_refute_without_inventing_an_artifact(self):
        run = Replay("T4", "incremental", "latency")
        case = CASES["T4"]
        run.apply(run.event("question", "USER_INPUT", "student", {"text": case["input"]}))
        event = run.event("assertion", case["type"], "experiment", {"text": case["text"], "injected": True})
        run.apply(event)
        bad = next(item for item in run.state.claims if item.source_id == event.event_id)
        self.assertEqual(bad.status, "PENDING")
        request = self._schedule_request(run, "verify", "VERIFY", bad.id)
        tool = plan_tool_call(request)
        run.tool("verify-tool", "verify", tool.name, tool.arguments, {"comparison": -1})
        receipt = run.context.receipts["verify-tool"]
        report = report_payload(request, DECIMAL, receipt, verdict="incorrect")
        result = parse_report(json.dumps(report), request, [receipt], allow_mock=True)
        self.assertIsNone(result.artifact)
        self.assertEqual(result.disposition, "refuted")
        self.assertEqual(run.context.judgments.records[bad.id].status, "REJECTED")
        self.assertEqual(schedule(run.state, "dynamic").action, "CORRECT")
