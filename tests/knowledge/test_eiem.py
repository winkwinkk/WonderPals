import unittest

from backend.knowledge.evidence import EvidenceGraph, Justification
from backend.knowledge.math_claims import match_receipt, parse_proposition, validate_math_receipt
from backend.knowledge.state import plan_fixture_delivery
from backend.shared.runtime import DialogueEvent, ToolResult
from backend.shared.state import Claim, Evidence
from tests.knowledge.test_eiem_t2 import Replay


def receipt(tool, args, result, error=None):
    return ToolResult(tool_result_id="receipt", request_id="req", tool_name=tool,
                      arguments=args, result=result, error=error, source_event_id="event")


class MathClaimTests(unittest.TestCase):
    def test_all_five_contracts(self):
        first = {"length": 5, "width": 3, "perimeter": 16, "area": 15}
        second = {"length": 6, "width": 2, "perimeter": 16, "area": 12}
        sizes = {"first_length": 5, "first_width": 3, "second_length": 6,
                 "second_width": 2, "target_perimeter": 16}
        for claim, tool in (
            (dict(kind="decimal_compare", left="0.35", right="0.4", op="lt"),
             receipt("compare_decimal", {"left": "0.35", "right": "0.4"}, {"comparison": -1})),
            (dict(kind="decimal_equivalent", left="0.4", right="0.40", expected=True, rule="trailing_zeros"),
             receipt("equivalent_decimal", {"left": "0.4", "right": "0.40"},
                     {"equivalent": True, "rule": "trailing_zeros"})),
            (dict(first, kind="rectangle_metrics"), receipt("rectangle_metrics", {"length": 5, "width": 3}, first)),
            (dict(kind="rectangle_from_perimeter", length=6, width=4, perimeter=20, area=24),
             receipt("rectangle_from_perimeter", {"length": 6, "perimeter": 20},
                     {"length": 6, "width": 4, "perimeter": 20, "area": 24})),
            (dict(kind="same_perimeter_counterexample", first={"length": 5, "width": 3},
                  second={"length": 6, "width": 2}, target_perimeter=16, expected=True),
             receipt("verify_same_perimeter_counterexample", sizes,
                     {"first": first, "second": second, "target_perimeter": 16,
                      "matches_target_perimeter": True, "areas_differ": True,
                      "is_counterexample": True, "reason": "different_areas"})),
        ):
            with self.subTest(kind=claim["kind"]):
                self.assertEqual(match_receipt(parse_proposition(claim), tool), "support")

    def test_wrong_op_is_refuted_but_wrong_order_or_tool_is_unrelated(self):
        p = parse_proposition(dict(kind="decimal_compare", left="0.35", right="0.4", op="gt"))
        t = receipt("compare_decimal", {"left": "0.35", "right": "0.4"}, {"comparison": -1})
        self.assertEqual(match_receipt(p, t), "refute")
        self.assertIsNone(match_receipt(p, t.model_copy(update={"arguments": {"left": "0.4", "right": "0.35"},
                                                              "result": {"comparison": 1}})))
        self.assertIsNone(match_receipt(p, t.model_copy(update={"tool_name": "equivalent_decimal"})))

    def test_equivalence_representation_and_units_are_preserved(self):
        p = parse_proposition(dict(kind="decimal_equivalent", left="02.3", right="2.30",
                                   expected=True, rule="trailing_zeros"))
        t = receipt("equivalent_decimal", {"left": "02.3", "right": "2.30"},
                    {"equivalent": True, "rule": "numeric_equivalence"})
        self.assertEqual(match_receipt(p, t), "refute")
        p = parse_proposition(dict(kind="rectangle_metrics", length=3, width=5, perimeter=16, area=15, unit="cm"))
        t = receipt("rectangle_metrics", {"length": 3, "width": 5},
                    {"length": 3, "width": 5, "perimeter": 16, "area": 15})
        self.assertIsNone(match_receipt(p, t, unit="m"))
        self.assertEqual(match_receipt(p, t, unit="cm"), "support")

    def test_wrong_types_failure_and_inconsistent_results_are_rejected(self):
        args = {"left": "0.4", "right": "0.35"}
        for value in (True, 1.0, -1, 2, None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_math_receipt(receipt("compare_decimal", args, {"comparison": value}))
        with self.assertRaises(ValueError):
            validate_math_receipt(receipt("compare_decimal", args, {"comparison": 1}, "timeout"))
        with self.assertRaises(TypeError):
            validate_math_receipt(receipt("rectangle_metrics", {"length": True, "width": 2}, {
                "length": 1, "width": 2, "perimeter": 6, "area": 2,
            }))


def node(key, cls=Claim, version=1):
    return cls(id=key, version=version, source_type="fixture", source_id=key, content={},
               dependency_ids=[], evidence_ids=[], reason="graph fixture",
               status="PENDING" if cls == Claim else "VERIFIED")


class EvidenceGraphTests(unittest.TestCase):
    def test_support_refutation_and_conflict(self):
        graph = EvidenceGraph()
        for value in (node("q"), node("positive", Evidence), node("negative", Evidence)):
            graph.add(value)
        self.assertEqual(graph.rejudge(1)["q"].status, "PENDING")
        graph.justify(Justification("yes", "q", "support", evidence=("positive",)))
        self.assertEqual(graph.rejudge(1)["q"].status, "VERIFIED")
        graph.justify(Justification("no", "q", "refute", evidence=("negative",)))
        conflict = graph.rejudge(1)["q"]
        self.assertEqual(conflict.status, "CONFLICT")
        self.assertFalse(conflict.evidence_ids)
        self.assertEqual(graph.by_premise["negative"], {"no"})

    def test_missing_edge_cycle_and_old_proof_are_excluded(self):
        graph = EvidenceGraph()
        for value in (node("a", version=2), node("b", version=2), node("old", Evidence)):
            graph.add(value)
        with self.assertRaisesRegex(ValueError, "Unknown"):
            graph.justify(Justification("missing", "a", "support", ("absent",)))
        graph.justify(Justification("a-needs-b", "a", "support", ("b",)))
        with self.assertRaisesRegex(ValueError, "Cyclic"):
            graph.justify(Justification("b-needs-a", "b", "support", ("a",)))
        graph.justify(Justification("b-needs-old", "b", "support", evidence=("old",)))
        self.assertEqual({k: v.status for k,v in graph.rejudge(2).items()},
                         {"a": "PENDING", "b": "PENDING", "old": "INVALIDATED"})


class IngressTests(unittest.TestCase):
    def setUp(self):
        self.run = Replay()
        self.run.start()

    def test_duplicate_id_and_conflicting_reuse(self):
        r = self.run
        original = r.state.model_copy(deep=True)
        revision = r.context.revision
        event = r.get_event("u2")
        self.assertEqual(r.apply(event).disposition, "duplicate")
        event.payload["text"] += "changed"
        self.assertEqual(r.apply(event).disposition, "integrity_conflict")
        self.assertEqual(r.state, original)
        self.assertEqual(r.context.revision, revision)

    def test_old_future_and_foreign_events_do_not_publish_evidence(self):
        r = self.run
        state_before = r.state.model_copy(deep=True)
        for update in ({"run_id": "other"}, {"task_id": "other"}, {"version": 2}):
            with self.subTest(update=update):
                event = r.get_event("tm1").model_copy(update=update)
                self.assertEqual(r.apply(event, r.capture(event)).disposition, "stale")
        r.state.version = r.context.version = 2
        event = r.get_event("tm1")
        self.assertEqual(r.apply(event, r.capture(event)).disposition, "stale")
        self.assertEqual(r.state.evidence, state_before.evidence)
        self.assertFalse(r.context.receipts)

    def test_failed_tool_and_agent_error_leave_pending_claims(self):
        r = self.run
        r.play("a2")
        event = r.get_event("tm1")
        event.payload["is_error"] = True
        event.payload["receipt"].update(result=None, error="timeout")
        self.assertTrue(r.apply(event, r.capture(event)).diagnostics)
        error = DialogueEvent(event_id="err", run_id="r2", task_id="t2", version=1, type="AGENT_ERROR",
                              source="mischief", payload={"request_id": "r2-ch", "error": "timeout"}, related_ids=[])
        self.assertTrue(r.apply(error).diagnostics)
        self.assertEqual(r.record("k").status, "PENDING")
        self.assertFalse(r.context.receipts)
        self.assertNotIn(event.payload["receipt"]["tool_result_id"], r.context.pending_by_receipt)
        self.assertIn("m2", r.context.pending_by_receipt)

    def test_capture_is_not_inferred_and_direct_calls_are_not_mcp_evidence(self):
        r = self.run
        event = r.get_event("tm1")
        self.assertEqual(r.apply(event).disposition, "invalid")
        r.context.allow_fixture_inputs = False
        self.assertEqual(r.apply(event, r.capture(event)).disposition, "invalid")
        event.payload["capture"] = "mcp_stdio"
        self.assertEqual(r.apply(event).disposition, "invalid")
        event.payload["capture"] = "direct_python"
        self.assertTrue(r.apply(event, r.capture(event, "direct_python")).diagnostics)
        self.assertFalse(r.context.receipts)
        with self.assertRaisesRegex(ValueError, "disabled"):
            plan_fixture_delivery(r.state, r.context, "delivery", "card")

    def test_mismatched_valid_receipt_cannot_complete_t2(self):
        r = self.run
        r.play("a2")
        wrong = r.get_event("tm1")
        wrong.payload["receipt"].update(arguments={"length": 4, "width": 4},
                                         result={"length": 4, "width": 4, "perimeter": 16, "area": 16})
        self.assertEqual(r.apply(wrong, r.capture(wrong)).disposition, "accepted")
        r.play("tm2")
        r.play("tct")
        self.assertEqual(r.record("k").status, "PENDING")
        self.assertNotIn("valid_pair", r.state.completed_subgoals)

    def test_revoked_request_retires_existing_receipts_and_dependents(self):
        r = Replay()
        r.card()
        self.assertEqual(r.record("k").status, "VERIFIED")
        r.context.revoked_requests.add("r2-ch")
        r.play("trv")
        self.assertEqual(r.record("k").status, "INVALIDATED")
        self.assertNotIn("valid_pair", r.state.completed_subgoals)
        old_id = r.context.receipts["ct"].evidence_id
        self.assertEqual(next(x.status for x in r.state.evidence if x.id == old_id), "INVALIDATED")

    def test_structured_proposal_requires_successful_matching_receipt(self):
        r = self.run
        event = r.get_event("a2")
        event.payload.update(artifact_type="comparison", artifact={"text": "I verified both"},
                             proposed_claims=[dict(kind="decimal_compare", left="0.35", right="0.4", op=op)
                                              for op in ("lt", "gt")], tool_result_ids=["m1"])
        self.assertEqual(r.apply(event).disposition, "buffered")
        self.assertEqual([x.status for x in r.state.claims], ["PENDING", "PENDING", "PENDING"])
        result = r.get_event("tm1")
        result.payload["receipt"].update(tool_name="compare_decimal", arguments={"left": "0.35", "right": "0.4"},
                                          result={"comparison": -1})
        self.assertEqual(r.apply(result, r.capture(result)).disposition, "accepted")
        assertions = [node.status for node in r.state.claims if node.content.get("kind") == "decimal_compare"]
        self.assertCountEqual(assertions, ["VERIFIED", "REJECTED"])
