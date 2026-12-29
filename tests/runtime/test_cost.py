from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from experiments.metrics.cost import CostDataError, main, read_jsonl, summarize_cost
from backend.runtime.executor import MockExecutor
from backend.runtime.logger import JsonlLogger
from tests.runtime.helpers import request


def audit(event_id="e1", request_id="q1", result_id="a1", source="dsh", **usage):
    event = {"event_id": event_id, "run_id": "r1", "task_id": "t1", "version": 1,
             "type": "AGENT_RESULT", "source": source, "related_ids": [request_id],
             "payload": {"result": {"result_id": result_id, "request_id": request_id,
                                    "version": 1, "error": None},
                         "usage": {"model_requests": 1, "input_tokens": 10,
                                   "output_tokens": 4, "latency_seconds": .5, **usage}}}
    return event


class CostTests(TestCase):
    def test_actual_integrated_logger_over_real_mcp_and_scripted_model(self):
        # Actual log producer, real A/B/MCP, explicit model double (not a live model claim).
        from tests.integration.test_runtime_bridge import harness, incoming
        from tests.integration.test_mischief_runtime import MischiefModel
        with harness(MischiefModel()) as (engine, store, sessions, runtime, model, tools):
            engine.submit_event("run1", incoming("周长为16的长方形面积一定相同吗？请举例并复核。"))
            engine.step("run1")
            total = summarize_cost(read_jsonl(runtime.logger.path), run_id="run1")
            self.assertEqual((total["role_calls"], total["model_requests"], total["total_tokens"]), (1, 2, 16))
            self.assertIsNone(total["retry_attempts"])
            self.assertIsNone(total["latency_seconds"])
            self.assertEqual(len(tools.audit), 3)

    def test_current_integrated_and_direct_shapes_and_engine_not_double_counted(self):
        direct = audit()
        integrated = audit("e2", "q2", "a2", model_requests=2, input_tokens=20, output_tokens=8)
        integrated["source"] = "runtime.dsh"
        integrated["type"] = "AGENT_REPORT"
        integrated["payload"] = {"result_id": "a2", "disposition": "report_only", "error": None,
                                  "usage": integrated["payload"]["usage"]}
        integrated["payload"]["usage"].pop("latency_seconds")
        engine_event = audit("engine1", "q2", "a2", source="mischief", input_tokens=999)
        total = summarize_cost([direct, integrated, engine_event], run_id="r1")
        self.assertEqual((total["role_calls"], total["model_requests"], total["total_tokens"]), (2, 3, 42))
        self.assertEqual(total["role_failures"], 0)
        self.assertIsNone(total["latency_seconds"])
        self.assertEqual(total["known_subtotals"]["latency_seconds"], .5)

    def test_replays_are_deduplicated_even_if_event_id_and_timestamp_change(self):
        original = audit()
        replay = deepcopy(original)
        replay.update(event_id="replayed", logged_at="different")
        total = summarize_cost([original, original, replay], run_id="r1")
        self.assertEqual(total["model_requests"], 1)
        self.assertEqual(total["duplicate_audits"], 2)

    def test_reexecution_with_same_request_and_new_result_still_costs(self):
        total = summarize_cost([audit(), audit("e2", "q1", "a2")], run_id="r1")
        self.assertEqual((total["role_calls"], total["model_requests"]), (2, 2))

    def test_conflicting_replays_and_reused_event_ids_are_rejected(self):
        for other in (audit(input_tokens=11), audit("e1", "q2", "a2"), audit("e2", input_tokens=11)):
            with self.subTest(other=other), self.assertRaises(CostDataError):
                summarize_cost([audit(), other], run_id="r1")

    def test_missing_samples_propagate_null_and_subtotals_are_not_exact_costs(self):
        total = summarize_cost([audit(input_tokens=None),
                               audit("e2", "q2", "a2", output_tokens=None, model_requests=None)], run_id="r1")
        for field in ("input_tokens", "output_tokens", "total_tokens", "model_requests"):
            self.assertIsNone(total[field])
        self.assertEqual(total["known_subtotals"]["input_tokens"], 10)
        self.assertEqual(total["known_subtotals"]["total_tokens"], 0)
        self.assertEqual(total["unknown_executions"]["total_tokens"], 2)

    def test_failed_execution_can_have_successful_billed_model_usage(self):
        failed = audit()
        failed["type"] = "AGENT_ERROR"
        failed["payload"]["result"]["error"] = "invalid card"
        failed["payload"]["runtime_events"] = [
            {"type": "assistant/attempt"}, {"type": "assistant/message"}]
        failed["payload"]["usage"]["model_requests"] = 2
        total = summarize_cost([failed], run_id="r1")
        self.assertEqual((total["role_failures"], total["model_requests"], total["retry_attempts"]), (1, 2, 1))
        self.assertEqual(total["total_tokens"], 14)
        self.assertIsNone(total["monetary_cost"])

    def test_timeout_cost_remains_unknown(self):
        row = audit(model_requests=None, input_tokens=None, output_tokens=None)
        row["type"] = "AGENT_ERROR"
        total = summarize_cost([row], run_id="r1")
        self.assertEqual(total["role_failures"], 1)
        self.assertIsNone(total["model_requests"])
        self.assertIsNone(total["retry_attempts"])

    def test_run_task_version_filters_and_old_version_costs(self):
        old, newer, other = audit(), audit("e2", "q2", "a2"), audit("e3", "q3", "a3")
        newer["version"] = newer["payload"]["result"]["version"] = 2
        other["run_id"] = "r2"
        self.assertEqual(summarize_cost([old, newer, other], run_id="r1")["role_calls"], 2)
        self.assertEqual(summarize_cost([old, newer], run_id="r1", version=2)["role_calls"], 1)
        self.assertEqual(summarize_cost([old], run_id="r1", task_id="different")["role_calls"], 0)
        empty = summarize_cost([], run_id="r1")
        self.assertEqual(empty["role_calls"], 0)
        self.assertIsNone(empty["total_tokens"])

    def test_actual_mock_logger_format_is_excluded_by_default(self):
        with TemporaryDirectory() as temp:
            logger = JsonlLogger(Path(temp) / "events.jsonl")
            MockExecutor(logger).execute_agent(request())
            total = summarize_cost(read_jsonl(logger.path), run_id="run1")
            self.assertEqual(total["role_calls"], 0)
            self.assertEqual(total["excluded_mock_audits"], 1)
            total = summarize_cost(read_jsonl(logger.path), run_id="run1", include_mock=True)
            self.assertEqual(total["model_requests"], 0)
            self.assertIsNone(total["input_tokens"])

    def test_numbers_must_be_nonnegative_finite_and_not_boolean(self):
        for field, value in (("input_tokens", -1), ("model_requests", True), ("output_tokens", 1.5),
                             ("input_tokens", "10"), ("latency_seconds", float("nan")),
                             ("latency_seconds", float("inf")), ("latency_seconds", -1)):
            with self.subTest(field=field, value=value), self.assertRaises(CostDataError):
                summarize_cost([audit(**{field: value})], run_id="r1")
        with self.assertRaises(CostDataError):
            summarize_cost([audit(model_requests=0)], run_id="r1")

    def test_invalid_scope_identifiers_and_attempt_counts(self):
        for change in ({"version": 0}, {"event_id": ""}, {"related_ids": ["wrong"]},
                       {"type": []}, {"source": []}):
            row = audit() | change
            with self.assertRaises(CostDataError):
                summarize_cost([row], run_id="r1")
        row = audit()
        row["payload"]["runtime_events"] = [{"type": "assistant/message"}] * 2
        with self.assertRaises(CostDataError):
            summarize_cost([row], run_id="r1")

    def test_accepts_shared_event_models_without_mutation(self):
        from backend.shared.runtime import DialogueEvent
        event = DialogueEvent.model_validate(audit())
        original = event.model_dump(mode="json")
        self.assertEqual(summarize_cost([event], run_id="r1")["total_tokens"], 14)
        self.assertEqual(event.model_dump(mode="json"), original)

    def test_jsonl_and_cli_do_not_output_free_text_or_keys(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            row = audit()
            row["payload"]["raw_response"] = "private-provider-text"
            row["payload"]["api_key"] = "private-key"
            path.write_text(json.dumps(row) + "\n\n", encoding="utf-8-sig")
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main([str(path), "--run-id", "r1"]), 0)
            self.assertEqual(json.loads(out.getvalue())["total_tokens"], 14)
            self.assertNotIn("private", out.getvalue())
            path.write_text('{"private-key": unfinished', encoding="utf-8")
            error = StringIO()
            with redirect_stderr(error):
                self.assertEqual(main([str(path), "--run-id", "r1"]), 2)
            self.assertNotIn("private", error.getvalue())
            for bad in ('[]', '{"x":NaN}'):
                path.write_text(bad, encoding="utf-8")
                with self.assertRaises(CostDataError):
                    list(read_jsonl(path))
