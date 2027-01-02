"""Read committed EIEM evidence without rejudging claims or opening runtime logs."""

import re
from collections import deque
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue, PositiveInt, model_validator

from backend.shared.common import AgentId, Contract
from backend.shared.runtime import SessionSnapshot, ToolResult
from backend.shared.state import Claim

from .evidence import Capture, CaptureMode, EvidenceContext, LiveArguments, Record, RevisionAudit, TrustedReceipt, record_id
from .math_claims import canonical_json

Status = Literal["PENDING", "VERIFIED", "REJECTED", "CONFLICT", "INVALIDATED"]


@dataclass(frozen=True)
class EvidenceReadView:
    """A snapshot and ledger obtained together by the authorized session reader.

    ledger_revision is the EIEM revision saved alongside the snapshot. It is
    distinct from the session store's own revision counter.
    """

    session_id: str
    snapshot: SessionSnapshot
    context: EvidenceContext
    ledger_revision: int


class EvidenceUnavailable(ValueError):
    """The session reader did not supply a coherent, attributable view."""


class EvidenceQuery(Contract):
    version: PositiveInt | None = None
    claim_id: str | None = None
    evidence_id: str | None = None
    status: Status | None = None
    include_history: bool = False

    @model_validator(mode="after")
    def one_record_filter(self):
        if self.claim_id is not None and self.evidence_id is not None:
            raise ValueError("Choose either claim_id or evidence_id")
        return self


class EvidenceSource(Contract):
    type: str
    id: str
    event_id: str | None = None
    event_type: Literal["USER_INPUT", "USER_CONSTRAINT_CHANGED", "AGENT_RESULT", "TOOL_RESULT"] | None = None
    agent_id: AgentId | None = None
    request_id: str | None = None


class ToolTrace(Contract):
    mode: CaptureMode
    outcome: Literal["evidence", "direct_only", "failed"]
    tool_name: str
    tool_result_id: str
    request_id: str
    agent_id: AgentId
    event_id: str
    call_id: str
    version: PositiveInt
    arguments: dict[str, JsonValue]
    result: dict[str, JsonValue] | None


class EvidenceProof(Contract):
    id: str
    polarity: Literal["support", "refute"]
    selected: bool
    dependency_ids: list[str]
    evidence_ids: list[str]
    condition_ids: list[str]
    rule_id: str | None
    independent_of: str | None


class EvidenceRecord(Contract):
    id: str
    kind: Literal["claim", "evidence"]
    version: PositiveInt
    status: Status
    current_status: Status | None
    reason: str
    invalidation_reason: str | None
    affected_by_revision: bool
    content: dict[str, JsonValue]
    source: EvidenceSource
    dependency_ids: list[str]
    evidence_ids: list[str]
    live_support_count: int | None
    live_refutation_count: int | None
    proofs: list[EvidenceProof]
    tool: ToolTrace | None = None


class EvidenceVersion(Contract):
    version: PositiveInt
    superseded_by_event_id: str | None
    root_ids: list[str]
    records: list[EvidenceRecord]
    missing_ids: list[str]
    cycle_detected: bool
    tool_observations: list[ToolTrace]


class EvidenceResponse(Contract):
    session_id: str
    run_id: str
    task_id: str
    current_version: PositiveInt
    available_versions: list[PositiveInt]
    versions: list[EvidenceVersion]


_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_DIMENSIONS = {"length", "width", "perimeter", "area"}
_TOOLS = {
    "compare_decimal", "equivalent_decimal", "rectangle_metrics", "rectangle_from_perimeter",
    "verify_same_perimeter_counterexample",
}
_LABELS = {
    "kind": {"decimal_compare", "decimal_equivalent", "decimal_operands", "decimal_equivalence_operands",
             "condition", "rule", "width", "perimeter", "area",
             "rectangle_metrics", "rectangle_from_perimeter", "same_perimeter_counterexample",
             "same_perimeter_implies_same_area", "counterexample_result", "calculation_result", "equivalence_result",
             "comparison_result"},
    "rule": {"trailing_zeros", "numeric_equivalence", "not_equivalent"},
    "op": {"lt", "eq", "gt"},
    "key": {"length", "width", "perimeter", "area"},
    "goal_key": {"valid_pair", "peer_review", "calculation", "checked", "answer", "correction", "delivered"},
    "formula": {"width = perimeter // 2 - length", "area = length * width", "perimeter = 2 * (length + width)"},
    "unit": {"毫米", "厘米", "分米", "米"},
    "reason": {"perimeter_mismatch", "equal_area", "different_areas"},
}
_REASONS = {
    "Outside current proof scope", "Applicable support and refutation", "Refuted by matching evidence",
    "Supported by matching evidence", "A necessary premise is unavailable", "Current task premise",
    "Awaiting a counterexample", "Awaiting matching tool evidence", "Current decimal operands",
    "Awaiting comparison evidence", "Awaiting a scoped comparison receipt", "Applicable task premise",
    "Applicable integer rectangle rule", "Validated tool receipt", "Awaiting card proof", "Awaiting calculation proof",
    "Awaiting answer proof",
}


