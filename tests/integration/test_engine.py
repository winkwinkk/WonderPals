"""Simulated B/C services. No model output or tool evidence is real."""

import unittest
from unittest.mock import Mock
from backend.orchestration.engine import Engine
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentResult, DialogueEvent, SessionSnapshot
from experiments.offline_cases import cases, state


def event(kind="USER_INPUT", version=1):
    return DialogueEvent(
        event_id=kind,
        run_id="r",
        task_id="mock",
        version=version,
        type=kind,
        source="student",
        payload={"text": "周长16，面积一定相同吗？请复核"},
        related_ids=[],
    )


class Memory:
    def __init__(self, s):
        self.value = SessionSnapshot(
            run_id="r",
            state=s,
            control_decision=evaluate(s),
            last_schedule=None,
            messages=[],
            usage_summary={},
        )

    def load(self, run_id):
        return self.value

    def save(self, snapshot):
        self.value = snapshot

    def session_id(self, run_id):
        return "session-1"


class Integration(unittest.TestCase):
    def setUp(self):
        self.fixtures = {name: s for name, s, _, _ in cases()}
        self.store = Memory(state())
        self.runtime = Mock()
        self.runtime.execute_agent.side_effect = self.execute
        self.updater = Mock()
        self.updater.update_state.side_effect = self.update
        self.engine = Engine(self.updater, self.runtime, self.store)

    def execute(self, req):
        card = req.action == "CHALLENGE"
        return AgentResult(
            agent_id=req.agent_id,
            version=req.version,
            request_id=req.request_id,
            result_id="K" if card else "review",
            artifact_type="challenge" if card else "review",
            artifact={"areas": [15, 12]} if card else {"checked": "K"},
            proposed_claims=[],
            references=[] if card else ["K"],
            tool_result_ids=["a" if card else "b"],
            collaboration_request=None,
            error=None,
        )

    def update(self, s, e):
        if e.type == "USER_INPUT":
            return self.fixtures["T2-start"].model_copy(deep=True)
        if e.type == "USER_CONSTRAINT_CHANGED":
            s.version += 1
            s.completed_subgoals = []
            s.evidence = []
        if e.type == "AGENT_RESULT":
            name = "T2-101" if e.payload["result_id"] == "K" else "T2-111"
            out = self.fixtures[name].model_copy(deep=True)
            out.progress = s.progress
            return out
        return s

    def step(self):
        return self.engine.step("r")

    def test_t2(self):
        initial = self.engine.submit_event("r", event())
        self.runtime.execute_agent.assert_not_called()
        first = self.step()
        self.assertEqual(first.control_decision.status, "CONTINUE")
        self.assertEqual(first.last_schedule.action, "CHALLENGE")
        self.assertEqual(self.runtime.execute_agent.call_count, 1)
        final = self.step()
        self.assertEqual(final.control_decision.status, "COMPLETED")
        self.assertIn("peer_review", final.control_decision.evidence_ids)
        self.assertEqual(final.state.progress.steps, 2)
        self.assertEqual(initial.state.progress.steps, 0)
        self.assertEqual(self.step(), final)
        self.assertEqual(self.runtime.execute_agent.call_count, 2)
        req = self.runtime.execute_agent.call_args.args[0]
        self.assertEqual(
            (req.session_id, req.agent_id, req.action, req.target_id),
            ("session-1", "role_model", "VERIFY", "K"),
        )
        self.assertEqual(
            self.runtime.log_event.call_args.args[0].payload["request_id"],
            req.request_id,
        )

    def test_round_robin_empty_slots(self):
        self.engine.policy = "round_robin"
        self.store.value = Memory(self.fixtures["T2-student"]).value
        for i in (1, 2):
            snap = self.step()
            self.assertEqual(snap.state.progress.steps, i)
            self.assertEqual(snap.control_decision.status, "CONTINUE")
        self.runtime.execute_agent.assert_not_called()
        self.assertEqual(self.step().last_schedule.action, "VERIFY")

    def test_no_candidate(self):
        self.assertEqual(self.step().control_decision.status, "PAUSED")
        self.step()
        self.runtime.log_event.assert_called_once()
        self.runtime.execute_agent.assert_not_called()

    def test_inactive(self):
        for name in ["quiz-wait", "stop", "idle", "T3-change-9", "last"]:
            self.store.value = Memory(self.fixtures[name]).value
            self.assertEqual(self.step(), self.store.value)
        self.runtime.execute_agent.assert_not_called()

    def test_interruption_during_execution(self):
        for kind in ["USER_INPUT", "USER_CONSTRAINT_CHANGED", "USER_STOP"]:
            self.setUp()
            self.engine.submit_event("r", event())

            def interrupt(req):
                self.step()
                self.engine.submit_event("r", event(kind))
                return self.execute(req)

            self.runtime.execute_agent.side_effect = interrupt
            snap = self.step()
            self.runtime.execute_agent.assert_called_once()
            self.assertFalse(snap.state.evidence)
            self.assertEqual(self.updater.update_state.call_count, 2)
            self.assertEqual(
                self.runtime.log_event.call_args.args[0].type, "AGENT_RESULT"
            )
            self.assertTrue(
                self.runtime.log_event.call_args.args[0].payload["discarded"]
            )
            self.assertEqual(snap.state.progress.steps, 1)
            if kind == "USER_STOP":
                self.assertEqual(snap.control_decision.status, "STOPPED")
            elif kind == "USER_CONSTRAINT_CHANGED":
                self.assertEqual(snap.state.version, 2)

    def test_last_budget_slot(self):
        self.store.value = Memory(self.fixtures["T2-start"]).value
        self.store.value.state.budget["max_steps"] = 1
        self.assertEqual(self.step().control_decision.status, "PAUSED")
        self.step()
        self.runtime.execute_agent.assert_called_once()

    def test_stale_tool_event_log_only(self):
        self.store.value = Memory(self.fixtures["T3-change-1"]).value
        snap = self.engine.submit_event("r", event("TOOL_RESULT"))
        self.assertEqual(snap.state.version, 2)
        self.updater.update_state.assert_not_called()
        self.runtime.log_event.assert_called_once()

    def test_tool_error_and_wrong_request(self):
        self.engine.submit_event("r", event())
        for bad in [{"error": "tool failed"}, {"request_id": "foreign"}]:
            self.runtime.execute_agent.side_effect = lambda req: self.execute(
                req
            ).model_copy(update=bad)
            snap = self.step()
            self.assertFalse(snap.state.evidence)
            self.assertEqual(
                self.runtime.log_event.call_args.args[0].type, "AGENT_ERROR"
            )

    def test_checkpoint_before_completion(self):
        self.store.value = Memory(self.fixtures["T2-101"]).value
        self.engine.checkpoint = lambda s, e: event("USER_CONSTRAINT_CHANGED")
        snap = self.step()
        self.assertEqual(snap.state.version, 2)
        self.assertNotEqual(snap.control_decision.status, "COMPLETED")

    def test_errors_bounded(self):
        self.engine.submit_event("r", event())
        for fault in [
            TimeoutError(),
            None,
            lambda req: self.execute(req).model_copy(update={"artifact": None}),
        ]:
            self.runtime.execute_agent.side_effect = fault
            self.runtime.execute_agent.return_value = None
            snap = self.step()
            self.assertEqual(
                self.runtime.log_event.call_args.args[0].type, "AGENT_ERROR"
            )
        self.assertEqual(snap.control_decision.status, "PAUSED")
        self.step()
        self.assertEqual(self.runtime.execute_agent.call_count, 3)

    def test_wrong_run(self):
        with self.assertRaises(ValueError):
            self.engine.submit_event(
                "r", event().model_copy(update={"run_id": "other"})
            )
        self.runtime.log_event.assert_not_called()
