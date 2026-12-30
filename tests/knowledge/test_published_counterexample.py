"""Publication reduction with scoped synthetic receipts and an in-memory snapshot."""

from dataclasses import replace
from unittest import TestCase

from backend.knowledge.state import plan_published_counterexample, prepare_counterexample_publication
from backend.orchestration.termination import evaluate
from backend.shared.runtime import SessionSnapshot
from tests.knowledge.test_eiem_t2 import Replay


class CounterexamplePublicationTests(TestCase):
    def setUp(self):
        self.replay = Replay()
        self.replay.start()
        self._play("a2", "tm1", "tm2", "tct")
        self.replay.register_request("r2-rv", "k", "role_model", "VERIFY")

    def _play(self, *keys):
        for key in keys:
            event = self.replay.get_event(key)
            capture = None
            if event.type == "TOOL_RESULT":
                event.payload["capture"] = "mcp_stdio"
                capture = self.replay.capture(event, mode="mcp_stdio")
            self.assertIn(self.replay.apply(event, capture).disposition, {"accepted", "buffered"})

    def _snapshot(self, messages):
        state = self.replay.state
        return SessionSnapshot(run_id=self.replay.context.scope[0], state=state, control_decision=evaluate(state),
                               last_schedule=None, messages=messages, usage_summary={})

    def test_waits_for_independent_review(self):
        self.assertIsNone(prepare_counterexample_publication(self.replay.state, self.replay.context))
        self._play("trv")
        self.assertIsNone(prepare_counterexample_publication(self.replay.state, self.replay.context))
        self._play("a2r")
        message = prepare_counterexample_publication(self.replay.state, self.replay.context)
        self.assertEqual(message["target_id"], self.replay.known_id("k"))
        self.assertEqual(message["review_id"], self.replay.known_id("review"))

    def test_rejects_unsaved_tampered_duplicate_and_wrong_scope_messages(self):
        self._play("trv", "a2r")
        context = self.replay.context
        message = prepare_counterexample_publication(self.replay.state, context)
        expected = message["message_id"]
        cases = (
            [],
            [{**message, "version": 2}],
            [{**message, "version": True}],
            [{**message, "target_id": self.replay.known_id("q")}],
            [{**message, "review_id": "other-review"}],
            [{**message, "text": "Untrusted replacement"}],
            [message, message],
        )
        for messages in cases:
            with self.subTest(messages=messages):
                plan = plan_published_counterexample(self._snapshot(messages), context, expected)
                self.assertEqual(plan.disposition, "invalid")
        wrong_run = self._snapshot([message]).model_copy(update={"run_id": "other-run"})
        self.assertEqual(plan_published_counterexample(wrong_run, context, expected).disposition, "invalid")
        later_state = self.replay.state.model_copy(update={"version": 2})
        later_snapshot = self._snapshot([message]).model_copy(update={
            "state": later_state, "control_decision": evaluate(later_state),
        })
        stale = plan_published_counterexample(later_snapshot, replace(context, version=2), expected)
        self.assertEqual(stale.disposition, "invalid")
        self.assertNotIn(expected, context.processed)
        self.assertEqual(self.replay.state.completed_subgoals, ["valid_pair", "peer_review"])

    def test_published_message_produces_completed_same_card_chain_once(self):
        self._play("trv", "a2r")
        context = self.replay.context
        message = prepare_counterexample_publication(self.replay.state, context)
        snapshot = self._snapshot([message])
        plan = plan_published_counterexample(snapshot, context, message["message_id"])
        self.assertEqual(plan.disposition, "accepted")
        delivery, = [row for row in plan.next_state.evidence if row.source_type == "delivery"]
        self.assertEqual(delivery.source_id, message["message_id"])
        self.assertEqual(set(delivery.dependency_ids), {message["target_id"], message["review_id"]})
        control = evaluate(plan.next_state)
        self.assertEqual(control.status, "COMPLETED")
        self.assertEqual(evaluate(snapshot.state).status, "CONTINUE")

        saved = snapshot.model_copy(update={"state": plan.next_state, "control_decision": control})
        again = plan_published_counterexample(saved, plan.context, message["message_id"])
        self.assertEqual(again.disposition, "duplicate")
        self.assertEqual(again.context.revision, plan.context.revision)
