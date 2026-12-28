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
class ToolObservation:
    """An attributed tool event that did not establish mathematical evidence."""

    capture: Capture
    receipt: ToolResult
    failed: bool


@dataclass(frozen=True)
class NoCandidateObservation:
    event_id: str
    source: str
    version: int
    empty_slot: bool
    trigger_ids: tuple[str, ...]
    reason: str
    pending_receipt_ids: tuple[str, ...]


@dataclass(frozen=True)
class Justification:
    id: str
    conclusion: str
    polarity: Polarity
    dependencies: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    rule_id: str | None = None
    conditions: tuple[str, ...] = ()
    independent_of: str | None = None

    @property
    def premises(self) -> frozenset[str]:
        return frozenset((*self.dependencies, *self.evidence, *self.conditions))


@dataclass(frozen=True)
class LiveArguments:
    """Representative proof IDs for distinct live bases, plus the selected provenance."""

    support: frozenset[str] = frozenset()
    refutations: frozenset[str] = frozenset()
    tool_calls: frozenset[str] = frozenset()
    roots: frozenset[str] = frozenset()

    @property
    def live_support_count(self) -> int:
        return len(self.support)

    @property
    def live_refutation_count(self) -> int:
        return len(self.refutations)


@dataclass
class Judgment:
    records: dict[str, Record] = field(default_factory=dict)
    arguments: dict[str, LiveArguments] = field(default_factory=dict)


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
    count_changes: int = 0
    seed_source: str = "scan"


@dataclass(frozen=True)
class RevisionAudit:
    source_event_id: str
    snapshot: DialogueState
    affected_ids: frozenset[str]
    search: VisitCounts
    reason: str
    arguments: dict[str, LiveArguments] | None = None


@dataclass
class ChangeSet:
    """Graph mutations within one staged update. Before/after objects are read-only here."""

    nodes: dict[str, tuple[Record | None, Record | None]] = field(default_factory=dict)
    proofs: dict[str, tuple[Justification | None, Justification | None]] = field(default_factory=dict)
    withdrawals: set[str] = field(default_factory=set)
    conditions: set[str] = field(default_factory=set)
    version_records: set[str] = field(default_factory=set)
    version_change: tuple[int, int] | None = None

    def node(self, key: str, before: Record | None, after: Record | None) -> None:
        first = self.nodes.get(key, (before, after))[0]
        if first == after:
            self.nodes.pop(key, None)
        else:
            self.nodes[key] = (first, after)
        if any(isinstance(record.content, dict) and record.content.get("kind") in {"condition", "decimal_operands"}
               for record in (before, after) if record is not None):
            self.conditions.add(key)

    def proof(self, key: str, before: Justification | None, after: Justification | None) -> None:
        first = self.proofs.get(key, (before, after))[0]
        if first == after:
            self.proofs.pop(key, None)
        else:
            self.proofs[key] = (first, after)

    def seeds(self) -> set[str]:
        return (self.nodes.keys() | self.withdrawals | self.version_records |
                {proof.conclusion for pair in self.proofs.values() for proof in pair if proof is not None})


