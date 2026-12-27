"""Scoped evidence records and the full, acyclic truth-maintenance baseline."""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Literal

from backend.shared.runtime import AgentRequest, AgentResult, ToolResult
from backend.shared.state import Claim, DialogueState, Evidence
from pydantic import JsonValue

from .math_claims import canonical_json

Scope = tuple[str, str]
Polarity = Literal["support", "refute"]
CaptureMode = Literal["mock", "direct_python", "mcp_stdio"]
Disposition = Literal["accepted", "buffered", "duplicate", "stale", "invalid", "integrity_conflict"]
Record = Claim | Evidence
MaintenanceMode = Literal["full", "incremental"]


def record_id(scope: Scope, kind: str, *parts: JsonValue) -> str:
    key = canonical_json([*scope, kind, *parts]).encode("utf-8")
    return f"{kind}:{sha256(key).hexdigest()}"


@dataclass(frozen=True)
class ConditionRevision:
    id: str
    key: str
    value: JsonValue
    version: int
    source_event_id: str
    unit: str | None = None
    supersedes: str | None = None


@dataclass(frozen=True)
class Capture:
    """Attestation supplied by an authorized adapter, outside the event payload."""

    scope: Scope
    version: int
    event_id: str
    request_id: str
    call_id: str
    mode: CaptureMode
    unit: str | None = None


@dataclass(frozen=True)
class TrustedReceipt:
    capture: Capture
    receipt: ToolResult
    evidence_id: str


@dataclass(frozen=True)
class Justification:
    id: str
    conclusion: str
    polarity: Polarity
    dependencies: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    rule_id: str | None = None

    @property
    def premises(self) -> frozenset[str]:
        return frozenset((*self.dependencies, *self.evidence))


@dataclass(frozen=True)
class VisitCounts:
    nodes: int = 0
    justifications: int = 0
    edges: int = 0


@dataclass(frozen=True)
class MaintenanceStats:
    mode: MaintenanceMode
    search: VisitCounts = VisitCounts()
    rejudged: VisitCounts = VisitCounts()
    fallback: str | None = None


@dataclass(frozen=True)
class RevisionAudit:
    source_event_id: str
    snapshot: DialogueState
    affected_ids: frozenset[str]
    search: VisitCounts
    reason: str


@dataclass
class EvidenceGraph:
    nodes: dict[str, Record] = field(default_factory=dict)
    justifications: dict[str, Justification] = field(default_factory=dict)
    by_conclusion: dict[str, dict[Polarity, str]] = field(default_factory=dict)
    by_premise: dict[str, set[str]] = field(default_factory=dict)
    withdrawn: set[str] = field(default_factory=set)
    archived_justifications: dict[str, Justification] = field(default_factory=dict)

    def add(self, record: Record) -> None:
        previous = self.nodes.get(record.id)
        if previous is not None and previous != record:
            raise ValueError("Record ID already denotes different data")
        if record.dependency_ids or record.evidence_ids:
            raise ValueError("Graph edges must be registered as a justification")
        if isinstance(record, Claim) and record.status not in {"PENDING", "INVALIDATED"}:
            raise ValueError("A claim verdict must come from a justification")
        self.nodes[record.id] = record

    def justify(self, proof: Justification) -> None:
        retired = self.archived_justifications.get(proof.id)
        if retired is not None and retired != proof:
            raise ValueError("Archived justification ID already denotes different data")
        previous = self.justifications.get(proof.id)
        if previous is not None:
            if previous != proof:
                raise ValueError("Justification ID already denotes different data")
            return
        if proof.conclusion not in self.nodes or proof.premises - self.nodes.keys():
            raise ValueError("Unknown conclusion or premise")
        if not proof.premises:
            raise ValueError("A justification requires at least one premise")
        slots = self.by_conclusion.get(proof.conclusion, {})
        if proof.polarity in slots:
            raise ValueError("Only one justification per polarity is active")
        queue = [proof.conclusion]
        visited = set()
        while queue:
            node = queue.pop()
            if node in visited:
                continue
            if node in proof.premises:
                raise ValueError("Cyclic justification")
            visited.add(node)
            queue.extend(self.justifications[key].conclusion for key in self.by_premise.get(node, ()))
        self.justifications[proof.id] = proof
        self.by_conclusion.setdefault(proof.conclusion, {})[proof.polarity] = proof.id
        for node in proof.premises:
            self.by_premise.setdefault(node, set()).add(proof.id)

    def remove_justification(self, proof_id: str) -> None:
        proof = self.justifications.pop(proof_id)
        self.archived_justifications[proof_id] = proof
        slots = self.by_conclusion[proof.conclusion]
        del slots[proof.polarity]
        if not slots:
            del self.by_conclusion[proof.conclusion]
        for premise in proof.premises:
            users = self.by_premise[premise]
            users.remove(proof_id)
            if not users:
                del self.by_premise[premise]

    def rejudge(self, version: int) -> dict[str, Record]:
        """Visit every node and every justification edge, prerequisites first."""
        evaluated, _ = self._rejudge_nodes(self.nodes.keys(), version, {})
        return evaluated

    def _rejudge_nodes(self, region, version: int, retained: dict[str, Record]):
        waiting = dict.fromkeys(region, 0)
        successors = defaultdict(list)
        proof_count = edge_count = 0
        for node in waiting:
            for pid in self.by_conclusion.get(node, {}).values():
                proof_count += 1
                for premise in self.justifications[pid].premises:
                    edge_count += 1
                    if premise in waiting:
                        waiting[node] += 1
                        successors[premise].append(node)
        ready = deque(key for key, count in waiting.items() if not count)
        evaluated = retained.copy()
        visited = 0
        while ready:
            key = ready.popleft()
            visited += 1
            record = self.nodes[key]
            live = {
                polarity: self.justifications[pid]
                for polarity, pid in self.by_conclusion.get(key, {}).items()
                if all(evaluated[p].status == "VERIFIED" for p in self.justifications[pid].premises)
            }
            evaluated[key] = _project(record, version, live, key in self.by_conclusion, key in self.withdrawn)
            for dependent in successors[key]:
                waiting[dependent] -= 1
                if not waiting[dependent]:
                    ready.append(dependent)
        if visited != len(waiting):
            raise ValueError("Cyclic evidence graph")
        return evaluated, VisitCounts(visited, proof_count, edge_count)

    def snapshot(self) -> "EvidenceGraph":
        """Read-only comparison view. Registered records and proofs are never edited in place."""
        return EvidenceGraph(self.nodes.copy(), self.justifications.copy(),
                             {key: slots.copy() for key, slots in self.by_conclusion.items()},
                             {key: edges.copy() for key, edges in self.by_premise.items()},
                             self.withdrawn.copy())


