import sys
import unittest
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from backend.api.evidence_routes import build_router
from backend.knowledge.evidence import EvidenceContext, EvidenceGraph, Justification, maintain
from backend.knowledge.evidence_query import EvidenceQuery, EvidenceReadView, query_evidence
from backend.math_mcp.rectangle import rectangle_metrics
from backend.orchestration.termination import evaluate
from backend.shared.runtime import SessionSnapshot
from backend.shared.state import Claim, DialogueState, Evidence
from experiments.evidence_benchmark_replay import CASES, Replay, t3, t4
from experiments.role_model_validation import RecordingMcpSender
from tests.knowledge.test_eiem_t2 import Replay as T2Replay


def read_view(run, session_id):
    snapshot = SessionSnapshot(run_id=run.context.scope[0], state=run.state, control_decision=evaluate(run.state),
                               last_schedule=None, messages=[], usage_summary={})
    return EvidenceReadView(session_id, snapshot, run.context, run.context.revision)


def t2_view():
    run = T2Replay()
    run.card()
    run.play("trv")
    run.play("a2r")
    run.play("d2")
    return read_view(run, "session2")


def _api(views):
    app = FastAPI()
    app.include_router(build_router(views.__getitem__))
    return TestClient(app)


class EvidenceRouteTests(unittest.TestCase):
    def test_t2_peer_review_traces_same_card_and_independent_calls(self):
        view = t2_view()
        card = view.context.aliases["k"]
        review = next(item for item in view.snapshot.state.claims if item.content.get("goal_key") == "peer_review")
        with _api({"session2": view}) as client:
            response = client.get("/sessions/session2/evidence", params={"claim_id": review.id})
        self.assertEqual(response.status_code, 200, response.text)
        version, = response.json()["versions"]
        rows = {item["id"]: item for item in version["records"]}
        self.assertEqual(version["root_ids"], [review.id])
        self.assertEqual(rows[review.id]["dependency_ids"], [card])
        self.assertEqual(rows[review.id]["source"]["agent_id"], "role_model")
        self.assertEqual(rows[review.id]["source"]["event_id"], "a2r")
        self.assertEqual(rows[review.id]["proofs"][0]["independent_of"], card)
        self.assertEqual(rows[card]["source"]["agent_id"], "mischief")
        tools = {item["tool"]["tool_result_id"]: item["tool"] for item in rows.values() if item["tool"]}
        self.assertEqual(set(tools), {"rv", "ct", "m1", "m2"})
        self.assertEqual(tools["rv"]["result"]["second"]["area"], 12)
        self.assertEqual(tools["rv"]["mode"], "mock")
        self.assertNotEqual(tools["rv"]["call_id"], tools["ct"]["call_id"])
        self.assertFalse(version["cycle_detected"])
        self.assertEqual(version["missing_ids"], [])

    def test_t3_historical_status_differs_from_current_projection(self):
        run = Replay("T3", "incremental", "latency")
        t3(run)
        view = read_view(run, "benchmark")
        former = run.context.aliases["initial-artifact"]
        latest = run.context.aliases["revised-artifact"]
        with _api({"benchmark": view}) as client:
            base = "/sessions/benchmark/evidence"
            history = client.get(base, params={"claim_id": former, "include_history": True}).json()
            now = client.get(base, params={"claim_id": latest}).json()
            self.assertEqual(client.get(base, params={"claim_id": former}).status_code, 404)
            archived = client.get(base, params={"version": 1}).json()["versions"][0]
            old_length = next(item for item in archived["records"] if item["content"].get("key") == "length")
            self.assertFalse(old_length["affected_by_revision"])
            self.assertEqual(old_length["invalidation_reason"], "Superseded version projection")
        self.assertEqual(history["available_versions"], [1, 2])
        self.assertEqual(history["versions"][0]["superseded_by_event_id"], "revision")
        self.assertEqual(history["versions"][0]["root_ids"], [former])
        historical = next(item for item in history["versions"][0]["records"] if item["id"] == former)
        self.assertEqual((historical["status"], historical["current_status"]), ("VERIFIED", "INVALIDATED"))
        self.assertEqual(historical["invalidation_reason"], "Condition changed")
        self.assertEqual(historical["content"]["area"], 24)
        self.assertTrue(historical["proofs"][0]["selected"])
        self.assertEqual(historical["live_support_count"], 1)
        current = now["versions"][0]
        self.assertTrue(all(item["version"] == 2 for item in current["records"]))
        self.assertEqual(next(item for item in current["records"] if item["id"] == latest)["content"]["area"], 36)
        self.assertNotIn("stale-receipt", str(now))
        self.assertEqual(current["missing_ids"], [])
        self.assertFalse(current["cycle_detected"])
        # Width, area and their shared premises are visited only once along the diamond.
        ids = [item["id"] for item in current["records"]]
        self.assertEqual(len(ids), len(set(ids)))
        width = next(item for item in current["records"] if item["content"].get("kind") == "width")
        area = next(item for item in current["records"] if item["content"].get("kind") == "area")
        self.assertIn(width["id"], area["dependency_ids"])
        self.assertTrue(set(width["evidence_ids"]) & set(area["evidence_ids"]))

    def test_t4_refutation_traces_tool_without_exposing_raw_assertion(self):
        run = Replay("T4", "incremental", "latency")
        t4(run)
        view = read_view(run, "benchmark")
        refuted = next(item for item in run.state.claims if item.source_id == "assertion")
        corrected = run.context.aliases["corrected"]
        with _api({"benchmark": view}) as client:
            base = "/sessions/benchmark/evidence"
            rejected = client.get(base, params={"claim_id": refuted.id, "status": "REJECTED"}).json()
            fixed = client.get(base, params={"claim_id": corrected}).json()
        version = rejected["versions"][0]
        rows = {item["id"]: item for item in version["records"]}
        self.assertEqual(version["root_ids"], [refuted.id])
        root = rows[refuted.id]
        self.assertEqual(root["source"]["event_id"], "assertion")
        self.assertEqual(root["source"]["event_type"], "USER_INPUT")
        self.assertEqual(root["content"]["op"], "gt")
        self.assertEqual(root["reason"], "Refuted by matching evidence")
        self.assertGreater(root["live_refutation_count"], 0)
        self.assertNotIn("text", root["content"])
        for proof in root["proofs"]:
            self.assertEqual(proof["polarity"], "refute")
            [ref] = proof["evidence_ids"]
            self.assertEqual(rows[ref]["tool"]["result"], {"comparison": -1})
        self.assertNotIn(refuted.id, {item["id"] for item in fixed["versions"][0]["records"]})

    def test_t3_historical_alternatives_survive_revision(self):
        run = Replay("T3", "incremental", "latency")
        case = CASES["T3"]
        run.apply(run.event("question", "USER_INPUT", "student", {"text": case["input"]}))
        run.request("calculate", "clever", "EXPLAIN", run.context.aliases["question"])
        args, values = {"length": 6, "perimeter": 20}, {"length": 6, "perimeter": 20, "width": 4, "area": 24}
        for key in ("first-calculation", "backup-calculation"):
            run.tool(key, "calculate", "rectangle_from_perimeter", args, values)
        run.artifact("answer", "calculate", "calculation", values, ("first-calculation", "backup-calculation"))
        width = next(item for item in run.state.claims if item.content.get("kind") == "width")
        self.assertEqual(run.context.judgments.arguments[width.id].live_support_count, 2)
        run.apply(run.event("revision", case["type"], "experiment", {"text": case["text"], "injected": True}))
        view = read_view(run, "benchmark")
        version, = query_evidence("benchmark", view, EvidenceQuery(version=1, claim_id=width.id)).versions
        root = next(item for item in version.records if item.id == width.id)
        self.assertEqual((root.status, root.current_status, root.live_support_count), ("VERIFIED", "INVALIDATED", 2))
        self.assertEqual(sum(proof.selected for proof in root.proofs), 1)
        self.assertEqual({item.tool.tool_result_id for item in version.records if item.tool},
                         {"first-calculation", "backup-calculation"})

    def test_route_errors_and_scope_isolation(self):
        view = t2_view()
        old = Replay("T3", "incremental", "latency")
        t3(old)
        card = view.context.aliases["k"]
        cases = {"session2": view, "benchmark": read_view(old, "benchmark"), "misrouted": view,
                 "unpaired": replace(view, session_id="unpaired", ledger_revision=view.ledger_revision + 1),
                 "wrong_task": replace(view, session_id="wrong_task", context=old.context)}
        with _api(cases) as client:
            for session, params, status in (
                ("missing", {}, 404), ("session2", {"version": 2}, 404), ("session2", {"evidence_id": card}, 404),
                ("session2", {"claim_id": "missing"}, 404), ("benchmark", {"claim_id": card}, 404),
                ("misrouted", {}, 409), ("unpaired", {}, 409), ("wrong_task", {}, 409),
                ("session2", {"version": 0}, 422), ("session2", {"version": "n/a"}, 422),
                ("session2", {"include_history": "n/a"}, 422), ("session2", {"status": "BAD"}, 422),
                ("session2", {"bogus": "1"}, 422), ("session2", {"claim_id": card, "evidence_id": "e"}, 422),
                ("session2", {"claim_id": " "}, 422),
            ):
                with self.subTest(session=session, params=params):
                    response = client.get(f"/sessions/{session}/evidence", params=params)
                    self.assertEqual(response.status_code, status, response.text)
            schema = client.get("/openapi.json").json()
            params = schema["paths"]["/sessions/{id}/evidence"]["get"]["parameters"]
            self.assertEqual({p["name"] for p in params},
                             {"id", "version", "include_history", "claim_id", "evidence_id", "status"})

    def test_read_has_no_side_effects_and_returns_detached_data(self):
        view = t2_view()
        view.snapshot.messages.append({"raw": "private-model-output", "api_key": "private-runtime-key"})
        view.snapshot.usage_summary["token"] = "private-runtime-token"
        before = deepcopy(view)
        with (patch("backend.knowledge.math_claims._calculate", side_effect=AssertionError("unexpected calculation")),
              patch("backend.knowledge.evidence.maintain", side_effect=AssertionError("unexpected rejudgment"))):
            queried = query_evidence("session2", view, EvidenceQuery())
            with _api({"session2": view}) as client:
                response = client.get("/sessions/session2/evidence")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("private-", response.text)
        first = queried.versions[0].records[0]
        first.content["value"] = 999
        first.dependency_ids.append("marker")
        self.assertEqual(view, before)

    def test_validation_error_does_not_echo_query_secrets(self):
        with _api({"session2": t2_view()}) as client:
            for parameters in ({"status": "private-api-value"}, {"private-token-name": "private-key-value"}):
                with self.subTest(parameters=parameters):
                    rejected = client.get("/sessions/session2/evidence", params=parameters)
                    self.assertEqual(rejected.status_code, 422)
                    self.assertNotIn("private-", rejected.text)

    def test_incoherent_control_version_and_foreign_request_are_rejected(self):
        view = t2_view()
        snapshot = view.snapshot.model_copy(deep=True)
        snapshot.control_decision.version += 1
        with _api({"session2": replace(view, snapshot=snapshot)}) as client:
            self.assertEqual(client.get("/sessions/session2/evidence").status_code, 409)
        view.context.requests["r2-rv"].session_id = "other-session"
        evidence_id = view.context.receipts["rv"].evidence_id
        with _api({"session2": view}) as client:
            result = client.get("/sessions/session2/evidence", params={"evidence_id": evidence_id})
            self.assertEqual(result.status_code, 409)
            self.assertNotIn("other-session", result.text)

    def test_invalid_capture_cannot_be_exported_as_tool_evidence(self):
        for changes in ({"call_id": "forged-call"}, {"mode": "direct_python"}):
            with self.subTest(changes=changes):
                view = t2_view()
                old = view.context.receipts["rv"]
                view.context.receipts["rv"] = replace(old, capture=replace(old.capture, **changes))
                with _api({"session2": view}) as client:
                    result = client.get("/sessions/session2/evidence", params={"evidence_id": old.evidence_id})
                self.assertEqual(result.status_code, 409)


