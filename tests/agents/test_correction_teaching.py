"""B's teaching boundary with explicitly simulated receipts and model callbacks."""
import json
from unittest import TestCase

from backend.agents.role_model.verify import VerifyReportError, prepare_teaching, run_teaching
from tests.agents.test_role_model import (
    CALCULATION, DECIMAL, EQUIVALENCE, METRICS, parse, report_payload, request_for, trusted_receipt,
)


def reply(text, question=None):
    return {"final_response": json.dumps({"explanation": text, "self_check": question})}


def revised():
    old = {**CALCULATION, "width": 4, "perimeter": 20, "area": 24, "unit": "cm"}
    request = request_for(old, action="REVISE", goal="solve", goal_key="calculation",
                          old_version=1, source="role_model",
                          constraints={"length": 6, "perimeter": 24, "unit": "cm", "problem_text": "旧周长20"})
    receipt = trusted_receipt(request, {"length": 6, "width": 6, "perimeter": 24, "area": 36})
    return old, request, receipt


class CorrectionTeachingTests(TestCase):
    def setUp(self):
        self.request = request_for(DECIMAL, action="CORRECT")
        self.trusted = trusted_receipt(self.request, {"comparison": -1})

    def test_refutation_is_local_and_requires_conclusion(self):
        context = prepare_teaching(self.request, self.trusted, allow_mock=True)
        answer = context.finish(reply("题目说0.35大于0.4是不对的哦。正确的是0.35小于0.4。"))
        self.assertEqual(answer.artifact.artifact["predicate"], {**DECIMAL, "op": "lt"})
        self.assertEqual(answer.artifact.tool_result_ids, ("receipt",))
        for text in ("0.35大于0.40。", "0.35小于0.40是不对的。", "0.35小于0.50。",
                     "3小于4。", "不确定。", "0.35小于0.40。答案可能错了。"):
            with self.subTest(text=text), self.assertRaises(VerifyReportError):
                context.finish(reply(text))
        with self.assertRaises(VerifyReportError):
            context.finish(reply(context.lesson.text, "所以0.35更大吗？"))

    def test_revision_uses_only_current_steps_units_and_formula(self):
        _, request, receipt = revised()
        context = prepare_teaching(request, receipt, allow_mock=True)
        data = json.loads(context.build_prompts()[1])
        self.assertEqual(data["constraints"], {"length": 6, "perimeter": 24, "unit": "cm"})
        self.assertNotIn("20", str(data))
        self.assertNotIn("proposition", data)
        text = context.lesson.text
        outcome = context.finish(reply(text))
        self.assertIn("周长是24厘米", text)
        self.assertIn("6×6=36平方厘米", text)
        self.assertEqual(outcome.artifact.artifact, receipt.receipt.result)
        self.assertEqual(outcome.report.version, 2)
        for wrong in ("周长是20厘米。", text.replace("周长是24", "面积是24"),
                      text.replace("24÷2−6", "24÷2+6"), text.replace("平方厘米", "厘米"),
                      text + "面积36不对。"):
            with self.subTest(wrong=wrong), self.assertRaises(VerifyReportError):
                context.finish(reply(wrong))

    def test_legacy_revision_sanitizes_all_free_text_before_projection(self):
        old, request, receipt = revised()
        payload = report_payload(request, old, receipt, corrected={**CALCULATION, "unit": "cm"})
        payload.update(explanation="周长20，所以面积36是错的。", self_check="周长20对吗？",
                       collaboration_request="请证实周长20。")
        with self.assertLogs("backend.agents.role_model.agent", level="INFO") as logs:
            result = parse(payload, request, receipt)
        self.assertIn("template_fallback", logs.output[0])
        self.assertIsNone(result.report.collaboration_request)
        self.assertNotIn("20", result.report.explanation + result.report.self_check)
        self.assertIn("36平方厘米", result.report.explanation)

    def test_second_attempt_reuses_receipt_and_reports_true_source(self):
        for success in (True, False):
            calls, diagnostics = [], []

            def scripted(system, user, *, agent_id):
                calls.append((user, agent_id))
                if success and len(calls) == 2:
                    return reply("".join(json.loads(user)["verified_steps"]))
                return reply("0.35大于0.40。")

            result = run_teaching(self.request, self.trusted, scripted, diagnostics, allow_mock=True)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0], calls[1])
            self.assertEqual(diagnostics[0]["stage"], "math_conflict")
            self.assertEqual(diagnostics[-1]["source"], "model" if success else "verified_steps")
            self.assertEqual(diagnostics[-1]["attempt"], 2)
            self.assertEqual(result.report.tool_result_ids, ["receipt"])
            self.assertEqual(result.artifact.artifact["explanation"], result.report.explanation)
            self.assertIn("0.35小于0.40", result.report.explanation)

    def test_format_failures_and_revision_fallback(self):
        _, request, receipt = revised()
        replies = iter([{"final_response": "{"}, reply("面积是24。")])
        diagnostics = []
        outcome = run_teaching(request, receipt, lambda *a, **kw: next(replies), diagnostics, allow_mock=True)
        self.assertEqual([row["stage"] for row in diagnostics],
                         ["json_syntax", "unverified_teaching", "template_fallback"])
        self.assertIn("36平方厘米", outcome.report.explanation)

    def test_missing_forged_or_inapplicable_receipt_cannot_publish(self):
        def unexpected(*args, **kwargs):
            self.fail("Invalid receipt must not reach the model")

        diagnostics = []
        for bad in (trusted_receipt(self.request, {"comparison": 1}), self.trusted):
            with self.assertRaises(VerifyReportError):
                run_teaching(self.request, bad, unexpected, diagnostics, allow_mock=bad is not self.trusted)
            self.assertEqual(diagnostics[-1]["source"], "rejected")
        failed = trusted_receipt(self.request, None, error="failed")
        result = run_teaching(self.request, failed, unexpected, diagnostics, allow_mock=True)
        self.assertEqual(result.disposition, "needs_evidence")
        self.assertIsNone(result.artifact)
        self.assertFalse(result.report.tool_result_ids)

    def test_equivalence_and_metrics_cannot_invert_verified_facts(self):
        for claim, result, bad in (
            (EQUIVALENCE, {"equivalent": True, "rule": "trailing_zeros"}, "去掉末尾的零会变小。"),
            (METRICS, {"length": 5, "width": 3, "perimeter": 16, "area": 15}, "周长是15，面积是16。"),
        ):
            request = request_for(claim, goal="solve" if claim is METRICS else "qa")
            context = prepare_teaching(request, trusted_receipt(request, result), allow_mock=True)
            with self.assertRaises(VerifyReportError):
                context.finish(reply(bad))
            self.assertNotIn(bad, context.fallback().report.explanation)

    def test_first_attempt_and_transport_failure_have_distinct_diagnostics(self):
        diagnostics = []
        def success(system, user, *, agent_id):
            return reply("".join(json.loads(user)["verified_steps"]))

        result = run_teaching(self.request, self.trusted, success, diagnostics, allow_mock=True)
        self.assertEqual(diagnostics, [{"attempt": 1, "stage": "accepted", "source": "model",
                                        "output_chars": len(reply(result.report.explanation)["final_response"]),
                                        "markdown_fence": False}])
        self.assertNotIn("comparison", result.report.explanation)
        self.assertNotIn("gt", result.report.explanation)

        def offline(*args, **kwargs):
            raise TimeoutError("not safe for diagnostics")

        diagnostics.clear()
        with self.assertRaises(TimeoutError):
            run_teaching(self.request, self.trusted, offline, diagnostics, allow_mock=True)
        self.assertEqual(diagnostics, [{"attempt": 1, "stage": "model_execution", "source": "rejected"}])