@dataclass
class EvidenceGraph:
    nodes: dict[str, Record] = field(default_factory=dict)
    justifications: dict[str, Justification] = field(default_factory=dict)
    by_conclusion: dict[str, set[str]] = field(default_factory=dict)
    by_premise: dict[str, set[str]] = field(default_factory=dict)
    withdrawn: set[str] = field(default_factory=set)
    archived_justifications: dict[str, Justification] = field(default_factory=dict)
    _changes: ChangeSet | None = field(default=None, compare=False, repr=False)

    def begin_changes(self) -> None:
        self._changes = ChangeSet()

    def take_changes(self) -> ChangeSet | None:
        changes, self._changes = self._changes, None
        return changes

    def change_version(self, before: int, after: int) -> None:
        if self._changes is not None and before != after:
            self._changes.version_change = (before, after)
            self._changes.version_records.update(
                key for key, node in self.nodes.items() if node.version in (before, after)
            )

    def set_withdrawn(self, keys, *, withdrawn: bool = True) -> None:
        for key in keys:
            if (key in self.withdrawn) == withdrawn:
                continue
            if withdrawn:
                self.withdrawn.add(key)
            else:
                self.withdrawn.remove(key)
            if self._changes is not None:
                self._changes.withdrawals.symmetric_difference_update((key,))


    def add(self, record: Record) -> None:
        previous = self.nodes.get(record.id)
        if previous is not None and previous != record:
            raise ValueError("Record ID already denotes different data")
        if record.dependency_ids or record.evidence_ids:
            raise ValueError("Graph edges must be registered as a justification")
        if isinstance(record, Claim) and record.status not in {"PENDING", "INVALIDATED"}:
            raise ValueError("A claim verdict must come from a justification")
        if previous is None:
            self.nodes[record.id] = record
            if self._changes is not None:
                self._changes.node(record.id, None, record)

    def replace_node(self, record: Record) -> None:
        previous = self.nodes[record.id]
        if record.dependency_ids or record.evidence_ids:
            raise ValueError("Graph edges must be registered as a justification")
        if isinstance(record, Claim) and record.status not in {"PENDING", "INVALIDATED"}:
            raise ValueError("A claim verdict must come from a justification")
        self.nodes[record.id] = record
        if self._changes is not None:
            self._changes.node(record.id, previous, record)

    def remove_node(self, key: str) -> None:
        if key in self.by_conclusion or key in self.by_premise:
            raise ValueError("Remove incident justifications before removing a node")
        previous = self.nodes.pop(key)
        self.set_withdrawn((key,), withdrawn=False)
        if self._changes is not None:
            self._changes.node(key, previous, None)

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
        if proof.independent_of is not None and proof.independent_of not in proof.dependencies:
            raise ValueError("Independent review must depend on its reviewed artifact")
        if not proof.premises:
            raise ValueError("A justification requires at least one premise")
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
        if self._changes is not None:
            self._changes.proof(proof.id, None, proof)
        self.by_conclusion.setdefault(proof.conclusion, set()).add(proof.id)
        for node in proof.premises:
            self.by_premise.setdefault(node, set()).add(proof.id)

    def remove_justification(self, proof_id: str) -> None:
        proof = self.justifications.pop(proof_id)
        self.archived_justifications[proof_id] = proof
        if self._changes is not None:
            self._changes.proof(proof_id, proof, None)
        slots = self.by_conclusion[proof.conclusion]
        slots.remove(proof_id)
        if not slots:
            del self.by_conclusion[proof.conclusion]
        for premise in proof.premises:
            users = self.by_premise[premise]
            users.remove(proof_id)
            if not users:
                del self.by_premise[premise]

    def rejudge(self, version: int) -> dict[str, Record]:
        """Full public verdicts without a prior judgment."""
        evaluated, _ = self._rejudge_nodes(self.nodes.keys(), version, Judgment())
        return evaluated.records

    def _rejudge_nodes(self, region, version: int, retained: Judgment) -> tuple[Judgment, VisitCounts]:
        waiting = dict.fromkeys(region, 0)
        successors = defaultdict(list)
        proof_count = edge_count = 0
        for node in waiting:
            for pid in self.by_conclusion.get(node, ()):
                proof_count += 1
                for premise in self.justifications[pid].premises:
                    edge_count += 1
                    if premise in waiting:
                        waiting[node] += 1
                        successors[premise].append(node)
        ready = deque(key for key, count in waiting.items() if not count)
        evaluated = Judgment(retained.records.copy(), retained.arguments.copy())
        visited = 0
        while ready:
            key = ready.popleft()
            visited += 1
            record = self.nodes[key]
            in_scope = record.version == version and record.status != "INVALIDATED" and key not in self.withdrawn
            live = LiveArguments()
            if in_scope:
                live = self._live_arguments(record, evaluated)
            selected = self.justifications[min(live.support)] if live.support else None
            evaluated.records[key] = _project(record, live, selected, key in self.by_conclusion, in_scope)
            evaluated.arguments[key] = live
            for dependent in successors[key]:
                waiting[dependent] -= 1
                if not waiting[dependent]:
                    ready.append(dependent)
        if visited != len(waiting):
            raise ValueError("Cyclic evidence graph")
        return evaluated, VisitCounts(visited, proof_count, edge_count)

    def _live_arguments(self, record: Record, evaluated: Judgment) -> LiveArguments:
        proofs = self.by_conclusion.get(record.id)
        if not proofs:
            if record.status != "VERIFIED":
                return LiveArguments()
            calls, roots = _own_basis(record)
            return LiveArguments(tool_calls=calls, roots=roots)

        # A wrapper changes the basis only if it adds a necessary source.
        groups = {"support": {}, "refute": {}}
        for pid in proofs:
            proof = self.justifications[pid]
            if not all(evaluated.records[p].status == "VERIFIED" for p in proof.premises):
                continue
            if proof.independent_of is not None:
                reviewed = evaluated.arguments[proof.independent_of].tool_calls
                review_calls = frozenset().union(*(evaluated.arguments[e].tool_calls for e in proof.evidence))
                if not (review_calls - reviewed):
                    continue
            calls, roots = _own_basis(record)
            premises = [evaluated.arguments[p] for p in proof.premises]
            calls = calls.union(*(p.tool_calls for p in premises))
            roots = roots.union(*(p.roots for p in premises))
            basis = calls, roots
            candidates = groups[proof.polarity]
            candidates[basis] = min(pid, candidates.get(basis, pid))
        support = frozenset(groups["support"].values())
        refutations = frozenset(groups["refute"].values())
        if support and not refutations:
            selected = min(support)
            calls, roots = next(basis for basis, pid in groups["support"].items() if pid == selected)
            return LiveArguments(support, refutations, calls, roots)
        return LiveArguments(support, refutations)

    def snapshot(self) -> "EvidenceGraph":
        """Read-only comparison view. Registered records and proofs are never edited in place."""
        return EvidenceGraph(self.nodes.copy(), self.justifications.copy(),
                             {key: slots.copy() for key, slots in self.by_conclusion.items()},
                             {key: edges.copy() for key, edges in self.by_premise.items()},
                             self.withdrawn.copy(), self.archived_justifications.copy())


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
            proofs.add(pid)
            for justification in (before.justifications.get(pid), after.justifications.get(pid)):
                if justification is not None and justification.conclusion not in seen:
                    seen.add(justification.conclusion)
                    queue.append(justification.conclusion)
    return seen, VisitCounts(len(seen), len(proofs), edges)


