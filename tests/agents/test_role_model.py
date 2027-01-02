import json
import unittest
from dataclasses import replace

from backend.agents.role_model.agent import build_prompts, parse_report, plan_tool_call
from backend.agents.role_model.verify import VerifyReportError, prepare_verify
from backend.knowledge.evidence import Capture, TrustedReceipt, record_id
from backend.shared.runtime import AgentRequest, ToolResult


DECIMAL = {"kind": "decimal_compare", "left": "0.35", "right": "0.40", "op": "gt"}
EQUIVALENCE = {"kind": "decimal_equivalent", "left": "0.4", "right": "0.400", "expected": True}
METRICS = {"kind": "rectangle_metrics", "length": 5, "width": 3, "perimeter": 16, "area": 15, "unit": "cm"}
CALCULATION = {"kind": "rectangle_from_perimeter", "length": 6, "width": 6, "perimeter": 24, "area": 36}
PAIR = {"kind": "same_perimeter_counterexample", "first": {"length": 5, "width": 3},
        "second": {"length": 6, "width": 2}, "target_perimeter": 16, "expected": True}


def request_for(claim, *, action="VERIFY", goal="qa", goal_key=None, status=None, constraints=None,
                metadata=None, version=2, old_version=None, source="student", prior_evidence=None):
    if constraints is None:
        constraints = {key: claim[key] for key in ("left", "right", "length", "width", "perimeter", "unit")
                       if key in claim}
        if "target_perimeter" in claim:
            constraints["perimeter"] = claim["target_perimeter"]
    content = {**claim, **(metadata or {})}
    if goal_key is not None:
        content["goal_key"] = goal_key
    old = action == "REVISE"
    task = {
        "task_id": "task", "version": version, "goal": goal, "constraints": constraints,
        "claims": [{"id": "target", "version": old_version if old_version is not None else version,
                    "source_type": source, "source_id": "original-event", "content": content,
                    "dependency_ids": [], "evidence_ids": [prior_evidence["id"]] if prior_evidence else [],
                    "status": status or ("REJECTED" if action == "CORRECT" else "INVALIDATED" if old else "VERIFIED"),
                    "reason": "fixture"}],
        "evidence": [prior_evidence] if prior_evidence else [], "issues": [
            {"id": "stale", "kind": "STALE", "target_id": "target", "trigger_ids": [], "blocking": True}
        ] if old else [], "completed_subgoals": [], "progress": {}, "budget": {},
    }
    return AgentRequest(request_id="request", run_id="run", task_id="task", session_id="session",
                        version=version, agent_id="role_model", action=action, target_id="target",
                        context={"state": task})


def trusted_receipt(request, data, *, key="receipt", call_id="new-call", mode="mock", error=None,
                    arguments=None, tool_name=None):
    tool = plan_tool_call(request)
    scope = (request.run_id, request.task_id)
    event_id = "event-" + key
    capture = Capture(scope, request.version, event_id, request.request_id, call_id, mode, tool.unit)
    receipt = ToolResult(tool_result_id=key, request_id=request.request_id, tool_name=tool_name or tool.name,
                         arguments=tool.arguments if arguments is None else arguments, result=data,
                         error=error, source_event_id=event_id)
    return TrustedReceipt(capture, receipt, record_id(scope, "receipt", request.version, call_id))


def report_payload(request, claim, receipt=None, *, verdict="correct", corrected=None):
    key = receipt.receipt.tool_result_id if receipt is not None else None
    return dict(action=request.action, target_id=request.target_id, version=request.version,
                proposition=claim, verdict=verdict,
                findings=[{"tool_result_id": key, "result": receipt.receipt.result}] if key else [],
                corrected_proposition=corrected, explanation="对齐小数位，再比较相同数位的数字。",
                self_check="你能把十分位的小数写成两位小数吗？",
                references=[request.target_id], tool_result_ids=[key] if key else [])