def _math_fields(value: JsonValue) -> dict[str, JsonValue]:
    """Project the typed math fields. Raw messages, diagnoses and arbitrary keys stay private."""
    if not isinstance(value, dict):
        return {}
    fields = {key: value[key] for key in _DIMENSIONS | {
        "value", "target_perimeter", "first_length", "first_width", "second_length", "second_width",
        "introduced_version",
    } if key in value and type(value[key]) is int and value[key] > 0}
    for key in ("left", "right"):
        text = value.get(key)
        if isinstance(text, str) and _DECIMAL.fullmatch(text):
            fields[key] = text
    for key, labels in _LABELS.items():
        label = value.get(key)
        if isinstance(label, str) and label in labels:
            fields[key] = label
    for key in ("expected", "equivalent", "matches_target_perimeter", "areas_differ", "is_counterexample",
                "fixture_only", "assertion"):
        if type(value.get(key)) is bool:
            fields[key] = value[key]
    for key in ("first", "second"):
        sides = value.get(key)
        if isinstance(sides, dict):
            fields[key] = {k: sides[k] for k in _DIMENSIONS if type(sides.get(k)) is int and sides[k] > 0}
    comparison = value.get("comparison")
    if type(comparison) is int and comparison in {-1, 0, 1}:
        fields["comparison"] = comparison
    return fields


def _records_for(view: EvidenceReadView, session_id: str) -> dict[str, Record]:
    snapshot, context = view.snapshot, view.context
    state = snapshot.state
    if (view.session_id != session_id or context.scope != (snapshot.run_id, state.task_id)
            or context.version != state.version or view.ledger_revision != context.revision
            or snapshot.control_decision.version != state.version
            or (snapshot.last_schedule is not None and snapshot.last_schedule.version != state.version)):
        raise EvidenceUnavailable("Session scope or ledger revision does not match")
    records = {record.id: record for record in (*state.claims, *state.evidence)}
    if context.judgments is None:
        coherent = not (records or context.graph.nodes)
    else:
        coherent = records == context.judgments.records
    if not coherent or len(records) != len(state.claims) + len(state.evidence):
        raise EvidenceUnavailable("Snapshot does not match the ledger's public evidence")
    return records


def _tool_trace(view: EvidenceReadView, capture: Capture, receipt: ToolResult,
                outcome: Literal["evidence", "direct_only", "failed"]) -> ToolTrace:
    request = view.context.requests.get(capture.request_id)
    if (request is None or capture.scope != view.context.scope or receipt.request_id != capture.request_id
            or receipt.source_event_id != capture.event_id or request.request_id != capture.request_id
            or request.session_id != view.session_id or (request.run_id, request.task_id) != capture.scope
            or request.version != capture.version):
        raise EvidenceUnavailable("Tool source does not belong to this session and task")
    known_tool = receipt.tool_name in _TOOLS
    return ToolTrace(mode=capture.mode, outcome=outcome, tool_name=receipt.tool_name if known_tool else "unknown",
                     tool_result_id=receipt.tool_result_id, request_id=capture.request_id, agent_id=request.agent_id,
                     event_id=capture.event_id, call_id=capture.call_id, version=capture.version,
                     arguments=_math_fields(receipt.arguments) if known_tool else {},
                     result=_math_fields(receipt.result) if known_tool and outcome != "failed" else None)


