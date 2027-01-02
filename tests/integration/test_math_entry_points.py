"""HTTP entry and proof-chain tests with a test-only adapter for the new EXPLAIN tasks."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.knowledge.decimal_task import prepare_equivalence_publication
from backend.knowledge.rectangle_task import prepare_calculation_publication
from backend.knowledge.state import plan_published_calculation, plan_published_equivalence
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentResult, ToolResult
from tests.integration.test_runtime_bridge import ScriptedModel


class MathEntryClever:
    """Stand in for the unfinished C route while using the production MCP client."""

    def __init__(self, tools):
        self.tools = tools
        self.events = {}
        self.wrong_area = False

    def execute_agent(self, request):
        constraints = request.context["state"]["constraints"]
        kind = constraints["problem_kind"]
        if kind == "decimal_equivalent":
            name, artifact_type = "equivalent_decimal", "comparison"
            args = {key: constraints[key] for key in ("left", "right")}
        else:
            name, artifact_type = "rectangle_metrics", "calculation"
            args = {key: constraints[key] for key in ("length", "width")}
        event = self.tools.call(request, name, args, unit=constraints.get("unit"))
        self.events[request.request_id] = event
        receipt = ToolResult.model_validate(event.payload["receipt"], strict=True)
        artifact = (
            {"kind": kind, **args, "expected": receipt.result["equivalent"], "rule": receipt.result["rule"]}
            if name == "equivalent_decimal" else dict(receipt.result)
        )
        if self.wrong_area:
            artifact["area"] += 1
        return AgentResult(result_id=uuid4().hex, request_id=request.request_id, version=request.version,
                           agent_id="clever", artifact_type=artifact_type, artifact=artifact,
                           proposed_claims=[], references=[], tool_result_ids=[receipt.tool_result_id],
                           collaboration_request=None, error=None)

    def take_tool_events(self, request_id):
        return [event] if (event := self.events.pop(request_id, None)) is not None else []


class MathEntryTests(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.model = ScriptedModel()
        app = create_app(adapter=self.model, log_path=Path(folder) / "events.jsonl")
        self.client = self.enterContext(TestClient(app))
        self.service = app.state.service
        # Exercise B's ordered manual publication below without C auto-publishing
        # first. C's test_clever_production covers the automatic /step path.
        self.enterContext(patch.object(self.service, "_publish_counterexample", return_value=None))
        self.clever = MathEntryClever(self.service.tools)
        self.service.runtime.delegates["clever"] = self.clever

    def _open(self):
        response = self.client.post("/sessions", json={})
        self.assertEqual(response.status_code, 201, response.text)
        sid = response.json()["session_id"]
        return sid, f"/sessions/{sid}"

    def _read(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _start(self, text, goal, kind):
        sid, path = self._open()
        state = self._read(self.client.post(path + "/messages", json={"text": text}))["state"]
        self.assertEqual(state["goal"], goal)
        self.assertEqual(state["constraints"]["problem_kind"], kind)
        self.assertEqual([issue["kind"] for issue in state["issues"]], ["EXPLAIN"])
        return sid, path

    def _publish(self, sid, prepare, plan_published):
        """Use the real C store transaction through test-only publication wiring."""
        sessions = self.service.sessions
        run_id = sessions.store.read(sid)[0].run_id
        with self.service._lock:
            snapshot = sessions.load(run_id)
            scope = (run_id, snapshot.state.task_id)
            context = sessions.load_context(scope)
            message = prepare(snapshot.state, context)
            self.assertIsNotNone(message)
            self.assertEqual(plan_published(snapshot, context, message["message_id"]).disposition, "invalid")
            snapshot.messages.append(message)
            sessions.save(snapshot)
            committed = sessions.load(run_id)
            plan = plan_published(committed, sessions.load_context(scope), message["message_id"])
            self.assertEqual(plan.disposition, "accepted")
            sessions.stage(plan)
            committed.state = plan.next_state
            committed.control_decision = evaluate(committed.state)
            sessions.save(committed)
        self.assertEqual(committed.control_decision.status, "COMPLETED")
        return message

    def _evidence(self, path):
        rows = self._read(self.client.get(path + "/evidence"))["versions"][0]["records"]
        return {node["id"]: node for node in rows}

    def test_equivalence_checks_original_decimals_and_delivers_its_verified_rule(self):
        for text, left, right, value, rule in (
            ("为什么 0.4 等于 0.40？", "0.4", "0.40", True, "trailing_zeros"),
            ("0.08 等于 0.080 吗？", "0.08", "0.080", True, "trailing_zeros"),
            ("判断 1.20 与 1.25 是否相等。", "1.20", "1.25", False, "not_equivalent"),
        ):
            with self.subTest(text=text):
                sid, path = self._start(text, "qa", "decimal_equivalent")
                start = len(self.service.tools.audit)
                step = self._read(self.client.post(path + "/step"))
                self.assertEqual(step["last_schedule"]["action"], "EXPLAIN")
                self.assertEqual(step["last_schedule"]["agent_id"], "clever")
                self.assertEqual(step["state"]["completed_subgoals"], ["answer"])
                message = self._publish(sid, prepare_equivalence_publication, plan_published_equivalence)
                records = self._evidence(path)
                answer = records[message["target_id"]]
                self.assertEqual(answer["status"], "VERIFIED")
                self.assertEqual(answer["content"]["rule"], rule)
                self.assertEqual(answer["content"]["expected"], value)
                tool, = [records[key]["tool"] for key in answer["evidence_ids"]]
                self.assertEqual(tool["tool_name"], "equivalent_decimal")
                self.assertEqual(tool["mode"], "mcp_stdio")
                self.assertEqual(tool["arguments"], {"left": left, "right": right})
                self.assertEqual(tool["result"], {"equivalent": value, "rule": rule})
                self.assertTrue(all(s in message["text"] for s in (left, right)))
                self.assertIn("末尾" if value else "不相等", message["text"])
                delivery, = [row for row in records.values() if row["source"]["type"] == "delivery"]
                self.assertEqual(delivery["source"]["event_id"], message["message_id"])
                self.assertEqual(delivery["dependency_ids"], [answer["id"]])
                self.assertEqual(self._read(self.client.post(path + "/step"))["control_decision"]["status"],
                                 "COMPLETED")
                self.assertEqual(len(self.service.tools.audit) - start, 1)

    def test_rectangle_metrics_preserves_units_dependencies_and_independent_check(self):
        for text, length, width, perimeter, area, unit in (
            ("长 5、宽 3，求周长和面积。", 5, 3, 16, 15, None),
            ("长方形的长为8cm，宽为12厘米，周长与面积是多少？", 8, 12, 40, 96, "厘米"),
        ):
            with self.subTest(text=text):
                sid, path = self._start(text, "solve", "rectangle_metrics")
                start = len(self.service.tools.audit)
                first = self._read(self.client.post(path + "/step"))
                self.assertEqual(first["last_schedule"]["action"], "EXPLAIN")
                self.assertEqual(first["state"]["completed_subgoals"], ["calculation"])
                self.assertEqual([issue["kind"] for issue in first["state"]["issues"]], ["CHECK"])
                second = self._read(self.client.post(path + "/step"))
                self.assertEqual(second["last_schedule"]["action"], "VERIFY")
                self.assertEqual(second["last_schedule"]["agent_id"], "role_model")
                self.assertEqual(second["state"]["completed_subgoals"], ["calculation", "checked"])
                message = self._publish(sid, prepare_calculation_publication, plan_published_calculation)
                records = self._evidence(path)
                calculation, checked = records[message["target_id"]], records[message["review_id"]]
                self.assertEqual(second["last_schedule"]["target_id"], calculation["id"])
                self.assertEqual(calculation["content"].get("unit"), unit)
                self.assertEqual(checked["dependency_ids"], [calculation["id"]])
                selected, = [proof for proof in checked["proofs"] if proof["selected"]]
                self.assertEqual(selected["independent_of"], calculation["id"])
                dimensions = {record["content"]["key"]: record for record in records.values()
                              if record["content"].get("kind") == "condition"}
                self.assertEqual({key: row["content"]["value"] for key, row in dimensions.items()},
                                 {"length": length, "width": width})
                self.assertTrue(all(row["content"].get("unit") == unit for row in dimensions.values()))
                condition_ids = {row["id"] for row in dimensions.values()}
                derived = {records[key]["content"]["kind"]: records[key] for key in calculation["dependency_ids"]}
                self.assertEqual({key: row["content"]["value"] for key, row in derived.items()},
                                 {"perimeter": perimeter, "area": area})
                for key, formula in (("perimeter", "perimeter = 2 * (length + width)"), ("area", "area = length * width")):
                    node = derived[key]
                    proof, = [item for item in node["proofs"] if item["selected"]]
                    self.assertEqual(set(proof["condition_ids"]), condition_ids)
                    self.assertEqual({records[ref]["content"]["formula"] for ref in proof["dependency_ids"]}, {formula})
                tools = [node["tool"] for node in records.values() if node["tool"]]
                self.assertEqual({tool["agent_id"] for tool in tools}, {"clever", "role_model"})
                self.assertEqual(len({tool["call_id"] for tool in tools}), 2)
                for tool in tools:
                    self.assertEqual(tool["mode"], "mcp_stdio")
                    self.assertEqual(tool["tool_name"], "rectangle_metrics")
                    self.assertEqual(tool["arguments"], {"length": length, "width": width})
                    self.assertEqual(tool["result"], {"length": length, "width": width, "perimeter": perimeter, "area": area})
                delivery, = [node for node in records.values() if node["source"]["type"] == "delivery"]
                self.assertEqual(set(delivery["dependency_ids"]), {calculation["id"], checked["id"]})
                if unit:
                    self.assertIn(f"面积是 {area}平方厘米", message["text"])
                self.assertEqual(self._read(self.client.post(path + "/step"))["control_decision"]["status"],
                                 "COMPLETED")
                self.assertEqual(len(self.service.tools.audit) - start, 2)

    def test_invalid_missing_and_unsupported_questions_are_rejected_before_tools(self):
        for text in (
            "为什么 -0.4 等于 0.40？",
            "为什么 0.4 等于？",
            "为什么 4e-1 等于 0.40？",
            "长 5，求周长和面积。",
            "长 0、宽 3，求周长和面积。",
            "长 5.5、宽 3，求周长和面积。",
            "长 5厘米、宽 3米，求周长和面积。",
            "三角形的长 5、宽 3，求周长和面积。",
        ):
            with self.subTest(text=text):
                _, path = self._open()
                response = self.client.post(path + "/messages", json={"text": text})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(self._read(self.client.get(path))["state"]["goal"], "unset")
                self.assertEqual(self._evidence(path), {})
        self.assertEqual(self.service.tools.audit, [])

    def test_incorrect_rectangle_artifact_cannot_be_reviewed_or_published(self):
        sid, path = self._start("长 5、宽 3，求周长和面积。", "solve", "rectangle_metrics")
        self.clever.wrong_area = True
        step = self._read(self.client.post(path + "/step"))
        self.assertEqual(step["state"]["completed_subgoals"], [])
        self.assertEqual([issue["kind"] for issue in step["state"]["issues"]], ["ERROR"])
        view = self.service.read_evidence(sid)
        self.assertIsNone(prepare_calculation_publication(view.snapshot.state, view.context))
        record, = [node for node in self._evidence(path).values() if node["content"].get("goal_key") == "calculation"]
        self.assertEqual(record["status"], "REJECTED")
