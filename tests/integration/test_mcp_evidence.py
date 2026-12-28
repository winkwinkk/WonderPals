"""Actual local stdio calls, B trust boundary, error recovery and batch evidence."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from backend.knowledge.state import EvidenceStateUpdater
from backend.orchestration.engine import Engine
from backend.runtime.math_mcp import MathMcpClient
from backend.shared.runtime import AgentRequest, AgentResult, DialogueEvent
from experiments.eiem_batch import FixtureEngine, FixtureSessions, TOOLS
from experiments.eiem_mcp_batch import run_batches
from experiments.runner import Config


class RealMcpIntegration(TestCase):
    def test_repeated_real_tool_errors_pause_without_false_evidence(self):
        store = FixtureSessions("invalid-rectangle", Config("no-model", TOOLS))
        with MathMcpClient() as client:
            class Runtime:
                def __init__(self):
                    self.queued, self.calls, self.events = [], 0, []

                def log_event(self, event):
                    self.events.append(event)

                def execute_agent(self, req):
                    self.calls += 1
                    store.context.requests[req.request_id] = req
                    failed = client.call(req, "rectangle_from_perimeter", {"length": 6, "perimeter": 21})
                    self.queued.append(failed)
                    return AgentResult(agent_id=req.agent_id, version=req.version, request_id=req.request_id,
                        result_id="failed-" + req.request_id, artifact_type="calculation", artifact={},
                        proposed_claims=[], references=[], tool_result_ids=[], collaboration_request=None,
                        error=failed.payload["receipt"]["error"])

            runtime = Runtime()
            updater = EvidenceStateUpdater(store.load_context, store.pending.append, client.capture)
            engine = FixtureEngine(updater, runtime, store)
            engine.submit_event("invalid-rectangle", DialogueEvent(event_id="start", run_id="invalid-rectangle",
                task_id="batch-task", version=1, type="USER_INPUT", source="student", related_ids=[],
                payload={"text": "长方形长6，周长21，求面积。"}))
            for step in range(1, 4):
                snapshot = engine.step("invalid-rectangle")
                self.assertEqual(snapshot.state.progress.steps, step)
                self.assertEqual(snapshot.state.progress.stagnant_steps, step)
                self.assertEqual(snapshot.control_decision.status, "PAUSED" if step == 3 else "CONTINUE")
                self.assertEqual(snapshot.state.completed_subgoals, [])
            self.assertEqual(engine.step("invalid-rectangle"), snapshot)
            self.assertEqual(runtime.calls, 3)
            self.assertEqual(len(client.audit), 3)
            self.assertFalse(store.context.receipts)
            self.assertEqual(sum(e.type == "TOOL_RESULT" for e in runtime.events), 3)
            self.assertEqual(sum(e.type == "AGENT_ERROR" for e in runtime.events), 3)

    def test_error_receipts_do_not_prove_math_and_connection_recovers(self):
        store = FixtureSessions("error-run", Config("no-model", TOOLS))
        store.context.allow_fixture_inputs = False
        with MathMcpClient() as client:
            self.assertEqual(client.tools, set(TOOLS))
            updater = EvidenceStateUpdater(store.load_context, store.pending.append, client.capture)
            class Runtime:
                def log_event(self, event):
                    pass
            engine = Engine(updater, Runtime(), store)
            start = DialogueEvent(event_id="start", run_id="error-run", task_id="batch-task", version=1,
                type="USER_INPUT", source="student", related_ids=[],
                payload={"text": "长方形长6，周长20，求面积。"})
            engine.submit_event("error-run", start)
            req = AgentRequest(request_id="request", run_id="error-run", task_id="batch-task", version=1,
                session_id=store.session_id("error-run"), agent_id="clever", action="EXPLAIN",
                target_id=store.context.aliases["question"], context={})
            store.context.requests[req.request_id] = req
            for perimeter in (21, 12, 10):
                bad = client.call(req, "rectangle_from_perimeter", {"length": 6, "perimeter": perimeter})
                self.assertTrue(bad.payload["is_error"])
                self.assertTrue(bad.payload["receipt"]["error"])
                failed = engine.submit_event("error-run", bad)
                self.assertNotEqual(failed.control_decision.status, "COMPLETED")
                self.assertFalse(store.context.receipts)
                self.assertEqual(failed.state.completed_subgoals, [])
                self.assertFalse(any(n.source_type == "tool" for n in failed.state.evidence))
            good = client.call(req, "rectangle_from_perimeter", {"length": 6, "perimeter": 20})
            self.assertFalse(good.payload["is_error"])
            self.assertEqual(good.payload["receipt"]["result"]["area"], 24)
            forged = good.model_copy(deep=True)
            forged.event_id = "unrecorded"
            self.assertIsNone(client.capture(forged))
            forged = good.model_copy(deep=True)
            forged.payload["receipt"]["result"]["area"] = 99
            self.assertIsNone(client.capture(forged))
            engine.submit_event("error-run", forged)
            self.assertFalse(store.context.receipts)
            accepted = engine.submit_event("error-run", good)
            self.assertEqual(len(store.context.receipts), 1)
            entry = next(iter(store.context.receipts.values()))
            self.assertEqual(entry.capture.mode, "mcp_stdio")
            self.assertEqual(entry.capture.call_id, client.audit[-1]["call_id"])
            self.assertEqual(accepted.state.completed_subgoals, [])
            revision = store.context.revision
            engine.submit_event("error-run", good)
            self.assertEqual(store.context.revision, revision)
        with self.assertRaises(RuntimeError):
            client.call(req, "compare_decimal", {"left": "0.35", "right": "0.4"})

    def test_real_stdio_batches_save_raw_responses_and_complete_all_cases(self):
        with TemporaryDirectory() as folder:
            reports = run_batches(folder)
            self.assertEqual(len(reports), 12)
            self.assertTrue(all(r["verdict"] == "PASS" for r in reports), [r["reason"] for r in reports])
            self.assertTrue(all(r["simulated"] for r in reports))
            calls = []
            for path in Path(folder).rglob("mcp-audit.json"):
                audit = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(audit["transport"], "mcp_stdio")
                calls.extend(audit["calls"])
            self.assertEqual(len(calls), 36)
            self.assertEqual(len({c["call_id"] for c in calls}), 36)
            for call in calls:
                self.assertFalse(call["raw_response"]["isError"])
                self.assertEqual(call["event"]["payload"]["receipt"]["result"], call["raw_response"]["structuredContent"])
            for report in reports:
                self.assertTrue(report["assessment"]["checks"]["real_stdio_capture"])
                tools = [n for n in report["final"]["state"]["evidence"] if n["source_type"] == "tool"]
                self.assertTrue(tools)
                self.assertTrue(all(n["content"]["capture"] == "mcp_stdio" for n in tools))
