"""Bounded T3 conditions, version projections, and typed calculation artifacts."""

import re
from dataclasses import replace

from backend.shared.runtime import AgentResult, DialogueEvent
from backend.shared.state import Claim, DialogueState, Evidence

from .counterexamples import _claim, _owned_receipts, _track_missing_receipts, add_proof
from .evidence import ConditionRevision, EvidenceContext, RevisionAudit, affected_region, record_id
from .math_claims import FROM_PERIMETER, match_receipt, parse_proposition


_START = re.compile(r"长方形长([1-9][0-9]*)[，,]周长([1-9][0-9]*)[，,]求面积[。.]?")
_PART = re.compile(r"(周长|长)(改为|仍为)([1-9][0-9]*)")
_RULES = {"width": (FROM_PERIMETER.id, "width = perimeter // 2 - length"),
          "area": ("rect.area@1", "area = length * width")}


def _condition(ctx: EvidenceContext, key: str, value: int, event_id: str) -> None:
    old = ctx.conditions.get(key)
    revision = ConditionRevision(record_id(ctx.scope, "condition", key, event_id), key, value,
                                  ctx.version, event_id, supersedes=old.id if old else None)
    ctx.conditions[key] = ctx.condition_history[revision.id] = revision


def _project_inputs(ctx: EvidenceContext) -> None:
    for key, revision in ctx.conditions.items():
        rid = (revision.id if revision.version == ctx.version
               else record_id(ctx.scope, "condition-view", revision.id, ctx.version))
        ctx.condition_nodes[key] = rid
        ctx.graph.add(Evidence(id=rid, version=ctx.version, source_type="student",
                               source_id=revision.source_event_id, content={"kind": "condition", "key": key,
                               "value": revision.value, "revision_id": revision.id, "introduced_version": revision.version},
                               dependency_ids=[], evidence_ids=[], status="VERIFIED", reason="Applicable task premise"))
    for key, (rule, formula) in _RULES.items():
        rid = ctx.rule_nodes[key] = record_id(ctx.scope, "rule-view", rule, ctx.version)
        ctx.graph.add(Evidence(id=rid, version=ctx.version, source_type="rule", source_id=rule,
                               content={"kind": "rule", "formula": formula}, dependency_ids=[], evidence_ids=[],
                               status="VERIFIED", reason="Applicable integer rectangle rule"))


def start_solve(state: DialogueState, ctx: EvidenceContext, event_id: str, text: str) -> bool:
    match = _START.fullmatch(text.strip())
    if not match or ctx.conditions:
        return False
    for key, value in zip(("length", "perimeter"), match.groups(), strict=True):
        _condition(ctx, key, int(value), event_id)
    _project_inputs(ctx)
    ctx.aliases["question"] = record_id(ctx.scope, "question", event_id)
    state.goal = "solve"
    state.constraints.update(length=int(match[1]), perimeter=int(match[2]), problem_text=text)
    return True


def revise(state: DialogueState, ctx: EvidenceContext, event: DialogueEvent) -> str | None:
    text = event.payload.get("text")
    if state.goal != "solve" or event.source not in {"student", "experiment"} or not isinstance(text, str):
        raise ValueError("Expected a bounded rectangle condition change")
    if event.source == "experiment" and event.payload.get("injected") is not True:
        raise ValueError("Experiment change must be explicitly marked")
    changed = {}
    seen = set()
    for part in re.split(r"[，,]", text.strip().rstrip("。.")):
        match = _PART.fullmatch(part.strip())
        if not match:
            raise ValueError("Ambiguous rectangle condition change")
        k = "length" if match[1] == "长" else "perimeter"
        value = int(match[3])
        if k in seen or (match[2] == "仍为" and value != ctx.conditions[k].value):
            raise ValueError("Conflicting rectangle condition change")
        seen.add(k)
        if value != ctx.conditions[k].value:
            changed[k] = value
    if not changed:
        return "Conditions are unchanged"

    seeds = {ctx.condition_nodes[key] for key in changed}
    affected, search = affected_region(ctx.graph, ctx.graph, seeds)
    candidates = [record for record in state.claims if record.version == state.version
                  and record.source_type in {"clever", "mischief", "role_model"}
                  and isinstance(record.content, dict) and record.content.get("goal_key") == "calculation"]
    if candidates:
        ctx.revision_target = min(x.id for x in candidates)
    audit_reason = "Changed conditions: " + ", ".join(sorted(changed))
    arguments = None if ctx.judgments is None else {
        record.id: ctx.judgments.arguments[record.id]
        for record in ctx.judgments.records.values() if record.version == state.version
    }
    ctx.version_history[state.version] = RevisionAudit(event.event_id, state.model_copy(deep=True),
                                                       frozenset(affected), search, audit_reason, arguments)
    # The BFS is a dependency audit. Only the replaced premises are retired here.
    ctx.graph.set_withdrawn(seeds)
    ctx.graph.change_version(ctx.version, ctx.version + 1)
    ctx.version += 1
    state.version = ctx.version
    state.completed_subgoals = []
    for key, value in changed.items():
        _condition(ctx, key, value, event.event_id)
        state.constraints[key] = value
    _project_inputs(ctx)
    return None


