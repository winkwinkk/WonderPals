"""Evidence and correction indicators for the three fixed WonderPals cases."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from backend.knowledge.evidence_query import (
    EvidenceProof, EvidenceQuery, EvidenceReadView, EvidenceRecord, EvidenceVersion, query_evidence,
)
from backend.shared.runtime import SessionSnapshot


Mode = Literal["formal", "fixture"]
Outcome = Literal["complete", "missing", "invalid", "untraceable"]
KEY_JUDGMENTS = {
    "T2": ("target_perimeter", "valid_pair", "refuted_conjecture", "independent_review"),
    "T3": ("original_calculation", "revised_conditions", "old_calculation_invalidated",
           "revised_calculation", "revised_review"),
    "T4": ("refuted_assertion", "correct_answer", "correction"),
}


@dataclass(frozen=True)
class Finding:
    key: str
    outcome: Outcome
    record_id: str | None = None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceMetrics:
    case: str
    mode: Mode
    findings: tuple[Finding, ...]

    @property
    def total(self) -> int:
        return len(KEY_JUDGMENTS[self.case])

    @property
    def complete(self) -> int:
        return sum(item.outcome == "complete" for item in self.findings)

    @property
    def rate(self) -> float:
        return self.complete / self.total


@dataclass(frozen=True)
class CorrectionMetrics:
    mode: Mode
    error_identified: Finding
    trusted_refutation: Finding
    correct_replacement: Finding
    premature_completion: bool | None
    wrong_in_final_proof: bool | None
    delivery: Finding


@dataclass(frozen=True)
class RevisionMetrics:
    mode: Mode
    invalidation: Finding
    length_retained: Finding
    rules_retained: Finding
    recalculation: Finding
    review: Finding


def _versions(view: EvidenceReadView, mode: Mode) -> tuple[EvidenceVersion, list[EvidenceVersion]]:
    if mode not in {"formal", "fixture"}:
        raise ValueError("Unknown evidence evaluation mode")
    result = query_evidence(view.session_id, view, EvidenceQuery(include_history=True))
    return result.versions[-1], result.versions[:-1]


def _index(version: EvidenceVersion | None) -> dict[str, EvidenceRecord]:
    return {item.id: item for item in version.records} if version else {}


def _find(records: dict[str, EvidenceRecord], **fields) -> EvidenceRecord | None:
    return next((item for item in records.values()
                 if all(item.content.get(key) == value for key, value in fields.items())), None)


def _issues(key: str, item: EvidenceRecord, problems: list[tuple[Outcome, str]]) -> Finding:
    priority = ("invalid", "untraceable", "missing")
    outcome = next((label for label in priority if any(kind == label for kind, _ in problems)), "complete")
    return Finding(key, outcome, item.id, tuple(dict.fromkeys(reason for _, reason in problems)))


def _walk(records: dict[str, EvidenceRecord], item: EvidenceRecord, proof: EvidenceProof | None,
          mode: Mode) -> tuple[list[tuple[Outcome, str]], dict[str, str]]:
    problems, calls = [], {}
    done, visiting = set(), set()
    stack = [(item.id, False)]
    while stack:
        key, leaving = stack.pop()
        if leaving:
            visiting.remove(key)
            done.add(key)
            continue
        if key in visiting:
            problems.append(("invalid", f"cyclic dependency: {key}"))
            continue
        if key in done:
            continue
        record = records.get(key)
        if record is None:
            problems.append(("missing", f"missing dependency: {key}"))
            continue
        if record.version != item.version or (key != item.id and record.status != "VERIFIED"):
            problems.append(("invalid", f"inapplicable dependency: {key}"))
            continue
        if record.source.type in {"tool", "student", "experiment", "mischief", "role_model", "clever"}:
            if not record.source.event_id:
                problems.append(("untraceable", f"source event unavailable: {key}"))
        elif record.source.type not in {"rule", "delivery"}:
            problems.append(("untraceable", f"unsupported source: {key}"))
        if record.source.type == "delivery":
            if not record.source.event_id and not (mode == "fixture" and record.content.get("fixture_only")):
                problems.append(("untraceable", f"delivery source event unavailable: {key}"))
        if record.source.type == "tool":
            tool = record.tool
            if tool is None:
                problems.append(("untraceable", f"tool receipt unavailable: {key}"))
            elif tool.mode == "mcp_stdio" or (mode == "fixture" and tool.mode == "mock"):
                calls[tool.call_id] = tool.tool_name
            else:
                problems.append(("invalid", f"tool provenance {tool.mode} is excluded: {key}"))

        selected = proof if key == item.id else next((p for p in record.proofs if p.selected), None)
        parents = set(record.dependency_ids) | set(record.evidence_ids)
        if selected:
            parents.update((*selected.dependency_ids, *selected.evidence_ids, *selected.condition_ids))
        elif (record.live_support_count or record.live_refutation_count or record.kind == "claim"):
            problems.append(("missing", f"effective justification unavailable: {key}"))
        visiting.add(key)
        stack.append((key, True))
        stack.extend((parent, False) for parent in sorted(parents, reverse=True))
    return problems, calls


def _judge(key: str, records: dict[str, EvidenceRecord], item: EvidenceRecord | None, mode: Mode,
           *, status="VERIFIED", tools: tuple[str, ...] = ()) -> Finding:
    if item is None:
        return Finding(key, "missing", reasons=("required judgment not found",))
    if item.status != status:
        outcome = "missing" if item.status == "PENDING" else "invalid"
        return Finding(key, outcome, item.id, (f"expected {status}, observed {item.status}",))
    if status == "REJECTED":
        proofs = [proof for proof in item.proofs if proof.polarity == "refute"]
        if not proofs:
            return Finding(key, "missing", item.id, ("no effective refutation recorded",))
    else:
        proofs = [next((proof for proof in item.proofs if proof.selected), None)]
    attempts = []
    for proof in proofs:
        problems, calls = _walk(records, item, proof, mode)
        for name, count in (Counter(tools) - Counter(calls.values())).items():
            problems.append(("missing", f"missing {count} distinct trusted {name} call(s)"))
        if not problems:
            return Finding(key, "complete", item.id)
        attempts.extend(problems)
    return _issues(key, item, attempts)


def _condition(key, records, item, mode, valid, reason):
    finding = _judge(key, records, item, mode)
    if finding.outcome == "complete" and not valid:
        return Finding(key, "invalid", item.id, (reason,))
    return finding


def _review(key, records, review, target, mode, tool_name):
    finding = _judge(key, records, review, mode, tools=(tool_name, tool_name))
    if finding.outcome != "complete":
        return finding
    selected = next((proof for proof in review.proofs if proof.selected), None)
    target_proof = next((proof for proof in target.proofs if proof.selected), None) if target else None
    _, old_calls = _walk(records, target, target_proof, mode) if target else ([], {})
    review_calls = {records[ref].tool.call_id for ref in selected.evidence_ids
                    if ref in records and records[ref].tool} if selected else set()
    if (not target or not selected or review.content.get("target_id") != target.id
            or selected.independent_of != target.id or not (review_calls - old_calls.keys())):
        return Finding(key, "invalid", review.id, ("review lacks independent evidence tied to the same target",))
    return finding


def _t2(records, mode):
    cards = [item for item in records.values() if item.content.get("goal_key") == "valid_pair"
             and item.content.get("target_perimeter") == 16 and item.content.get("expected") is True]
    reviews = {item.content.get("target_id"): item for item in records.values() if item.content.get("goal_key") == "peer_review"}
    card = min(cards, key=lambda item: (item.status != "VERIFIED", item.id not in reviews, item.id), default=None)
    review = reviews.get(card.id) if card else None
    tool = "verify_same_perimeter_counterexample"
    return (
        _judge("target_perimeter", records, _find(records, kind="condition", key="perimeter", value=16), mode),
        _judge("valid_pair", records, card, mode, tools=("rectangle_metrics", "rectangle_metrics", tool)),
        _judge("refuted_conjecture", records, _find(records, kind="same_perimeter_implies_same_area", target_perimeter=16),
               mode, status="REJECTED", tools=(tool,)),
        _review("independent_review", records, review, card, mode, tool),
    )


def _calculation(records, *, perimeter, width, area):
    return _find(records, goal_key="calculation", kind="rectangle_from_perimeter", length=6, perimeter=perimeter,
                 width=width, area=area)


def _invalidation(old: dict[str, EvidenceRecord], initial: EvidenceRecord | None, before: Finding) -> Finding:
    key = "old_calculation_invalidated"
    if before.outcome != "complete" or initial is None:
        return Finding(key, before.outcome, before.record_id, before.reasons)
    perimeter = _find(old, kind="condition", key="perimeter", value=20)
    measurements = {old[ref].content.get("kind"): old[ref] for ref in initial.dependency_ids if ref in old}
    review = _find(old, goal_key="checked", target_id=initial.id)
    targets = [initial, perimeter, measurements.get("width"), measurements.get("area")]
    if review and review.status == "VERIFIED":
        targets.append(review)
    refs = {ref for item in targets if item for ref in item.evidence_ids}
    targets.extend(old.get(ref) for ref in sorted(refs))
    if any(item is None for item in targets):
        return Finding(key, "missing", initial.id, ("old condition, calculation or a necessary premise is missing",))
    missed = tuple(item.id for item in targets
                   if item.current_status != "INVALIDATED" or not item.affected_by_revision)
    if missed:
        return Finding(key, "invalid", initial.id, tuple(f"old dependency was not invalidated: {ref}" for ref in missed))
    return Finding(key, "complete", initial.id)


def _revision(current, history, mode):
    records = _index(current)
    version_one = next((version for version in (*history, current) if version.version == 1), None)
    old = _index(version_one)
    initial = _calculation(old, perimeter=20, width=4, area=24)
    revised = _calculation(records, perimeter=24, width=6, area=36)
    length = _find(records, kind="condition", key="length", value=6)
    perimeter = _find(records, kind="condition", key="perimeter", value=24)
    original_length = _find(old, kind="condition", key="length", value=6)
    review = _find(records, goal_key="checked", target_id=revised.id) if revised else None
    tool = "rectangle_from_perimeter"
    before = _judge("original_calculation", old, initial, mode, tools=(tool,))
    invalidation = _invalidation(old, initial, before)
    retained = _condition("length_retained", records, length, mode,
                          current.version > 1 and length and original_length and length.source == original_length.source
                          and length.content.get("revision_id") == original_length.content.get("revision_id"),
                          "current length does not retain the original condition source")
    formulas = {"width = perimeter // 2 - length", "area = length * width"}
    old_rules = {(item.content.get("formula"), item.source.id) for item in old.values()
                 if item.status == "VERIFIED" and item.content.get("formula") in formulas}
    new_rules = {(item.content.get("formula"), item.source.id) for item in records.values()
                 if item.status == "VERIFIED" and item.content.get("formula") in formulas}
    rules = (Finding("rules_retained", "complete")
             if current.version > 1 and old_rules == new_rules and len(old_rules) == len(formulas)
             else Finding("rules_retained", "missing", reasons=("rule projections or their sources differ",)))
    new_calc = _judge("revised_calculation", records, revised, mode, tools=(tool,))
    new_review = _review("revised_review", records, review, revised, mode, tool)
    revision = RevisionMetrics(mode, invalidation, retained, rules, new_calc, new_review)
    condition = _judge("revised_conditions", records, perimeter, mode)
    if condition.outcome == "complete":
        matched_length = _judge("revised_length", records, length, mode)
        if matched_length.outcome != "complete":
            condition = Finding(condition.key, matched_length.outcome, condition.record_id, matched_length.reasons)
    return (before, condition, invalidation, new_calc, new_review), revision


def _t4(records, mode):
    operands = {"kind": "decimal_compare", "left": "0.35", "right": "0.4"}
    bad = _find(records, **operands, op="gt", assertion=True)
    answer = _find(records, **operands, op="lt", goal_key="answer")
    correction = _find(records, **operands, op="lt", goal_key="correction", corrects=bad.id) if bad else None
    tool = ("compare_decimal",)
    findings = (_judge("refuted_assertion", records, bad, mode, status="REJECTED", tools=tool),
                _judge("correct_answer", records, answer, mode, tools=tool),
                _judge("correction", records, correction, mode, tools=tool))
    return findings, bad, correction


def evidence_completeness(case: str, view: EvidenceReadView, *, mode: Mode = "formal") -> EvidenceMetrics:
    """Score the predefined case judgments even when a run has not produced them."""
    if case not in KEY_JUDGMENTS:
        raise ValueError("Unknown WonderPals evaluation case")
    current, history = _versions(view, mode)
    records = _index(current)
    if case == "T2":
        findings = _t2(records, mode)
    elif case == "T3":
        findings, _ = _revision(current, history, mode)
    else:
        findings, _, _ = _t4(records, mode)
    return EvidenceMetrics(case, mode, findings)


def evaluate_revision(view: EvidenceReadView, *, mode: Mode = "formal") -> RevisionMetrics:
    current, history = _versions(view, mode)
    _, metrics = _revision(current, history, mode)
    return metrics


def _wrong_in_proof(snapshot: SessionSnapshot, records: dict[str, EvidenceRecord], wrong_id: str) -> bool | None:
    if snapshot.control_decision.status != "COMPLETED" or not snapshot.control_decision.evidence_ids:
        return None
    pending = list(snapshot.control_decision.evidence_ids)
    checked, missing = set(), False
    while pending:
        key = pending.pop()
        if key == wrong_id:
            return True
        if key in checked:
            continue
        checked.add(key)
        record = records.get(key)
        if record is None:
            missing = True
        else:
            pending.extend((*record.dependency_ids, *record.evidence_ids))
    return None if missing else False


def evaluate_correction(view: EvidenceReadView, trace: Sequence[SessionSnapshot] = (), *,
                        trace_complete: bool = False, mode: Mode = "formal") -> CorrectionMetrics:
    """Assess T4 using recorded control decisions. Unknown chronology remains None."""
    current, _ = _versions(view, mode)
    records = _index(current)
    (refutation, answer, replacement), bad, correction = _t4(records, mode)
    identified = (Finding("error_identified", "complete", bad.id) if bad else
                  Finding("error_identified", "missing", reasons=("the injected claim was not registered",)))
    if replacement.outcome == "complete" and answer.outcome != "complete":
        replacement = Finding("correction", answer.outcome, replacement.record_id, answer.reasons)
    premature, observed_unresolved = None, False
    snapshot = view.snapshot
    for frame in trace:
        if (frame.run_id != snapshot.run_id or frame.state.task_id != snapshot.state.task_id
                or frame.state.version != current.version or frame.control_decision.version != current.version):
            raise ValueError("Correction trace belongs to another run, task or version")
        prior = {item.id: item for item in frame.state.claims}
        unresolved = correction is None or correction.id not in prior or prior[correction.id].status != "VERIFIED"
        observed_unresolved |= bad is not None and bad.id in prior and unresolved
        if unresolved and frame.control_decision.status == "COMPLETED":
            premature = True
    if (premature is None and trace_complete and observed_unresolved and trace
            and trace[-1].state == snapshot.state and trace[-1].control_decision == snapshot.control_decision):
        premature = False
    propagated = _wrong_in_proof(snapshot, records, bad.id) if bad else None
    delivery = next((item for item in records.values() if correction and item.content.get("goal_key") == "delivered"
                     and correction.id in item.dependency_ids), None)
    delivered = _judge("delivery", records, delivery, mode, tools=("compare_decimal",))
    return CorrectionMetrics(mode, identified, refutation, replacement, premature, propagated, delivered)
