"""C production paths: actual A/B + MCP, explicit teaching-model double."""
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.api.app import create_app
from backend.agents.clever.output import CleverOutputError, decode
from backend.agents.clever.trusted import prepare
from backend.knowledge.evidence import TrustedReceipt
from backend.runtime.session import SessionConflict
from tests.integration.test_mischief_runtime import MischiefModel


class TeachingModel(MischiefModel):
    def __init__(self):
        super().__init__()
        self.replies, self.clever_inputs = [], []

    def run(self, system, user, *, agent_id):
        if agent_id != "clever":
            return super().run(system, user, agent_id=agent_id)
        self.calls.append(agent_id)
        self.clever_inputs.append(json.loads(user))
        raw = self.replies.pop(0) if self.replies else json.dumps({
            "explanation": "根据当前题设和工具结果，逐步理解每一项。", "self_check": "你能说说计算依据吗？"})
        return {"final_response": raw, "finish_reason": "completed", "session_id": "test-model",
                "events": [{"type": "assistant/message", "usage": {"inputTokens": 5, "outputTokens": 3}}]}


class CleverProductionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = TemporaryDirectory()
        cls.model = TeachingModel()
        cls.app = create_app(adapter=cls.model, log_path=Path(cls.folder.name) / "events.jsonl")
        cls.client = TestClient(cls.app)
        cls.client.__enter__()
        cls.service = cls.app.state.service

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.folder.cleanup()

    def setUp(self):
        self.model.replies = []

    def start(self, text):
        created = self.client.post("/sessions", json={}).json()
        path = f"/sessions/{created['session_id']}"
        response = self.client.post(path + "/messages", json={"text": text})
        self.assertEqual(response.status_code, 200, response.text)
        return created["session_id"], path

    def step(self, path):
        response = self.client.post(path + "/step")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_equivalence_and_metrics_complete_via_production_step(self):
        for text, tool, expected, rounds in (
            ("为什么 0.4 等于 0.40？", "equivalent_decimal", {"expected": True, "rule": "trailing_zeros"}, 1),
            ("判断 1.20 与 1.25 是否相等。", "equivalent_decimal", {"expected": False, "rule": "not_equivalent"}, 1),
            ("长 5、宽 3，求周长和面积。", "rectangle_metrics", {"length": 5, "width": 3, "perimeter": 16, "area": 15}, 2),
            ("长方形的长为8cm，宽为12厘米，周长与面积是多少？", "rectangle_metrics", {"perimeter": 40, "area": 96}, 2),
        ):
            with self.subTest(text=text):
                start = len(self.service.tools.audit)
                sid, path = self.start(text)
                first = self.step(path)
                self.assertEqual(self.service.tools.audit[start]["event"]["payload"]["receipt"]["tool_name"], tool)
                final = first if rounds == 1 else self.step(path)
                self.assertEqual(final["control_decision"]["status"], "COMPLETED")
                delivery, = [m for m in final["messages"] if m.get("source") == "delivery"]
                records = self.client.get(path + "/evidence").json()["versions"][0]["records"]
                target = next(r for r in records if r["id"] == delivery["target_id"])
                for key, value in expected.items():
                    self.assertEqual(target["content"][key], value)
                before = len(self.model.calls), len(self.service.tools.audit)
                self.step(path)
                self.assertEqual((len(self.model.calls), len(self.service.tools.audit)), before)
                self.assertEqual(len([m for m in self.service.read(sid).messages if m.get("source") == "delivery"]), 1)

    def test_t3_revision_delivers_current_version_only(self):
        sid, path = self.start("长方形长6，周长20，求面积。")
        self.step(path)
        response = self.client.post(path + "/messages", json={"text": "周长改为24，长仍为6。", "version": 1, "change_constraints": True})
        self.assertEqual(response.status_code, 200)
        revised = self.step(path)
        self.assertEqual(revised["last_schedule"]["action"], "REVISE")
        final = self.step(path)
        self.assertEqual(final["control_decision"]["status"], "COMPLETED")
        delivery, = [m for m in final["messages"] if m.get("source") == "delivery"]
        self.assertEqual(delivery["version"], 2)
        self.assertIn("面积 36", delivery["text"])
        self.assertFalse(self.service.read_evidence(sid).context.allow_fixture_inputs)

    def test_independent_explain_uses_tools_and_hint_remains_text_only(self):
        count = len(self.service.tools.audit)
        response = self.client.post("/agents/clever/run", json={"text": "为什么 0.4 等于 0.40？"})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertIsNone(result["error"])
        self.assertEqual(result["artifact"]["kind"], "decimal_equivalent")
        self.assertEqual(len(result["tool_result_ids"]), 1)
        self.assertEqual(len(self.service.tools.audit), count + 1)
        self.model.replies = ['```json\n{"explanation":"先观察十分位，再自己比较。","self_check":"你先观察哪一位？"}\n```']
        response = self.client.post("/agents/clever/run", json={"text": "先给我提示", "action": "HINT"})
        result = response.json()["result"]
        self.assertIsNone(result["error"])
        self.assertEqual(result["artifact"]["mode"], "hint")
        self.assertIsNone(result["artifact"]["final_answer"])
        self.assertEqual(len(self.service.tools.audit), count + 1)

    def test_json_format_retry_is_bounded_and_does_not_repeat_tool(self):
        sid, path = self.start("为什么 0.4 等于 0.40？")
        self.model.replies = ['{"explanation":', '```json\n{"explanation":"末尾添零没有改变数量。"}\n```']
        tools, calls = len(self.service.tools.audit), len(self.model.calls)
        self.assertEqual(self.step(path)["control_decision"]["status"], "COMPLETED")
        self.assertEqual(len(self.service.tools.audit) - tools, 1)
        self.assertEqual(len(self.model.calls) - calls, 2)
        rows = [json.loads(line) for line in self.service.runtime.logger.path.read_text("utf-8").splitlines()]
        logged = [row for row in rows if row["source"] == "runtime.dsh"][-1]
        self.assertEqual(logged["payload"]["usage"], {"model_requests": 2, "input_tokens": 10, "output_tokens": 6})
        sid, path = self.start("比较0.35和0.4的大小")
        self.model.replies = ['not json', 'still not json']
        tools, calls = len(self.service.tools.audit), len(self.model.calls)
        result = self.step(path)
        self.assertNotEqual(result["control_decision"]["status"], "COMPLETED")
        self.assertEqual((len(self.service.tools.audit) - tools, len(self.model.calls) - calls), (1, 2))

    def test_tool_error_and_capture_mismatch_do_not_create_business(self):
        sid, path = self.start("长方形长6，周长21，求面积。")
        count = len(self.model.calls)
        self.step(path)
        self.assertEqual(len(self.model.calls), count)
        sid, path = self.start("为什么 0.4 等于 0.40？")
        with patch.object(self.service.tools, "capture", return_value=None):
            result = self.step(path)
        self.assertNotEqual(result["control_decision"]["status"], "COMPLETED")
        self.assertEqual(len(self.model.calls), count)

    def test_independent_hint_retries_json_once_and_counts_both_attempts(self):
        tools, calls = len(self.service.tools.audit), len(self.model.calls)
        self.model.replies = ['bad json', '{"explanation":"先观察位值。","self_check":"你会先比较哪一位？"}']
        response = self.client.post("/agents/clever/run", json={"text": "给我一点提示", "action": "HINT"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["result"]["error"])
        self.assertEqual((len(self.service.tools.audit) - tools, len(self.model.calls) - calls), (0, 2))
        rows = [json.loads(line) for line in self.service.text_runtime.logger.path.read_text("utf-8").splitlines()]
        logged = [row for row in rows if row["source"] == "dsh"][-1]
        usage = logged["payload"]["usage"]
        self.assertEqual((usage["model_requests"], usage["input_tokens"], usage["output_tokens"]), (2, 10, 6))
        self.model.replies = ['bad json', 'bad again']
        calls = len(self.model.calls)
        response = self.client.post("/agents/clever/run", json={"text": "给我一点提示", "action": "HINT"})
        self.assertIsNotNone(response.json()["result"]["error"])
        self.assertEqual(len(self.model.calls) - calls, 2)

    def test_publication_save_conflict_can_retry_without_reexecuting(self):
        sid, path = self.start("为什么 0.4 等于 0.40？")
        store = self.service.store
        save = store.save_pair
        failures = [True]
        def broken(session_id, snapshot, context, **kwargs):
            if session_id == sid and any(m.get("source") == "delivery" for m in snapshot.messages) and failures:
                failures.pop()
                raise SessionConflict("injected save failure")
            return save(session_id, snapshot, context, **kwargs)
        with patch.object(store, "save_pair", side_effect=broken):
            self.assertEqual(self.client.post(path + "/step").status_code, 409)
        before = len(self.model.calls), len(self.service.tools.audit)
        self.assertEqual(self.step(path)["control_decision"]["status"], "COMPLETED")
        self.assertEqual((len(self.model.calls), len(self.service.tools.audit)), before)

    def test_forged_receipt_scope_arguments_and_legacy_numbers_are_rejected(self):
        sid, path = self.start("长 5、宽 3，求周长和面积。")
        self.step(path)
        view = self.service.read_evidence(sid)
        trusted = next(iter(view.context.receipts.values()))
        request = view.context.requests[trusted.capture.request_id]
        # Reuse initial state from the registered request, not its advanced state.
        facts = prepare(request, trusted)
        for changed in (trusted.receipt.model_copy(update={"arguments": {"length": 8, "width": 3}}),
                        trusted.receipt.model_copy(update={"request_id": "wrong"})):
            with self.assertRaises(ValueError):
                prepare(request, TrustedReceipt(trusted.capture, changed, trusted.evidence_id))
        for capture in (replace(trusted.capture, scope=("other-run", request.task_id)),
                        replace(trusted.capture, version=request.version + 1),
                        replace(trusted.capture, mode="mock")):
            with self.assertRaises(ValueError):
                prepare(request, TrustedReceipt(capture, trusted.receipt, trusted.evidence_id))
        card, _ = facts.finish('{"explanation":"先看条件。"}')
        data = card.model_dump(mode="json")
        data["business"]["area"] = 999
        with self.assertRaises(CleverOutputError):
            facts.finish(json.dumps(data))

    def test_delivery_evidence_save_conflict_keeps_message_and_retries_once(self):
        sid, path = self.start("长 5、宽 3，求周长和面积。")
        self.step(path)
        save = self.service.store.save_pair
        def broken(session_id, snapshot, context, **kwargs):
            if session_id == sid and "delivered" in snapshot.state.completed_subgoals:
                raise SessionConflict("injected evidence save failure")
            return save(session_id, snapshot, context, **kwargs)
        with patch.object(self.service.store, "save_pair", side_effect=broken):
            self.assertEqual(self.client.post(path + "/step").status_code, 409)
        view = self.service.read_evidence(sid)
        delivery, = [m for m in view.snapshot.messages if m.get("source") == "delivery"]
        self.assertNotIn(delivery["message_id"], view.context.processed)
        self.assertNotIn("delivered", view.snapshot.state.completed_subgoals)
        before = len(self.model.calls), len(self.service.tools.audit)
        final = self.step(path)
        self.assertEqual(final["control_decision"]["status"], "COMPLETED")
        self.assertEqual((len(self.model.calls), len(self.service.tools.audit)), before)
        self.assertEqual([m for m in final["messages"] if m.get("source") == "delivery"], [delivery])

    def test_edit_after_delivery_invalidates_old_answer_and_publishes_new_version(self):
        sid, path = self.start("长方形长6，周长20，求面积。")
        self.step(path)
        old = self.step(path)
        self.assertEqual(old["control_decision"]["status"], "COMPLETED")
        response = self.client.post(path + "/messages", json={"text": "周长改为24，长仍为6。", "version": 1, "change_constraints": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("delivered", response.json()["state"]["completed_subgoals"])
        self.step(path)
        final = self.step(path)
        self.assertEqual(final["control_decision"]["status"], "COMPLETED")
        deliveries = [m for m in final["messages"] if m.get("source") == "delivery"]
        self.assertEqual([m["version"] for m in deliveries], [1, 2])
        self.assertIn("面积 36", deliveries[-1]["text"])
        versions = self.client.get(path + "/evidence", params={"include_history": True}).json()["versions"]
        old_delivery, = [r for r in versions[0]["records"] if r["source"]["type"] == "delivery"]
        self.assertEqual(old_delivery["current_status"], "INVALIDATED")

    def test_strict_json_rejects_duplicate_fields_nonfinite_and_extra_text(self):
        for raw in ('{"explanation":"a","explanation":"b"}', '{"explanation":NaN}',
                    '说明：{"explanation":"a"}', '{} {}', '[]', '```json\n{}\n``` trailing'):
            with self.subTest(raw=raw), self.assertRaises(CleverOutputError):
                decode(raw)
