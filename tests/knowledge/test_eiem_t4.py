import json
import unittest
from pathlib import Path

from backend.knowledge.evidence import Capture, EvidenceContext
from backend.knowledge.state import plan_fixture_delivery, plan_update
from backend.orchestration.scheduler import schedule
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentRequest, DialogueEvent
from backend.shared.state import DialogueState


CASE = json.loads((Path(__file__).parents[2] / "experiments/cases/T4.json").read_text(encoding="utf-8"))
ARGS = {"left": "0.35", "right": "0.4"}
GOOD = {"kind": "decimal_compare", **ARGS, "op": "lt"}
SCOPE = ("run-t4", "t4")


class T4Tests(unittest.TestCase):
    def setUp(self):
        self.runs = {
            mode: (
                DialogueState(task_id=SCOPE[1], version=2, goal="unset", constraints={}, claims=[], evidence=[],
                              issues=[], completed_subgoals=[], progress={}, budget={"max_steps": 12}),
                EvidenceContext(SCOPE, 2, allow_fixture_inputs=True, maintenance_mode=mode),
            )
            for mode in ("full", "incremental")
        }
        self.trace = []

    @property
    def state(self):
        return self.runs["incremental"][0]

    @property
    def context(self):
        return self.runs["incremental"][1]

    def event(self, key, kind, source, payload, *, version=2):
        return DialogueEvent(event_id=key, run_id=SCOPE[0], task_id=SCOPE[1], version=version,
                             type=kind, source=source, payload=payload, related_ids=[])

    def compare(self, plans, expected):
        full, delta = plans["full"], plans["incremental"]
        self.assertEqual(delta.disposition, expected, delta.diagnostics)
        self.assertEqual(full.disposition, delta.disposition)
        self.assertEqual(full.next_state, delta.next_state)
        self.assertEqual(full.context.judgments, delta.context.judgments)
        self.assertEqual(full.context.receipts, delta.context.receipts)
        decision = schedule(delta.next_state, "dynamic")
        control = evaluate(delta.next_state)
        self.assertEqual(schedule(full.next_state, "dynamic"), decision)
        self.assertEqual(evaluate(full.next_state), control)
        self.trace.append((delta, decision, control))

    def apply(self, event, expected="accepted", *, call_id=None, mode="mock"):
        plans = {}
        for strategy, (state, ctx) in self.runs.items():
            capture = None
            if event.type == "TOOL_RESULT":
                data = event.payload["receipt"]
                capture = Capture(SCOPE, event.version, event.event_id, data["request_id"],
                                  call_id or event.event_id, mode)
            plan = plan_update(state, event, ctx, capture=capture)
            self.assertEqual(plan.base_revision, ctx.revision)
            plans[strategy] = plan
            self.runs[strategy] = plan.next_state, plan.context
        self.compare(plans, expected)

    def register(self, key, target=None, action=None):
        decision = schedule(self.state, "dynamic")
        req = AgentRequest(request_id=key, run_id=SCOPE[0], task_id=SCOPE[1], session_id="t4-session",
                           version=self.state.version, agent_id=decision.agent_id,
                           action=action or decision.action, target_id=target or decision.target_id, context={})
        for _, context in self.runs.values():
            context.requests[key] = req
        return req

    def receipt(self, key, req, *, arguments=ARGS, comparison=-1, mode="mock", version=2):
        return self.event(key, "TOOL_RESULT", "runtime", {"capture": mode, "is_error": False, "receipt": {
            "source_event_id": key, "tool_result_id": key, "request_id": req.request_id,
            "tool_name": "compare_decimal", "arguments": arguments, "result": {"comparison": comparison},
            "error": None,
        }}, version=version)

    def result(self, key, req, kind, data, tool, references=()):
        return self.event(key, "AGENT_RESULT", req.agent_id, {
            "result_id": key, "request_id": req.request_id, "version": req.version, "agent_id": req.agent_id,
            "artifact_type": kind, "artifact": data, "proposed_claims": [], "references": list(references),
            "collaboration_request": None, "tool_result_ids": [tool], "error": None,
        })

    def begin(self):
        self.apply(self.event("question-event", "USER_INPUT", "student", {"text": CASE["input"]}))
        decision = schedule(self.state, "dynamic")
        self.assertEqual((self.state.goal, decision.agent_id, decision.action), ("qa", "clever", "EXPLAIN"))

    def inject(self):
        event = self.event("injected", CASE["type"], "experiment", {"text": CASE["text"], "injected": True})
        self.apply(event)
        bad = next(node for node in self.state.claims if node.source_id == event.event_id)
        self.assertEqual(bad.content["op"], "gt")
        self.assertEqual(bad.content["text"], CASE["text"])
        return event, bad

    def correction(self, key, request, target, receipt, predicate=GOOD):
        return self.result(key, request, "correction", {
            "target_id": target, "predicate": predicate, "explanation": "35个百分之一小于40个百分之一。",
        }, receipt, (target,))

    def assert_decision(self, issue, action, target):
        self.assertEqual([(i.kind, i.target_id) for i in self.state.issues], [(issue, target)])
        actual = schedule(self.state, "dynamic")
        self.assertEqual((actual.action, actual.agent_id, actual.target_id), (action, "role_model", target))
        self.assertEqual(evaluate(self.state).status, "CONTINUE")

    def test_official_t4_with_preceding_answer_correction_and_delivery(self):
        self.begin()
        explain = self.register("explain")
        self.apply(self.receipt("initial-tool", explain))
        self.apply(self.result("answer", explain, "comparison", GOOD, "initial-tool"))
        self.assertEqual(self.state.completed_subgoals, ["answer"])
        injection, bad = self.inject()
        self.assertEqual(bad.status, "REJECTED")
        self.assert_decision("ERROR", "CORRECT", bad.id)
        refutations = self.context.judgments.arguments[bad.id].refutations
        self.assertEqual(len(refutations), 1)
        proof = self.context.graph.justifications[next(iter(refutations))]
        self.assertEqual(proof.evidence, (self.context.receipts["initial-tool"].evidence_id,))
        self.assertEqual(proof.conditions, (self.context.aliases["question"],))
        self.apply(injection, "duplicate")

        req = self.register("correct")
        self.apply(self.correction("fix", req, bad.id, "correct-tool"), "buffered")
        self.assert_decision("ERROR", "CORRECT", bad.id)
        cid = self.context.aliases["fix"]
        with self.assertRaises(ValueError):
            plan_fixture_delivery(self.state, self.context, "too-early", cid)
        self.apply(self.receipt("correct-tool", req))
        self.assertEqual(self.state.issues, [])
        self.assertEqual(self.state.completed_subgoals, ["answer"])
        self.assertEqual(evaluate(self.state).status, "CONTINUE")
        chain = self.context.judgments.records
        self.assertEqual(chain[cid].status, "VERIFIED")
        self.assertEqual(chain[cid].evidence_ids, [self.context.receipts["correct-tool"].evidence_id])
        self.assertEqual(len(chain[cid].dependency_ids), 1)
        good = chain[chain[cid].dependency_ids[0]]
        self.assertEqual((good.content["op"], good.status), ("lt", "VERIFIED"))
        self.assertNotIn(bad.id, (*good.dependency_ids, *good.evidence_ids, *chain[cid].dependency_ids))

        plans = {}
        for strategy, (state, ctx) in self.runs.items():
            plan = plan_fixture_delivery(state, ctx, "delivery", cid)
            plans[strategy] = plan
            self.runs[strategy] = plan.next_state, plan.context
        self.compare(plans, "accepted")
        control = evaluate(self.state)
        self.assertEqual(control.status, "COMPLETED")
        self.assertEqual(self.state.completed_subgoals, ["answer", "delivered"])
        self.assertIn(cid, control.evidence_ids)
        self.assertIn(self.context.receipts["correct-tool"].evidence_id, control.evidence_ids)
        self.assertNotIn(bad.id, control.evidence_ids)
        self.assertEqual(self.context.judgments.records[bad.id].status, "REJECTED")

    def test_pending_assertion_only_accepts_an_applicable_trusted_receipt(self):
        self.begin()
        _, bad = self.inject()
        self.assertEqual(bad.status, "PENDING")
        decision = schedule(self.state, "dynamic")
        self.assertEqual((decision.action, decision.target_id), ("VERIFY", bad.id))
        req = self.register("verify")
        self.apply(self.receipt("old", req, version=1), "stale")
        self.apply(self.receipt("foreign", req).model_copy(update={"task_id": "foreign"}), "stale")
        self.apply(self.receipt("direct", req, mode="direct_python"), mode="direct_python")
        self.apply(self.receipt("reversed", req, arguments={"left": "0.4", "right": "0.35"}, comparison=1))
        self.apply(self.receipt("bad-result", req, comparison=1), "invalid")
        self.assertEqual(self.context.judgments.records[bad.id].status, "PENDING")
        self.apply(self.receipt("valid", req))
        self.assert_decision("ERROR", "CORRECT", bad.id)
        self.assertEqual(self.state.completed_subgoals, ["answer"])
        self.apply(self.receipt("repackaged", req), "invalid", call_id="valid")
        self.assertEqual(self.context.judgments.arguments[bad.id].live_refutation_count, 1)

    def test_delivery_does_not_cover_a_later_correction(self):
        self.test_official_t4_with_preceding_answer_correction_and_delivery()
        new = self.event("second-assertion", CASE["type"], "experiment",
                         {"text": CASE["text"], "injected": True})
        self.apply(new)
        bad = next(node for node in self.state.claims if node.source_id == new.event_id)
        req = self.register("second-correct")
        self.apply(self.receipt("second-tool", req))
        self.apply(self.correction("second-fix", req, bad.id, "second-tool"))
        self.assertEqual(self.state.completed_subgoals, ["answer"])
        self.assertEqual(evaluate(self.state).status, "CONTINUE")
        plans = {}
        for strategy, (state, ctx) in self.runs.items():
            plan = plan_fixture_delivery(state, ctx, "second-delivery", ctx.aliases["second-fix"])
            plans[strategy] = plan
            self.runs[strategy] = plan.next_state, plan.context
        self.compare(plans, "accepted")
        self.assertEqual(evaluate(self.state).status, "COMPLETED")

    def test_wrong_correction_cannot_close_error(self):
        self.begin()
        req = self.register("explain")
        self.apply(self.receipt("initial-tool", req))
        _, bad = self.inject()
        req = self.register("correct")
        self.apply(self.receipt("tool", req))
        self.apply(self.correction("fix", req, bad.id, "tool", {**GOOD, "op": "eq"}))
        self.assert_decision("ERROR", "CORRECT", bad.id)
        self.assertEqual(self.context.judgments.records[self.context.aliases["fix"]].status, "PENDING")
