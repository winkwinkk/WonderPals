"""A engine + B reducer; runtime, receipts and delivery are fixture-only."""
import unittest

from backend.knowledge.state import EvidenceStateUpdater, plan_fixture_delivery
from backend.orchestration.engine import Engine
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentResult, SessionSnapshot
from tests.knowledge.test_eiem_t2 import Replay


class TransactionMemory:
    def __init__(self, replay):
        self.replay = replay
        self.pending = []
        self.value = SessionSnapshot(run_id=replay.context.scope[0], state=replay.state,
            control_decision=evaluate(replay.state), last_schedule=None,
            messages=[], usage_summary={})

    def load(self, run_id):
        return self.value

    def session_id(self, run_id):
        return "session2"

    def load_context(self, scope):
        context = self.pending[-1].context if self.pending else self.replay.context
        assert context.scope == scope
        return context

    def save(self, snapshot):
        context = self.replay.context
        for plan in self.pending:
            assert plan.base_revision == context.revision
            context = plan.context
        self.replay.context = context
        self.pending.clear()
        self.value = snapshot.model_copy(deep=True)
        self.replay.state = self.value.state


class FixtureRuntime:
    def __init__(self, replay):
        self.replay = replay
        self.requests = []
        self.events = []

    def log_event(self, event):
        self.events.append(event)

    def execute_agent(self, request):
        self.requests.append(request)
        self.replay.context.requests[request.request_id] = request
        challenge = request.action == "CHALLENGE"
        for key in (("tm1", "tm2", "tct") if challenge else ("trv",)):
            event = self.replay.get_event(key)
            event.payload["receipt"]["request_id"] = request.request_id
            self.engine.submit_event("r2", event)
        event = self.replay.get_event("a2" if challenge else "a2r")
        payload = dict(event.payload)
        payload.pop("decision")
        payload["request_id"] = request.request_id
        return AgentResult.model_validate(payload)


class EngineEvidenceIntegration(unittest.TestCase):
    def test_challenge_review_delivery_and_no_calls_after_completion(self):
        replay = Replay()
        store = TransactionMemory(replay)
        runtime = FixtureRuntime(replay)
        updater = EvidenceStateUpdater(lambda scope: replay.context,
                                       store.pending.append, replay.capture)
        engine = Engine(updater, runtime, store)
        runtime.engine = engine
        initial = engine.submit_event("r2", replay.get_event("u2"))
        self.assertEqual(initial.control_decision.status, "CONTINUE")
        self.assertEqual(runtime.requests, [])
        challenged = engine.step("r2")
        self.assertEqual(challenged.last_schedule.action, "CHALLENGE")
        self.assertEqual(challenged.control_decision.status, "CONTINUE")
        self.assertEqual(challenged.state.completed_subgoals, ["valid_pair"])
        self.assertEqual([i.kind for i in challenged.state.issues], ["PEER_REVIEW"])
        reviewed = engine.step("r2")
        self.assertEqual(reviewed.last_schedule.action, "VERIFY")
        self.assertEqual(reviewed.last_schedule.target_id, replay.known_id("k"))
        self.assertEqual(reviewed.control_decision.status, "CONTINUE")
        self.assertEqual(reviewed.state.completed_subgoals, ["valid_pair", "peer_review"])
        self.assertEqual(reviewed.state.progress.steps, 2)
        self.assertEqual([r.agent_id for r in runtime.requests], ["mischief", "role_model"])
        card, review = replay.record("k"), replay.record("review")
        self.assertEqual(review.dependency_ids, [card.id])
        self.assertTrue(set(card.evidence_ids).isdisjoint(review.evidence_ids))
        # Production delivery is not implemented: explicitly use B's test-only plan.
        plan = plan_fixture_delivery(reviewed.state, replay.context, "d2", card.id)
        store.pending.append(plan)
        final = reviewed.model_copy(deep=True)
        final.state = plan.next_state
        final.control_decision = evaluate(final.state)
        store.save(final)
        self.assertEqual(final.control_decision.status, "COMPLETED")
        event_count = len(runtime.events)
        for _ in range(2):
            self.assertEqual(engine.step("r2"), final)
        self.assertEqual(len(runtime.requests), 2)
        self.assertEqual(len(runtime.events), event_count)
        self.assertEqual(initial.state.progress.steps, 0)
        self.assertEqual(store.pending, [])

class DeferredRuntime(FixtureRuntime):
    """C boundary: register requests now, deliver fixture receipts later."""
    def __init__(self, replay):
        super().__init__(replay)
        self.deferred = []

    def execute_agent(self, request):
        self.requests.append(request)
        self.replay.context.requests[request.request_id] = request
        for key in ("tm1", "tm2", "tct"):
            event = self.replay.get_event(key)
            event.payload["receipt"]["request_id"] = request.request_id
            self.deferred.append(event)
        payload = dict(self.replay.get_event("a2").payload)
        payload.pop("decision")
        payload["request_id"] = request.request_id
        return AgentResult.model_validate(payload)