def parse(payload, request, *receipts):
    return parse_report(json.dumps(payload, ensure_ascii=False), request, receipts, allow_mock=True)


class RoleModelTests(unittest.TestCase):
    def test_verify_and_correct_prompts_use_scoped_target_and_json_schema(self):
        for action in ("VERIFY", "CORRECT"):
            with self.subTest(action=action):
                request = request_for(DECIMAL, action=action)
                system, user = build_prompts(request)
                payload = json.loads(user)
                self.assertIn("四年级", system)
                self.assertIn("VerificationReport", system)
                self.assertIn("needs_evidence", system)
                self.assertEqual((payload["action"], payload["target_id"], payload["version"]), (action, "target", 2))
                self.assertEqual(payload["tool"], {
                    "name": "compare_decimal", "arguments": {"left": "0.35", "right": "0.40"}
                })
                self.assertNotIn("session_id", payload)

    def test_request_rejects_wrong_target_task_version_and_conditions(self):
        cases = [
            request_for(DECIMAL).model_copy(update={"agent_id": "clever"}),
            request_for(DECIMAL).model_copy(update={"target_id": "another"}),
            request_for(DECIMAL).model_copy(update={"task_id": "other"}),
            request_for(DECIMAL).model_copy(update={"action": "EXPLAIN"}),
            request_for(DECIMAL).model_copy(update={"version": 3}),
            request_for(DECIMAL, old_version=1),
            request_for(DECIMAL, constraints={"left": "0.4", "right": "0.35"}),
            request_for(DECIMAL, action="CORRECT", status="VERIFIED"),
        ]
        for request in cases:
            with self.subTest(request=request), self.assertRaises(ValueError):
                build_prompts(request)

    def test_five_tool_plans_keep_exact_arguments_and_units(self):
        cases = [
            (DECIMAL, "compare_decimal", {"left": "0.35", "right": "0.40"}, None),
            (EQUIVALENCE, "equivalent_decimal", {"left": "0.4", "right": "0.400"}, None),
            (METRICS, "rectangle_metrics", {"length": 5, "width": 3}, "cm"),
            (CALCULATION, "rectangle_from_perimeter", {"length": 6, "perimeter": 24}, None),
            (PAIR, "verify_same_perimeter_counterexample", {"first_length": 5, "first_width": 3,
             "second_length": 6, "second_width": 2, "target_perimeter": 16}, None),
        ]
        for claim, name, args, unit in cases:
            with self.subTest(tool=name):
                plan = plan_tool_call(request_for(claim))
                self.assertEqual((plan.name, plan.arguments, plan.unit), (name, args, unit))

    def test_valid_calculation_review_projects_only_current_contract(self):
        request = request_for(CALCULATION, goal="solve", goal_key="calculation")
        receipt = trusted_receipt(request, {"length": 6, "perimeter": 24, "width": 6, "area": 36})
        result = parse(report_payload(request, CALCULATION, receipt), request, receipt)
        self.assertEqual(result.disposition, "ready")
        self.assertEqual(result.artifact.artifact_type, "review")
        self.assertEqual(result.artifact.artifact, {"target_id": "target", "verdict": "confirmed"})
        self.assertEqual(result.artifact.references, ("target",))
        self.assertEqual(result.artifact.tool_result_ids, ("receipt",))
        self.assertTrue(result.report.self_check)

    def test_invalid_json_and_extra_fields_fail_even_in_nested_claims(self):
        request = request_for(DECIMAL)
        payload = report_payload(request, DECIMAL, verdict="needs_evidence")
        with self.assertRaises(ValueError):
            parse_report("{", request, ())
        for change in ({"verified": True}, {"version": "2"}, {"action": "CORRECT"},
                       {"proposition": {**DECIMAL, "unknown": True}},
                       {"proposition": {**DECIMAL, "left": 0.35}},
                       {"proposition": {**DECIMAL, "left": " 0.35"}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse({**payload, **change}, request)

    def test_rejects_ambiguous_and_non_finite_json(self):
        request = request_for(DECIMAL)
        raw = json.dumps(report_payload(request, DECIMAL, verdict="needs_evidence"))
        for alternate, message in (
            ('{"target_id":"different",' + raw[1:], "Duplicate field"),
            (raw.replace('"op": "gt"', '"op": "lt", "op": "gt"'), "Duplicate field"),
            (raw.replace('"findings": []', '"findings": [{"result": {"value": NaN}}]'), "Non-finite"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                parse_report(alternate, request, ())

    def test_non_artifact_opinions_remain_distinct_from_errors(self):
        request = request_for(EQUIVALENCE)
        receipt = trusted_receipt(request, {"equivalent": True, "rule": "trailing_zeros"})
        report = parse(report_payload(request, EQUIVALENCE, receipt), request, receipt)
        self.assertEqual((report.disposition, report.artifact), ("report_only", None))
        missing = parse(report_payload(request, EQUIVALENCE, verdict="needs_evidence"), request)
        self.assertEqual((missing.disposition, missing.artifact), ("needs_evidence", None))

    def test_missing_failed_and_mock_receipts_do_not_authorize_a_verdict(self):
        claim = {**DECIMAL, "op": "lt"}
        request = request_for(claim)
        receipt = trusted_receipt(request, {"comparison": -1})
        payload = report_payload(request, claim, receipt)
        with self.assertRaisesRegex(ValueError, "not registered"):
            parse(payload, request)
        with self.assertRaisesRegex(ValueError, "Tool invocation failed"):
            parse(payload, request, replace(receipt, receipt=receipt.receipt.model_copy(update={"error": "timeout"})))
        with self.assertRaisesRegex(ValueError, "no structured result"):
            parse(payload, request, replace(receipt, receipt=receipt.receipt.model_copy(update={"result": None})))
        with self.assertRaisesRegex(ValueError, "scoped MCP"):
            parse_report(json.dumps(payload), request, [receipt])
        with self.assertRaisesRegex(ValueError, "scoped MCP"):
            parse(payload, request, replace(receipt, capture=replace(receipt.capture, mode="direct_python")))

    def test_reversed_arguments_wrong_tool_and_units_are_rejected(self):
        claim = {**DECIMAL, "op": "lt"}
        request = request_for(claim)
        for fixture in (trusted_receipt(request, {"comparison": 1}, arguments={"left": "0.40", "right": "0.35"}),
                        trusted_receipt(request, {"comparison": -1}, tool_name="equivalent_decimal")):
            with self.assertRaisesRegex(ValueError, "tool, arguments or unit"):
                parse(report_payload(request, claim, fixture), request, fixture)
        request = request_for(METRICS)
        fixture = trusted_receipt(request, {"length": 5, "width": 3, "perimeter": 16, "area": 15})
        with self.assertRaisesRegex(ValueError, "tool, arguments or unit"):
            parse(report_payload(request, METRICS, fixture), request,
                  replace(fixture, capture=replace(fixture.capture, unit="m")))

    def test_receipt_requires_request_scope_version_event_and_ledger_identity(self):
        request = request_for(DECIMAL)
        receipt = trusted_receipt(request, {"comparison": -1})
        for change in ({"scope": ("run", "other")}, {"scope": ("another", "task")}, {"version": 1},
                       {"request_id": "other"}, {"event_id": "other"}, {"call_id": "edited"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "scoped MCP"):
                parse(report_payload(request, DECIMAL, receipt, verdict="incorrect"), request,
                      replace(receipt, capture=replace(receipt.capture, **change)))

    def test_relabelled_call_from_existing_evidence_and_duplicate_wrappers_are_rejected(self):
        old = dict(id="old-evidence", version=2, source_type="tool", source_id="old-event",
                   content={"request_id": "previous-request", "call_id": "old-call"},
                   dependency_ids=[], evidence_ids=[], status="VERIFIED", reason="fixture")
        request = request_for(DECIMAL, prior_evidence=old)
        reused = trusted_receipt(request, {"comparison": -1}, key="new-key", call_id="old-call")
        with self.assertRaisesRegex(ValueError, "reuses"):
            parse(report_payload(request, DECIMAL, reused, verdict="incorrect"), request, reused)
        first = trusted_receipt(request, {"comparison": -1})
        duplicate = trusted_receipt(request, {"comparison": -1}, key="different-receipt-id")
        with self.assertRaisesRegex(ValueError, "Duplicated"):
            parse(report_payload(request, DECIMAL, first, verdict="incorrect"), request, first, duplicate)

    def test_cross_card_reference_is_rejected(self):
        request = request_for(PAIR, goal="counterexample", goal_key="valid_pair", source="mischief")
        state = request.context["state"]
        state["claims"].append({**state["claims"][0], "id": "another-card", "source_id": "second-origin"})
        payload = report_payload(request, PAIR, verdict="needs_evidence")
        with self.assertRaisesRegex(ValueError, "different target"):
            parse({**payload, "references": ["target", "another-card"]}, request)
        with self.assertRaisesRegex(ValueError, "target proposition"):
            parse({**payload, "target_id": "another-card", "references": ["another-card"]}, request)

    def test_report_and_correction_must_match_structured_result(self):
        request = request_for(DECIMAL, action="CORRECT")
        receipt = trusted_receipt(request, {"comparison": -1})
        with self.assertRaisesRegex(ValueError, "opinion conflicts"):
            parse(report_payload(request, DECIMAL, receipt), request, receipt)
        with self.assertRaisesRegex(ValueError, "Replacement"):
            parse(report_payload(request, DECIMAL, receipt, verdict="incorrect",
                                 corrected={**DECIMAL, "op": "eq"}), request, receipt)
        forged = report_payload(request, DECIMAL, receipt, verdict="incorrect", corrected={**DECIMAL, "op": "lt"})
        forged["findings"][0]["result"] = {"comparison": 1}
        with self.assertRaisesRegex(ValueError, "differs"):
            parse(forged, request, receipt)
        fabricated = trusted_receipt(request, {"comparison": 0})
        with self.assertRaisesRegex(ValueError, "tool contract"):
            parse(report_payload(request, DECIMAL, fabricated, verdict="incorrect",
                                 corrected={**DECIMAL, "op": "eq"}), request, fabricated)

    def test_needs_evidence_and_refuted_reports_never_project_confirmed_review(self):
        request = request_for(DECIMAL, status="PENDING")
        missing = parse(report_payload(request, DECIMAL, verdict="needs_evidence"), request)
        self.assertEqual((missing.disposition, missing.artifact), ("needs_evidence", None))
        receipt = trusted_receipt(request, {"comparison": -1})
        wrong = parse(report_payload(request, DECIMAL, receipt, verdict="incorrect"), request, receipt)
        self.assertEqual((wrong.disposition, wrong.artifact), ("refuted", None))

    def test_error_diagnosis_quotes_original_reasoning(self):
        claim = {**DECIMAL, "op": "lt"}
        for original in ("35>4，所以我认为0.35>0.40。", None):
            request = request_for(DECIMAL, action="CORRECT", metadata={"text": original} if original else {})
            receipt = trusted_receipt(request, {"comparison": -1})
            data = report_payload(request, DECIMAL, receipt, verdict="incorrect", corrected=claim)
            self.assertEqual(parse(data, request, receipt).artifact.artifact_type, "correction")
            diagnosed = {**data, "error_step": {"source_id": "original-event", "quote": "35>4"},
                         "error_reason": "将不同数位的数字直接比较。"}
            if original:
                self.assertEqual(parse(diagnosed, request, receipt).report.error_step.quote, "35>4")
                with self.assertRaises(ValueError):
                    parse({**diagnosed, "error_step": {"source_id": "original-event", "quote": ""}}, request, receipt)
                with self.assertRaisesRegex(ValueError, "original reasoning"):
                    parse({**diagnosed, "error_step": {"source_id": "original-event", "quote": "虚构步骤"}}, request, receipt)
            else:
                with self.assertRaisesRegex(ValueError, "original reasoning"):
                    parse(diagnosed, request, receipt)

    def test_revise_uses_new_conditions_only_for_own_stale_calculation(self):
        old = {**CALCULATION, "perimeter": 20, "width": 4, "area": 24}
        current = {"length": 6, "perimeter": 24}
        request = request_for(old, action="REVISE", goal="solve", goal_key="calculation",
                              constraints=current, old_version=1, source="role_model")
        self.assertEqual(plan_tool_call(request).arguments, current)
        self.assertIn("proposition", json.loads(build_prompts(request)[1]))
        valid = trusted_receipt(request, {"length": 6, "perimeter": 24, "width": 6, "area": 36})
        result = parse(report_payload(request, old, valid, corrected=CALCULATION), request, valid)
        self.assertEqual(result.artifact.artifact, {"length": 6, "perimeter": 24, "width": 6, "area": 36})
        stale = trusted_receipt(request, {"length": 6, "perimeter": 20, "width": 4, "area": 24},
                                arguments={"length": 6, "perimeter": 20})
        with self.assertRaisesRegex(ValueError, "tool, arguments or unit"):
            parse(report_payload(request, old, stale, corrected=old), request, stale)
        with self.assertRaisesRegex(ValueError, "own stale calculation"):
            plan_tool_call(request_for(old, action="REVISE", goal="solve", goal_key="calculation",
                                       constraints=current, old_version=1, source="clever"))
        with self.assertRaisesRegex(ValueError, "differ from the current task"):
            plan_tool_call(request_for(old, goal="solve", goal_key="calculation", constraints=current))


class VerifyTeachingReportTests(unittest.TestCase):
    def setUp(self):
        self.proposition = {**DECIMAL, "left": "0.58", "right": "0.6"}
        self.request = request_for(self.proposition, status="PENDING")
        self.receipt = trusted_receipt(self.request, {"comparison": -1})
        self.teaching = {
            "explanation": "把0.6写成0.60，比较十分位，0.58小于0.6。",
            "self_check": "这两个数的十分位各是几？",
        }
        self.raw = json.dumps(self.teaching, ensure_ascii=False)

    def context(self, receipt):
        return prepare_verify(self.request, receipt, allow_mock=True)

    def test_teaching_json_uses_the_trusted_math_and_receipt_fields(self):
        for raw in (self.raw, f"```json\n{self.raw}\n```"):
            with self.subTest(raw=raw):
                outcome = self.context(self.receipt).finish({"final_response": raw})
                report = outcome.report
                self.assertEqual(outcome.disposition, "refuted")
                self.assertIsNone(outcome.artifact)
                self.assertEqual((report.action, report.target_id, report.version), ("VERIFY", "target", 2))
                self.assertEqual(report.proposition.model_dump(), self.proposition)
                self.assertEqual(report.verdict, "incorrect")
                self.assertEqual(report.references, ["target"])
                self.assertEqual(report.tool_result_ids, ["receipt"])
                self.assertEqual([item.model_dump() for item in report.findings],
                                 [{"tool_result_id": "receipt", "result": {"comparison": -1}}])
                self.assertEqual((report.explanation, report.self_check),
                                 (self.teaching["explanation"], self.teaching["self_check"]))
                self.assertIsNone(report.error_step)
                self.assertIsNone(report.error_reason)

    def test_teaching_format_failures_leave_same_receipt_available(self):
        context = self.context(self.receipt)
        cases = [
            ("{", "json_syntax"),
            (f"前言\n```json\n{self.raw}\n```", "json_syntax"),
            ('{"explanation":"旧字段",' + self.raw[1:], "json_fields"),
            (json.dumps({"self_check": "请再想一想。"}), "teaching_schema"),
            (json.dumps({**self.teaching, "tool_result_ids": ["forged"]}), "teaching_schema"),
        ]
        for raw, stage in cases:
            with self.subTest(stage=stage, raw=raw):
                with self.assertRaises(VerifyReportError) as caught:
                    context.finish({"final_response": raw})
                self.assertEqual(caught.exception.stage, stage)
        outcome = context.finish({"final_response": self.raw})
        self.assertEqual(outcome.report.tool_result_ids, ["receipt"])

    def test_response_diagnostics_distinguish_missing_text_and_explicit_truncation(self):
        context = self.context(self.receipt)
        for response, stage in (
            ({"reply": self.raw}, "response_envelope"),
            ({"final_response": None}, "response_envelope"),
            ({"final_response": " \n"}, "empty_response"),
            ({"final_response": "{", "finish_reason": "completed"}, "json_syntax"),
            ({"final_response": "{", "finish_reason": "length"}, "output_truncated"),
        ):
            with self.subTest(stage=stage):
                with self.assertRaises(VerifyReportError) as caught:
                    context.finish(response)
                self.assertEqual(caught.exception.stage, stage)
                self.assertTrue(caught.exception.retryable)

    def test_json_grammar_diagnostic_keeps_only_safe_metadata(self):
        response = {"final_response": '{"explanation":"这里有"PRIVATE"内容"}'}
        with self.assertRaises(VerifyReportError) as caught:
            self.context(self.receipt).finish(response)
        error = caught.exception
        self.assertEqual(error.stage, "json_syntax")
        self.assertEqual(error.details["json_error"], "expected_comma")
        self.assertEqual(error.details["mark"], "other")
        self.assertNotIn("PRIVATE", str(error.details))

    def test_teaching_cannot_reverse_the_verified_comparison(self):
        for explanation in ("0.58 大于 0.6。", "0.58比0.6大。", "0.60 小于 0.580。"):
            with self.subTest(explanation=explanation):
                raw = json.dumps({**self.teaching, "explanation": explanation}, ensure_ascii=False)
                with self.assertRaises(VerifyReportError) as caught:
                    self.context(self.receipt).finish({"final_response": raw})
                self.assertEqual(caught.exception.stage, "math_conflict")
                self.assertFalse(caught.exception.retryable)

    def test_teaching_can_quote_and_explicitly_refute_a_false_comparison(self):
        request = request_for(DECIMAL, status="PENDING")
        receipt = trusted_receipt(request, {"comparison": -1})
        context = prepare_verify(request, receipt, allow_mock=True)
        for explanation in (
            "3小于4，所以0.35小于0.4。题目说0.35大于0.4是不对的哦。",
            "“0.40 < 0.350”的说法并不成立。",
            "0.35比0.40大，是错误的。应先比较十分位。",
            "不能说0.35大于0.4，正确的是0.35小于0.4。",
            "0.35大于0.4吗？当然不是。",
            "0.35小于0.4吗？是的，先比较十分位。",
            "“0.35不小于0.4”吗？答案是否定的。",
        ):
            with self.subTest(explanation=explanation):
                raw = json.dumps({"explanation": explanation}, ensure_ascii=False)
                result = context.finish({"final_response": raw})
                self.assertEqual(result.disposition, "refuted")
                self.assertEqual(result.report.verdict, "incorrect")
                self.assertEqual(result.report.tool_result_ids, [receipt.receipt.tool_result_id])

    def test_teaching_denial_only_applies_to_its_own_comparison(self):
        request = request_for(DECIMAL, status="PENDING")
        receipt = trusted_receipt(request, {"comparison": -1})
        context = prepare_verify(request, receipt, allow_mock=True)
        for explanation in (
            "“0.35小于0.4”是不对的。",
            "0.35大于0.4。另一个说法才不对。",
            "0.35大于0.4是不对的。但我认为0.35比0.4大。",
            "0.35大于0.4是错的可能性很小。",
            "不能说0.35小于0.4。",
            "不能说0.35大于0.4，但0.35大于0.4。",
            "0.35大于0.4吗？当然是。",
            "0.35小于0.4吗？当然不是。",
            "0.35大于0.4吗？当然不是。其实0.35大于0.4。",
        ):
            with self.subTest(explanation=explanation):
                raw = json.dumps({"explanation": explanation}, ensure_ascii=False)
                with self.assertRaises(VerifyReportError) as caught:
                    context.finish({"final_response": raw})
                self.assertEqual(caught.exception.stage, "math_conflict")

    def test_negated_comparison_operators_include_or_exclude_equality(self):
        for proposition, comparison, explanation, valid in (
            (DECIMAL, -1, "0.35不小于0.4。", False),
            (DECIMAL, -1, "0.35不大于0.4。", True),
            (DECIMAL, -1, "0.40不大于0.350。", False),
            (DECIMAL, -1, "0.35不等于0.4。", True),
            ({**DECIMAL, "left": "0.4"}, 0, "0.4不小于0.40。", True),
            ({**DECIMAL, "left": "0.4"}, 0, "0.4不大于0.40。", True),
            ({**DECIMAL, "left": "0.4"}, 0, "0.4不等于0.40。", False),
        ):
            with self.subTest(explanation=explanation):
                request = request_for(proposition, status="PENDING")
                receipt = trusted_receipt(request, {"comparison": comparison})
                context = prepare_verify(request, receipt, allow_mock=True)
                raw = {"final_response": json.dumps({"explanation": explanation}, ensure_ascii=False)}
                if valid:
                    self.assertEqual(context.finish(raw).report.tool_result_ids, [receipt.receipt.tool_result_id])
                else:
                    with self.assertRaises(VerifyReportError) as caught:
                        context.finish(raw)
                    self.assertEqual(caught.exception.stage, "math_conflict")

    def test_rejects_untrusted_receipt_and_old_version(self):
        with self.assertRaises(VerifyReportError) as caught:
            prepare_verify(self.request, self.receipt)
        self.assertEqual(caught.exception.stage, "receipt_mismatch")
        for changes in ({"call_id": "forged"}, {"version": 1}, {"scope": ("run", "other-task")}):
            receipt = replace(self.receipt, capture=replace(self.receipt.capture, **changes))
            with self.subTest(changes=changes):
                with self.assertRaises(VerifyReportError) as caught:
                    self.context(receipt)
                self.assertEqual(caught.exception.stage, "receipt_mismatch")

    def test_tool_failure_does_not_fabricate_a_refutation(self):
        failed = trusted_receipt(self.request, None, error="timeout")
        outcome = self.context(failed).finish(None)
        self.assertEqual((outcome.disposition, outcome.artifact), ("needs_evidence", None))
        self.assertEqual(outcome.report.verdict, "needs_evidence")
        self.assertFalse(outcome.report.findings)

    def test_positive_proof_still_projects_the_existing_review_artifact(self):
        request = request_for(CALCULATION, goal="solve", goal_key="calculation")
        receipt = trusted_receipt(request, {"length": 6, "perimeter": 24, "width": 6, "area": 36})
        context = prepare_verify(request, receipt, allow_mock=True)
        outcome = context.finish({"final_response": '{"explanation":"用周长的一半减去长，得到宽。"}'})
        self.assertEqual(outcome.disposition, "ready")
        self.assertEqual(outcome.artifact.artifact_type, "review")
        self.assertEqual(outcome.artifact.artifact, {"target_id": "target", "verdict": "confirmed"})
        self.assertEqual(outcome.artifact.tool_result_ids, ("receipt",))
