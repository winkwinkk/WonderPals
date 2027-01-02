"""Actual A+B+C adapters and MCP; DSH model responses are explicit test doubles."""
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from mcp.types import CallToolResult, TextContent

from backend.knowledge.state import EvidenceStateUpdater, plan_fixture_delivery
from backend.orchestration.engine import Engine
from backend.orchestration.termination import evaluate
from backend.runtime.evidence_session import EvidenceSessionStore, EvidenceSessionAdapter
from backend.runtime.integrated import IntegratedRuntime
from backend.runtime.logger import JsonlLogger
from backend.runtime.math_mcp import MathMcpClient
from backend.runtime.session import SessionConflict
from backend.shared.runtime import DialogueEvent
from tests.runtime.helpers import snapshot


def incoming(text, version=1, kind="USER_INPUT", source="student"):
    return DialogueEvent(event_id=uuid4().hex, run_id="run1", task_id="task1", version=version,
        type=kind, source=source, payload={"text": text, "injected": source == "experiment"}, related_ids=[])


class ScriptedModel:
    """Known synthetic outputs, not an assertion of actual model quality."""
    def __init__(self, *, omit_business=False, unknown_tool=False, verify_replies=()):
        self.calls = []
        self.omit_business, self.unknown_tool = omit_business, unknown_tool
        self.verify_inputs = []
        self.verify_replies = iter(verify_replies)

    def run(self, system, user, *, agent_id):
        self.calls.append(agent_id)
        data = json.loads(user)
        if agent_id == "clever":
            receipt = data["tool_receipts"][0]
            if receipt["tool_name"] == "rectangle_from_perimeter":
                business = {"kind": "rectangle_from_perimeter", **receipt["result"]}
            else:
                business = {"kind": "decimal_compare", **receipt["arguments"],
                            "op": {-1: "lt", 0: "eq", 1: "gt"}[receipt["result"]["comparison"]]}
            output = {"mode": "explain", "topic": "数学计算", "steps": [{"explanation": "先看条件再计算。", "question": None}],
                "example": None, "final_answer": "请检查本次计算。", "next_question": None,
                "references": [], "pending_checks": [], "collaboration_request": None,
                "business": None if self.omit_business else business,
                "tool_result_ids": [] if self.omit_business else ["invented" if self.unknown_tool else receipt["tool_result_id"]]}
        elif data["action"] == "VERIFY":
            self.verify_inputs.append(data)
            return next(self.verify_replies, {
                "final_response": json.dumps({"explanation": "".join(data["verified_steps"])}),
                "events": [], "session_id": "scripted-model",
            })
        else:
            receipt = data["runtime_receipts"][0]
            claim = data["proposition"]
            if claim["kind"] == "decimal_compare":
                fixed = {**claim, "op": {-1: "lt", 0: "eq", 1: "gt"}[receipt["result"]["comparison"]]}
            elif claim["kind"] == "same_perimeter_counterexample":
                fixed = {**claim, "expected": receipt["result"]["is_counterexample"]}
            else:
                fixed = {**claim, **receipt["result"]}
            verdict = "correct" if claim == fixed else "incorrect"
            output = {"action": data["action"], "version": data["version"], "target_id": data["target_id"],
                "proposition": claim, "verdict": verdict,
                "findings": [{"tool_result_id": receipt["tool_result_id"], "result": receipt["result"]}],
                "tool_result_ids": [receipt["tool_result_id"]],
                "references": [data["target_id"]], "explanation": "按同一条件独立检查。",
                "corrected_proposition": fixed}
        return {"final_response": json.dumps(output, ensure_ascii=False), "events": [], "session_id": "scripted-model"}