def calculation(ctx: EvidenceContext, result: AgentResult) -> None:
    req = ctx.requests[result.request_id]
    if (not {"length", "perimeter"} <= ctx.conditions.keys() or not _RULES.keys() <= ctx.rule_nodes.keys()
            or req.action not in {"EXPLAIN", "REVISE", "CORRECT"}
            or (req.action == "EXPLAIN" and req.target_id != ctx.aliases.get("question"))
            or (req.action == "REVISE" and req.target_id != ctx.revision_target)):
        raise ValueError("Calculation request does not match the current task")
    if set(result.artifact) != {"length", "perimeter", "width", "area"}:
        raise ValueError("Expected length, perimeter, width and area")
    data = {"kind": "rectangle_from_perimeter", **result.artifact}
    proposition = parse_proposition(data)
    if any(ctx.conditions[key].value != data[key] for key in ("length", "perimeter")):
        raise ValueError("Calculation uses different rectangle conditions")
    content = {**data, "goal_key": "calculation"}
    if req.action == "CORRECT":
        content["corrects"] = req.target_id
    root = _claim(ctx, result, content)
    condition_ids = (ctx.condition_nodes["length"], ctx.condition_nodes["perimeter"])
    width, area = (record_id(ctx.scope, key, result.version, result.result_id) for key in ("width", "area"))
    for key, rid in (("width", width), ("area", area)):
        ctx.graph.add(Claim(id=rid, version=result.version, source_type=result.agent_id, source_id=result.result_id,
                            content={"kind": key, "value": data[key]}, dependency_ids=[], evidence_ids=[],
                            status="PENDING", reason="Awaiting matching tool evidence"))
    _track_missing_receipts(ctx, result)
    for entry in _owned_receipts(ctx, result):
        width_match = match_receipt(replace(proposition, expected={"width": data["width"]}),
                                    entry.receipt, unit=entry.capture.unit)
        if width_match is None:
            continue
        area_match = match_receipt(replace(proposition, expected={"area": data["area"]}),
                                   entry.receipt, unit=entry.capture.unit)
        add_proof(ctx, width, width_match, dependencies=(ctx.rule_nodes["width"],), conditions=condition_ids,
                  evidence=(entry.evidence_id,), rule=FROM_PERIMETER.id)
        if width_match == area_match == "support":
            add_proof(ctx, area, "support", dependencies=(width, ctx.rule_nodes["area"]), conditions=(condition_ids[0],),
                      evidence=(entry.evidence_id,))
            add_proof(ctx, root, "support", dependencies=(width, area))
        else:
            if area_match == "refute":
                add_proof(ctx, area, "refute", conditions=condition_ids, evidence=(entry.evidence_id,))
            add_proof(ctx, root, "refute", conditions=condition_ids, evidence=(entry.evidence_id,))


