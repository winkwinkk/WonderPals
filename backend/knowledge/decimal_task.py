"""T4 decimal comparison and correction over scoped tool receipts."""

import re

from backend.shared.runtime import AgentResult, DialogueEvent
from backend.shared.state import Claim, DialogueState, Evidence

from .counterexamples import _claim, _owned_receipts, _track_missing_receipts, add_proof
from .evidence import EvidenceContext, TrustedReceipt, record_id
from .math_claims import COMPARE, EQUIVALENT, match_receipt, parse_proposition

_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_QUESTION = re.compile(rf"比较\s*({_NUMBER})\s*和\s*({_NUMBER})\s*的大小[。.]?")
_EQUIVALENCE_QUESTIONS = (
    re.compile(rf"为什么\s*({_NUMBER})\s*(?:等于|[=＝])\s*({_NUMBER})\s*[？?。.]?"),
    re.compile(rf"(?:判断\s*)?({_NUMBER})\s*(?:和|与)\s*({_NUMBER})\s*"
               r"(?:(?:是否|是不是)\s*相等|相等吗)\s*[？?。.]?"),
    re.compile(rf"({_NUMBER})\s*等于\s*({_NUMBER})\s*吗\s*[？?。.]?"),
)
_ASSERTION = re.compile(
    rf"(?:[0-9]+\s*[<>＝=＜＞]\s*[0-9]+\s*[，,]\s*所以\s*)?"
    rf"({_NUMBER})\s*([<>＝=＜＞])\s*({_NUMBER})\s*[。.]?"
)
_OPERATORS = {"<": "lt", "＜": "lt", "=": "eq", "＝": "eq", ">": "gt", "＞": "gt"}
_FROM_RESULT = {-1: "lt", 0: "eq", 1: "gt"}
_FIELDS = ("kind", "left", "right", "op")


def start_comparison(state: DialogueState, ctx: EvidenceContext, event_id: str, text: str) -> bool:
    if ctx.aliases:
        return False
    question_text = text.strip()
    match = _QUESTION.fullmatch(question_text)
    kind = "decimal_operands"
    if not match:
        for pattern in _EQUIVALENCE_QUESTIONS:
            match = pattern.fullmatch(question_text)
            if match:
                kind = "decimal_equivalence_operands"
                break
    if not match:
        return False
    left, right = match.groups()
    question = record_id(ctx.scope, "decimal-operands", event_id)
    ctx.aliases["question"] = question
    ctx.graph.add(Evidence(id=question, version=ctx.version, source_type="student", source_id=event_id,
                           content={"kind": kind, "left": left, "right": right},
                           status="VERIFIED", reason="Current decimal operands", dependency_ids=[], evidence_ids=[]))
    state.goal = "qa"
    state.constraints.update(left=left, right=right, problem_text=text)
    if kind == "decimal_equivalence_operands":
        state.constraints["problem_kind"] = "decimal_equivalent"
    return True


