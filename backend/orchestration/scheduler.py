from collections import defaultdict
from backend.shared.common import Policy
from backend.shared.decisions import ScheduleDecision
from backend.shared.state import DialogueState
from .round_robin import next_agent

ORDER = ["CORRECT", "REVISE", "VERIFY", "CHALLENGE", "HINT", "EXPLAIN"]
ROUTES = {
    "CHECK": ("role_model", "VERIFY"),
    "PEER_REVIEW": ("role_model", "VERIFY"),
    "CONFLICT": ("role_model", "VERIFY"),
    "ERROR": ("role_model", "CORRECT"),
    "CHALLENGE": ("mischief", "CHALLENGE"),
    "HELP": ("clever", "HINT"),
    "EXPLAIN": ("clever", "EXPLAIN"),
}


def candidates(state):
    records = {x.id: x for x in state.claims + state.evidence}
    groups = defaultdict(list)
    blocking = any(i.blocking and i.kind != "AWAIT_ANSWER" for i in state.issues)
    for issue in state.issues:
        if blocking and not issue.blocking:
            continue
        k, t = issue.kind, issue.target_id
        obj = records.get(t)
        if k == "STALE":
            if not obj or obj.source_type not in {"clever", "mischief", "role_model"}:
                continue
            if obj.version == state.version and obj.status != "INVALIDATED":
                continue
            agent, action = obj.source_type, "REVISE"
        elif k in ROUTES:
            agent, action = ROUTES[k]
        else:
            continue
        if state.goal == "hint" and action != "HINT":
            continue
        if action in {"VERIFY", "CORRECT"}:
            if not obj or obj.version != state.version or obj.status == "INVALIDATED":
                continue
            if (action == "CORRECT") != (obj.status == "REJECTED"):
                continue
            if k == "PEER_REVIEW" and obj.source_type not in {"mischief", "clever"}:
                continue
        groups[agent, action, t].append(issue)
    return groups


def schedule(
    state: DialogueState, policy: Policy, *, coverage=False
) -> ScheduleDecision:
    groups = candidates(state)
    keys = list(groups)
    if policy == "round_robin":
        keys = [k for k in keys if k[0] == next_agent(state.progress.steps)]
    if not keys:
        return ScheduleDecision(
            version=state.version,
            agent_id=None,
            action="NO_CANDIDATE",
            target_id=None,
            trigger_ids=[i.id for i in state.issues],
            reason="轮询空步" if groups else "全体无合法候选",
        )

    def rank(key):
        agent, action, target = key
        count = len({i.kind for i in groups[key]}) if coverage else 0
        return (
            agent != state.progress.requested_agent,
            -count,
            ORDER.index(action),
            target,
            agent,
        )

    key = min(keys, key=rank)
    agent, action, target = key
    triggers = sorted({tid for i in groups[key] for tid in [i.id, *i.trigger_ids]})
    kinds = sorted({i.kind for i in groups[key]})
    return ScheduleDecision(
        version=state.version,
        agent_id=agent,
        action=action,
        target_id=target,
        trigger_ids=triggers,
        reason=f"{target} 待处理 {kinds}，{policy} 排序键 {rank(key)}",
    )
