import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend.runtime.dsh_adapter import DshAdapter, DshError, DshSettings
from backend.runtime.dsh_worker import project_event
from backend.runtime.executor import DshExecutor
from backend.runtime.logger import JsonlLogger
from tests.agents.test_clever import card
from tests.runtime.helpers import request


class DshTests(unittest.TestCase):
    def test_config_validation_and_key_not_in_repr(self):
        settings = DshSettings(model="test", api_key="private-key")
        self.assertNotIn("private-key", repr(settings))
        for change in ({"model": ""}, {"api_key": ""}, {"timeout_seconds": 0},
                       {"timeout_seconds": float("nan")}, {"base_url": "https://key:secret@example.com"}):
            with self.assertRaises(DshError):
                DshSettings(**({"model": "test", "api_key": "private-key"} | change))

    def test_missing_configuration(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(DshError, "DSH_MODEL.*DEEPSEEK_API_KEY"):
                DshSettings.from_env(Path(temp) / "missing")

    def test_adapter_passes_prompt_and_isolates_sessions_without_key_in_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            adapter = DshAdapter(DshSettings(model="test", api_key="private-key", home=Path(temp)))
            child = Mock(returncode=0)
            captured = []
            def communicate(payload, **kwargs):
                data = json.loads(payload)
                captured.append(data)
                return json.dumps({"finish_reason": "completed", "session_id": data["session_id"],
                                   "events": [], "final_response": "{}"}), ""
            child.communicate.side_effect = communicate
            with patch("backend.runtime.dsh_adapter.subprocess.Popen", return_value=child) as spawn:
                adapter.run("系统", "问题", agent_id="clever")
                adapter.run("系统", "问题", agent_id="clever")
                self.assertEqual(spawn.call_args.kwargs["env"]["DEEPSEEK_API_KEY"], "private-key")
            self.assertNotEqual(captured[0]["session_id"], captured[1]["session_id"])
            self.assertNotIn("private-key", json.dumps(captured))
            self.assertEqual(captured[0]["config"]["profile"], "sdk-minimal")

    def test_protocol_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            adapter = DshAdapter(DshSettings(model="test", api_key="key", home=Path(temp)))
            for body in ("not json", '{"error":"JsonRpcError"}',
                         '{"session_id":"wrong","finish_reason":"completed"}'):
                child = Mock(returncode=0)
                child.communicate.return_value = (body, "secret diagnostics")
                with patch("backend.runtime.dsh_adapter.subprocess.Popen", return_value=child):
                    with self.assertRaises(DshError):
                        adapter.run("system", "user", agent_id="clever")

    def test_timeout_cleans_up_owned_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            adapter = DshAdapter(DshSettings(model="test", api_key="key", home=Path(temp)))
            child = Mock(pid=12345)
            child.communicate.side_effect = [subprocess.TimeoutExpired("worker", 1), ("", "")]
            with patch("backend.runtime.dsh_adapter.subprocess.Popen", return_value=child), \
                 patch("backend.runtime.dsh_adapter.subprocess.run"), \
                 patch("backend.runtime.dsh_adapter.os.killpg", create=True):
                with self.assertRaises(subprocess.TimeoutExpired):
                    adapter.run("system", "user", agent_id="clever")
            child.kill.assert_called_once()
            self.assertEqual(child.communicate.call_count, 2)

    def test_event_projection_does_not_copy_reasoning(self):
        event = {"type": "assistant/attempt", "seq": 3, "data": {"stream": [
            {"type": "reasoning", "text": "private"},
            {"type": "usage", "usage": {"inputTokens": 5, "outputTokens": 2}}]}}
        projected = project_event(event)
        self.assertEqual(projected["usage"]["inputTokens"], 5)
        self.assertNotIn("private", json.dumps(projected))
        self.assertIsNone(project_event({"type": "unknown", "data": {}}))

    def test_executor_validates_card_counts_attempts_and_handles_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            logger = JsonlLogger(Path(temp) / "events.jsonl")
            adapter = Mock()
            adapter.run.return_value = {
                "session_id": "dsh-session", "final_response": json.dumps(card()),
                "events": [{"type": kind, "usage": {"inputTokens": 5, "outputTokens": 2}}
                           for kind in ("assistant/attempt", "assistant/message")]}
            runtime = DshExecutor(adapter, logger)
            result = runtime.execute_agent(request())
            self.assertIsNone(result.error)
            self.assertEqual(result.artifact_type, "explanation_card")
            self.assertEqual(result.tool_result_ids, [])
            row = json.loads(logger.path.read_text("utf-8").splitlines()[-1])
            self.assertEqual(row["payload"]["usage"]["model_requests"], 2)
            self.assertEqual(row["payload"]["usage"]["input_tokens"], 10)
            adapter.run.return_value["final_response"] = "not json"
            self.assertIsNotNone(runtime.execute_agent(request()).error)
            adapter.run.side_effect = subprocess.TimeoutExpired("worker", 1)
            self.assertIn("超时", runtime.execute_agent(request()).error)
            adapter.run.side_effect = RuntimeError("private-key")
            self.assertNotIn("private-key", runtime.execute_agent(request()).error)
            row = json.loads(logger.path.read_text("utf-8").splitlines()[-1])
            self.assertIsNone(row["payload"]["usage"]["input_tokens"])
            self.assertIsNone(row["payload"]["usage"]["model_requests"])
