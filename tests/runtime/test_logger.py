import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.runtime.logger import JsonlLogger
from tests.runtime.helpers import event


class LoggerTests(unittest.TestCase):
    def test_append_unicode_trace_and_redaction(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "events.jsonl"
            logger = JsonlLogger(path)
            original = event({"text": "中文\n下一行", "api_key": "private-value",
                              "nested": [{"Authorization": "private-auth"}],
                              "error": "Bearer abc123 sk-example123"})
            logger.log_event(original)
            logger.log_event(event(event_id="event2"))
            text = path.read_text("utf-8")
            rows = [json.loads(line) for line in text.splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["payload"]["text"], "中文\n下一行")
            self.assertEqual(rows[0]["version"], 1)
            self.assertEqual(rows[0]["run_id"], "run1")
            self.assertIn("logged_at", rows[0])
            for secret in ("private-value", "private-auth", "abc123", "sk-example123"):
                self.assertNotIn(secret, text)
            self.assertEqual(original.payload["api_key"], "private-value")

    def test_concurrent_writes_are_complete_lines(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            logger = JsonlLogger(path)
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda i: logger.log_event(event(event_id=str(i))), range(80)))
            rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
            self.assertEqual({row["event_id"] for row in rows}, {str(i) for i in range(80)})

    def test_io_errors_are_not_silenced(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(OSError):
                JsonlLogger(temp).log_event(event())
