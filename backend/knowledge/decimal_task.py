"""T4 decimal comparison and correction over scoped tool receipts."""

import re

from backend.shared.runtime import AgentResult, DialogueEvent
from backend.shared.state import Claim, DialogueState, Evidence

from .counterexamples import _claim, _owned_receipts, _track_missing_receipts, add_proof
from .evidence import EvidenceContext, TrustedReceipt, record_id
from .math_claims import COMPARE, match_receipt, parse_proposition

_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_QUESTION = re.compile(rf"比较\s*({_NUMBER})\s*和\s*({_NUMBER})\s*的大小[。.]?")
_ASSERTION = re.compile(
    rf"(?:[0-9]+\s*[<>＝=＜＞]\s*[0-9]+\s*[，,]\s*所以\s*)?"
    rf"({_NUMBER})\s*([<>＝=＜＞])\s*({_NUMBER})\s*[。.]?"
)
_OPERATORS = {"<": "lt", "＜": "lt", "=": "eq", "＝": "eq", ">": "gt", "＞": "gt"}
_FROM_RESULT = {-1: "lt", 0: "eq", 1: "gt"}
_FIELDS = ("kind", "left", "right", "op")


def start_comparison(state: DialogueState, ctx: EvidenceContext, event_id: str, text: str) -> bool:
    match = _QUESTION.fullmatch(text.strip())
    if not match or ctx.aliases:
        return False
    left, right = match.groups()
    question = record_id(ctx.scope, "decimal-operands", event_id)
    ctx.aliases["question"] = question
    ctx.graph.add(Evidence(id=question, version=ctx.version, source_type="student", source_id=event_id,
                           content={"kind": "decimal_operands", "left": left, "right": right},
                           status="VERIFIED", reason="Current decimal operands", dependency_ids=[], evidence_ids=[]))
    state.goal = "qa"
    state.constraints.update(left=left, right=right, problem_text=text)
    return True


def operand_id(ctx: EvidenceContext, arguments: dict) -> str | None:
    key = ctx.aliases.get("question")
    question = ctx.graph.nodes.get(key)
    if (question is not None and question.version == ctx.version and isinstance(question.content, dict)
            and question.content.get("kind") == "decimal_operands"
            and all(arguments.get(side) == question.content[side] for side in ("left", "right"))):
        return key
    return None


def register_assertion(ctx: EvidenceContext, event: DialogueEvent, text: str) -> None:
    match = _ASSERTION.fullmatch(text.strip())
    if match is None:
        raise ValueError("Unsupported decimal comparison assertion")
    left, relation, right = match.groups()
    data = {"kind": "decimal_compare", "left": left, "right": right, "op": _OPERATORS[relation]}
    _require_comparison(ctx, data)
    ctx.graph.add(Claim(id=record_id(ctx.scope, "decimal-assertion", ctx.version, event.event_id),
                        version=ctx.version, source_type=event.source, source_id=event.event_id,
                        content={**data, "assertion": True, "text": text}, status="PENDING",
                        reason="Awaiting comparison evidence", dependency_ids=[], evidence_ids=[]))


def _require_comparison(ctx: EvidenceContext, data: dict):
    proposition = parse_proposition(data)
    operands = operand_id(ctx, proposition.arguments)
    if proposition.rule != COMPARE or operands is None:
        raise ValueError("Expected a comparison of the current decimal operands in order")
    return proposition, operands


def _publish_math_answer(ctx: EvidenceContext, operands: str, entry: TrustedReceipt) -> str:
    receipt = entry.receipt
    op = _FROM_RESULT[receipt.result["comparison"]]
    key = record_id(ctx.scope, "decimal-answer", ctx.version, operands, op)
    ctx.graph.add(Claim(id=key, version=ctx.version, source_type="rule", source_id=COMPARE.id,
                        content={"kind": "decimal_compare", **receipt.arguments, "op": op, "goal_key": "answer"},
                        status="PENDING", reason="Awaiting a scoped comparison receipt",
                        dependency_ids=[], evidence_ids=[]))
    add_proof(ctx, key, "support", conditions=(operands,), evidence=(entry.evidence_id,), rule=COMPARE.id)
    return key


def ground_assertions(ctx: EvidenceContext) -> None:
    assertions = [node for node in ctx.graph.nodes.values() if isinstance(node, Claim)
                  and node.version == ctx.version and isinstance(node.content, dict)
                  and node.content.get("assertion") is True]
    for node in assertions:
        proposition, operands = _require_comparison(ctx, {key: node.content[key] for key in _FIELDS})
        for entry in ctx.receipts.values():
            request = ctx.requests[entry.receipt.request_id]
            if entry.capture.version != ctx.version or request.request_id in ctx.revoked_requests:
                continue
            if (request.agent_id, request.action, request.target_id) not in {
                ("clever", "EXPLAIN", operands), ("role_model", "VERIFY", node.id),
            }:
                continue
            relation = match_receipt(proposition, entry.receipt, unit=entry.capture.unit)
            if relation is not None:
                add_proof(ctx, node.id, relation, conditions=(operands,), evidence=(entry.evidence_id,),
                          rule=COMPARE.id)
                if relation == "refute":
                    _publish_math_answer(ctx, operands, entry)


def comparison(ctx: EvidenceContext, result: AgentResult) -> None:
    request = ctx.requests[result.request_id]
    proposition, operands = _require_comparison(ctx, result.artifact)
    if (request.agent_id, request.action, request.target_id) != ("clever", "EXPLAIN", operands):
        raise ValueError("Comparison must belong to the active question")
    claim = _claim(ctx, result, {**result.artifact, "goal_key": "answer"})
    _track_missing_receipts(ctx, result)
    for entry in _owned_receipts(ctx, result):
        relation = match_receipt(proposition, entry.receipt, unit=entry.capture.unit)
        if relation is not None:
            add_proof(ctx, claim, relation, conditions=(operands,), evidence=(entry.evidence_id,), rule=COMPARE.id)
            if relation == "refute":
                _publish_math_answer(ctx, operands, entry)


def correction_target(ctx: EvidenceContext, result: AgentResult) -> str:
    request = ctx.requests[result.request_id]
    data = result.artifact
    if set(data) != {"target_id", "predicate", "explanation"}:
        raise ValueError("Invalid decimal correction artifact")
    target = data["target_id"]
    if (not isinstance(target, str) or set(result.references) != {target}
            or (request.agent_id, request.action, request.target_id) != ("role_model", "CORRECT", target)
            or not isinstance(data["explanation"], str) or not data["explanation"].strip()):
        raise ValueError("Correction does not match its request or target")
    _require_comparison(ctx, data["predicate"])
    return target


def correction(ctx: EvidenceContext, result: AgentResult) -> None:
    target = correction_target(ctx, result)
    data = result.artifact
    proposition, operands = _require_comparison(ctx, data["predicate"])
    claim = _claim(ctx, result, {**data["predicate"], "goal_key": "correction", "corrects": target,
                                 "explanation": data["explanation"]})
    _track_missing_receipts(ctx, result)
    for entry in _owned_receipts(ctx, result):
        if match_receipt(proposition, entry.receipt, unit=entry.capture.unit) == "support":
            answer = _publish_math_answer(ctx, operands, entry)
            add_proof(ctx, claim, "support", dependencies=(answer,), evidence=(entry.evidence_id,), rule=COMPARE.id)
