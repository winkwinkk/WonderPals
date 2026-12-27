"""T2 challenge and review registration over the shared proof graph."""

import re

from backend.agents.mischief.agent import Rectangle
from backend.agents.mischief.schemas import ChallengeCard
from backend.shared.runtime import AgentResult
from backend.shared.state import Claim, DialogueState, Evidence

from .evidence import ConditionRevision, EvidenceContext, Justification, record_id
from .math_claims import match_receipt, parse_proposition


_QUESTION = re.compile(r"周长(?:为)?\s*([1-9][0-9]*)\s*(?:的)?长方形面积一定相同吗[？?](?:请举例并复核[。.]?)?")


def start_question(state: DialogueState, ctx: EvidenceContext, source: str, text: str) -> bool:
    match = _QUESTION.fullmatch(text.strip())
    if match is None or ctx.conditions:
        return False
    perimeter = int(match[1])
    condition = ConditionRevision(record_id(ctx.scope, "condition", "perimeter", source),
                                  "perimeter", perimeter, ctx.version, source)
    ctx.conditions[condition.key] = ctx.condition_history[condition.id] = condition
    ctx.condition_nodes[condition.key] = condition.id
    ctx.graph.add(Evidence(id=condition.id, version=ctx.version, source_type="student", source_id=source,
                           content={"kind": "condition", "key": condition.key, "value": perimeter},
                           status="VERIFIED", reason="Current task premise", dependency_ids=[], evidence_ids=[]))
    q = record_id(ctx.scope, "claim", source, "conjecture")
    ctx.aliases["question"] = q
    ctx.graph.add(Claim(id=q, version=ctx.version, source_type="student", source_id=source,
                        content={"kind": "same_perimeter_implies_same_area", "target_perimeter": perimeter},
                        status="PENDING", reason="Awaiting a counterexample", dependency_ids=[], evidence_ids=[]))
    state.goal = "counterexample"
    state.constraints.update(perimeter=perimeter, require_review="复核" in text, problem_text=text)
    return True


def add_proof(ctx: EvidenceContext, node: str, polarity: str, *, dependencies=(), evidence=(), rule=None) -> None:
    dependencies, evidence = tuple(sorted(set(dependencies))), tuple(sorted(set(evidence)))
    pid = record_id(ctx.scope, "proof", node, polarity, list(dependencies), list(evidence), rule)
    ctx.graph.justify(Justification(pid, node, polarity, dependencies, evidence, rule))


def _wait_for(ctx: EvidenceContext, result: AgentResult, receipt_ids: set[str]) -> bool:
    missing = receipt_ids - ctx.seen_receipt_ids
    for rid in missing:
        ctx.pending_by_receipt.setdefault(rid, set()).add(result.result_id)
    return bool(missing)


def _claim(ctx: EvidenceContext, result: AgentResult, content: dict) -> str:
    rid = record_id(ctx.scope, "artifact", result.version, result.result_id)
    ctx.aliases[result.result_id] = rid
    ctx.graph.add(Claim(id=rid, version=result.version, source_type=result.agent_id, source_id=result.result_id,
                        content=content, status="PENDING", reason="Awaiting matching tool evidence",
                        dependency_ids=[], evidence_ids=[]))
    return rid


def _owned_receipts(ctx: EvidenceContext, result: AgentResult):
    return [ctx.receipts[rid] for rid in result.tool_result_ids
            if rid in ctx.receipts and ctx.receipts[rid].receipt.request_id == result.request_id
            and ctx.receipts[rid].capture.version == result.version]