def check_calculation(ctx: EvidenceContext, result: AgentResult, current: dict) -> None:
    req = ctx.requests[result.request_id]
    alias = result.artifact.get("target_id")
    if not isinstance(alias, str):
        raise ValueError("Missing calculation review target")
    target = ctx.aliases.get(alias, alias)
    node = current.get(target)
    if (set(result.artifact) != {"target_id", "verdict"} or result.artifact["verdict"] != "confirmed"
            or result.agent_id != "role_model" or req.action != "VERIFY" or req.target_id != target
            or {ctx.aliases.get(ref, ref) for ref in result.references} != {target}
            or node is None or node.version != result.version or not isinstance(node.content, dict)
            or node.content.get("goal_key") != "calculation"):
        raise ValueError("Review must target its own calculation request")
    rid = _claim(ctx, result, {"goal_key": "checked", "target_id": target})
    _track_missing_receipts(ctx, result)
    if node.status != "VERIFIED":
        return
    p = parse_proposition({k: v for k, v in node.content.items() if k not in {"goal_key", "corrects"}})
    for entry in _owned_receipts(ctx, result):
        if match_receipt(p, entry.receipt, unit=entry.capture.unit) == "support":
            add_proof(ctx, rid, "support", dependencies=(target,), evidence=(entry.evidence_id,),
                      rule=p.rule.id, independent_of=target)


def prepare_calculation_publication(state: DialogueState, ctx: EvidenceContext) -> dict | None:
    """Render a final answer from a current calculation and its independent MCP review."""
    if (state.goal != "solve" or state.task_id != ctx.scope[1] or state.version != ctx.version
            or state.progress.stopped or any(issue.blocking for issue in state.issues) or ctx.judgments is None):
        return None
    current = ctx.judgments.records
    receipts = {
        entry.evidence_id: entry for entry in ctx.receipts.values()
        if entry.capture.scope == ctx.scope and entry.capture.version == state.version
        and entry.capture.mode == "mcp_stdio" and entry.receipt.tool_name == FROM_PERIMETER.tool_name
    }
    for review in sorted(current.values(), key=lambda record: record.id):
        if (review.version != state.version or review.status != "VERIFIED" or review.source_type != "role_model"
                or not isinstance(review.content, dict) or review.content.get("goal_key") != "checked"
                or len(review.dependency_ids) != 1 or len(review.evidence_ids) != 1):
            continue
        target = current.get(review.dependency_ids[0])
        live = ctx.judgments.arguments.get(review.id)
        proof = ctx.graph.justifications.get(min(live.support)) if live and live.support else None
        if (target is None or target.version != state.version or target.status != "VERIFIED"
                or not isinstance(target.content, dict) or target.content.get("goal_key") != "calculation"
                or proof is None or proof.independent_of != target.id
                or review.content.get("target_id") != target.id
                or ctx.aliases.get(target.source_id) != target.id):
            continue
        author = ctx.results.get(target.source_id)
        original = ctx.judgments.arguments.get(target.id)
        checked = receipts.get(review.evidence_ids[0])
        if author is None or original is None or not original.tool_calls or checked is None:
            continue
        if checked.capture.call_id in original.tool_calls or checked.capture.request_id == author.request_id:
            continue
        calculation_receipts = [
            entry for entry in receipts.values()
            if entry.receipt.tool_result_id in author.tool_result_ids
            and entry.capture.request_id == author.request_id and entry.capture.call_id in original.tool_calls
        ]
        if not any(entry.receipt.arguments == checked.receipt.arguments
                   and entry.receipt.result == checked.receipt.result for entry in calculation_receipts):
            continue
        result = checked.receipt.result
        return {
            "source": "delivery", "kind": "calculation_result", "version": state.version,
            "message_id": record_id(ctx.scope, "publication", state.version, target.id, review.id),
            "target_id": target.id, "review_id": review.id, "result_id": target.source_id,
            "text": (
                f"长方形的长是 {result['length']}，周长是 {result['perimeter']}。"
                f"用周长的一半减去长，得到宽 {result['width']}；长乘以宽，得到面积 {result['area']}。"
                "好榜样已按本次题设独立核验。"
            ),
        }
    return None