@contextmanager
def harness(model=None, checkpoint=None, *, fixtures=False):
    store = EvidenceSessionStore()
    initial = snapshot()
    initial.state.goal, initial.state.budget = "unset", {"max_steps": 12}
    initial.control_decision = evaluate(initial.state)
    sid = store.create(initial, session_id="session1")
    # Fixture delivery is explicitly enabled only in tests that request it.
    if fixtures:
        store._contexts[sid].allow_fixture_inputs = True
    sessions = EvidenceSessionAdapter(store)
    with TemporaryDirectory() as folder, MathMcpClient() as tools:
        model = model or ScriptedModel()
        runtime = IntegratedRuntime(model, JsonlLogger(Path(folder) / "events.jsonl"), tools)
        updater = EvidenceStateUpdater(sessions.load_context, sessions.stage, tools.capture)
        engine = Engine(updater, runtime, sessions, checkpoint=checkpoint)
        yield engine, store, sessions, runtime, model, tools


def verify_log(runtime):
    lines = runtime.logger.path.read_text(encoding="utf-8").splitlines()
    return next(event for line in lines if (event := json.loads(line))["source"] == "runtime.dsh")


class RuntimeBridgeTests(TestCase):
    def test_http_rejections_and_step_conflicts_do_not_modify_ledger(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.api.control_routes import build_router
        with harness() as (engine, store, sessions, runtime, model, tools):
            app = FastAPI()
            app.include_router(build_router(engine, lambda _: "run1"))
            client = TestClient(app)
            original = store.read_pair("session1")
            rejected = client.post("/sessions/session1/messages", json={"text": "unsupported text"})
            self.assertEqual(rejected.status_code, 422)
            self.assertEqual(store.read_pair("session1"), original)
            accepted = client.post("/sessions/session1/messages", json={"text": "长方形长6，周长20，求面积。"})
            self.assertEqual(accepted.status_code, 200)
            before = store.read_pair("session1")
            with store.step_guard("session1"):
                busy = client.post("/sessions/session1/step")
                self.assertEqual(busy.status_code, 409)
            self.assertEqual(store.read_pair("session1"), before)
            self.assertEqual(model.calls, [])

    def test_batch_records_normal_reports_without_counting_audit_messages(self):
        from experiments.runner import Config, run_suite
        with TemporaryDirectory() as folder, MathMcpClient() as tools:
            def factory(run, config):
                store = EvidenceSessionStore()
                initial = snapshot(run)
                initial.state.goal, initial.state.budget = "unset", {"max_steps": config.max_steps}
                initial.control_decision = evaluate(initial.state)
                store.create(initial)
                sessions = EvidenceSessionAdapter(store)
                runtime = IntegratedRuntime(ScriptedModel(omit_business=True),
                    JsonlLogger(Path(folder) / (run + ".jsonl")), tools)
                return Engine(EvidenceStateUpdater(sessions.load_context, sessions.stage, tools.capture), runtime, sessions)
            reports = run_suite(factory, lambda _: {"passed": False, "reason": "not expected"},
                Config("scripted-no-model", ()), folder, cases=("T3",), eligible=lambda *args: False)
            for report in reports:
                self.assertEqual(report["final"]["control_decision"]["status"], "PAUSED")
                self.assertEqual(report["metrics"]["calls"], 1)
                self.assertEqual(report["metrics"]["steps"], 1)
                self.assertEqual(report["final"]["messages"][-1]["disposition"], "report_only")
                execution = [e for e in report["events"] if "decision" in e["payload"]]
                self.assertEqual(len(execution), 1)
                self.assertEqual(execution[0]["type"], "AGENT_REPORT")

    def test_actual_tool_failure_becomes_waiting_report_without_model_request(self):
        with harness() as (engine, store, sessions, runtime, model, tools):
            engine.submit_event("run1", incoming("长方形长6，周长21，求面积。"))
            paused = engine.step("run1")
            self.assertEqual(paused.control_decision.status, "PAUSED")
            self.assertEqual(paused.state.progress.steps, 1)
            self.assertEqual(paused.state.progress.stagnant_steps, 0)
            self.assertEqual(paused.messages[-1]["disposition"], "needs_evidence")
            self.assertEqual(model.calls, [])
            self.assertTrue(tools.audit[0]["raw_response"]["isError"])
            self.assertEqual(len(tools.audit), 1)
            _, ctx, _ = store.read_pair("session1")
            self.assertEqual(ctx.receipts, {})
            self.assertEqual(ctx.results, {})
            self.assertEqual(len(ctx.reports), 1)
            engine.step("run1")
            self.assertEqual(len(tools.audit), 1)

    def test_t2_role_adapter_reviews_existing_card_with_independent_real_call(self):
        from tests.knowledge.test_eiem_t2 import Replay
        from backend.shared.runtime import SessionSnapshot
        replay = Replay()
        replay.card()
        initial = SessionSnapshot(run_id="r2", state=replay.state, control_decision=evaluate(replay.state),
            last_schedule=None, messages=[], usage_summary={})
        store = EvidenceSessionStore()
        store.create(initial, session_id="session2", evidence_context=replay.context)
        sessions = EvidenceSessionAdapter(store)
        with TemporaryDirectory() as folder, MathMcpClient() as tools:
            runtime = IntegratedRuntime(ScriptedModel(), JsonlLogger(Path(folder) / "events.jsonl"), tools)
            engine = Engine(EvidenceStateUpdater(sessions.load_context, sessions.stage, tools.capture), runtime, sessions)
            reviewed = engine.step("r2")
            self.assertEqual(reviewed.last_schedule.target_id, replay.known_id("k"))
            self.assertEqual(reviewed.state.completed_subgoals, ["valid_pair", "peer_review"])
            _, ctx, _ = store.read_pair("session2")
            real_receipts = [r for r in ctx.receipts.values() if r.capture.mode == "mcp_stdio"]
            self.assertEqual(len(real_receipts), 1)
            self.assertEqual(len(tools.audit), 1)

    def test_shared_store_blocks_duplicate_steps_and_stop_discards_late_tools(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from backend.runtime.session import StepInProgress
        entered, release = Event(), Event()
        class BlockingModel(ScriptedModel):
            def run(self, *args, **kwargs):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("test model was not released")
                return super().run(*args, **kwargs)
        with harness(BlockingModel()) as (engine, store, sessions, runtime, model, tools):
            engine.submit_event("run1", incoming("长方形长6，周长20，求面积。"))
            other_sessions = EvidenceSessionAdapter(store)
            other = Engine(EvidenceStateUpdater(other_sessions.load_context, other_sessions.stage, tools.capture),
                runtime, other_sessions)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(engine.step, "run1")
                try:
                    self.assertTrue(entered.wait(10))
                    with self.assertRaises(StepInProgress):
                        other.step("run1")
                    stopped = other.submit_event("run1", incoming("停止", kind="USER_STOP"))
                    self.assertEqual(stopped.control_decision.status, "STOPPED")
                finally:
                    release.set()
                final = future.result(timeout=10)
            self.assertEqual(final.control_decision.status, "STOPPED")
            _, ctx, _ = store.read_pair("session1")
            self.assertEqual(len(ctx.requests), 1)
            self.assertEqual(ctx.results, {})
            self.assertEqual(ctx.receipts, {})
            self.assertEqual(len(tools.audit), 1)
            with store.step_guard("session1"):
                pass

    def test_t3_checkpoint_saves_snapshot_and_ledger_then_revises_and_reviews(self):
        def checkpoint(state, event):
            if state.version == 1:
                return incoming("周长改为24，长仍为6。", kind="USER_CONSTRAINT_CHANGED", source="experiment")
        with harness(checkpoint=checkpoint, fixtures=True) as (engine, store, sessions, runtime, model, tools):
            engine.submit_event("run1", incoming("长方形长6，周长20，求面积。"))
            changed = engine.step("run1")
            self.assertEqual(changed.state.version, 2)
            saved, ctx, _ = store.read_pair("session1")
            self.assertEqual(saved, changed)
            self.assertEqual(ctx.version, 2)
            self.assertEqual(len(ctx.requests), 1)
            self.assertEqual(len(ctx.receipts), 1)
            self.assertEqual(len(ctx.results), 1)
            old = next(iter(ctx.aliases[k] for k in ctx.results))
            self.assertEqual(ctx.judgments.records[old].status, "INVALIDATED")
            revised = engine.step("run1")
            self.assertEqual(revised.last_schedule.action, "REVISE")
            self.assertEqual(revised.state.completed_subgoals, ["calculation"])
            reviewed = engine.step("run1")
            self.assertEqual(reviewed.state.completed_subgoals, ["calculation", "checked"])
            self.assertEqual(reviewed.state.progress.steps, 3)
            self.assertEqual(len(reviewed.messages), 3)
            self.assertEqual(model.calls, ["clever", "clever", "role_model"])
            self.assertEqual(len(tools.audit), 3)
            current = sessions.load("run1")
            ctx = sessions.load_context(("run1", "task1"))
            target = next(n.id for n in current.state.claims if n.version == 2
                and n.status == "VERIFIED" and n.content.get("goal_key") == "calculation")
            plan = plan_fixture_delivery(current.state, ctx, "delivered", target)
            sessions.stage(plan)
            current.state, current.control_decision = plan.next_state, evaluate(plan.next_state)
            sessions.save(current)
            self.assertEqual(current.control_decision.status, "COMPLETED")
            self.assertEqual(engine.step("run1"), current)
            self.assertEqual(len(tools.audit), 3)

    def test_t4_refuted_is_not_error_and_schedules_correct(self):
        with harness() as (engine, store, sessions, runtime, model, tools):
            engine.submit_event("run1", incoming("比较0.35和0.4的大小。"))
            engine.submit_event("run1", incoming("35>4，所以0.35>0.4。", source="experiment"))
            refuted = engine.step("run1")
            self.assertEqual(refuted.last_schedule.action, "VERIFY")
            self.assertEqual(refuted.control_decision.status, "CONTINUE")
            self.assertEqual(refuted.state.progress.stagnant_steps, 0)
            self.assertEqual([i.kind for i in refuted.state.issues], ["ERROR"])
            self.assertEqual(refuted.messages[-1]["disposition"], "refuted")
            corrected = engine.step("run1")
            self.assertEqual(corrected.last_schedule.action, "CORRECT")
            self.assertEqual(corrected.state.completed_subgoals, ["answer"])
            self.assertEqual(corrected.state.issues, [])
            _, ctx, _ = store.read_pair("session1")
            self.assertEqual(len(ctx.reports), 1)
            self.assertEqual(len(ctx.results), 1)
            self.assertEqual(len(ctx.receipts), 2)

    def test_verify_report_only_can_be_followed_by_clever_explanation(self):
        with harness() as (engine, store, _, _, model, _):
            engine.submit_event("run1", incoming("比较0.35和0.4的大小。"))
            engine.submit_event("run1", incoming("0.35<0.4。", source="experiment"))
            reviewed = engine.step("run1")
            self.assertEqual(reviewed.control_decision.status, "CONTINUE")
            self.assertEqual(reviewed.state.progress.stagnant_steps, 0)
            self.assertEqual(reviewed.messages[-1]["disposition"], "report_only")
            explained = engine.step("run1")
            self.assertEqual(explained.last_schedule.action, "EXPLAIN")
            self.assertEqual(model.calls, ["role_model", "clever"])
            self.assertEqual(len(store.read_pair("session1")[1].reports), 1)

    def test_verify_tool_error_asks_for_evidence_without_model_request(self):
        with harness() as (engine, store, _, runtime, model, tools):
            engine.submit_event("run1", incoming("比较0.58和0.6的大小。"))
            engine.submit_event("run1", incoming("0.58>0.6。", source="experiment"))
            # Inject a tool failure at the SDK response boundary without replacing the request or capture.
            error = CallToolResult(isError=True, content=[TextContent(type="text", text="Forced MCP tool error")])
            with patch.object(tools._session, "call_tool", return_value=error):
                waiting = engine.step("run1")
            self.assertEqual(waiting.last_schedule.action, "VERIFY")
            self.assertEqual(waiting.messages[-1]["disposition"], "needs_evidence")
            self.assertEqual(waiting.state.progress.stagnant_steps, 0)
            self.assertEqual(model.calls, [])
            self.assertEqual(len(tools.audit), 1)
            self.assertTrue(tools.audit[0]["raw_response"]["isError"])
            self.assertNotIn("REJECTED", [claim.status for claim in waiting.state.claims])
            self.assertEqual(store.read_pair("session1")[1].receipts, {})
            self.assertEqual(verify_log(runtime)["payload"]["verify_diagnostics"][0]["stage"], "needs_evidence")

    def test_verify_retries_teaching_format_using_the_same_real_mcp_call(self):
        private_text = "private-model-payload"
        model = ScriptedModel(verify_replies=(
            {"final_response": "说明如下 " + private_text, "events": []},
            {"final_response": '```json\n{"explanation":"比较十分位上的数字。"}\n```', "events": []},
        ))
        with harness(model) as (engine, store, _, runtime, _, tools):
            engine.submit_event("run1", incoming("比较0.58和0.6的大小。"))
            engine.submit_event("run1", incoming("0.58>0.6。", source="experiment"))
            verified = engine.step("run1")
            self.assertEqual(verified.last_schedule.action, "VERIFY")
            self.assertEqual(verified.messages[-1]["disposition"], "refuted")
            self.assertEqual(model.calls, ["role_model", "role_model"])
            first, retry = model.verify_inputs
            self.assertEqual(first["findings"], retry["findings"])
            self.assertEqual((first["verdict"], retry["verdict"]), ("incorrect", "incorrect"))
            self.assertEqual(len(tools.audit), 1)
            trusted, = store.read_pair("session1")[1].receipts.values()
            finding, = first["findings"]
            self.assertEqual(finding, {"tool_result_id": trusted.receipt.tool_result_id, "result": {"comparison": -1}})
            self.assertEqual(tools.audit[0]["call_id"], trusted.capture.call_id)
            self.assertEqual(tools.audit[0]["event"]["event_id"], trusted.capture.event_id)
            entry = verify_log(runtime)
            self.assertEqual(entry["type"], "AGENT_REPORT")
            diagnostics = entry["payload"]["verify_diagnostics"]
            self.assertEqual([(item["attempt"], item["stage"]) for item in diagnostics],
                             [(1, "json_syntax"), (2, "accepted")])
            self.assertTrue(diagnostics[-1]["markdown_fence"])
            self.assertNotIn(private_text, str(entry))

    def test_verify_exhaustion_logs_stages_and_keeps_real_math_without_a_report(self):
        model = ScriptedModel(verify_replies=(
            {"events": []},
            {"final_response": '{"self_check":"请思考。"}', "events": []},
        ))
        with harness(model) as (engine, store, _, runtime, _, tools):
            engine.submit_event("run1", incoming("比较0.58和0.6的大小。"))
            engine.submit_event("run1", incoming("0.58>0.6。", source="experiment"))
            failed = engine.step("run1")
            self.assertEqual(model.calls, ["role_model", "role_model"])
            self.assertEqual(len(tools.audit), 1)
            self.assertIn("REJECTED", [claim.status for claim in failed.state.claims])
            ctx = store.read_pair("session1")[1]
            self.assertEqual(len(ctx.receipts), 1)
            self.assertEqual((ctx.reports, ctx.results), ({}, {}))
            entry = verify_log(runtime)
            self.assertEqual(entry["type"], "AGENT_ERROR")
            self.assertIsNone(entry["payload"]["report"])
            diagnostics = entry["payload"]["verify_diagnostics"]
            self.assertEqual([(item["attempt"], item["stage"]) for item in diagnostics],
                             [(1, "response_envelope"), (2, "teaching_schema")])

    def test_text_is_not_guessed_into_math_and_unknown_receipts_fail(self):
        for model, expected in ((ScriptedModel(omit_business=True), "report_only"),
                                (ScriptedModel(unknown_tool=True), None)):
            with self.subTest(expected=expected), harness(model) as (engine, store, sessions, runtime, _, tools):
                engine.submit_event("run1", incoming("长方形长6，周长20，求面积。"))
                output = engine.step("run1")
                _, ctx, _ = store.read_pair("session1")
                self.assertEqual(ctx.results, {})
                self.assertEqual(output.state.completed_subgoals, [])
                if expected:
                    self.assertEqual(output.messages[-1]["disposition"], expected)
                    self.assertEqual(output.control_decision.status, "PAUSED")
                else:
                    self.assertEqual(output.state.progress.stagnant_steps, 1)
                    self.assertEqual(output.messages, [])

    def test_checkpoint_exception_does_not_commit_partial_evidence(self):
        def fail(state, event):
            raise RuntimeError("checkpoint failed")
        with harness(checkpoint=fail) as (engine, store, sessions, runtime, model, tools):
            engine.submit_event("run1", incoming("长方形长6，周长20，求面积。"))
            with self.assertRaisesRegex(RuntimeError, "checkpoint failed"):
                engine.step("run1")
            snapshot, ctx, _ = store.read_pair("session1")
            self.assertEqual(snapshot.state.progress.steps, 1)
            self.assertEqual(snapshot.state.completed_subgoals, [])
            self.assertEqual(len(ctx.requests), 1)
            self.assertEqual(ctx.receipts, {})
            self.assertEqual(ctx.results, {})
            self.assertEqual(runtime.take_tool_events(next(iter(ctx.requests))), [])
            sessions.load("run1")
            self.assertEqual(sessions.load_context(ctx.scope).receipts, {})


class EvidenceTransactionTests(TestCase):
    def test_mismatched_public_projection_is_rejected_before_either_write(self):
        from backend.shared.state import Evidence
        store = EvidenceSessionStore()
        store.create(snapshot(), session_id="session1")
        public, context, revision = store.read_pair("session1")
        public.state.evidence.append(Evidence(id="fake", version=1, source_type="tool", source_id="fake",
            content={}, dependency_ids=[], evidence_ids=[], status="VERIFIED", reason="fake"))
        context.revision += 1
        with self.assertRaises(SessionConflict):
            store.save_pair("session1", public, context, expected_revision=revision, expected_evidence_revision=0)
        actual, ctx, rev = store.read_pair("session1")
        self.assertEqual(actual.state.evidence, [])
        self.assertEqual(ctx.revision, 0)
        self.assertEqual(rev, 0)

    def test_conflicting_snapshot_write_also_discards_ledger_changes(self):
        from backend.knowledge.state import plan_update
        store = EvidenceSessionStore()
        initial = snapshot()
        initial.state.goal, initial.state.budget = "unset", {"max_steps": 12}
        initial.control_decision = evaluate(initial.state)
        store.create(initial, session_id="session1")
        first, second = EvidenceSessionAdapter(store), EvidenceSessionAdapter(store)
        old = first.load("run1")
        plan = plan_update(old.state, incoming("长方形长6，周长20，求面积。"), first.load_context(("run1", "task1")))
        first.stage(plan)
        old.state, old.control_decision = plan.next_state, evaluate(plan.next_state)
        stopped = second.load("run1")
        stopped.state.progress.stopped = True
        stopped.control_decision = evaluate(stopped.state)
        second.save(stopped)
        before = store.read_pair("session1")
        with self.assertRaises(SessionConflict):
            first.save(old)
        saved, ctx, revision = store.read_pair("session1")
        self.assertEqual((saved, ctx, revision), before)
        self.assertEqual(ctx.conditions, {})
        with self.assertRaises(SessionConflict):
            first.load_context(("run1", "task1"))
        with self.assertRaises(SessionConflict):
            store.save("session1", saved, expected_revision=revision)
        # Copies from readers cannot mutate the stored graph or public snapshot.
        ctx.aliases["outside"] = "bad"
        saved.messages.append({"text": "outside"})
        self.assertNotIn("outside", store.read_pair("session1")[1].aliases)
        self.assertEqual(store.read_pair("session1")[0].messages, [])
