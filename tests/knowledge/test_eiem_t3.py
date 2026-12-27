import json
import unittest
from pathlib import Path

from backend.knowledge.evidence import Capture, EvidenceContext
from backend.knowledge.state import plan_fixture_delivery, plan_update
from backend.orchestration.scheduler import schedule
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentRequest, DialogueEvent
from backend.shared.state import DialogueState


CASE = Path(__file__).parents[2] / "experiments/cases/T3.json"


class T3Replay:
    def __init__(self, mode):
        self.context = EvidenceContext(("run-t3", "t3"), 1, allow_fixture_inputs=True, maintenance_mode=mode)
        self.state = DialogueState(task_id="t3", version=1, goal="unset", constraints={}, claims=[], evidence=[],
                                   issues=[], completed_subgoals=[], progress={}, budget={"max_steps": 12})

    def register(self, key, agent, action, target):
        self.context.requests[key] = AgentRequest(request_id=key, run_id="run-t3", task_id="t3",
            session_id="t3-session", version=self.state.version, agent_id=agent, action=action,
            target_id=target, context={})

    def commit(self, plan):
        assert plan.base_revision == self.context.revision
        self.state, self.context = plan.next_state, plan.context
        return plan

    def apply(self, event):
        capture = None
        if event.type == "TOOL_RESULT":
            capture = Capture(self.context.scope, event.version, event.event_id,
                              event.payload["receipt"]["request_id"], "call-" + event.event_id, "mock")
        return self.commit(plan_update(self.state, event, self.context, capture=capture))


def event(key, version, kind, source, payload):
    return DialogueEvent(event_id=key, run_id="run-t3", task_id="t3", version=version, type=kind,
                         source=source, payload=payload, related_ids=[])


def receipt(key, req, length, perimeter, width, area):
    tool = {"tool_result_id": key, "source_event_id": key, "request_id": req.request_id, "error": None,
            "tool_name": "rectangle_from_perimeter", "arguments": {"length": length, "perimeter": perimeter},
            "result": {"length": length, "perimeter": perimeter, "width": width, "area": area}}
    return event(key, req.version, "TOOL_RESULT", "runtime", {"capture": "mock", "is_error": False, "receipt": tool})


def artifact(key, req, kind, data, ref, references=()):
    return event(key, req.version, "AGENT_RESULT", req.agent_id, {
        "version": req.version, "result_id": key, "request_id": req.request_id, "agent_id": req.agent_id,
        "artifact_type": kind, "artifact": data, "proposed_claims": [], "references": list(references),
        "collaboration_request": None, "tool_result_ids": [ref], "error": None,
    })


