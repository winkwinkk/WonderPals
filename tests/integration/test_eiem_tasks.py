"""Real A/B T3/T4 integration; tool transport, agents and delivery are fixtures."""
from types import SimpleNamespace
from unittest import TestCase

from backend.knowledge.evidence import Capture, EvidenceContext
from backend.knowledge.state import EvidenceStateUpdater, plan_fixture_delivery
from backend.orchestration.engine import Engine
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentResult
from backend.shared.state import DialogueState
from tests.integration.test_eiem_engine import TransactionMemory
from tests.knowledge.test_eiem_t3 import T3Replay, artifact, event, receipt
from tests.knowledge import test_eiem_t4 as t4


class ScriptedRuntime:
    def __init__(self, replay, execute):
        self.replay, self.execute = replay, execute
        self.requests, self.events = [], []

    def log_event(self, incoming):
        self.events.append(incoming)

    def execute_agent(self, request):
        self.requests.append(request)
        self.replay.context.requests[request.request_id] = request
        return self.execute(request, len(self.requests))


class TaskIntegration(TestCase):
    def bind(self, replay, execute, strategy, checkpoint):
        store = TransactionMemory(replay)
        runtime = ScriptedRuntime(replay, execute)
        capture = lambda e: Capture(replay.context.scope, e.version, e.event_id,
            e.payload["receipt"]["request_id"], "call-" + e.event_id, "mock")
        updater = EvidenceStateUpdater(store.load_context, store.pending.append, capture)
        engine = Engine(updater, runtime, store, checkpoint=checkpoint, dynamic_strategy=strategy)
        return store, runtime, engine

    def deliver(self, replay, store, engine, target):
        current = store.value
        self.assertEqual(current.control_decision.status, "CONTINUE")
        plan = plan_fixture_delivery(current.state, replay.context, "fixture-delivery", target)
        store.pending.append(plan)
        final = current.model_copy(deep=True)
        final.state = plan.next_state
        final.control_decision = evaluate(final.state)
        store.save(final)
        self.assertEqual(final.control_decision.status, "COMPLETED")
        self.assertEqual(store.pending, [])
        return final

    def assert_inactive(self, engine, runtime, final):
        counts = len(runtime.requests), len(runtime.events)
        for _ in range(2):
            self.assertEqual(engine.step(final.run_id), final)
        self.assertEqual((len(runtime.requests), len(runtime.events)), counts)

    def test_t3_checkpoint_revision_recalculation_review_and_delivery(self):
        for strategy in ("S1", "S2"):
            with self.subTest(strategy=strategy):
                replay = T3Replay("incremental")

                def execute(req, index):
                    perimeter = 20 if req.version == 1 else 24
                    width, area = (4, 24) if req.version == 1 else (6, 36)
                    tool = receipt(f"tool-{index}", req, 6, perimeter, width, area)
                    engine.submit_event("run-t3", tool)
                    if req.action == "VERIFY":
                        output = artifact(f"result-{index}", req, "review",
                            {"target_id": req.target_id, "verdict": "confirmed"}, tool.event_id, [req.target_id])
                    else:
                        output = artifact(f"result-{index}", req, "calculation",
                            dict(length=6, perimeter=perimeter, width=width, area=area), tool.event_id)
                    return AgentResult.model_validate(output.payload)

                def checkpoint(state, output):
                    if state.version == 1:
                        return event("change", 1, "USER_CONSTRAINT_CHANGED", "experiment",
                            {"text": "周长改为24，长仍为6。", "injected": True})
                    return None

                store, runtime, engine = self.bind(replay, execute, strategy, checkpoint)
                engine.submit_event("run-t3", event("start", 1, "USER_INPUT", "student",
                    {"text": "长方形长6，周长20，求面积。"}))
                changed = engine.step("run-t3")
                old_id = replay.context.aliases["result-1"]
                self.assertEqual(changed.state.version, 2)
                self.assertEqual(changed.state.completed_subgoals, [])
                self.assertEqual([i.kind for i in changed.state.issues], ["STALE"])
                revised = engine.step("run-t3")
                self.assertEqual(revised.last_schedule.action, "REVISE")
                self.assertEqual(revised.last_schedule.target_id, old_id)
                self.assertEqual(revised.state.completed_subgoals, ["calculation"])
                reviewed = engine.step("run-t3")
                self.assertEqual(reviewed.last_schedule.action, "VERIFY")
                self.assertEqual(reviewed.state.completed_subgoals, ["calculation", "checked"])
                self.assertEqual(reviewed.state.progress.steps, 3)
                target = replay.context.aliases["result-2"]
                final = self.deliver(replay, store, engine, target)
                public = {n.id: n for n in final.state.claims + final.state.evidence}
                self.assertEqual(public[old_id].status, "INVALIDATED")
                self.assertEqual(public[target].content["area"], 36)
                proof = final.control_decision.evidence_ids
                self.assertNotIn(old_id, proof)
                self.assertTrue(all(public[key].version == 2 and public[key].status == "VERIFIED" for key in proof))
                self.assertEqual([(r.agent_id, r.action) for r in runtime.requests],
                    [("clever", "EXPLAIN"), ("clever", "REVISE"), ("role_model", "VERIFY")])
                self.assert_inactive(engine, runtime, final)

    def test_t4_injected_error_requires_valid_correction_and_delivery(self):
        for strategy in ("S1", "S2"):
            with self.subTest(strategy=strategy):
                helpers = t4.T4Tests()
                replay = SimpleNamespace(
                    state=DialogueState(task_id="t4", version=2, goal="unset", constraints={}, claims=[],
                        evidence=[], issues=[], completed_subgoals=[], progress={}, budget={"max_steps": 12}),
                    context=EvidenceContext(("run-t4", "t4"), 2, allow_fixture_inputs=True))

                def execute(req, index):
                    tool = helpers.receipt(f"tool-{index}", req)
                    engine.submit_event("run-t4", tool)
                    if req.action == "EXPLAIN":
                        output = helpers.result("answer", req, "comparison", t4.GOOD, tool.event_id)
                    else:
                        # First correction is mathematically wrong despite a valid receipt.
                        predicate = {**t4.GOOD, "op": "eq"} if index == 2 else t4.GOOD
                        output = helpers.correction(f"fix-{index}", req, req.target_id, tool.event_id, predicate)
                    return AgentResult.model_validate(output.payload)

                def checkpoint(state, output):
                    if output.payload["artifact_type"] == "comparison":
                        return helpers.event("injected", t4.CASE["type"], "experiment",
                            {"text": t4.CASE["text"], "injected": True})
                    return None

                store, runtime, engine = self.bind(replay, execute, strategy, checkpoint)
                engine.submit_event("run-t4", helpers.event("start", "USER_INPUT", "student", {"text": t4.CASE["input"]}))
                injected = engine.step("run-t4")
                self.assertEqual(injected.state.version, 2)
                bad = next(n for n in injected.state.claims if n.source_id == "injected")
                self.assertEqual(bad.status, "REJECTED")
                self.assertEqual([(i.kind, i.target_id) for i in injected.state.issues], [("ERROR", bad.id)])
                wrong = engine.step("run-t4")
                self.assertEqual(wrong.last_schedule.action, "CORRECT")
                self.assertEqual(wrong.control_decision.status, "CONTINUE")
                self.assertEqual([i.kind for i in wrong.state.issues], ["ERROR"])
                wrong_id = replay.context.aliases["fix-2"]
                self.assertEqual(replay.context.judgments.records[wrong_id].status, "PENDING")
                with self.assertRaises(ValueError):
                    plan_fixture_delivery(wrong.state, replay.context, "premature", wrong_id)
                corrected = engine.step("run-t4")
                self.assertEqual(corrected.state.issues, [])
                self.assertEqual(corrected.state.completed_subgoals, ["answer"])
                self.assertEqual(corrected.state.progress.steps, 3)
                target = replay.context.aliases["fix-3"]
                self.assertEqual(replay.context.judgments.records[target].status, "VERIFIED")
                final = self.deliver(replay, store, engine, target)
                self.assertIn(target, final.control_decision.evidence_ids)
                self.assertNotIn(bad.id, final.control_decision.evidence_ids)
                self.assertNotIn(wrong_id, final.control_decision.evidence_ids)
                self.assertEqual([r.action for r in runtime.requests], ["EXPLAIN", "CORRECT", "CORRECT"])
                self.assertEqual(runtime.requests[-1].target_id, bad.id)
                self.assert_inactive(engine, runtime, final)
