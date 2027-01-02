"""Real Engine, store and stdio MCP. Scripted model and test-only C publication wiring."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.knowledge.decimal_task import prepare_comparison_publication as prepare
from backend.knowledge.state import plan_published_comparison as acknowledge
from backend.orchestration.termination import evaluate
from backend.runtime.session import SessionConflict
from backend.shared.runtime import DialogueEvent
from experiments.eiem_batch import eligible
from experiments.metrics.evidence import evaluate_correction, evidence_completeness
from tests.integration.test_clever_production import TeachingModel


class WrongExplanation(TeachingModel):
    def run(self, system, user, *, agent_id):
        response = super().run(system, user, agent_id=agent_id)
        if agent_id == "role_model" and json.loads(user)["action"] == "CORRECT":
            data = json.loads(response["final_response"])
            data["explanation"] = "所以0.35大于0.4。"
            response["final_response"] = json.dumps(data)
        return response


class ComparisonPublicationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.model = WrongExplanation()
        app = create_app(adapter=cls.model, log_path=Path(cls.folder.name) / "events.jsonl")
        cls.client = cls.enterClassContext(TestClient(app))
        cls.service = app.state.service
        cls.case = json.loads((Path(__file__).parents[2] / "experiments/cases/T4.json").read_text("utf-8"))

    def start(self, text=None):
        sid = self.client.post("/sessions", json={}).json()["session_id"]
        self.path = f"/sessions/{sid}"
        self.sid = sid
        self.run = self.service.read(sid).run_id
        self.send(text or self.case["input"])

    def send(self, text):
        response = self.client.post(self.path + "/messages", json={"text": text})
        self.assertEqual(response.status_code, 200, response.text)

    def step(self):
        response = self.client.post(self.path + "/step")
        self.assertEqual(response.status_code, 200, response.text)
        return self.service.read(self.sid)

    def read(self):
        snap, ctx, _ = self.service.store.read_pair(self.sid)
        return snap, ctx

    def publish(self):
        sessions = self.service.sessions
        with self.service._lock:
            snapshot = sessions.load(self.run)
            scope = self.run, snapshot.state.task_id
            ctx = sessions.load_context(scope)
            message = prepare(snapshot.state, ctx)
            self.assertIsNotNone(message)
            mid = message["message_id"]
            if not any(row.get("message_id") == mid for row in snapshot.messages):
                self.assertEqual(acknowledge(snapshot, ctx, mid).disposition, "invalid")
                snapshot.messages.append(message)
                sessions.save(snapshot)
            committed = sessions.load(self.run)
            plan = acknowledge(committed, sessions.load_context(scope), mid)
            self.assertEqual(plan.disposition, "accepted")
            sessions.stage(plan)
            committed.state = plan.next_state
            committed.control_decision = evaluate(committed.state)
            sessions.save(committed)
        self.assertEqual(committed.control_decision.status, "COMPLETED")
        return message

    def test_plain_delivery_trace_duplicate_and_no_extra_calls(self):
        for text, expected in (("比较1.500和1.5的大小。", "1.500等于1.5"), ("比较12和2的大小", "12大于2")):
            self.start(text)
            self.assertEqual(self.step().state.completed_subgoals, ["answer"])
            message = self.publish()
            self.assertIn(expected, message["text"])
            snap, ctx = self.read()
            self.assertEqual(acknowledge(snap, ctx, message["message_id"]).disposition, "duplicate")
            calls = len(self.model.calls), len(self.service.tools.audit)
            self.assertEqual(self.step().control_decision.status, "COMPLETED")
            self.assertEqual(calls, (len(self.model.calls), len(self.service.tools.audit)))
            self.assert_trace(message)

    def assert_trace(self, message):
        result = self.client.get(self.path + "/evidence")
        self.assertEqual(result.status_code, 200, result.text)
        records = {r["id"]: r for r in result.json()["versions"][0]["records"]}
        delivery, = [r for r in records.values() if r["source"]["id"] == message["message_id"]]
        self.assertEqual(delivery["status"], "VERIFIED")
        trace = self.client.get(self.path + "/evidence", params={"evidence_id": delivery["id"]})
        self.assertEqual(trace.status_code, 200, trace.text)
        version, = trace.json()["versions"]
        self.assertEqual(version["root_ids"], [delivery["id"]])
        self.assertFalse(version["missing_ids"])
        records = {r["id"]: r for r in version["records"]}
        self.assertEqual(records[message["target_id"]]["status"], "VERIFIED")
        self.assertEqual(delivery["content"]["correction_ids"], message["correction_ids"])
        self.assertEqual(set(delivery["dependency_ids"]), {message["target_id"], *message["correction_ids"]})
        self.assertEqual(set(delivery["evidence_ids"]), set(message["evidence_ids"]))
        self.assertTrue(delivery["evidence_ids"])
        for key in delivery["evidence_ids"]:
            self.assertEqual(records[key]["tool"]["mode"], "mcp_stdio")
            self.assertEqual(records[key]["tool"]["tool_name"], "compare_decimal")

    def test_t4_checkpoint_correction_and_safe_intermediate_report(self):
        self.start()
        observed = []

        def checkpoint(state, event):
            if observed or event.payload["artifact_type"] != self.case["trigger"]:
                return None
            if not eligible("T4", state, event):
                return None
            observed.append((state.completed_subgoals, evaluate(state).status))
            return DialogueEvent(event_id="inject", run_id=self.run, task_id=state.task_id, version=state.version,
                                 type=self.case["type"], source="experiment", related_ids=[event.event_id],
                                 payload={"text": self.case["text"], "injected": True})

        self.service._engines[self.run].checkpoint = checkpoint
        initial = self.read()[0]
        first = self.step()
        self.assertEqual(observed, [(["answer"], "CONTINUE")])
        self.assertTrue(any(n.status == "REJECTED" for n in first.state.claims))
        self.assertIsNone(prepare(first.state, self.read()[1]))
        second = self.step()
        self.assertEqual(second.last_schedule.action, "CORRECT")
        self.assertNotIn("0.35大于0.4", str(second.messages))
        self.assertIn("0.35小于0.4", second.messages[-1]["report"]["explanation"])
        message = self.publish()
        self.assertEqual(len(message["correction_ids"]), 1)
        self.assertEqual(len(message["evidence_ids"]), 2)
        self.assertIn("0.35小于0.4", message["text"])
        self.assert_trace(message)
        view = self.service.read_evidence(self.sid)
        self.assertEqual(evidence_completeness("T4", view).complete, 3)
        metrics = evaluate_correction(view, [initial, first, second, view.snapshot], trace_complete=True)
        self.assertIs(metrics.premature_completion, False)
        self.assertIs(metrics.wrong_in_final_proof, False)
        self.assertEqual(metrics.delivery.outcome, "complete")

    def test_new_assertion_retires_prior_delivery(self):
        self.start()
        self.step()
        old = self.publish()
        self.send(self.case["text"])
        snap, ctx = self.read()
        self.assertNotIn("delivered", snap.state.completed_subgoals)
        self.assertEqual(acknowledge(snap, ctx, old["message_id"]).disposition, "invalid")
        self.assertNotIn("delivered", self.step().state.completed_subgoals)
        new = self.publish()
        self.assertNotEqual(new["message_id"], old["message_id"])
        self.assert_trace(new)
        self.send("0.35=0.4。")
        snap, ctx = self.read()
        self.assertIsNone(prepare(snap.state, ctx))
        self.assertEqual(acknowledge(snap, ctx, new["message_id"]).disposition, "invalid")
        revised = self.step()
        self.assertNotIn("delivered", revised.state.completed_subgoals)
        final = self.publish()
        self.assertEqual(len(final["correction_ids"]), 2)
        self.assert_trace(final)

    def test_wrong_version_forgery_and_missing_or_revoked_receipt(self):
        self.start()
        self.step()
        snap, ctx = self.read()
        msg = prepare(snap.state, ctx)
        for changes in ({"version": 0}, {"text": "错误"}, {"target_id": "other"}, {"task_id": "other"}):
            snap.messages[-1:] = [{**msg, **changes}]
            self.assertEqual(acknowledge(snap, ctx, msg["message_id"]).disposition, "invalid")
        snap.state.version += 1
        self.assertIsNone(prepare(snap.state, ctx))
        for status in ("PENDING", "CONFLICT", "INVALIDATED", "REJECTED"):
            snap, ctx = self.read()
            snap.state.claims[0].status = ctx.judgments.records[msg["target_id"]].status = status
            self.assertIsNone(prepare(snap.state, ctx))
        snap, ctx = self.read()
        ctx.revoked_requests.add(next(iter(ctx.receipts.values())).capture.request_id)
        self.assertIsNone(prepare(snap.state, ctx))
        ctx.revoked_requests.clear()
        ctx.receipts.clear()
        self.assertIsNone(prepare(snap.state, ctx))

    def test_retry_each_save_boundary(self):
        for fail_on in (1, 2):
            self.start()
            self.step()
            save = self.service.store.save_pair
            attempts = []

            def failing(session_id, snapshot, *args, **kwargs):
                attempts.append(snapshot)
                if len(attempts) == fail_on:
                    raise SessionConflict("injected")
                return save(session_id, snapshot, *args, **kwargs)

            with patch.object(self.service.store, "save_pair", side_effect=failing), self.assertRaises(SessionConflict):
                self.publish()
            snap, ctx = self.read()
            self.assertNotIn("delivered", snap.state.completed_subgoals)
            self.assertFalse(any(n.source_type == "delivery" for n in ctx.graph.nodes.values()))
            self.assertEqual(sum(m.get("source") == "delivery" for m in snap.messages), fail_on - 1)
            self.publish()
            self.assertEqual(sum(m.get("source") == "delivery" for m in self.read()[0].messages), 1)
