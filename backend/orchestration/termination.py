from backend.shared.decisions import ControlDecision
from backend.shared.state import DialogueState

GOALS = {
    "qa": ["answer", "delivered"],
    "counterexample": ["valid_pair", "delivered"],
    "solve": ["calculation", "checked", "delivered"],
    "hint": ["safe_hint"],
    "quiz": ["student_attempt", "checked", "feedback"],
}


def is_card(record):
    return isinstance(record.content, dict) and record.content.get("goal_key") == "valid_pair"


def supported(state, goal, card_id=None):
    """Return IDs of a valid proof chain, or an empty set. B owns mathematical validity."""
    records = {x.id: x for x in state.claims + state.evidence}

    def trace(key, path):
        x = records.get(key)
        if not x or key in path or x.version != state.version or x.status != "VERIFIED":
            return set()
        ids = {key}
        for dep in x.dependency_ids + x.evidence_ids:
            chain = trace(dep, path | {key})
            if not chain:
                return set()
            ids.update(chain)
        return ids

    def tools(ids):
        return {records[k].source_id for k in ids if records[k].source_type == "tool"}

    for x in records.values():
        if not isinstance(x.content, dict) or x.content.get("goal_key") != goal:
            continue
        ids = trace(x.id, set())
        if not ids:
            continue
        if card_id is not None:
            # A receipt or a second card in the chain cannot substitute for
            # an explicit link to the card being explained or reviewed.
            if goal != "valid_pair" and card_id not in x.dependency_ids:
                continue
            if {key for key in ids if is_card(records[key])} != {card_id}:
                continue
        if goal in {"delivered", "safe_hint", "feedback", "student_attempt"}:
            if x.source_type == (
                "student" if goal == "student_attempt" else "delivery"
            ):
                return ids
        elif goal == "peer_review":
            for key in x.dependency_ids:
                card = records[key]
                if (
                    isinstance(card.content, dict)
                    and card.content.get("goal_key") == "valid_pair"
                    and x.source_type == "role_model"
                    and card.source_type in {"mischief", "clever"}
                    and tools(x.evidence_ids) - tools(trace(key, set()))
                ):
                    return ids
        elif tools(ids):
            return ids
    return set()


def evaluate(state: DialogueState, *, evidence=True, patience=3) -> ControlDecision:
    """E1 by default. evidence=False is the E0 offline ablation."""
    used = set()

    def decision(status, reason):
        return ControlDecision(
            status=status,
            reason=reason,
            version=state.version,
            pending_issue_ids=[i.id for i in state.issues],
            evidence_ids=sorted(used),
        )

    kinds = {i.kind for i in state.issues}
    p = state.progress
    if p.stopped:
        return decision("STOPPED", "用户已停止")
    if kinds & {"SELF_TRY", "NEED_INPUT"} or (
        "AWAIT_ANSWER" in kinds and "HELP" not in kinds
    ):
        return decision("WAIT_USER", "等待学生补充或作答")
    required = list(GOALS.get(state.goal, []))
    if not required or "max_steps" not in state.budget:
        return decision("PAUSED", "目标或预算配置不完整")
    if state.goal == "counterexample" and state.constraints.get("require_review"):
        required.append("peer_review")
    def check(card_id):
        missing, proofs = [], set()
        for goal in required:
            proof = supported(state, goal, card_id) if evidence else set()
            if goal not in state.completed_subgoals or (evidence and not proof):
                missing.append(goal)
            else:
                proofs.update(proof)
        return missing, proofs

    if evidence and "peer_review" in required:
        cards = sorted(x.id for x in state.claims + state.evidence if is_card(x))
        # Keep one coherent chain even when reporting partial progress.
        missing, used = min(
            (check(key) for key in cards),
            key=lambda result: len(result[0]),
            default=(required, set()),
        )
    else:
        missing, used = check(None)
    if (
        not missing
        and not any(i.blocking for i in state.issues)
        and "UNRESOLVABLE" not in kinds
    ):
        return decision("COMPLETED", "必要目标均已满足")
    if (
        p.steps >= state.budget["max_steps"]
        or p.stagnant_steps >= patience
        or "UNRESOLVABLE" in kinds
    ):
        return decision("PAUSED", "预算耗尽、停滞或冲突无法解决，缺项 " + str(missing))
    return decision("CONTINUE", "尚有阻塞或缺项 " + str(missing))