def affected_region(before: EvidenceGraph, after: EvidenceGraph,
                    seeds: set[str]) -> tuple[set[str], VisitCounts]:
    """Follow distinct premise-to-proof edges across both graph versions."""
    queue = deque(seeds)
    seen = set(seeds)
    proofs = set()
    edges = 0
    while queue:
        node = queue.popleft()
        users = before.by_premise.get(node, set()) | after.by_premise.get(node, set())
        edges += len(users)
        for pid in users:
            proof = after.justifications.get(pid) or before.justifications[pid]
            proofs.add(pid)
            if proof.conclusion not in seen:
                seen.add(proof.conclusion)
                queue.append(proof.conclusion)
    return seen, VisitCounts(len(seen), len(proofs), edges)


def maintain(graph: EvidenceGraph, version: int, mode: MaintenanceMode,
             before: EvidenceGraph | None = None, before_version: int | None = None,
             previous: dict[str, Record] | None = None) -> tuple[dict[str, Record], MaintenanceStats]:
    if mode == "full":
        result, work = graph._rejudge_nodes(graph.nodes, version, {})
        return result, MaintenanceStats("full", rejudged=work)
    if before is None or previous is None or before_version is None or previous.keys() != before.nodes.keys():
        result, work = graph._rejudge_nodes(graph.nodes, version, {})
        return result, MaintenanceStats("incremental", rejudged=work, fallback="No complete prior judgment")
    seeds = {key for key in before.nodes.keys() | graph.nodes.keys()
             if before.nodes.get(key) != graph.nodes.get(key)}
    seeds.update(before.withdrawn ^ graph.withdrawn)
    for key in before.justifications.keys() | graph.justifications.keys():
        old, new = before.justifications.get(key), graph.justifications.get(key)
        if old != new:
            seeds.update(proof.conclusion for proof in (old, new) if proof is not None)
    if before_version != version:
        seeds.update(key for key, node in graph.nodes.items() if node.version in (before_version, version))
    region, search = affected_region(before, graph, seeds)
    retained = {key: previous[key] for key in graph.nodes.keys() - region}
    result, work = graph._rejudge_nodes(region & graph.nodes.keys(), version, retained)
    return result, MaintenanceStats("incremental", search, work)


def _project(record: Record, version: int, live: dict[Polarity, Justification],
             has_proof: bool, withdrawn: bool) -> Record:
    record = record.model_copy(deep=True)
    if record.version != version or record.status == "INVALIDATED" or withdrawn:
        return record.model_copy(update={"status": "INVALIDATED", "reason": "Outside current proof scope"})
    if len(live) == 2:
        return record.model_copy(update={"status": "CONFLICT", "reason": "Applicable support and refutation"})
    if "refute" in live:
        return record.model_copy(update={"status": "REJECTED", "reason": "Refuted by matching evidence"})
    if "support" in live:
        proof = live["support"]
        return record.model_copy(update={"status": "VERIFIED", "reason": "Supported by matching evidence",
                                         "dependency_ids": list(proof.dependencies), "evidence_ids": list(proof.evidence)})
    if has_proof:
        return record.model_copy(update={"status": "PENDING", "reason": "A necessary premise is unavailable"})
    return record


@dataclass
class EvidenceContext:
    scope: Scope
    version: int
    revision: int = 0
    graph: EvidenceGraph = field(default_factory=EvidenceGraph)
    conditions: dict[str, ConditionRevision] = field(default_factory=dict)
    condition_nodes: dict[str, str] = field(default_factory=dict)
    rule_nodes: dict[str, str] = field(default_factory=dict)
    condition_history: dict[str, ConditionRevision] = field(default_factory=dict)
    version_history: dict[int, RevisionAudit] = field(default_factory=dict)
    revision_target: str | None = None
    requests: dict[str, AgentRequest] = field(default_factory=dict)
    revoked_requests: set[str] = field(default_factory=set)
    receipts: dict[str, TrustedReceipt] = field(default_factory=dict)
    seen_receipt_ids: set[str] = field(default_factory=set)
    call_ids: set[str] = field(default_factory=set)
    results: dict[str, AgentResult] = field(default_factory=dict)
    result_events: dict[str, str] = field(default_factory=dict)
    pending_by_receipt: dict[str, set[str]] = field(default_factory=dict)
    processed: dict[str, tuple[str, Disposition]] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    allow_fixture_inputs: bool = False
    maintenance_mode: MaintenanceMode = "incremental"
    judgments: dict[str, Record] | None = None


@dataclass(frozen=True)
class UpdatePlan:
    scope: Scope
    base_revision: int
    event_id: str
    disposition: Disposition
    next_state: DialogueState
    context: EvidenceContext
    diagnostics: tuple[str, ...] = ()
    maintenance: tuple[MaintenanceStats, ...] = ()