def challenge(ctx: EvidenceContext, result: AgentResult) -> None:
    card = ChallengeCard.model_validate(result.artifact, strict=True)
    condition = ctx.conditions.get("perimeter")
    request = ctx.requests[result.request_id]
    if (condition is None or condition.version != result.version
            or result.agent_id not in {"mischief", "clever"}
            or request.action != "CHALLENGE" or request.target_id != ctx.aliases.get("question")):
        raise ValueError("Challenge does not belong to the current question")
    if card.constraints.get("perimeter") != condition.value or type(card.constraints.get("perimeter")) is not int:
        raise ValueError("Challenge has different perimeter constraints")
    if len(card.candidates) not in {0, 2}:
        raise ValueError("Challenge needs exactly two proposed rectangles")
    if not card.candidates:
        _claim(ctx, result, {"kind": "challenge_attempt", "card": card.model_dump(mode="json")})
        return
    first, second = [Rectangle.model_validate(row, strict=True) for row in card.candidates]
    target = condition.value
    proposition = {
        "kind": "same_perimeter_counterexample", "target_perimeter": target, "expected": True,
        "first": {"length": first.length, "width": first.width},
        "second": {"length": second.length, "width": second.width}, "unit": condition.unit,
    }
    cid = _claim(ctx, result, {**proposition, "goal_key": "valid_pair"})
    if _wait_for(ctx, result, set(result.tool_result_ids)):
        return
    owned = {x.receipt.tool_result_id: x for x in _owned_receipts(ctx, result)}
    if (len({first.tool_result_id, second.tool_result_id}) != 2
            or not {first.tool_result_id, second.tool_result_id} <= set(card.references)):
        return
    chosen = []
    refuted = False
    for row in (first, second):
        entry = owned.get(row.tool_result_id)
        if entry is None:
            return
        data = {**row.model_dump(exclude={"tool_result_id"}), "kind": "rectangle_metrics", "unit": condition.unit}
        match = match_receipt(parse_proposition(data), entry.receipt, unit=entry.capture.unit)
        if match is None:
            return
        refuted = refuted or match == "refute"
        chosen.append(entry.evidence_id)
    expected = parse_proposition(proposition)
    for rid in sorted(set(card.references) & owned.keys()):
        entry = owned[rid]
        match = match_receipt(expected, entry.receipt, unit=entry.capture.unit)
        if match is None:
            continue
        polarity = "refute" if refuted or match == "refute" else "support"
        add_proof(ctx, cid, polarity, dependencies=(condition.id,),
                  evidence=(*chosen, entry.evidence_id), rule=expected.rule.id)
        return


def review(ctx: EvidenceContext, result: AgentResult, current: dict) -> None:
    artifact = result.artifact
    if set(artifact) != {"target_id", "verdict"} or artifact["verdict"] != "confirmed":
        raise ValueError("Unsupported review artifact")
    target = artifact["target_id"]
    if not isinstance(target, str):
        raise ValueError("Invalid review target")
    target = ctx.aliases.get(target, target)
    request = ctx.requests[result.request_id]
    card = current.get(target)
    if (result.agent_id != "role_model" or request.action != "VERIFY" or request.target_id != target
            or {ctx.aliases.get(ref, ref) for ref in result.references} != {target}
            or card is None or card.version != result.version or card.source_type not in {"mischief", "clever"}
            or not isinstance(card.content, dict) or card.content.get("goal_key") != "valid_pair"):
        raise ValueError("Review must target the card from its own verification request")
    rid = _claim(ctx, result, {"goal_key": "peer_review", "target_id": target})
    if card.status != "VERIFIED" or _wait_for(ctx, result, set(result.tool_result_ids)):
        return
    proposition = parse_proposition({key: value for key, value in card.content.items() if key != "goal_key"})
    original_sources = {current[eid].source_id for eid in card.evidence_ids}
    for entry in sorted(_owned_receipts(ctx, result), key=lambda entry: entry.evidence_id):
        if entry.capture.event_id in original_sources:
            continue
        if match_receipt(proposition, entry.receipt, unit=entry.capture.unit) == "support":
            add_proof(ctx, rid, "support", dependencies=(target,), evidence=(entry.evidence_id,),
                      rule=proposition.rule.id)
            return