def _source(view: EvidenceReadView, record: Record, receipt_index: dict[str, TrustedReceipt],
            revisions: set[str]) -> tuple[EvidenceSource, ToolTrace | None]:
    context = view.context
    source = EvidenceSource(type=record.source_type, id=record.source_id)
    entry = receipt_index.get(record.id)
    if entry is not None:
        if (record.source_type != "tool" or record.version != entry.capture.version
                or record.source_id != entry.capture.event_id or entry.receipt.error is not None
                or not isinstance(entry.receipt.result, dict) or not entry.capture.call_id
                or entry.capture.call_id not in context.call_ids
                or entry.evidence_id != record_id(context.scope, "receipt", record.version, entry.capture.call_id)
                or not (entry.capture.mode == "mcp_stdio"
                        or (context.allow_fixture_inputs and entry.capture.mode == "mock"))):
            raise EvidenceUnavailable("Evidence source and tool capture do not match")
        tool = _tool_trace(view, entry.capture, entry.receipt, "evidence")
        return EvidenceSource(type="tool", id=record.source_id, event_id=tool.event_id, event_type="TOOL_RESULT",
                              agent_id=tool.agent_id, request_id=tool.request_id), tool
    if record.source_type in {"role_model", "mischief", "clever"}:
        result = context.results.get(record.source_id)
        request = context.requests.get(result.request_id) if result else None
        if (request is None or request.session_id != view.session_id or request.version != record.version
                or request.agent_id != record.source_type or (request.run_id, request.task_id) != context.scope):
            raise EvidenceUnavailable("Agent source does not belong to this session and task")
        return EvidenceSource(type=record.source_type, id=record.source_id, agent_id=request.agent_id,
                              request_id=request.request_id, event_id=context.result_events.get(record.source_id),
                              event_type="AGENT_RESULT"), None
    if record.source_type in {"student", "experiment"} and record.source_id in context.processed:
        return EvidenceSource(type=record.source_type, id=record.source_id, event_id=record.source_id,
                              event_type="USER_CONSTRAINT_CHANGED" if record.source_id in revisions
                              else "USER_INPUT"), None
    if (record.source_type == "delivery" and isinstance(record.content, dict)
            and record.content.get("kind") in {"counterexample_result", "calculation_result", "equivalence_result",
                                               "comparison_result"}):
        message_id = record.source_id
        saved = [message for message in view.snapshot.messages if message.get("message_id") == message_id]
        if (len(saved) != 1 or saved[0].get("source") != "delivery"
                or type(saved[0].get("version")) is not int or saved[0]["version"] != record.version
                or any(saved[0].get(key) != record.content.get(key)
                       for key in ("kind", "message_id", "target_id", "review_id", "result_id", "correction_ids"))
                or context.processed.get(message_id) != (canonical_json(saved[0]), "accepted")
                or record.id != record_id(context.scope, "delivery", record.version, message_id)):
            raise EvidenceUnavailable("Delivery is not backed by a committed message")
        return EvidenceSource(type="delivery", id=message_id, event_id=message_id), None
    return source, None


def _project_proofs(view: EvidenceReadView, record: Record,
                    live: LiveArguments | None) -> tuple[list[EvidenceProof], set[str]]:
    if live is None:
        return [], set()
    graph = view.context.graph
    selected = min(live.support) if record.status == "VERIFIED" and live.support else None
    proofs, missing = [], set()
    for proof_id in sorted(live.support | live.refutations):
        proof = graph.justifications.get(proof_id)
        if proof is None and record.version < view.context.version:
            proof = graph.archived_justifications.get(proof_id)
        polarity = "support" if proof_id in live.support else "refute"
        if proof is None or proof.conclusion != record.id or proof.polarity != polarity:
            missing.add(proof_id)
            continue
        proofs.append(EvidenceProof(id=proof_id, polarity=proof.polarity, selected=proof_id == selected,
                                    dependency_ids=list(proof.dependencies), evidence_ids=list(proof.evidence),
                                    condition_ids=list(proof.conditions), rule_id=proof.rule_id,
                                    independent_of=proof.independent_of))
    return proofs, missing


def _has_cycle(edges: dict[str, set[str]]) -> bool:
    incoming = dict.fromkeys(edges, 0)
    for parents in edges.values():
        for parent in parents & incoming.keys():
            incoming[parent] += 1
    ready = deque(key for key, count in incoming.items() if count == 0)
    remaining = len(incoming)
    while ready:
        remaining -= 1
        for parent in edges[ready.popleft()] & incoming.keys():
            incoming[parent] -= 1
            if incoming[parent] == 0:
                ready.append(parent)
    return remaining != 0


