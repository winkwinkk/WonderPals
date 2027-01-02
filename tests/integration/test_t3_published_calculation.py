"""T3 with actual session transactions and stdio MCP, using a scripted model."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.knowledge.rectangle_task import prepare_calculation_publication
from backend.knowledge.state import plan_published_calculation, plan_update
from backend.orchestration.termination import evaluate
from backend.runtime.session import SessionConflict
from experiments.metrics.evidence import evidence_completeness, evaluate_revision
from tests.integration.test_runtime_bridge import ScriptedModel


class PublishedCalculationTests(TestCase):
    def setUp(self):
        self.model = ScriptedModel()
        folder = self.enterContext(TemporaryDirectory())
        app = create_app(adapter=self.model, log_path=Path(folder) / "events.jsonl")
        self.client = self.enterContext(TestClient(app))
        self.service = app.state.service
        # Keep manual publication and injected save-failure tests independent of
        # C auto-publication, which is exercised by test_clever_production.
        self.enterContext(patch.object(self.service, "_publish_counterexample", return_value=None))
        response = self.client.post("/sessions", json={})
        self.assertEqual(response.status_code, 201)
        opened = response.json()
        self.session_id = opened["session_id"]
        self.run_id = opened["snapshot"]["run_id"]
        self.path = f"/sessions/{self.session_id}"
        self._post("messages", {"text": "长方形长6，周长20，求面积。"})

    def _post(self, route, body=None):
        response = self.client.post(f"{self.path}/{route}", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _change_perimeter(self):
        return self._post("messages", {"text": "周长改为24，长仍为6。", "change_constraints": True, "version": 1})

    def _view(self):
        return self.service.read_evidence(self.session_id)

    def _assert_step(self, action, version, subgoals):
        snapshot = self._post("step")
        self.assertEqual(snapshot["last_schedule"]["action"], action)
        self.assertEqual(snapshot["state"]["version"], version)
        self.assertEqual(snapshot["state"]["completed_subgoals"], subgoals)
        return snapshot

    def _acknowledge(self, message):
        """Test wiring only. Use the same ordered saves and CAS as the production T2 path."""
        sessions = self.service.sessions
        with self.service._lock:
            snapshot = sessions.load(self.run_id)
            if not any(item.get("message_id") == message["message_id"] for item in snapshot.messages):
                snapshot.messages.append(message)
                sessions.save(snapshot)
            committed = sessions.load(self.run_id)
            context = sessions.load_context((committed.run_id, committed.state.task_id))
            plan = plan_published_calculation(committed, context, message["message_id"])
            sessions.stage(plan)
            committed.state = plan.next_state
            committed.control_decision = evaluate(committed.state)
            sessions.save(committed)
        return committed

    def _publication(self):
        view = self._view()
        message = prepare_calculation_publication(view.snapshot.state, view.context)
        self.assertIsNotNone(message)
        return message

    def _evidence(self):
        response = self.client.get(f"{self.path}/evidence", params={"include_history": True})
        self.assertEqual(response.status_code, 200, response.text)
        return [{row["id"]: row for row in version["records"]} for version in response.json()["versions"]]

    def test_edit_after_first_computation_delivers_current_verified_answer(self):
        self._assert_step("EXPLAIN", 1, ["calculation"])
        view = self._view()
        self.assertIsNone(prepare_calculation_publication(view.snapshot.state, view.context))
        changed = self._change_perimeter()
        self.assertEqual(changed["state"]["version"], 2)
        self.assertEqual(changed["state"]["completed_subgoals"], [])
        self._assert_step("REVISE", 2, ["calculation"])
        self._assert_step("VERIFY", 2, ["calculation", "checked"])

        message = self._publication()
        self.assertIn("宽 6", message["text"])
        self.assertIn("面积 36", message["text"])
        completed = self._acknowledge(message)
        self.assertEqual(completed.control_decision.status, "COMPLETED")
        self.assertEqual(completed.state.completed_subgoals, ["calculation", "checked", "delivered"])
        self.assertEqual(completed.state.progress.steps, 3)
        self.assertEqual(self._post("step"), completed.model_dump(mode="json"))
        self.assertEqual(self.model.calls, ["clever", "clever", "role_model"])
        self.assertEqual(len(self.service.tools.audit), 3)

        old, current = self._evidence()
        original, = [row for row in old.values() if row["content"].get("goal_key") == "calculation"]
        self.assertEqual((original["content"]["width"], original["content"]["area"]), (4, 24))
        self.assertEqual((original["status"], original["current_status"]), ("VERIFIED", "INVALIDATED"))
        self.assertEqual(original["invalidation_reason"], "Condition changed")
        result, review = current[message["target_id"]], current[message["review_id"]]
        self.assertEqual((result["content"]["width"], result["content"]["area"]), (6, 36))
        self.assertEqual(review["dependency_ids"], [result["id"]])
        delivery, = [row for row in current.values() if row["source"]["type"] == "delivery"]
        self.assertEqual(delivery["source"]["event_id"], message["message_id"])
        self.assertEqual(delivery["content"]["result_id"], result["source"]["id"])
        self.assertEqual(set(delivery["dependency_ids"]), {result["id"], review["id"]})
        answer = self.client.get(f"{self.path}/evidence", params={"evidence_id": delivery["id"]})
        self.assertEqual(answer.status_code, 200, answer.text)
        sources = [row["tool"] for row in answer.json()["versions"][0]["records"] if row.get("tool")]
        self.assertEqual({t["agent_id"] for t in sources}, {"clever", "role_model"})
        self.assertEqual({t["version"] for t in sources}, {2})
        self.assertEqual(len({t["call_id"] for t in sources}), 2)
        self.assertTrue(all(t["arguments"] == {"length": 6, "perimeter": 24} for t in sources))
        original_length = next(row for row in old.values() if row["content"].get("key") == "length")
        revised_length = next(row for row in current.values() if row["content"].get("key") == "length")
        self.assertEqual(original_length["content"]["revision_id"], revised_length["content"]["revision_id"])
        measured = evidence_completeness("T3", self._view())
        self.assertEqual((measured.complete, measured.total), (5, 5))
        revision = evaluate_revision(self._view())
        self.assertTrue(all(finding.outcome == "complete" for finding in
                            (revision.invalidation, revision.length_retained, revision.rules_retained,
                             revision.recalculation, revision.review)))

    def test_old_review_and_delivery_invalidated_and_fresh_late_receipt_rejected(self):
        self._assert_step("EXPLAIN", 1, ["calculation"])
        self._assert_step("VERIFY", 1, ["calculation", "checked"])
        message = self._publication()
        self.assertEqual(self._acknowledge(message).control_decision.status, "COMPLETED")
        old_request = next(req for req in self._view().context.requests.values() if req.agent_id == "clever")
        self._change_perimeter()
        before = self._view()
        late = self.service.tools.call(old_request, "rectangle_from_perimeter", {"length": 6, "perimeter": 20})
        plan = plan_update(before.snapshot.state, late, before.context, capture=self.service.tools.capture(late))
        self.assertEqual(plan.disposition, "stale")
        self.service.submit_event(self.run_id, late)
        after = self._view()
        self.assertEqual(before.snapshot.state, after.snapshot.state)
        self.assertEqual(before.context.revision, after.context.revision)
        self.assertNotIn(late.payload["receipt"]["tool_result_id"], after.context.receipts)
        self.assertEqual(plan_published_calculation(after.snapshot, after.context, message["message_id"]).disposition,
                         "invalid")
        old, _ = self._evidence()
        for goal in ("calculation", "checked", "delivered"):
            record, = [row for row in old.values() if row["content"].get("goal_key") == goal]
            self.assertEqual((record["status"], record["current_status"]), ("VERIFIED", "INVALIDATED"))
            self.assertEqual(record["invalidation_reason"], "Condition changed")
        self.assertEqual(after.snapshot.control_decision.status, "CONTINUE")
        self.assertNotIn("delivered", after.snapshot.state.completed_subgoals)

    def test_save_failures_wrong_target_and_repeated_delivery(self):
        self._assert_step("EXPLAIN", 1, ["calculation"])
        self._change_perimeter()
        self._assert_step("REVISE", 2, ["calculation"])
        self._assert_step("VERIFY", 2, ["calculation", "checked"])
        message = self._publication()
        msg_id = message["message_id"]
        store = self.service.store
        original = store.save_pair
        with patch.object(store, "save_pair", side_effect=SessionConflict("message write rejected")):
            with self.assertRaises(SessionConflict):
                self._acknowledge(message)
        view = self._view()
        self.assertFalse(any(row.get("source") == "delivery" for row in view.snapshot.messages))
        self.assertEqual(plan_published_calculation(view.snapshot, view.context, msg_id).disposition, "invalid")

        def reject_evidence(session_id, snapshot, ctx, **expected):
            if "delivered" in snapshot.state.completed_subgoals:
                raise SessionConflict("evidence write rejected")
            return original(session_id, snapshot, ctx, **expected)

        with patch.object(store, "save_pair", side_effect=reject_evidence):
            with self.assertRaises(SessionConflict):
                self._acknowledge(message)
        view = self._view()
        self.assertEqual(view.snapshot.messages[-1], message)
        self.assertNotIn(msg_id, view.context.processed)
        self.assertEqual(view.snapshot.control_decision.status, "CONTINUE")
        for field, value in (("target_id", "another-calculation"), ("review_id", "another-review"), ("version", 1)):
            with self.subTest(field=field):
                altered = view.snapshot.model_copy(update={"messages": [
                    *view.snapshot.messages[:-1], {**message, field: value},
                ]})
                self.assertEqual(plan_published_calculation(altered, view.context, msg_id).disposition, "invalid")
        # A test-only capture label is insufficient to publish even if the tool values are unchanged.
        verified = view.context.judgments.records[message["review_id"]]
        receipt_id, = view.context.results[verified.source_id].tool_result_ids
        checked = view.context.receipts[receipt_id]
        mocked = replace(checked, capture=replace(checked.capture, mode="mock"))
        untrusted = replace(view.context, receipts={**view.context.receipts, receipt_id: mocked})
        self.assertIsNone(prepare_calculation_publication(view.snapshot.state, untrusted))

        self.assertEqual(self._acknowledge(message).control_decision.status, "COMPLETED")
        saved = self._view()
        repeated = plan_published_calculation(saved.snapshot, saved.context, msg_id)
        self.assertEqual(repeated.disposition, "duplicate")
        self.assertEqual(repeated.context.revision, saved.context.revision)
        self.assertEqual([row for row in saved.snapshot.messages if row.get("source") == "delivery"], [message])
        self.assertEqual(self.model.calls, ["clever", "clever", "role_model"])
        self.assertEqual(len(self.service.tools.audit), 3)
