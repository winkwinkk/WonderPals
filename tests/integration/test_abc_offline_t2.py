"""ABC T2 over real in-process modules, with explicit fixture execution and delivery."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from threading import RLock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.agents.mischief.agent import build_prompts as build_challenge_prompts, parse_card
from backend.agents.role_model.agent import build_prompts, parse_report, plan_tool_call
from backend.api.control_routes import build_router as control_router
from backend.api.evidence_routes import build_router as evidence_router
from backend.knowledge.evidence import Capture, EvidenceContext, UpdatePlan
from backend.knowledge.evidence_query import EvidenceQuery, EvidenceReadView, EvidenceUnavailable, query_evidence
from backend.knowledge.state import EvidenceStateUpdater, plan_fixture_delivery, plan_update
from backend.orchestration.engine import Engine
from backend.orchestration.termination import evaluate
from backend.runtime.session import EngineSessionAdapter, SessionConflict, SessionStore
from backend.shared.runtime import AgentRequest, AgentResult, DialogueEvent, SessionSnapshot, ToolResult
from backend.shared.state import DialogueState


FIXTURE = Path(__file__).resolve().parents[2] / "fixtures/state/t2.eiem.mock.json"
RUN_ID = "abc-offline-run"
SESSION_ID = "abc-offline-session"
SCOPE = (RUN_ID, "t2")


def initial_snapshot() -> SessionSnapshot:
    state = DialogueState(task_id=SCOPE[1], version=1, goal="unset", constraints={}, claims=[], evidence=[],
                          issues=[], completed_subgoals=[], progress={}, budget={"max_steps": 8})
    return SessionSnapshot(run_id=RUN_ID, state=state, control_decision=evaluate(state), last_schedule=None,
                           messages=[], usage_summary={"fixture_only": True, "model_requests": 0})


class FixtureSessions(EngineSessionAdapter):
    """Pairing for one test session only. The real C store owns public snapshot CAS."""

    def __init__(self):
        super().__init__(SessionStore())
        self.store.create(initial_snapshot(), session_id=SESSION_ID)
        self._lock = RLock()
        self._committed = EvidenceContext(SCOPE, 1, allow_fixture_inputs=True)
        self._staged = None
        self._session_revision = 0
        self.saves = []

    def _current_context(self) -> EvidenceContext:
        return self._staged if self._staged is not None else self._committed

    def load_context(self, scope) -> EvidenceContext:
        with self._lock:
            if scope != SCOPE:
                raise KeyError(scope)
            return deepcopy(self._current_context())

    def register_request(self, request: AgentRequest) -> None:
        with self._lock:
            view = self.read_evidence(request.session_id)
            if ((request.run_id, request.task_id, request.version) != (*SCOPE, view.snapshot.state.version)
                    or request.request_id in self._current_context().requests):
                raise ValueError("Unscoped or duplicate fixture request")
            staged = deepcopy(self._current_context())
            staged.requests[request.request_id] = request.model_copy(deep=True)
            self._staged = staged

    def stage(self, plan: UpdatePlan) -> None:
        with self._lock:
            if plan.scope != SCOPE or plan.base_revision != self._current_context().revision:
                raise SessionConflict("Fixture plan no longer matches its ledger")
            if plan.disposition not in {"accepted", "buffered"}:
                raise ValueError(f"Unexpected fixture plan: {plan.disposition} {plan.diagnostics}")
            self._staged = plan.context

    def save(self, snapshot: SessionSnapshot) -> None:
        with self._lock:
            context = self._current_context()
            try:
                # Check every Engine write, even the step reservation with no EIEM event.
                query_evidence(SESSION_ID, EvidenceReadView(SESSION_ID, snapshot, context, context.revision),
                               EvidenceQuery())
                super().save(snapshot)
            finally:
                self._staged = None
            saved, revision = self.store.read(SESSION_ID)
            if saved != snapshot or revision != self._session_revision + 1:
                raise SessionConflict("Fixture snapshot write did not commit the expected state")
            self._committed = context
            self._session_revision = revision
            self.saves.append((revision, context.revision, saved.state.version, saved.control_decision.status))

    def read_evidence(self, session_id: str) -> EvidenceReadView:
        with self._lock:
            snapshot, revision = self.store.read(session_id)
            if revision != self._session_revision:
                raise EvidenceUnavailable("Snapshot changed outside the fixture pairing")
            return EvidenceReadView(session_id, snapshot, deepcopy(self._committed), self._committed.revision)


class FixtureUpdater(EvidenceStateUpdater):
    def __init__(self, sessions, captures):
        super().__init__(sessions.load_context, sessions.stage, lambda event: captures.get(event.event_id))
        self.sessions = sessions

    def update_state(self, state, event):
        if event.source != "fixture_delivery":
            return super().update_state(state, event)
        # Test-only transport for a signal the production DialogueEvent contract lacks.
        if event.type != "AGENT_RESULT" or event.payload.get("fixture_only") is not True:
            raise ValueError("Invalid fixture delivery signal")
        context = self.sessions.load_context((event.run_id, event.task_id))
        plan = plan_fixture_delivery(state, context, event.event_id, event.payload["card_id"])
        self.sessions.stage(plan)
        return plan.next_state


class FixtureRuntime:
    """Controlled role output and mock captures; no model or tool process is invoked."""

    def __init__(self, sessions):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.fixtures = {step["event"]["event_id"]: step["event"] for step in data["steps"] if "event" in step}
        self.sessions = sessions
        self.events = []
        self.requests = []
        self.captures = {}
        self.challenge_tools = []
        self.engine = Engine(FixtureUpdater(sessions, self.captures), self, sessions)

    def log_event(self, event):
        self.events.append(event.model_copy(deep=True))

    def _tool_event(self, key, request):
        data = self.fixtures[key]["payload"]["receipt"]
        receipt = ToolResult.model_validate({**data, "request_id": request.request_id}, strict=True)
        capture = Capture(SCOPE, request.version, key, request.request_id, f"offline:{key}", "mock")
        self.captures[key] = capture
        event = DialogueEvent(event_id=key, run_id=request.run_id, task_id=request.task_id, version=request.version,
                              type="TOOL_RESULT", source="runtime", related_ids=[request.request_id],
                              payload={"capture": "mock", "is_error": False, "receipt": receipt.model_dump(mode="json")})
        return receipt, event

    def execute_agent(self, request: AgentRequest) -> AgentResult:
        # The integrated Engine registers and commits the request before execution.
        self.requests.append(request)
        if (request.agent_id, request.action) == ("mischief", "CHALLENGE"):
            build_challenge_prompts(request)
            captured = [self._tool_event(key, request) for key in ("tm1", "tm2", "tct")]
            self.challenge_tools = [event for _, event in captured]
            receipts = [receipt for receipt, _ in captured]
            card = parse_card(json.dumps(self.fixtures["a2"]["payload"]["artifact"]), request, receipts)
            return AgentResult(result_id="fixture-challenge", request_id=request.request_id, agent_id=request.agent_id,
                               version=request.version, artifact_type="challenge", artifact=card.model_dump(mode="json"),
                               references=card.references, tool_result_ids=[item.tool_result_id for item in receipts],
                               proposed_claims=[], collaboration_request={"kind": "PEER_REVIEW"}, error=None)

        if (request.agent_id, request.action) != ("role_model", "VERIFY"):
            raise ValueError("Unexpected T2 fixture action")
        _, user_prompt = build_prompts(request)
        planned = plan_tool_call(request)
        receipt, tool_event = self._tool_event("trv", request)
        if (receipt.tool_name, receipt.arguments, planned.unit) != (planned.name, planned.arguments, None):
            raise ValueError("Independent fixture receipt does not match the real role plan")
        self.engine.submit_event(request.run_id, tool_event)
        trusted = self.sessions.read_evidence(request.session_id).context.receipts[receipt.tool_result_id]
        report = json.dumps({"action": request.action, "target_id": request.target_id, "version": request.version,
                             "proposition": json.loads(user_prompt)["proposition"], "verdict": "correct",
                             "findings": [{"tool_result_id": receipt.tool_result_id, "result": receipt.result}],
                             "references": [request.target_id], "tool_result_ids": [receipt.tool_result_id],
                             "explanation": "两个长方形周长都是16，面积分别是15和12。"})
        role = parse_report(report, request, [trusted], allow_mock=True)
        if role.disposition != "ready" or role.artifact is None:
            raise ValueError("Expected a confirmed review from the role adapter")
        product = role.artifact
        return AgentResult(result_id="fixture-review", request_id=request.request_id, agent_id=request.agent_id,
                           version=request.version, artifact_type=product.artifact_type, artifact=product.artifact,
                           references=list(product.references), tool_result_ids=list(product.tool_result_ids),
                           proposed_claims=[], collaboration_request=None, error=None)


class AbcOfflineT2Tests(unittest.TestCase):
    def test_public_routes_real_engine_and_store_follow_the_same_card(self):
        sessions = FixtureSessions()
        runtime = FixtureRuntime(sessions)
        app = FastAPI()
        app.include_router(control_router(runtime.engine, {SESSION_ID: RUN_ID}.__getitem__))
        app.include_router(evidence_router(sessions.read_evidence))
        url = f"/sessions/{SESSION_ID}"

        with TestClient(app) as client:
            def request(method, path, **kwargs):
                response = client.request(method, url + path, **kwargs)
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            initial = request("POST", "/messages", json={"text": runtime.fixtures["u2"]["payload"]["text"]})
            self.assertEqual([item["kind"] for item in initial["state"]["issues"]], ["CHALLENGE"])
            proposal = request("POST", "/step")
            card = sessions.read_evidence(SESSION_ID).context.aliases["fixture-challenge"]
            before_tools = request("GET", "/evidence", params={"claim_id": card})["versions"][0]["records"]
            self.assertEqual(next(item for item in before_tools if item["id"] == card)["status"], "PENDING")
            self.assertEqual(proposal["control_decision"]["status"], "CONTINUE")

            paused = request("POST", "/step")
            self.assertEqual(paused["control_decision"]["status"], "PAUSED")
            pending, = sessions.read_evidence(SESSION_ID).context.no_candidates.values()
            self.assertEqual(pending.pending_receipt_ids, ("ct", "m1", "m2"))

            for event in runtime.challenge_tools[:2]:
                resumed = runtime.engine.submit_event(RUN_ID, event)
                self.assertEqual(resumed.control_decision.status, "CONTINUE")
                self.assertEqual(next(item for item in resumed.state.claims if item.id == card).status, "PENDING")
            verified = runtime.engine.submit_event(RUN_ID, runtime.challenge_tools[2])
            self.assertEqual(verified.state.completed_subgoals, ["valid_pair"])
            ledger = sessions.read_evidence(SESSION_ID).context
            self.assertEqual(ledger.judgments.records[card].status, "VERIFIED")
            self.assertEqual(ledger.judgments.records[ledger.aliases["question"]].status, "REJECTED")
            issue, = verified.state.issues
            self.assertEqual((issue.kind, issue.target_id), ("PEER_REVIEW", card))

            reviewed = request("POST", "/step")
            self.assertEqual(reviewed["control_decision"]["status"], "CONTINUE")
            self.assertEqual(reviewed["state"]["completed_subgoals"], ["valid_pair", "peer_review"])
            view = sessions.read_evidence(SESSION_ID)
            review = view.context.aliases["fixture-review"]
            trace, = request("GET", "/evidence", params={"claim_id": review})["versions"]
            rows = {record["id"]: record for record in trace["records"]}
            self.assertEqual(rows[review]["proofs"][0]["independent_of"], card)
            self.assertEqual(rows[review]["dependency_ids"], [card])
            tools = [item["tool"] for item in rows.values() if item["tool"]]
            self.assertEqual({item["tool_result_id"] for item in tools}, {"m1", "m2", "ct", "rv"})
            self.assertEqual({item["mode"] for item in tools}, {"mock"})
            self.assertEqual(len({item["call_id"] for item in tools}), 4)
            self.assertEqual(len({item["request_id"] for item in tools}), 2)
            self.assertEqual(trace["missing_ids"], [])
            self.assertFalse(trace["cycle_detected"])

            delivery = DialogueEvent(event_id="demo-delivery", run_id=RUN_ID, task_id=SCOPE[1], version=1,
                                     type="AGENT_RESULT", source="fixture_delivery", related_ids=[card],
                                     payload={"card_id": card, "fixture_only": True})
            finished = runtime.engine.submit_event(RUN_ID, delivery)
            self.assertEqual(finished.control_decision.status, "COMPLETED")
            self.assertEqual(finished.state.completed_subgoals, ["valid_pair", "peer_review", "delivered"])
            final = request("GET", "/evidence")["versions"][0]["records"]
            delivered, = [item for item in final if item["content"].get("goal_key") == "delivered"]
            self.assertEqual(delivered["dependency_ids"], [card])
            self.assertTrue(delivered["content"]["fixture_only"])
            self.assertEqual(request("POST", "/step"), finished.model_dump(mode="json"))

        self.assertEqual([(item.agent_id, item.action) for item in runtime.requests],
                         [("mischief", "CHALLENGE"), ("role_model", "VERIFY")])
        expected_events = ["USER_INPUT", "AGENT_RESULT", "NO_CANDIDATE",
                           "TOOL_RESULT", "TOOL_RESULT", "TOOL_RESULT", "TOOL_RESULT", "AGENT_RESULT", "AGENT_RESULT"]
        self.assertEqual([event.type for event in runtime.events], expected_events)
        ledger_revisions = [1, 1, 2, 3, 4, 5, 6, 6, 7, 8, 9]
        controls = ["CONTINUE"] * 3 + ["PAUSED"] + ["CONTINUE"] * 6 + ["COMPLETED"]
        self.assertEqual(sessions.saves, list(zip(range(1, 12), ledger_revisions, [1] * 11, controls, strict=True)))
        self.assertEqual(finished.state.progress.steps, 2)
        self.assertEqual(finished.usage_summary["model_requests"], 0)

    def test_failed_cas_does_not_publish_staged_eiem(self):
        sessions = FixtureSessions()
        snapshot = sessions.load(RUN_ID)
        event = DialogueEvent(event_id="user-fixture", run_id=RUN_ID, task_id=SCOPE[1], version=1,
                              type="USER_INPUT", source="student", related_ids=[],
                              payload={"text": "周长为16的长方形面积一定相同吗？请举例并复核。"})
        plan = plan_update(snapshot.state, event, sessions.load_context(SCOPE))
        sessions.stage(plan)
        old_snapshot, _ = sessions.store.read(SESSION_ID)
        sessions.store.save(SESSION_ID, old_snapshot, expected_revision=0)
        snapshot.state = plan.next_state
        snapshot.control_decision = evaluate(snapshot.state)
        with self.assertRaises(SessionConflict):
            sessions.save(snapshot)
        self.assertEqual(sessions.load_context(SCOPE).revision, 0)
        self.assertEqual(sessions.store.read(SESSION_ID)[0], old_snapshot)
        with self.assertRaises(EvidenceUnavailable):
            sessions.read_evidence(SESSION_ID)