def _trace(view: EvidenceReadView, records: dict[str, Record], roots: list[str],
           arguments: dict[str, LiveArguments] | None, current: dict[str, Record], audit: RevisionAudit | None,
           receipt_index: dict[str, TrustedReceipt], revisions: set[str]) -> tuple[list[EvidenceRecord], list[str], bool]:
    queue = deque(roots)
    seen, missing, edges, output = set(), set(), {}, []
    while queue:
        key = queue.popleft()
        if key in seen:
            continue
        seen.add(key)
        node = records.get(key)
        if node is None:
            missing.add(key)
            continue
        live = arguments.get(key) if arguments is not None else None
        proofs, missing_proofs = _project_proofs(view, node, live)
        missing.update(missing_proofs)
        parents = set(node.dependency_ids) | set(node.evidence_ids)
        for proof in proofs:
            parents.update((*proof.dependency_ids, *proof.evidence_ids, *proof.condition_ids))
        edges[key] = parents
        queue.extend(parents - seen)
        source, tool = _source(view, node, receipt_index, revisions)
        current_status = current[key].status if key in current else None
        affected = audit is not None and key in audit.affected_ids
        invalidation = None
        if current_status == "INVALIDATED":
            if node.status == "INVALIDATED" or audit is None:
                invalidation = "Outside current proof scope"
            else:
                invalidation = "Condition changed" if affected else "Superseded version projection"
        content = _math_fields(node.content)
        if isinstance(node.content, dict):
            for field in ("target_id", "corrects", "revision_id"):
                ref = node.content.get(field)
                if isinstance(ref, str) and (ref in records or ref in view.context.condition_history):
                    content[field] = ref
            if source.type == "delivery" and source.event_id is not None:
                for field in ("message_id", "review_id", "result_id"):
                    if field in node.content:
                        content[field] = node.content[field]
                if "correction_ids" in node.content:
                    content["correction_ids"] = list(node.content["correction_ids"])
        output.append(EvidenceRecord(id=key, kind="claim" if isinstance(node, Claim) else "evidence",
            version=node.version, status=node.status, current_status=current_status,
            reason=node.reason if node.reason in _REASONS else node.status, invalidation_reason=invalidation,
            affected_by_revision=affected, content=content, source=source, dependency_ids=list(node.dependency_ids),
            evidence_ids=list(node.evidence_ids), live_support_count=len(live.support) if live is not None else None,
            live_refutation_count=len(live.refutations) if live is not None else None, proofs=proofs, tool=tool))
    return sorted(output, key=lambda record: record.id), sorted(missing), _has_cycle(edges)


def query_evidence(session_id: str, view: EvidenceReadView, query: EvidenceQuery) -> EvidenceResponse:
    current = _records_for(view, session_id)
    context = view.context
    available = sorted({context.version, *context.version_history})
    if query.version is not None and query.version not in available:
        raise KeyError("Evidence version not found")
    versions = ([query.version] if query.version is not None else
                available if query.include_history else [context.version])
    receipt_index = {entry.evidence_id: entry for entry in context.receipts.values()}
    revisions = {audit.source_event_id for audit in context.version_history.values()}
    selected = []
    record_id = query.claim_id or query.evidence_id
    for version in versions:
        audit = context.version_history.get(version) if version != context.version else None
        if audit is not None:
            history = audit.snapshot
            if (history.version != version or history.task_id != context.scope[1] or version >= context.version):
                raise EvidenceUnavailable("Historical snapshot does not belong to this task and version")
            records = {item.id: item for item in (*history.claims, *history.evidence) if item.version == version}
            arguments = audit.arguments
        else:
            records = {key: item for key, item in current.items() if item.version == version}
            arguments = context.judgments.arguments if context.judgments is not None else {}
        roots = sorted(key for key, item in records.items()
                       if (query.status is None or item.status == query.status)
                       and (record_id is None or (key == record_id and isinstance(item, Claim) == bool(query.claim_id))))
        if record_id is not None and not roots:
            continue
        trace, missing, cyclic = _trace(view, records, roots, arguments, current, audit, receipt_index, revisions)
        observations = [] if record_id is not None or query.status is not None else [
            _tool_trace(view, item.capture, item.receipt, "failed" if item.failed else "direct_only")
            for _, item in sorted(context.tool_observations.items()) if item.capture.version == version
        ]
        selected.append(EvidenceVersion(version=version, superseded_by_event_id=audit.source_event_id if audit else None,
            root_ids=roots, records=trace, missing_ids=missing, cycle_detected=cyclic, tool_observations=observations))
    if not selected:
        raise KeyError("Evidence record not found in the selected versions")
    return EvidenceResponse(session_id=session_id, run_id=view.snapshot.run_id, task_id=context.scope[1],
                            current_version=context.version, available_versions=available, versions=selected)