class T3Tests(unittest.TestCase):
    def setUp(self):
        self.full, self.delta = T3Replay("full"), T3Replay("incremental")
        self.case = json.loads(CASE.read_text(encoding="utf-8"))
        self.trace = []

    def record(self, label, a, b):
        self.assertEqual(a.disposition, b.disposition, label)
        self.assertEqual(a.next_state, b.next_state, label)
        self.assertEqual(a.context.judgments, b.context.judgments, label)
        self.assertEqual(a.context.conditions, b.context.conditions, label)
        self.assertEqual(a.context.receipts, b.context.receipts, label)
        self.assertEqual(a.context.version_history, b.context.version_history, label)
        control = evaluate(a.next_state)
        self.assertEqual(control, evaluate(b.next_state), label)
        self.assertEqual(schedule(a.next_state, "dynamic"), schedule(b.next_state, "dynamic"), label)
        self.trace.append((label, a, b))
        return b

    def apply(self, e, disposition="accepted"):
        plan = self.record(e.event_id, self.full.apply(e), self.delta.apply(e))
        self.assertEqual(plan.disposition, disposition, plan.diagnostics)
        return plan

    def register(self, key, agent, action, target):
        for replay in (self.full, self.delta):
            replay.register(key, agent, action, target)
        return self.delta.context.requests[key]

    def assert_decision(self, agent, action, target=None):
        decision = schedule(self.delta.state, "dynamic")
        self.assertEqual((decision.agent_id, decision.action), (agent, action))
        if target:
            self.assertEqual(decision.target_id, target)

    def start(self):
        self.apply(event("t3-input", 1, "USER_INPUT", "student", {"text": self.case["input"]}))
        self.assert_decision("clever", "EXPLAIN")

    def solve(self, key, length, perimeter, width, area, target, action="EXPLAIN"):
        req = self.register(key, "clever", action, target)
        values = dict(length=length, width=width, perimeter=perimeter, area=area)
        self.apply(artifact(key + "-artifact", req, "calculation", values, key + "-tool"), "buffered")
        tool_event = receipt(key + "-tool", req, length, perimeter, width, area)
        self.apply(tool_event)
        card = self.delta.context.aliases[key + "-artifact"]
        self.assert_decision("role_model", "VERIFY", card)
        self.assertEqual(self.delta.state.completed_subgoals, ["calculation"])
        check = self.register(key + "-check", "role_model", "VERIFY", card)
        self.apply(receipt(key + "-review-tool", check, length, perimeter, width, area))
        self.apply(artifact(key + "-review", check, "review", {"target_id": card, "verdict": "confirmed"},
                            key + "-review-tool", [card]))
        self.assertEqual(self.delta.state.completed_subgoals, ["calculation", "checked"])
        return card, tool_event

    def test_t3_revisions_and_current_chain_match_full_baseline(self):
        self.start()
        card1, _ = self.solve("before", 6, 20, 4, 24, self.delta.context.aliases["question"])
        ctx = self.delta.context
        original_length = ctx.conditions["length"]
        original_rule = ctx.graph.nodes[ctx.rule_nodes["width"]]
        old_result_ids = {x.id for x in self.delta.state.claims}
        original_receipt = ctx.receipts["before-tool"]
        change = event("t3-change", 1, self.case["type"], "experiment", {"text": self.case["text"], "injected": True})
        self.apply(change)
        self.assertEqual(self.delta.state.version, 2)
        ctx = self.delta.context
        audit = ctx.version_history[1]
        self.assertEqual(audit.snapshot.constraints["perimeter"], 20)
        self.assertEqual(ctx.conditions["length"], original_length)
        self.assertEqual(ctx.graph.nodes[ctx.rule_nodes["width"]].source_id, original_rule.source_id)
        self.assertEqual(ctx.receipts["before-tool"], original_receipt)
        self.assertIn(original_receipt.evidence_id, audit.affected_ids)
        self.assertTrue(old_result_ids <= audit.affected_ids)
        self.assertTrue(old_result_ids.isdisjoint(ctx.graph.withdrawn))
        self.assertNotIn(original_length.id, audit.affected_ids)
        self.assertNotIn(original_rule.id, audit.affected_ids)
        self.assertEqual({x.status for x in self.delta.state.claims if x.id in old_result_ids}, {"INVALIDATED"})
        self.assertEqual(self.delta.state.completed_subgoals, [])
        self.assertEqual([issue.kind for issue in self.delta.state.issues], ["STALE"])
        self.assert_decision("clever", "REVISE", card1)
        self.apply(change, "duplicate")
        old_req = ctx.requests["before"]
        self.apply(receipt("late", old_req, 6, 20, 4, 24), "stale")
        self.assertNotIn("late", self.delta.context.receipts)

        card2, _ = self.solve("after", 6, 24, 6, 36, card1, action="REVISE")
        self.assertEqual(evaluate(self.delta.state).status, "CONTINUE")
        plans = [replay.commit(plan_fixture_delivery(replay.state, replay.context, "delivery", card2))
                 for replay in (self.full, self.delta)]
        self.record("delivery", *plans)
        result = evaluate(self.delta.state)
        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(self.delta.state.completed_subgoals, ["calculation", "checked", "delivered"])
        self.assertFalse(self.delta.state.issues)
        public = {x.id: x for x in self.delta.state.claims + self.delta.state.evidence}
        self.assertTrue(all(public[key].version == 2 and public[key].status == "VERIFIED"
                            for key in result.evidence_ids))
        self.assertIn(36, [node.content.get("area") for node in public.values() if node.id in result.evidence_ids])

    def test_reserved_result_id_cannot_overwrite_question(self):
        self.start()
        question = self.delta.context.aliases["question"]
        req = self.register("initial", "clever", "EXPLAIN", question)
        values = dict(length=6, perimeter=20, width=4, area=24)
        self.apply(artifact("question", req, "calculation", values, "tool"), "invalid")
        self.assertEqual(self.delta.context.aliases["question"], question)
        self.apply(artifact("candidate", req, "calculation", values, "tool"), "buffered")
        self.apply(receipt("tool", req, 6, 20, 4, 24))
        self.assert_decision("role_model", "VERIFY", self.delta.context.aliases["candidate"])

    def test_correction_resolves_error_only_after_matching_evidence(self):
        self.start()
        question = self.delta.context.aliases["question"]
        req = self.register("initial", "clever", "EXPLAIN", question)
        self.apply(receipt("tool", req, 6, 20, 4, 24))
        wrong = dict(length=6, perimeter=20, width=5, area=30)
        self.apply(artifact("incorrect", req, "calculation", wrong, "tool"))
        target = self.delta.context.aliases["incorrect"]
        self.assert_decision("role_model", "CORRECT", target)

        fixed = dict(length=6, perimeter=20, width=4, area=24)
        unrelated = self.register("wrong-target", "role_model", "CORRECT", question)
        self.apply(artifact("irrelevant-fix", unrelated, "calculation", fixed, "unknown"), "invalid")
        correction = self.register("fix", "role_model", "CORRECT", target)
        self.apply(artifact("corrected", correction, "calculation", fixed, "fix-tool"), "buffered")
        self.assertEqual([issue.kind for issue in self.delta.state.issues], ["ERROR"])
        self.apply(receipt("fix-tool", correction, 6, 20, 4, 24))
        self.assertEqual(self.delta.context.judgments.records[target].status, "REJECTED")
        self.assertEqual([issue.kind for issue in self.delta.state.issues], ["CHECK"])
        corrected = self.delta.context.aliases["corrected"]
        self.assert_decision("role_model", "VERIFY", corrected)

        review = self.register("review", "role_model", "VERIFY", corrected)
        self.apply(receipt("check-tool", review, 6, 20, 4, 24))
        self.apply(artifact("checked", review, "review", {"target_id": corrected, "verdict": "confirmed"},
                            "check-tool", [corrected]))
        self.assertEqual(self.delta.state.completed_subgoals, ["calculation", "checked"])
        self.assertFalse(self.delta.state.issues)

    def test_noop_and_consecutive_multi_condition_revisions(self):
        self.start()
        self.apply(event("same", 1, "USER_CONSTRAINT_CHANGED", "student", {"text": "周长改为20，长仍为6。"}))
        self.assertEqual(self.delta.state.version, 1)
        first = self.delta.context.conditions.copy()
        self.apply(event("both", 1, "USER_CONSTRAINT_CHANGED", "student", {"text": "长改为7，周长改为26。"}))
        second = self.delta.context.conditions.copy()
        self.assertEqual(self.delta.state.version, 2)
        self.assertEqual(second["length"].supersedes, first["length"].id)
        self.assertEqual(second["perimeter"].supersedes, first["perimeter"].id)
        self.apply(event("back", 2, "USER_CONSTRAINT_CHANGED", "student", {"text": "周长改为20，长仍为7。"}))
        self.assertEqual(self.delta.state.version, 3)
        self.assertEqual(self.delta.context.conditions["length"], second["length"])
        self.assertNotEqual(self.delta.context.conditions["perimeter"].id, first["perimeter"].id)
        self.assertEqual(len(self.delta.context.condition_history), 5)
        self.apply(event("ambiguous", 3, "USER_CONSTRAINT_CHANGED", "student", {"text": "周长改为24，长仍为6。"}),
                   "invalid")
        self.assertEqual(self.delta.state.version, 3)