def _affected_seeds(before: EvidenceGraph, graph: EvidenceGraph,
                    before_version: int, version: int) -> set[str]:
    seeds = {key for key in before.nodes.keys() | graph.nodes.keys()
             if before.nodes.get(key) != graph.nodes.get(key)}
    seeds.update(before.withdrawn ^ graph.withdrawn)
    for key in before.justifications.keys() | graph.justifications.keys():
        old, new = before.justifications.get(key), graph.justifications.get(key)
        if old != new:
            seeds.update(proof.conclusion for proof in (old, new) if proof is not None)
    if before_version != version:
        seeds.update(key for key, node in graph.nodes.items() if node.version in (before_version, version))
    return seeds


def maintain(graph: EvidenceGraph, version: int, mode: MaintenanceMode,
             before: EvidenceGraph | None = None, before_version: int | None = None,
             previous: Judgment | None = None, *, changes: ChangeSet | None = None,
             verify_changes: bool = False) -> tuple[Judgment, MaintenanceStats]:
    complete = (before is not None and previous is not None and before_version is not None
                and previous.records.keys() == before.nodes.keys()
                and previous.arguments.keys() == before.nodes.keys())
    fallback = None
    seed_source = "none"
    search = VisitCounts()
    if mode == "full" or not complete:
        if mode == "incremental":
            fallback = "No complete prior judgment"
        region = graph.nodes.keys()
        retained = Judgment()
    else:
        revision = (before_version, version) if before_version != version else None
        if changes is None or changes.version_change != revision:
            seeds = _affected_seeds(before, graph, before_version, version)
            seed_source = "scan"
        else:
            seeds = changes.seeds()
            seed_source = "changeset"
            if verify_changes:
                scanned = _affected_seeds(before, graph, before_version, version)
                if seeds != scanned:
                    seeds = scanned
                    seed_source = "scan"
                    fallback = "ChangeSet disagrees with graph scan"
        affected, search = affected_region(before, graph, seeds)
        region = affected & graph.nodes.keys()
        unchanged = graph.nodes.keys() - region
        retained = Judgment({key: previous.records[key] for key in unchanged},
                            {key: previous.arguments[key] for key in unchanged})
    result, work = graph._rejudge_nodes(region, version, retained)
    prior = previous.arguments if previous is not None else {}
    empty = LiveArguments()
    count_changes = 0
    for key in region | (prior.keys() - graph.nodes.keys()):
        old, new = prior.get(key, empty), result.arguments.get(key, empty)
        count_changes += int(old.live_support_count != new.live_support_count)
        count_changes += int(old.live_refutation_count != new.live_refutation_count)
    return result, MaintenanceStats(mode, search, work, fallback, count_changes, seed_source)


def _own_basis(record: Record) -> tuple[frozenset[str], frozenset[str]]:
    if record.source_type == "tool":
        call = record.content.get("call_id") if isinstance(record.content, dict) else None
        return frozenset((call or record.source_id,)), frozenset()
    roots = frozenset((record.id,)) if record.status == "VERIFIED" else frozenset()
    return frozenset(), roots


def _project(record: Record, live: LiveArguments, selected: Justification | None,
             has_proof: bool, in_scope: bool) -> Record:
    record = record.model_copy(deep=True)
    if not in_scope:
        return record.model_copy(update={"status": "INVALIDATED", "reason": "Outside current proof scope"})
    if live.refutations:
        if live.support:
            return record.model_copy(update={"status": "CONFLICT", "reason": "Applicable support and refutation"})
        return record.model_copy(update={"status": "REJECTED", "reason": "Refuted by matching evidence"})
    if selected is not None:
        dependencies = sorted(set(selected.dependencies) | set(selected.conditions))
        return record.model_copy(update={"status": "VERIFIED", "reason": "Supported by matching evidence",
                                         "dependency_ids": dependencies, "evidence_ids": list(selected.evidence)})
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
    tool_observations: dict[str, ToolObservation] = field(default_factory=dict)
    seen_receipt_ids: set[str] = field(default_factory=set)
    call_ids: set[str] = field(default_factory=set)
    results: dict[str, AgentResult] = field(default_factory=dict)
    reports: dict[str, AgentResult] = field(default_factory=dict)
    result_events: dict[str, str] = field(default_factory=dict)
    pending_by_receipt: dict[str, set[str]] = field(default_factory=dict)
    processed: dict[str, tuple[str, Disposition]] = field(default_factory=dict)
    no_candidates: dict[str, NoCandidateObservation] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    allow_fixture_inputs: bool = False
    maintenance_mode: MaintenanceMode = "incremental"
    judgments: Judgment | None = None
    use_changeset: bool = False
    local_copy: bool = False
    verify_changeset: bool = False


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