class EvidenceGraphQueryTests(unittest.TestCase):
    @staticmethod
    def _view(*, conflict=False):
        # A focused graph fixture is used for conflicts that accurate tools cannot fabricate.
        graph = EvidenceGraph()
        for key in ("a", "b", "c", "q"):
            cls = Claim if key == "q" else Evidence
            graph.add(cls(id=key, version=1, source_type="rule", source_id=f"rule-{key}", content={},
                          status="PENDING" if key == "q" else "VERIFIED", reason="fixture",
                          dependency_ids=[], evidence_ids=[]))
        for key in ("a", "b"):
            graph.justify(Justification(f"support-{key}", "q", "support", evidence=(key,)))
        if conflict:
            graph.justify(Justification("negative", "q", "refute", evidence=("c",)))
        judgment, _ = maintain(graph, 1, "full")
        records = judgment.records
        state = DialogueState(task_id="example", version=1, goal="qa", constraints={}, claims=[records["q"]],
                              evidence=[records[key] for key in ("a", "b", "c")], issues=[],
                              completed_subgoals=[], progress={}, budget={})
        context = EvidenceContext(("run", "example"), 1, graph=graph, judgments=judgment)
        snapshot = SessionSnapshot(run_id="run", state=state, control_decision=evaluate(state),
                                   last_schedule=None, messages=[], usage_summary={})
        return EvidenceReadView("graph", snapshot, context, 0)

    def test_multiple_supports_distinguish_selected_and_backup(self):
        result = query_evidence("graph", self._view(), EvidenceQuery(claim_id="q"))
        version, = result.versions
        root = next(item for item in version.records if item.id == "q")
        self.assertEqual(root.live_support_count, 2)
        self.assertEqual([(proof.polarity, proof.selected) for proof in root.proofs],
                         [("support", True), ("support", False)])
        self.assertEqual({item.id for item in version.records}, {"q", "a", "b"})

    def test_conflict_exposes_both_polarities_without_selecting_a_public_proof(self):
        version, = query_evidence("graph", self._view(conflict=True), EvidenceQuery(status="CONFLICT")).versions
        root = next(item for item in version.records if item.id == "q")
        self.assertEqual(version.root_ids, ["q"])
        self.assertEqual((root.status, root.live_support_count, root.live_refutation_count), ("CONFLICT", 2, 1))
        self.assertEqual({proof.polarity for proof in root.proofs}, {"support", "refute"})
        self.assertFalse(any(proof.selected for proof in root.proofs))
        self.assertEqual({item.id for item in version.records}, {"q", "a", "b", "c"})

    def test_missing_references_and_cycle_return_bounded_trace(self):
        view = self._view()
        # Fault injection after maintenance simulates malformed persisted edges.
        view.context.judgments.records["a"].dependency_ids.extend(("q", "missing"))
        view.context.graph.justifications.pop("support-b")
        version, = query_evidence("graph", view, EvidenceQuery(claim_id="q")).versions
        self.assertEqual(version.missing_ids, ["missing", "support-b"])
        self.assertTrue(version.cycle_detected)
        self.assertEqual({item.id for item in version.records}, {"q", "a"})

    def test_retired_proof_is_not_a_current_live_backup(self):
        view = self._view()
        view.context.graph.remove_justification("support-b")
        version, = query_evidence("graph", view, EvidenceQuery(claim_id="q")).versions
        self.assertEqual(version.missing_ids, ["support-b"])
        root = next(item for item in version.records if item.id == "q")
        self.assertEqual([proof.id for proof in root.proofs], ["support-a"])


class EvidenceCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_mcp_mock_direct_and_failed_events_are_distinguishable(self):
        run = T2Replay()
        run.start()
        event = run.get_event("tct")
        receipt = event.payload["receipt"]
        params = StdioServerParameters(command=sys.executable, args=["-m", "backend.math_mcp.server"])
        async with stdio_client(params) as (reader, sender):
            wire = RecordingMcpSender(sender)
            async with ClientSession(reader, wire, read_timeout_seconds=timedelta(seconds=12)) as client:
                await client.initialize()
                captured = await client.call_tool(receipt["tool_name"], receipt["arguments"])
        [rpc_id] = wire.calls
        self.assertFalse(captured.isError)
        receipt["result"] = captured.structuredContent
        event.payload["capture"] = "mcp_stdio"
        self.assertEqual(run.apply(event, run.capture(event, "mcp_stdio", f"independent-test/{rpc_id}")).disposition,
                         "accepted")
        run.play("tm1")
        direct = run.get_event("tm2")
        direct.payload["capture"] = "direct_python"
        direct_tool = direct.payload["receipt"]
        direct_tool["result"] = rectangle_metrics(**direct_tool["arguments"])
        self.assertEqual(run.apply(direct, run.capture(direct, "direct_python")).disposition, "accepted")
        failed = run.get_event("tm2").model_copy(update={"event_id": "failed"})
        failed.payload["is_error"] = True
        failed.payload["receipt"].update(tool_result_id="failed", source_event_id="failed", error="private-error")
        self.assertEqual(run.apply(failed, run.capture(failed)).disposition, "accepted")
        view = read_view(run, "session2")
        version, = query_evidence("session2", view, EvidenceQuery()).versions
        modes = {item.tool.mode: item.tool for item in version.records if item.tool}
        self.assertEqual(set(modes), {"mcp_stdio", "mock"})
        self.assertEqual(modes["mcp_stdio"].result, captured.structuredContent)
        self.assertEqual(modes["mcp_stdio"].call_id, f"independent-test/{rpc_id}")
        observations = {item.outcome: item for item in version.tool_observations}
        self.assertEqual(observations["direct_only"].mode, "direct_python")
        self.assertEqual(observations["direct_only"].result, direct_tool["result"])
        self.assertIsNone(observations["failed"].result)
        self.assertNotIn("private-error", version.model_dump_json())
