"""Student feedback is readable, non-mutating and separate from B's decisions."""
from unittest import TestCase

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.control_routes import build_router
from backend.api.feedback import describe
from tests.integration.test_control import fixture


class FeedbackTests(TestCase):
    def setUp(self):
        self.base = fixture()
        self.snapshot = self.base.store.value
        self.snapshot.state.goal = "solve"
        self.snapshot.state.constraints = {"length": 6, "perimeter": 20}
        self.snapshot.control_decision.status = "CONTINUE"

    def test_impossible_rectangles_ask_for_edit_without_exposing_raw_errors(self):
        for length, perimeter in ((6, 21), (6, 12), (6, 10), (0, 20), (6, 0)):
            with self.subTest(length=length, perimeter=perimeter):
                self.snapshot.state.constraints = dict(length=length, perimeter=perimeter)
                self.snapshot.control_decision.reason = "InternalTraceback secret-debug-info"
                before = self.snapshot.model_copy(deep=True)
                feedback = describe(self.snapshot)
                self.assertEqual((feedback.code, feedback.next_action, feedback.can_step),
                    ("INVALID_RECTANGLE", "edit_problem", False))
                self.assertNotIn("secret-debug-info", feedback.message)
                self.assertEqual(self.snapshot, before)

    def test_correcting_conditions_restores_step_hint(self):
        self.snapshot.state.constraints["perimeter"] = 21
        self.assertFalse(describe(self.snapshot).can_step)
        self.snapshot.state.constraints["perimeter"] = 24
        self.assertEqual(describe(self.snapshot).code, "READY")
        self.assertTrue(describe(self.snapshot).can_step)

    def test_terminal_and_waiting_feedback(self):
        for status, code in (("STOPPED", "STOPPED"), ("COMPLETED", "COMPLETED"),
                             ("WAIT_USER", "WAIT_USER"), ("PAUSED", "PAUSED")):
            with self.subTest(status=status):
                self.snapshot.control_decision.status = status
                feedback = describe(self.snapshot)
                self.assertEqual(feedback.code, code)
                self.assertFalse(feedback.can_step)
        self.snapshot.state.progress.stopped = True
        self.snapshot.state.constraints["perimeter"] = 21
        self.assertEqual(describe(self.snapshot).code, "STOPPED")

    def test_budget_and_no_candidate_have_distinct_hints(self):
        self.snapshot.control_decision.status = "PAUSED"
        self.snapshot.state.progress.steps = self.snapshot.state.budget["max_steps"]
        self.assertEqual(describe(self.snapshot).code, "STEP_LIMIT")
        self.snapshot.state.progress.steps = 1
        from backend.orchestration.scheduler import schedule
        self.snapshot.last_schedule = schedule(self.snapshot.state, "dynamic")
        self.assertEqual(describe(self.snapshot).code, "WAIT_RESULT")
        self.assertEqual(describe(self.snapshot).next_action, "wait")

    def test_feedback_endpoint_is_read_only_and_checks_session(self):
        app = FastAPI()
        app.include_router(build_router(self.base.engine, lambda _: "r"))
        client = TestClient(app)
        before = self.snapshot.model_copy(deep=True)
        response = client.get("/sessions/session-1/feedback")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["code"], "READY")
        self.assertEqual(self.base.store.value, before)
        self.base.runtime.execute_agent.assert_not_called()
        self.base.runtime.log_event.assert_not_called()
        self.assertEqual(client.get("/sessions/unknown/feedback").status_code, 404)
