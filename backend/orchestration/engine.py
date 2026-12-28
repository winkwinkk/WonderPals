"""Single-step orchestration. Use one shared Engine per process.

C creates the initial snapshot. Incoming events identify the version they
were submitted against; B advances the version when applying a change.
"""

from dataclasses import dataclass, field
from threading import RLock
from typing import Callable, Literal, Protocol
from uuid import uuid4

from backend.shared.common import Policy
from backend.shared.runtime import (
    AgentRequest,
    AgentResult,
    DialogueEvent,
    SessionSnapshot,
)
from backend.shared.services import Runtime, StateUpdater
from backend.shared.state import DialogueState
from .scheduler import schedule, candidates
from .termination import evaluate


class Sessions(Protocol):
    """Local adapter boundary until C supplies a session service."""

    def load(self, run_id: str) -> SessionSnapshot: ...
    def save(self, snapshot: SessionSnapshot) -> None: ...
    def session_id(self, run_id: str) -> str: ...


Checkpoint = Callable[[DialogueState, DialogueEvent], DialogueEvent | None]


@dataclass
class Engine:
    updater: StateUpdater
    runtime: Runtime
    sessions: Sessions
    policy: Policy = "dynamic"
    checkpoint: Checkpoint | None = None
    dynamic_strategy: Literal["S1", "S2"] = "S1"
    _lock: RLock = field(default_factory=RLock, init=False)
    _busy: dict[str, bool] = field(default_factory=dict, init=False)

    def __post_init__(self):
        if self.dynamic_strategy not in {"S1", "S2"}:
            raise ValueError("动态策略必须为 S1 或 S2")

    def _load(self, run_id):
        snap = self.sessions.load(run_id).model_copy(deep=True)
        if snap.run_id != run_id:
            raise ValueError("会话与运行编号不匹配")
        return snap

    def _save(self, snap):
        self.sessions.save(snap.model_copy(deep=True))
        return snap

    def _apply(self, snap, event):
        if event.run_id != snap.run_id:
            raise ValueError("事件属于其他运行")
        self.runtime.log_event(event)
        s = snap.state
        if (event.task_id, event.version) != (
            s.task_id,
            s.version,
        ) or s.progress.stopped:
            return False
        updated = self.updater.update_state(s.model_copy(deep=True), event)
        if updated.version < s.version and updated.task_id == s.task_id:
            raise ValueError("状态版本回退")
        if updated.task_id == s.task_id:
            updated.progress.steps = s.progress.steps
            # A state refresh must not silently increase the run's step limit.
            if "max_steps" in s.budget:
                cap = s.budget["max_steps"]
                updated.budget["max_steps"] = min(
                    cap, updated.budget.get("max_steps", cap)
                )
        if event.type in {"USER_INPUT", "USER_CONSTRAINT_CHANGED", "USER_STOP"}:
            if snap.run_id in self._busy:
                self._busy[snap.run_id] = True
            snap.last_schedule = None
        if event.type == "USER_STOP":
            updated.progress.stopped = True
        snap.state = updated
        if (updated.task_id, updated.version) != (s.task_id, s.version):
            snap.last_schedule = None
        return True

    def submit_event(self, run_id: str, event: DialogueEvent) -> SessionSnapshot:
        with self._lock:
            snap = self._load(run_id)
            if not self._apply(snap, event):
                return snap
            snap.control_decision = evaluate(snap.state)
            return self._save(snap)

    def _execute(self, req):
        try:
            result = self.runtime.execute_agent(req)
        except Exception as exc:
            return "AGENT_ERROR", {"error": type(exc).__name__}
        if not isinstance(result, AgentResult) or (
            result.agent_id,
            result.request_id,
            result.version,
        ) != (req.agent_id, req.request_id, req.version):
            return "AGENT_ERROR", {"error": "执行结果与请求不匹配"}
        if result.error or not result.artifact_type or not result.artifact:
            return "AGENT_ERROR", {
                "error": result.error or "缺少有效产物",
                "result_id": result.result_id,
            }
        return "AGENT_RESULT", result.model_dump(mode="json")

    def step(self, run_id: str) -> SessionSnapshot:
        with self._lock:
            snap = self._load(run_id)
            if run_id in self._busy or snap.control_decision.status != "CONTINUE":
                return snap
            s = snap.state
            snap.control_decision = evaluate(s)
            if snap.control_decision.status != "CONTINUE":
                return self._save(snap)
            d = schedule(s, self.policy, coverage=(
                self.policy == "dynamic" and self.dynamic_strategy == "S2"
            ))
            snap.last_schedule = d
            meta = dict(
                event_id=uuid4().hex,
                run_id=run_id,
                task_id=s.task_id,
                version=s.version,
                source=d.agent_id or "engine",
                related_ids=d.trigger_ids,
            )
            decision = d.model_dump(mode="json")
            if d.agent_id is None:
                empty_slot = self.policy == "round_robin" and bool(candidates(s))
                event = DialogueEvent(
                    **meta,
                    type="NO_CANDIDATE",
                    payload={"decision": decision, "empty_slot": empty_slot}
                )
                self._apply(snap, event)
                if empty_slot:
                    snap.state.progress.steps = s.progress.steps + 1
                    snap.state.progress.stagnant_steps = s.progress.stagnant_steps + 1
                control = evaluate(snap.state)
                if not empty_slot and control.status == "CONTINUE":
                    control.status = "PAUSED"
                    control.reason = "全体无合法候选，检查待办和依据"
                snap.control_decision = control
                return self._save(snap)

            req = AgentRequest(
                request_id=uuid4().hex,
                session_id=self.sessions.session_id(run_id),
                run_id=run_id,
                task_id=s.task_id,
                version=s.version,
                agent_id=d.agent_id,
                action=d.action,
                target_id=d.target_id,
                context={"state": s.model_dump(mode="json"), "decision": decision},
            )
            # Reserve one step even if the result later becomes obsolete.
            s.progress.steps += 1
            self._save(snap)
            self._busy[run_id] = False
        try:
            kind, payload = self._execute(req)
            event = DialogueEvent(
                **meta,
                type=kind,
                payload={**payload, "decision": decision, "request_id": req.request_id}
            )
            with self._lock:
                current = self._load(run_id)
                before = current.state
                if self._busy[run_id]:
                    event.payload["discarded"] = True
                    self.runtime.log_event(event)
                    return current
                if not self._apply(current, event):
                    return current
                # B owns semantic progress. The engine owns the reserved step
                # and counts failed executions even if B ignores error events.
                current.state.progress.steps = before.progress.steps
                if kind == "AGENT_ERROR":
                    current.state.progress.stagnant_steps = (
                        before.progress.stagnant_steps + 1
                    )
                elif self.checkpoint:
                    extra = self.checkpoint(current.state.model_copy(deep=True), event)
                    if extra is not None:
                        self._apply(current, extra)
                current.control_decision = evaluate(current.state)
                return self._save(current)
        finally:
            with self._lock:
                self._busy.pop(run_id, None)
