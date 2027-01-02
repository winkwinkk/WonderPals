"""C application assembly over the unmodified A/B contracts."""
from threading import RLock
from uuid import uuid4

from backend.knowledge.evidence_query import EvidenceReadView
from backend.knowledge.state import (
    EvidenceStateUpdater, plan_published_counterexample, prepare_counterexample_publication,
    plan_published_calculation, plan_published_comparison, plan_published_equivalence,
)
from backend.knowledge.rectangle_task import prepare_calculation_publication
from backend.knowledge.decimal_task import prepare_comparison_publication, prepare_equivalence_publication
from backend.orchestration.engine import Engine
from backend.orchestration.termination import evaluate
from backend.runtime.evidence_session import EvidenceSessionStore, EvidenceSessionAdapter, EvidenceUpdateRejected
from backend.shared.runtime import AgentRequest, DialogueEvent, SessionSnapshot
from backend.shared.state import DialogueState, Progress
from .schemas import AgentRunResponse, CreatedSession, CreateSession


class RuntimeUnavailable(RuntimeError):
    pass


class InvalidAgentTask(ValueError):
    pass


class ApplicationService:
    """A control router's Engine-shaped facade, with per-run strategy selection.

    A shared lock also covers the existing router's load/version/submit sequence.
    No role selection or evidence judgment is implemented by this facade.
    """

    def __init__(self, runtime, tools, *, text_runtime=None, check_ready=None):
        self.runtime, self.text_runtime = runtime, text_runtime
        self.tools, self.check_ready = tools, check_ready or (lambda: None)
        self.store = EvidenceSessionStore()
        self.sessions = EvidenceSessionAdapter(self.store)
        self._lock = RLock()
        self._engines = {}

    def create(self, options: CreateSession) -> CreatedSession:
        state = DialogueState(task_id=uuid4().hex, version=1, goal="unset", constraints={},
                              claims=[], evidence=[], issues=[], completed_subgoals=[],
                              progress=Progress(), budget={"max_steps": options.max_steps})
        snap = SessionSnapshot(run_id=uuid4().hex, state=state, control_decision=evaluate(state),
                               last_schedule=None, messages=[], usage_summary={
                                   "input_tokens": None, "output_tokens": None, "model_requests": None})
        with self._lock:
            sid = self.store.create(snap, policy=options.policy)
            updater = EvidenceStateUpdater(self.sessions.load_context, self.sessions.stage, self.tools.capture)
            engine = Engine(updater, self.runtime, self.sessions, policy=options.policy,
                            dynamic_strategy=options.dynamic_strategy)
            engine._lock = self._lock
            self._engines[snap.run_id] = engine
        return CreatedSession(session_id=sid, policy=options.policy,
                              dynamic_strategy=options.dynamic_strategy, snapshot=snap)

    def resolve_run_id(self, session_id):
        return self.store.read(session_id)[0].run_id

    def read(self, session_id):
        return self.store.read(session_id)[0]

    def read_evidence(self, session_id):
        snap, ctx, _ = self.store.read_pair(session_id)
        return EvidenceReadView(session_id, snap, ctx, ctx.revision)

    def submit_event(self, run_id, event):
        with self._lock:
            snap = self._engines[run_id].submit_event(run_id, event)
            if event.type in {"USER_INPUT", "USER_CONSTRAINT_CHANGED"}:
                snap = self.sessions.load(run_id)
                snap.messages.append({"source": "student", "event_id": event.event_id,
                                      "version": snap.state.version, "text": event.payload["text"]})
                self.sessions.save(snap)
            return snap

    def step(self, run_id):
        with self._lock:
            engine = self._engines[run_id]
            snapshot = self.sessions.load(run_id)
            completed = self._publish_counterexample(snapshot)
            if completed is not None:
                return completed
            if snapshot.control_decision.status == "CONTINUE":
                self.check_ready()
        engine.step(run_id)
        with self._lock:
            snapshot = self.sessions.load(run_id)
            return self._publish_counterexample(snapshot) or snapshot

    def _publish_counterexample(self, snapshot):
        """Save the final message before committing the evidence that acknowledges it."""
        if snapshot.control_decision.status not in {"CONTINUE", "PAUSED"}:
            return None
        scope = (snapshot.run_id, snapshot.state.task_id)
        context = self.sessions.load_context(scope)
        state = snapshot.state
        if state.goal == "counterexample":
            prepare, publish = prepare_counterexample_publication, plan_published_counterexample
        elif state.goal == "solve":
            prepare, publish = prepare_calculation_publication, plan_published_calculation
        elif state.goal == "qa" and state.constraints.get("problem_kind") == "decimal_equivalent":
            prepare, publish = prepare_equivalence_publication, plan_published_equivalence
        elif state.goal == "qa" and {"left", "right"} <= state.constraints.keys():
            prepare, publish = prepare_comparison_publication, plan_published_comparison
        else:
            return None
        message = prepare(state, context)
        if message is None:
            return None
        message_id = message["message_id"]
        if not any(item.get("message_id") == message_id for item in snapshot.messages):
            snapshot.messages.append(message)
            self.sessions.save(snapshot)

        committed = self.sessions.load(snapshot.run_id)
        context = self.sessions.load_context(scope)
        plan = publish(committed, context, message_id)
        self.sessions.stage(plan)
        committed.state = plan.next_state
        committed.control_decision = evaluate(committed.state)
        self.sessions.save(committed)
        return committed

    def run_agent(self, agent_id, body):
        action = body.action or {"clever": "EXPLAIN", "mischief": "CHALLENGE", "role_model": "VERIFY"}[agent_id]
        allowed = {"clever": {"EXPLAIN", "HINT"}, "mischief": {"CHALLENGE"},
                   "role_model": {"VERIFY"}}
        if action not in allowed[agent_id]:
            raise InvalidAgentTask("该角色不支持此独立动作")
        if agent_id == "role_model" and body.claim is None:
            raise InvalidAgentTask("好榜样独立核验需要题目 text 和待核验观点 claim")
        if agent_id != "role_model" and body.claim is not None:
            raise InvalidAgentTask("claim 仅用于好榜样独立核验")
        self.check_ready()
        created = self.create(CreateSession())
        sid, run = created.session_id, created.snapshot.run_id
        # Recognized EXPLAIN tasks use trusted mathematics; HINT and unrecognized
        # questions retain text tutoring. Independent calls never start peers.
        text_mode = agent_id == "clever" and self.text_runtime is not None
        with self.store.step_guard(sid):
            with self._lock:
                submitted = False
                if text_mode and action == "EXPLAIN":
                    try:
                        self.submit_event(run, DialogueEvent(event_id=uuid4().hex, run_id=run,
                            task_id=created.snapshot.state.task_id, version=1, type="USER_INPUT",
                            source="student", payload={"text": body.text}, related_ids=[]))
                    except EvidenceUpdateRejected:
                        self.sessions.load(run)  # discard a rejected transaction; keep text-only tutoring
                    else:
                        text_mode, submitted = False, True
                if not text_mode and not submitted:
                    self.submit_event(run, DialogueEvent(event_id=uuid4().hex, run_id=run,
                        task_id=created.snapshot.state.task_id, version=1, type="USER_INPUT",
                        source="student", payload={"text": body.text}, related_ids=[]))
                    if body.claim is not None:
                        self.submit_event(run, DialogueEvent(event_id=uuid4().hex, run_id=run,
                            task_id=created.snapshot.state.task_id, version=1, type="USER_INPUT",
                            source="student", payload={"text": body.claim}, related_ids=[]))
                snap = self.sessions.load(run)
                target = None
                if agent_id == "clever" and not text_mode:
                    targets = [i.target_id for i in snap.state.issues if i.kind == "EXPLAIN"]
                    if len(targets) != 1:
                        raise InvalidAgentTask("当前题目没有唯一讲解目标")
                    target = targets[0]
                if agent_id == "mischief":
                    targets = [i.target_id for i in snap.state.issues if i.kind == "CHALLENGE"]
                    if len(targets) != 1:
                        raise InvalidAgentTask("当前题目没有可挑战的唯一命题")
                    target = targets[0]
                if agent_id == "role_model":
                    targets = [r for r in snap.state.claims if r.version == snap.state.version
                               and ((r.status == "REJECTED") == (action == "CORRECT"))
                               and r.status != "INVALIDATED"]
                    if len(targets) != 1:
                        raise InvalidAgentTask("请提供一个明确的待核验观点，例如 0.35 大于 0.4")
                    target = targets[0].id
                req = AgentRequest(request_id=uuid4().hex, run_id=run, task_id=snap.state.task_id,
                    session_id=sid, version=snap.state.version, agent_id=agent_id, action=action,
                    target_id=target, context={"question": body.text, "state": snap.state.model_dump(mode="json")})
                self.sessions.register_request(req)
                if text_mode:
                    snap.messages.append({"source": "student", "text": body.text, "version": req.version})
                self.sessions.save(snap)
            runtime = self.text_runtime if text_mode else self.runtime
            result = runtime.execute_agent(req)
            if (result.request_id, result.agent_id, result.version) != (req.request_id, agent_id, req.version):
                raise RuntimeError("runtime identity mismatch")
            with self._lock:
                if not text_mode:
                    for event in self.runtime.take_tool_events(req.request_id):
                        self.submit_event(run, event)
                    event_type = "AGENT_ERROR" if result.error else (
                        "AGENT_RESULT" if result.disposition == "ready" else "AGENT_REPORT")
                    self.submit_event(run, DialogueEvent(event_id=uuid4().hex, run_id=run,
                        task_id=req.task_id, version=req.version, type=event_type, source=agent_id,
                        payload=result.model_dump(mode="json"), related_ids=[req.request_id]))
                snap = self.sessions.load(run)
                if text_mode:
                    snap.messages.append({"source": agent_id, "request_id": req.request_id,
                                          "result": result.model_dump(mode="json")})
                    self.sessions.save(snap)
        return AgentRunResponse(session_id=sid, request_id=req.request_id, result=result, snapshot=snap)
