"""C's real application assembly; model responses are explicit test doubles."""
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.runtime.math_mcp import MathMcpClient
from backend.runtime.session import SessionConflict
from tests.agents.test_clever import card
from tests.integration.test_mischief_runtime import MischiefModel


class ApplicationModel(MischiefModel):
    def run(self, system, user, *, agent_id):
        data = json.loads(user)
        if agent_id == "clever" and "facts" in data:
            self.calls.append(agent_id)
            return {"final_response": json.dumps({"explanation": "根据当前题设理解工具结果。"}), "events": [], "session_id": "test-only"}
        if agent_id == "clever" and "tool_receipts" not in data:
            self.calls.append(agent_id)
            output = card("hint" if data["action"] == "HINT" else "explain")
            return {"final_response": json.dumps(output), "events": [], "session_id": "test-only"}
        return super().run(system, user, agent_id=agent_id)


class ApplicationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.model = ApplicationModel()
        cls.lifecycle = []

        @contextmanager
        def tools_factory():
            with MathMcpClient() as tools:
                cls.tools = tools
                cls.lifecycle.append("opened")
                yield tools
            cls.lifecycle.append("closed")

        cls.app = create_app(adapter=cls.model, tools_factory=tools_factory,
                             log_path=Path(cls.temp.name) / "web.jsonl",
                             cors_origins=("http://localhost:5173",))
        cls.client = TestClient(cls.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.client.__exit__(None, None, None)
            assert cls.lifecycle == ["opened", "closed"]
            assert cls.tools._session is None
        finally:
            cls.temp.cleanup()

    def create(self, **options):
        response = self.client.post("/sessions", json=options)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_create_read_isolation_and_per_session_strategies(self):
        first = self.create(policy="round_robin", dynamic_strategy="S2", max_steps=5)
        second = self.create()
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertNotEqual(first["snapshot"]["run_id"], second["snapshot"]["run_id"])
        path = f"/sessions/{first['session_id']}"
        self.assertEqual(self.client.get(path).json(), first["snapshot"])
        self.assertEqual(self.client.post(path + "/messages", json={
            "text": "比较0.35和0.4的大小", "version": 1}).status_code, 200)
        response = self.client.post(path + "/step")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["last_schedule"]["agent_id"], "clever")
        self.assertEqual(self.client.get(f"/sessions/{second['session_id']}").json()["messages"], [])
        service = self.app.state.service
        engine = service._engines[first["snapshot"]["run_id"]]
        self.assertEqual((engine.policy, engine.dynamic_strategy), ("round_robin", "S2"))

    def test_control_evidence_feedback_and_stop_use_same_session(self):
        created = self.create()
        path = f"/sessions/{created['session_id']}"
        response = self.client.post(path + "/messages", json={"text": "长方形长6，周长20，求面积。"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["messages"][-1]["text"], "长方形长6，周长20，求面积。")
        self.assertEqual(self.client.post(path + "/step").status_code, 200)
        evidence = self.client.get(path + "/evidence")
        self.assertEqual(evidence.status_code, 200, evidence.text)
        self.assertEqual(evidence.json()["run_id"], created["snapshot"]["run_id"])
        self.assertTrue(any(r["tool"] for v in evidence.json()["versions"] for r in v["records"]))
        changed = self.client.post(path + "/messages", json={
            "text": "周长改为24，长仍为6。", "change_constraints": True, "version": 1})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["state"]["version"], 2)
        self.assertEqual(self.client.post(path + "/messages", json={"text": "周长改为20",
            "change_constraints": True, "version": 1}).status_code, 409)
        self.assertEqual(self.client.post(path + "/stop").json()["control_decision"]["status"], "STOPPED")
        calls = len(self.model.calls)
        self.assertEqual(self.client.post(path + "/step").status_code, 200)
        self.assertEqual(len(self.model.calls), calls)
        self.assertFalse(self.client.get(path + "/feedback").json()["can_step"])

    def test_independent_clever_explain_and_hint_only_call_requested_role(self):
        for action in ("EXPLAIN", "HINT"):
            start = len(self.model.calls)
            response = self.client.post("/agents/clever/run", json={"text": "为什么0.4等于0.40？", "action": action})
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertIsNone(data["result"]["error"])
            self.assertEqual(self.model.calls[start:], ["clever"])
            teaching = data["result"]["artifact"] if action == "HINT" else data["result"]["report"]
            self.assertEqual(teaching["mode"], "hint" if action == "HINT" else "explain")
            if action == "HINT":
                self.assertIsNone(data["result"]["artifact"]["final_answer"])
            self.assertEqual(self.client.get(f"/sessions/{data['session_id']}").status_code, 200)

    def test_independent_mischief_real_tools_without_peer_invitation(self):
        start = len(self.model.calls)
        response = self.client.post("/agents/mischief/run", json={
            "text": "周长为16的长方形面积一定相同吗？请举例并复核。"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertIsNone(data["result"]["error"], data)
        self.assertEqual(self.model.calls[start:], ["mischief", "mischief"])
        self.assertEqual(len(data["result"]["tool_result_ids"]), 3)
        self.assertNotIn("peer_review", data["snapshot"]["state"]["completed_subgoals"])
        self.assertNotIn("delivered", data["snapshot"]["state"]["completed_subgoals"])

    def test_t2_evidence_api_preserves_same_card_and_all_real_mcp_invocations(self):
        created = self.create()
        path = f"/sessions/{created['session_id']}"
        start = len(self.tools.audit)
        calls_start = len(self.model.calls)
        self.assertEqual(self.client.post(path + "/messages", json={
            "text": "周长为16的长方形面积一定相同吗？请举例并复核。"
        }).status_code, 200)
        challenge = self.client.post(path + "/step")
        self.assertEqual(challenge.status_code, 200)
        self.assertEqual(challenge.json()["state"]["completed_subgoals"], ["valid_pair"])
        self.assertFalse(any(m.get("source") == "delivery" for m in challenge.json()["messages"]))
        review = self.client.post(path + "/step")
        self.assertEqual(review.status_code, 200)
        snapshot = review.json()
        self.assertEqual(snapshot["state"]["completed_subgoals"], ["valid_pair", "peer_review", "delivered"])
        self.assertEqual(snapshot["control_decision"]["status"], "COMPLETED")
        stored = self.client.get(path)
        self.assertEqual(stored.status_code, 200)
        self.assertEqual(stored.json(), snapshot)
        message, = [m for m in snapshot["messages"] if m.get("source") == "delivery"]
        self.assertEqual(message["kind"], "counterexample_result")
        self.assertEqual(message["version"], 1)
        for expected in ("16", "15", "12"):
            self.assertIn(expected, message["text"])
        result = self.client.get(path + "/evidence", params={"version": 1})
        self.assertEqual(result.status_code, 200)
        version, = result.json()["versions"]
        records = {item["id"]: item for item in version["records"]}
        card, = [row for row in records.values() if row["content"].get("goal_key") == "valid_pair"]
        peer, = [row for row in records.values() if row["content"].get("goal_key") == "peer_review"]
        delivery, = [row for row in records.values() if row["content"].get("goal_key") == "delivered"]
        self.assertEqual((message["target_id"], message["review_id"]), (card["id"], peer["id"]))
        self.assertEqual(message["result_id"], card["source"]["id"])
        self.assertEqual(delivery["status"], "VERIFIED")
        self.assertEqual(delivery["version"], 1)
        self.assertEqual(delivery["source"]["type"], "delivery")
        self.assertEqual(delivery["source"]["id"], message["message_id"])
        self.assertEqual(delivery["source"]["event_id"], message["message_id"])
        self.assertEqual(delivery["content"], {"goal_key": "delivered", "kind": "counterexample_result", **{
            field: message[field] for field in ("message_id", "target_id", "review_id", "result_id")
        }})
        self.assertEqual(snapshot["last_schedule"]["target_id"], card["id"])
        self.assertEqual((card["status"], peer["status"]), ("VERIFIED", "VERIFIED"))
        card_proof, = [item for item in card["proofs"] if item["selected"]]
        review_proof, = [item for item in peer["proofs"] if item["selected"]]
        delivery_proof, = [item for item in delivery["proofs"] if item["selected"]]
        self.assertEqual(set(delivery_proof["dependency_ids"]), {card["id"], peer["id"]})
        self.assertIn(delivery["id"], snapshot["control_decision"]["evidence_ids"])
        self.assertEqual(review_proof["independent_of"], card["id"])
        self.assertEqual(review_proof["dependency_ids"], [card["id"]])
        original = [records[record_id]["tool"] for record_id in card_proof["evidence_ids"]]
        checked, = [records[record_id]["tool"] for record_id in review_proof["evidence_ids"]]
        self.assertEqual(sorted(item["tool_name"] for item in original),
                         ["rectangle_metrics", "rectangle_metrics", "verify_same_perimeter_counterexample"])
        counterexample, = [item for item in original if item["tool_name"] == checked["tool_name"]]
        self.assertEqual(counterexample["arguments"], checked["arguments"])
        self.assertEqual(counterexample["result"], checked["result"])
        self.assertTrue(checked["result"]["is_counterexample"])
        self.assertEqual(checked["agent_id"], "role_model")
        self.assertNotIn(checked["request_id"], {item["request_id"] for item in original})
        self.assertEqual({item["mode"] for item in original + [checked]}, {"mcp_stdio"})
        self.assertEqual({item["call_id"] for item in original + [checked]},
                         {call["call_id"] for call in self.tools.audit[start:]})
        self.assertEqual(len(self.tools.audit[start:]), 4)
        trace = self.client.get(path + "/evidence", params={"evidence_id": delivery["id"]})
        self.assertEqual(trace.status_code, 200)
        chain, = trace.json()["versions"]
        self.assertEqual(chain["root_ids"], [delivery["id"]])
        self.assertEqual({row["tool"]["call_id"] for row in chain["records"] if row["tool"]},
                         {item["call_id"] for item in original + [checked]})
        repeated = self.client.post(path + "/step")
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json(), snapshot)
        self.assertEqual(self.model.calls[calls_start:], ["mischief", "mischief", "role_model"])
        self.assertEqual(len(self.tools.audit[start:]), 4)

    def test_t2_retries_failed_delivery_saves_without_reexecuting_roles(self):
        created = self.create()
        path = f"/sessions/{created['session_id']}"
        calls_start, tools_start = len(self.model.calls), len(self.tools.audit)
        self.assertEqual(self.client.post(path + "/messages", json={
            "text": "周长为16的长方形面积一定相同吗？请举例并复核。"
        }).status_code, 200)
        self.assertEqual(self.client.post(path + "/step").status_code, 200)
        store = self.app.state.service.store
        original = store.save_pair
        failed_writes = []

        def fail_deliveries(session_id, snapshot, context, **expected):
            message = next((m for m in snapshot.messages if m.get("source") == "delivery"), None)
            if message is not None:
                is_proof = "delivered" in snapshot.state.completed_subgoals
                if (not is_proof and not failed_writes) or (is_proof and len(failed_writes) == 1):
                    failed_writes.append((is_proof, message["message_id"]))
                    raise SessionConflict("test delivery save failure")
            return original(session_id, snapshot, context, **expected)

        with patch.object(store, "save_pair", side_effect=fail_deliveries):
            self.assertEqual(self.client.post(path + "/step").status_code, 409)
            first = self.client.get(path).json()
            self.assertEqual(first["state"]["completed_subgoals"], ["valid_pair", "peer_review"])
            self.assertFalse(any(m.get("source") == "delivery" for m in first["messages"]))
            self.assertEqual(self.client.post(path + "/step").status_code, 409)
            second = self.client.get(path).json()
            self.assertEqual(second["state"]["completed_subgoals"], ["valid_pair", "peer_review"])
            pending, = [m for m in second["messages"] if m.get("source") == "delivery"]
            self.assertEqual(second["control_decision"]["status"], "CONTINUE")
            evidence = self.client.get(path + "/evidence").json()["versions"][0]
            self.assertFalse(any(r["content"].get("goal_key") == "delivered" for r in evidence["records"]))

        self.assertEqual(failed_writes, [(False, pending["message_id"]), (True, pending["message_id"])])
        retry = self.client.post(path + "/step")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json()["control_decision"]["status"], "COMPLETED")
        self.assertEqual([m for m in retry.json()["messages"] if m.get("source") == "delivery"], [pending])
        self.assertEqual(self.model.calls[calls_start:], ["mischief", "mischief", "role_model"])
        self.assertEqual(len(self.tools.audit[tools_start:]), 4)

    def test_independent_verifier_uses_student_claim_and_real_receipt(self):
        start = len(self.model.calls)
        tool_start = len(self.tools.audit)
        response = self.client.post("/agents/role_model/run", json={
            "text": "比较0.58和0.6的大小", "claim": "0.58>0.6"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertIsNone(data["result"]["error"], data)
        self.assertEqual(data["result"]["disposition"], "refuted")
        self.assertEqual(self.model.calls[start:], ["role_model"])
        call, = self.tools.audit[tool_start:]
        report = data["result"]["report"]
        finding, = report["findings"]
        self.assertEqual(report["verdict"], "incorrect")
        self.assertEqual(finding["result"], {"comparison": -1})
        rejected, = [claim for claim in data["snapshot"]["state"]["claims"] if claim["status"] == "REJECTED"]
        evidence = self.client.get(f"/sessions/{data['session_id']}/evidence", params={"claim_id": rejected["id"]})
        self.assertEqual(evidence.status_code, 200, evidence.text)
        version, = evidence.json()["versions"]
        row, = [row for row in version["records"] if row["tool"]]
        tool = row["tool"]
        self.assertEqual(tool["mode"], "mcp_stdio")
        self.assertEqual(tool["tool_result_id"], finding["tool_result_id"])
        self.assertEqual(tool["call_id"], call["call_id"])
        self.assertEqual(row["source"]["event_id"], call["event"]["event_id"])
        self.assertEqual(tool["arguments"], {"left": "0.58", "right": "0.6"})
        self.assertEqual(tool["result"], finding["result"])

    def test_validation_unknown_sessions_and_redacted_errors(self):
        for payload in ({"max_steps": 0}, {"policy": "bad"}, {"dynamic_strategy": "S3"},
                        {"max_steps": True}, {"api_key": "private-test-value"}):
            response = self.client.post("/sessions", json=payload)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("private-test-value", response.text)
        for path in ("", "/evidence", "/feedback"):
            self.assertEqual(self.client.get("/sessions/unknown" + path).status_code, 404)
        for path in ("step", "stop", "messages"):
            self.assertEqual(self.client.post("/sessions/unknown/" + path,
                json={"text": "x"} if path == "messages" else None).status_code, 404)
        for role, payload in (("unknown", {"text": "x"}), ("clever", {"text": " "}),
                              ("clever", {"text": "x", "context": {"state": "fake"}}),
                              ("clever", {"text": "x", "action": "VERIFY"}),
                              ("role_model", {"text": "x"})):
            self.assertEqual(self.client.post(f"/agents/{role}/run", json=payload).status_code, 422)

    def test_cors_and_documented_routes(self):
        response = self.client.options("/sessions", headers={"Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST"})
        self.assertEqual(response.headers["access-control-allow-origin"], "http://localhost:5173")
        schema = self.client.get("/openapi.json").json()
        self.assertEqual(len(schema["paths"]), 8)

    def test_step_conflict_and_read_routes_do_not_call_runtime(self):
        created = self.create()
        path = f"/sessions/{created['session_id']}"
        self.client.post(path + "/messages", json={"text": "比较0.35和0.4的大小"})
        calls, tools = len(self.model.calls), len(self.tools.audit)
        with self.app.state.service.store.step_guard(created["session_id"]):
            self.assertEqual(self.client.post(path + "/step").status_code, 409)
            self.assertEqual(self.client.get(path).status_code, 200)
            self.assertEqual(self.client.get(path + "/evidence").status_code, 200)
            self.assertEqual(self.client.get(path + "/feedback").status_code, 200)
        self.assertEqual((len(self.model.calls), len(self.tools.audit)), (calls, tools))

    def test_model_failure_stays_failure_without_mock_result(self):
        with patch.object(self.model, "run", side_effect=RuntimeError("private-diagnostic")):
            response = self.client.post("/agents/clever/run", json={"text": "解释小数"})
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        self.assertIsNotNone(result["error"])
        self.assertIsNone(result["artifact"])
        self.assertNotIn("private-diagnostic", response.text)

    def test_unconfigured_model_does_not_prevent_session_or_evidence_reads(self):
        with patch("backend.api.app.DshSettings.from_env", side_effect=ValueError("private-key")):
            with TestClient(create_app(log_path=Path(self.temp.name) / "unconfigured.jsonl")) as client:
                created = client.post("/sessions", json={}).json()
                path = f"/sessions/{created['session_id']}"
                self.assertEqual(client.get(path + "/evidence").status_code, 200)
                client.post(path + "/messages", json={"text": "比较0.35和0.4的大小"})
                before = client.get(path).json()
                self.assertEqual(client.post(path + "/step").status_code, 503)
                self.assertEqual(client.get(path).json(), before)
                failed = client.post("/agents/clever/run", json={"text": "hello"})
                self.assertEqual(failed.status_code, 503)
                self.assertNotIn("private-key", failed.text)
                client.post(path + "/stop")
                self.assertEqual(client.post(path + "/step").status_code, 200)
