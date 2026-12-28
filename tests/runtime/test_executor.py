import json
import tempfile
import unittest
from pathlib import Path

from backend.runtime.executor import MockExecutor
from backend.runtime.logger import JsonlLogger
from tests.runtime.helpers import request


class ExecutorTests(unittest.TestCase):
    def test_roles_contract_identity_and_unknown_tokens(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            runtime = MockExecutor(JsonlLogger(path))
            ids = []
            for agent in ("clever", "mischief", "role_model"):
                req = request(agent)
                result = runtime.execute_agent(req)
                self.assertEqual((result.request_id, result.version, result.agent_id),
                                 (req.request_id, req.version, agent))
                self.assertTrue(result.artifact["mock"])
                self.assertEqual(result.tool_result_ids, [])
                ids.append(result.result_id)
            self.assertEqual(len(set(ids)), 3)
            rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
            self.assertEqual(len(rows), 3)
            for row in rows:
                self.assertEqual(row["source"], "mock")
                self.assertIsNone(row["payload"]["usage"]["input_tokens"])
                self.assertEqual(row["payload"]["usage"]["model_requests"], 0)

    def test_scripted_error_and_defensive_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            logger = JsonlLogger(Path(temp) / "events.jsonl")
            script = MockExecutor(logger).execute_agent(request())
            script.error = "模拟工具失败"
            script.artifact = None
            runtime = MockExecutor(logger, script)
            script.error = "outside mutation"
            result = runtime.execute_agent(request("role_model", "new-request"))
            self.assertEqual(result.error, "模拟工具失败")
            self.assertIsNone(result.artifact)
            self.assertEqual(result.request_id, "new-request")
            self.assertEqual(result.agent_id, "role_model")
            row = json.loads(logger.path.read_text("utf-8").splitlines()[-1])
            self.assertEqual(row["type"], "AGENT_ERROR")
            result.error = "changed"
            self.assertEqual(runtime.execute_agent(request()).error, "模拟工具失败")