def operand_id(ctx: EvidenceContext, arguments: dict, tool_name: str = COMPARE.tool_name) -> str | None:
    key = ctx.aliases.get("question")
    question = ctx.graph.nodes.get(key)
    kind = "decimal_equivalence_operands" if tool_name == EQUIVALENT.tool_name else "decimal_operands"
    if (question is not None and question.version == ctx.version and isinstance(question.content, dict)
            and question.content.get("kind") == kind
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
    # A later assertion opens a new discussion even within the same task version.
    # Keep the saved message for audit, but retire its proof of delivery.
    ctx.graph.set_withdrawn(
        node.id for node in ctx.graph.nodes.values()
        if node.version == ctx.version and node.source_type == "delivery"
        and isinstance(node.content, dict) and node.content.get("kind") == "comparison_result"
    )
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
    proposition = parse_proposition(result.artifact)
    rule = proposition.rule
    if rule not in {COMPARE, EQUIVALENT} or (rule == EQUIVALENT and "rule" not in proposition.expected):
        raise ValueError("Expected a supported decimal answer with its equivalence rule")
    operands = operand_id(ctx, proposition.arguments, rule.tool_name)
    if operands is None or (request.agent_id, request.action, request.target_id) != ("clever", "EXPLAIN", operands):
        raise ValueError("Comparison must belong to the active question")
    claim = _claim(ctx, result, {**result.artifact, "goal_key": "answer"})
    _track_missing_receipts(ctx, result)
    for entry in _owned_receipts(ctx, result):
        relation = match_receipt(proposition, entry.receipt, unit=entry.capture.unit)
        if relation is not None:
            add_proof(ctx, claim, relation, conditions=(operands,), evidence=(entry.evidence_id,), rule=rule.id)
            if relation == "refute" and rule == COMPARE:
                _publish_math_answer(ctx, operands, entry)


def prepare_equivalence_publication(state: DialogueState, ctx: EvidenceContext) -> dict | None:
    if (state.goal != "qa" or state.constraints.get("problem_kind") != "decimal_equivalent"
            or state.task_id != ctx.scope[1] or state.version != ctx.version or state.progress.stopped
            or any(issue.blocking for issue in state.issues) or ctx.judgments is None):
        return None
    for answer in sorted(ctx.judgments.records.values(), key=lambda node: node.id):
        content = answer.content
        if (answer.version != state.version or answer.status != "VERIFIED" or not isinstance(content, dict)
                or content.get("goal_key") != "answer" or content.get("kind") != "decimal_equivalent"):
            continue
        result = ctx.results.get(answer.source_id)
        if result is None or ctx.aliases.get(result.result_id) != answer.id:
            continue
        for entry in _owned_receipts(ctx, result):
            if (entry.evidence_id not in answer.evidence_ids or entry.capture.mode != "mcp_stdio"
                    or entry.capture.scope != ctx.scope or entry.receipt.tool_name != EQUIVALENT.tool_name):
                continue
            left, right = entry.receipt.arguments["left"], entry.receipt.arguments["right"]
            rule = entry.receipt.result["rule"]
            if rule == "trailing_zeros":
                text = f"{left} 等于 {right}。小数末尾添上或去掉零，小数的大小不变。"
            elif rule == "numeric_equivalence":
                text = f"{left} 和 {right} 写法不同或相同，但所表示的数相等。"
            else:
                text = f"{left} 和 {right} 不相等。对齐小数点，逐位比较这些数。"
            return {
                "source": "delivery", "kind": "equivalence_result", "version": state.version,
                "message_id": record_id(ctx.scope, "publication", state.version, answer.id),
                "target_id": answer.id, "result_id": result.result_id, "text": text,
            }
    return None


def _comparison_basis(ctx: EvidenceContext, answer: Claim, fixes: list[Claim]) -> list[str] | None:
    """Pin the selected proofs and a live refutation, never the rejected claim itself."""
    keys = set()
    for node in [answer, *fixes]:
        if node.id in ctx.graph.withdrawn or len(node.evidence_ids) != 1:
            return None
        keys.update(node.evidence_ids)
    for fix in fixes:
        live = ctx.judgments.arguments.get(fix.content["corrects"])
        if not live or not live.refutations or live.support:
            return None
        proof = ctx.graph.justifications.get(min(live.refutations))
        if not proof or proof.rule_id != COMPARE.id or len(proof.evidence) != 1:
            return None
        keys.update(proof.evidence)

    proposition = parse_proposition({key: answer.content[key] for key in _FIELDS})
    for key in keys:
        record = ctx.judgments.records.get(key)
        if (record is None or record.source_type != "tool" or record.version != ctx.version
                or record.status != "VERIFIED" or key in ctx.graph.withdrawn or not isinstance(record.content, dict)):
            return None
        entry = ctx.receipts.get(record.content.get("tool_result_id"))
        if entry is None:
            return None
        capture, receipt = entry.capture, entry.receipt
        request = ctx.requests.get(capture.request_id)
        if (capture.scope != ctx.scope or capture.version != ctx.version or capture.mode != "mcp_stdio"
                or capture.request_id in ctx.revoked_requests or request is None or request.version != ctx.version
                or (request.run_id, request.task_id) != ctx.scope or request.request_id != capture.request_id
                or capture.request_id != receipt.request_id or capture.event_id != receipt.source_event_id
                or record.source_id != capture.event_id or capture.call_id not in ctx.call_ids
                or receipt.tool_result_id != record.content.get("tool_result_id")
                or capture.call_id != record.content.get("call_id") or entry.evidence_id != key
                or key != record_id(ctx.scope, "receipt", ctx.version, capture.call_id)):
            return None
        try:
            if match_receipt(proposition, receipt, unit=capture.unit) != "support":
                return None
        except ValueError:
            return None
    return sorted(keys)


def prepare_comparison_publication(state: DialogueState, ctx: EvidenceContext) -> dict | None:
    """Select a live answer and the corrections covering every rejected assertion."""
    args = {key: state.constraints.get(key) for key in ("left", "right")}
    question = operand_id(ctx, args)
    if (state.goal != "qa" or question is None or state.task_id != ctx.scope[1]
            or state.version != ctx.version or state.progress.stopped or ctx.judgments is None
            or any(issue.blocking for issue in state.issues) or ctx.pending_by_receipt):
        return None
    records = ctx.judgments.records
    if {n.id: n for n in state.claims + state.evidence} != records:
        return None
    claims = [n for n in state.claims if n.version == state.version and isinstance(n.content, dict)
              and n.content.get("kind") == "decimal_compare"]
    if any(n.status in {"PENDING", "CONFLICT"} for n in claims):
        return None
    rejected = {n.id for n in claims if n.status == "REJECTED"}
    corrections = {}
    for node in sorted(claims, key=lambda n: n.id):
        if (node.status == "VERIFIED" and node.content.get("goal_key") == "correction"
                and node.content.get("corrects") in rejected):
            corrections.setdefault(node.content["corrects"], node)
    if corrections.keys() != rejected:
        return None
    fixes = list(corrections.values())
    answers = [n for n in claims if n.status == "VERIFIED" and n.content.get("goal_key") == "answer"
               and all(n.id in fix.dependency_ids for fix in fixes)]
    if not answers:
        return None
    answer = min(answers, key=lambda n: n.id)
    if (question not in answer.dependency_ids or question in ctx.graph.withdrawn
            or question not in records or records[question].status != "VERIFIED"
            or any(n.content.get(k) != v for n in [answer, *fixes] for k, v in args.items())
            or any(f.content["op"] != answer.content["op"] for f in fixes)):
        return None
    basis = _comparison_basis(ctx, answer, fixes)
    if not basis:
        return None
    correction_ids = sorted(node.id for node in fixes)
    assertions = sorted(n.id for n in claims if n.content.get("assertion"))
    message_id = record_id(ctx.scope, "publication", state.version, answer.id, correction_ids, basis, assertions)
    relation = {"lt": "小于", "eq": "等于", "gt": "大于"}[answer.content["op"]]
    prefix = "原来的判断需要纠正。" if fixes else ""
    return {
        "source": "delivery", "kind": "comparison_result", "task_id": state.task_id,
        "version": state.version, "message_id": message_id, "target_id": answer.id,
        "correction_ids": correction_ids, "evidence_ids": basis,
        "text": f"{prefix}对齐小数点，从高位逐位比较。{args['left']}{relation}{args['right']}。",
    }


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
