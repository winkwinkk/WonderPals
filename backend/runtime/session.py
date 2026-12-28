"""In-memory snapshot storage, optimistic writes and per-session step guards.

The caller (A/B) supplies all state/control decisions. No algorithms live here.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock, RLock, local
from uuid import uuid4

from backend.shared.common import Policy
from backend.shared.runtime import SessionSnapshot


class SessionNotFound(KeyError):
    pass


class SessionConflict(RuntimeError):
    pass


class StepInProgress(RuntimeError):
    pass


@dataclass
class _Session:
    snapshot: SessionSnapshot
    policy: Policy
    revision: int = 0
    turn_index: int = 0
    step_lock: Lock = field(default_factory=Lock)


class SessionStore:
    def __init__(self):
        self._sessions: dict[str, _Session] = {}
        self._runs: dict[str, str] = {}
        self._lock = RLock()

    def _get(self, session_id: str) -> _Session:
        try:
            return self._sessions[session_id]
        except KeyError:
            raise SessionNotFound(session_id) from None

    @staticmethod
    def _copy(snapshot: SessionSnapshot) -> SessionSnapshot:
        # Revalidate even mutated model instances; retain no caller-owned objects.
        copy = SessionSnapshot.model_validate(snapshot.model_dump(mode="json"))
        if copy.state.version != copy.control_decision.version:
            raise ValueError("state/control versions must match")
        if copy.last_schedule and copy.last_schedule.version != copy.state.version:
            raise ValueError("schedule version must match current state")
        return copy

    def create(self, snapshot: SessionSnapshot, policy: Policy = "dynamic",
               session_id: str | None = None) -> str:
        if policy not in ("dynamic", "round_robin"):
            raise ValueError("unknown policy")
        snapshot = self._copy(snapshot)
        session_id = str(uuid4()) if session_id is None else session_id
        if not session_id.strip():
            raise ValueError("session_id cannot be empty")
        with self._lock:
            if session_id in self._sessions or snapshot.run_id in self._runs:
                raise SessionConflict("session_id/run_id already exists")
            self._sessions[session_id] = _Session(snapshot, policy)
            self._runs[snapshot.run_id] = session_id
        return session_id

    def session_id_for_run(self, run_id: str) -> str:
        with self._lock:
            try:
                return self._runs[run_id]
            except KeyError:
                raise SessionNotFound(run_id) from None

    def read(self, session_id: str) -> tuple[SessionSnapshot, int]:
        """Return an isolated snapshot and a revision for compare-and-swap writes."""
        with self._lock:
            item = self._get(session_id)
            return item.snapshot.model_copy(deep=True), item.revision

    def save(self, session_id: str, snapshot: SessionSnapshot, *,
             expected_revision: int) -> int:
        snapshot = self._copy(snapshot)
        with self._lock:
            item = self._get(session_id)
            if item.revision != expected_revision:
                raise SessionConflict("snapshot changed; read again before saving")
            old = item.snapshot
            if snapshot.run_id != old.run_id or snapshot.state.task_id != old.state.task_id:
                raise SessionConflict("new run/task requires a new session")
            if snapshot.state.version < old.state.version:
                raise SessionConflict("cannot overwrite with an older task version")
            item.snapshot = snapshot
            item.revision += 1
            return item.revision

    def metadata(self, session_id: str) -> dict:
        with self._lock:
            item = self._get(session_id)
            return {"policy": item.policy, "turn_index": item.turn_index}

    def advance_turn(self, session_id: str, *, expected_revision: int) -> int:
        """A chooses when a completed step advances the persistent cursor."""
        with self._lock:
            item = self._get(session_id)
            if item.revision != expected_revision:
                raise SessionConflict("snapshot changed")
            item.turn_index += 1
            item.revision += 1
            return item.revision

    @contextmanager
    def step_guard(self, session_id: str):
        """A must hold this across its entire read/schedule/execute/save step.

        User updates do not take this lock; stale writes fail via revision checks.
        """
        with self._lock:
            item = self._get(session_id)
        if not item.step_lock.acquire(blocking=False):
            raise StepInProgress(session_id)
        try:
            yield
        finally:
            item.step_lock.release()


class EngineSessionAdapter:
    """Adapter for A's current Sessions protocol, without editing A's code.

    load/save must run on the same thread. Revisions are kept per thread/run;
    a concurrent user update therefore invalidates the earlier writer.
    """

    def __init__(self, store: SessionStore):
        self.store = store
        self._local = local()

    def _revisions(self):
        if not hasattr(self._local, "revisions"):
            self._local.revisions = {}
        return self._local.revisions

    def session_id(self, run_id: str) -> str:
        return self.store.session_id_for_run(run_id)

    def load(self, run_id: str) -> SessionSnapshot:
        snapshot, revision = self.store.read(self.session_id(run_id))
        self._revisions()[run_id] = revision
        return snapshot

    def save(self, snapshot: SessionSnapshot) -> None:
        revisions = self._revisions()
        if snapshot.run_id not in revisions:
            raise SessionConflict("load before save on the same thread")
        revisions[snapshot.run_id] = self.store.save(
            self.session_id(snapshot.run_id), snapshot,
            expected_revision=revisions[snapshot.run_id],
        )