class EvidenceTimingIntegration(unittest.TestCase):
    def test_late_receipts_pause_without_spending_steps_then_resume(self):
        replay = Replay()
        store = TransactionMemory(replay)
        runtime = DeferredRuntime(replay)
        updater = EvidenceStateUpdater(lambda scope: replay.context,
                                       store.pending.append, replay.capture)
        engine = Engine(updater, runtime, store)
        engine.submit_event("r2", replay.get_event("u2"))
        buffered = engine.step("r2")
        self.assertEqual(buffered.state.progress.steps, 1)
        self.assertEqual(replay.record("k").status, "PENDING")
        self.assertEqual(buffered.state.completed_subgoals, [])
        paused = engine.step("r2")
        self.assertEqual(paused.control_decision.status, "PAUSED")
        self.assertEqual(paused.state.progress.steps, 1)
        self.assertEqual(engine.step("r2"), paused)
        self.assertEqual(len(runtime.requests), 1)
        for receipt_event in runtime.deferred:
            resumed = engine.submit_event("r2", receipt_event)
            self.assertEqual(resumed.state.progress.steps, 1)
        self.assertEqual(resumed.control_decision.status, "CONTINUE")
        self.assertEqual(resumed.state.completed_subgoals, ["valid_pair"])
        self.assertEqual([issue.kind for issue in resumed.state.issues], ["PEER_REVIEW"])
        self.assertEqual(replay.record("k").status, "VERIFIED")
        self.assertEqual(len(runtime.requests), 1)
        # Redelivery is idempotent and does not consume a model step.
        before = replay.context.revision
        repeated = engine.submit_event("r2", runtime.deferred[-1])
        self.assertEqual(repeated.state, resumed.state)
        self.assertEqual(replay.context.revision, before)

    def t3_engine(self, execute):
        from unittest.mock import Mock
        from backend.knowledge.evidence import Capture
        from tests.knowledge.test_eiem_t3 import T3Replay
        replay = T3Replay("incremental")
        store = TransactionMemory(replay)
        store.value.run_id = "run-t3"
        runtime = Mock()
        runtime.execute_agent.side_effect = execute
        capture = lambda e: Capture(replay.context.scope, e.version, e.event_id,
            e.payload["receipt"]["request_id"], "call-" + e.event_id, "mock")
        updater = EvidenceStateUpdater(lambda scope: replay.context, store.pending.append, capture)
        return replay, store, runtime, Engine(updater, runtime, store)

    def test_condition_change_during_execution_discards_old_result_and_receipt(self):
        from tests.knowledge.test_eiem_t3 import artifact, event, receipt
        late = []

        def execute(req):
            replay.context.requests[req.request_id] = req
            late.append(receipt("old-tool", req, 6, 20, 4, 24))
            engine.submit_event("run-t3", event("change", 1, "USER_CONSTRAINT_CHANGED",
                "student", {"text": "周长改为24，长仍为6。"}))
            return AgentResult.model_validate(artifact("old-card", req, "calculation",
                dict(length=6, perimeter=20, width=4, area=24), "old-tool").payload)

        replay, store, runtime, engine = self.t3_engine(execute)
        engine.submit_event("run-t3", event("start", 1, "USER_INPUT", "student",
            {"text": "长方形长6，周长20，求面积。"}))
        changed = engine.step("run-t3")
        self.assertEqual(changed.state.version, 2)
        self.assertEqual(changed.state.constraints["perimeter"], 24)
        self.assertEqual(changed.state.progress.steps, 1)
        self.assertEqual(changed.state.completed_subgoals, [])
        self.assertNotIn("old-card", replay.context.aliases)
        discarded = runtime.log_event.call_args.args[0]
        self.assertTrue(discarded.payload["discarded"])
        revision = replay.context.revision
        ignored = engine.submit_event("run-t3", late[0])
        self.assertEqual(ignored, changed)
        self.assertEqual(replay.context.revision, revision)
        self.assertNotIn("old-tool", replay.context.receipts)
        runtime.execute_agent.assert_called_once()

    def test_impossible_rectangle_errors_pause_with_bounded_attempts(self):
        from backend.math_mcp.rectangle import rectangle_from_perimeter
        from tests.knowledge.test_eiem_t3 import event
        for perimeter in (21, 12, 10):
            with self.subTest(perimeter=perimeter):
                def execute(req):
                    replay.context.requests[req.request_id] = req
                    return rectangle_from_perimeter(6, perimeter)

                replay, store, runtime, engine = self.t3_engine(execute)
                started = engine.submit_event("run-t3", event("start", 1, "USER_INPUT", "student",
                    {"text": f"长方形长6，周长{perimeter}，求面积。"}))
                self.assertEqual(started.control_decision.status, "CONTINUE")
                for step in range(1, 4):
                    failed = engine.step("run-t3")
                    self.assertEqual(failed.state.progress.steps, step)
                    self.assertEqual(failed.state.progress.stagnant_steps, step)
                    self.assertEqual(failed.state.completed_subgoals, [])
                    self.assertEqual(failed.control_decision.status, "PAUSED" if step == 3 else "CONTINUE")
                    self.assertEqual(runtime.log_event.call_args.args[0].type, "AGENT_ERROR")
                self.assertEqual(engine.step("run-t3"), failed)
                self.assertEqual(runtime.execute_agent.call_count, 3)
                self.assertFalse(replay.context.receipts)
