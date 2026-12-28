"""Atomic in-memory C snapshots + B ledgers. No persistence across restarts."""
from copy import deepcopy
from dataclasses import dataclass
from threading import local

from backend.knowledge.evidence import EvidenceContext
from .session import SessionStore, SessionConflict


class EvidenceUpdateRejected(ValueError):
    pass


class EvidenceSessionStore(SessionStore):
    def __init__(self):
        super().__init__()
        self._contexts = {}

    @staticmethod
    def _validate(snapshot, context):
        if (snapshot.run_id, snapshot.state.task_id) != context.scope or snapshot.state.version != context.version:
            raise SessionConflict("snapshot and evidence scope/version differ")
        public = {n.id: n for n in snapshot.state.claims + snapshot.state.evidence}
        expected = context.judgments.records if context.judgments is not None else {}
        if public != expected:
            raise SessionConflict("public evidence differs from the ledger judgment")

    def create(self, snapshot, policy="dynamic", session_id=None, *, evidence_context=None):
        context = deepcopy(evidence_context) if evidence_context is not None else EvidenceContext(
            (snapshot.run_id, snapshot.state.task_id), snapshot.state.version)
        self._validate(snapshot, context)
        with self._lock:
            sid = super().create(snapshot, policy, session_id)
            self._contexts[sid] = context
            return sid

    def read_pair(self, session_id):
        with self._lock:
            snapshot, revision = super().read(session_id)
            return snapshot, deepcopy(self._contexts[session_id]), revision

    def save(self, *args, **kwargs):
        raise SessionConflict("use save_pair for evidence-backed sessions")

    def save_pair(self, session_id, snapshot, context, *, expected_revision, expected_evidence_revision):
        snapshot, context = self._copy(snapshot), deepcopy(context)
        self._validate(snapshot, context)
        with self._lock:
            self._get(session_id)
            if self._contexts[session_id].revision != expected_evidence_revision:
                raise SessionConflict("evidence changed; reload the complete pair")
            if context.revision < expected_evidence_revision:
                raise SessionConflict("cannot roll back evidence revision")
            revision = super().save(session_id, snapshot, expected_revision=expected_revision)
            self._contexts[session_id] = context
            return revision


@dataclass
class _Transaction:
    snapshot: object
    context: EvidenceContext
    revision: int
    base_evidence_revision: int


class EvidenceSessionAdapter:
    """One transaction per thread/run; failed saves discard staged ledger writes."""
    def __init__(self, store: EvidenceSessionStore):
        self.store = store
        self._local = local()

    def _transactions(self):
        if not hasattr(self._local, "transactions"):
            self._local.transactions = {}
        return self._local.transactions

    def session_id(self, run_id):
        return self.store.session_id_for_run(run_id)

    def step_guard(self, run_id):
        return self.store.step_guard(self.session_id(run_id))

    def load(self, run_id):
        snapshot, context, revision = self.store.read_pair(self.session_id(run_id))
        self._transactions()[run_id] = _Transaction(snapshot.model_copy(deep=True), context, revision, context.revision)
        return snapshot

    def _transaction(self, scope):
        tx = self._transactions().get(scope[0])
        if tx is None or tx.context.scope != scope:
            raise SessionConflict("load the current scope before staging updates")
        return tx

    def load_context(self, scope):
        return deepcopy(self._transaction(scope).context)

    def stage(self, plan):
        tx = self._transaction(plan.scope)
        if plan.disposition in {"invalid", "integrity_conflict"}:
            raise EvidenceUpdateRejected("B rejected update: " + plan.disposition)
        if plan.base_revision != tx.context.revision or plan.context.scope != plan.scope:
            raise SessionConflict("staged evidence revision or scope differs")
        tx.context = deepcopy(plan.context)

    def register_request(self, request):
        tx = self._transaction((request.run_id, request.task_id))
        if (request.version != tx.context.version or request.session_id != self.session_id(request.run_id)
                or request.request_id in tx.context.requests):
            raise SessionConflict("request identity/version differs")
        tx.context.requests[request.request_id] = request.model_copy(deep=True)
        tx.context.revision += 1

    def save(self, snapshot):
        tx = self._transaction((snapshot.run_id, snapshot.state.task_id))
        try:
            revision = self.store.save_pair(self.session_id(snapshot.run_id), snapshot, tx.context,
                expected_revision=tx.revision, expected_evidence_revision=tx.base_evidence_revision)
        except BaseException:
            self._transactions().pop(snapshot.run_id, None)
            raise
        tx.snapshot = snapshot.model_copy(deep=True)
        tx.revision, tx.base_evidence_revision = revision, tx.context.revision
