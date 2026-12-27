"""Pure state planning plus an adapter for the existing StateUpdater protocol."""

from collections.abc import Callable
from copy import deepcopy

from backend.shared.decisions import ScheduleDecision
from backend.shared.runtime import AgentRequest, AgentResult, DialogueEvent, ToolResult
from backend.shared.state import Claim, DialogueState, Evidence, Issue

from .counterexamples import add_proof, challenge, review, start_question
from .evidence import Capture, EvidenceContext, Scope, TrustedReceipt, UpdatePlan, maintain, record_id
from .math_claims import canonical_json, match_receipt, parse_proposition, validate_math_receipt
from .rectangle_task import calculation, check_calculation, revise, start_solve


def _request(ctx: EvidenceContext, key: str, event: DialogueEvent) -> AgentRequest:
    req = ctx.requests.get(key)
    if (req is None or req.request_id != key or key in ctx.revoked_requests
            or (req.run_id, req.task_id, req.version) != (event.run_id, event.task_id, event.version)):
        raise ValueError("Unknown, revoked or out-of-scope request")
    return req


def _issue(ctx: EvidenceContext, kind: str, target: str, source: str) -> Issue:
    return Issue(id=record_id(ctx.scope, "issue", ctx.version, kind, target), kind=kind,
                 target_id=target, trigger_ids=[source], blocking=True)


def _accept_receipt(ctx: EvidenceContext, event: DialogueEvent, capture: Capture | None) -> str | None:
    data = event.payload
    if (capture is None or capture.scope != ctx.scope or capture.version != event.version
            or capture.event_id != event.event_id or not capture.call_id
            or capture.mode not in ("mock", "mcp_stdio", "direct_python")
            or (capture.mode == "mock" and not ctx.allow_fixture_inputs)
            or event.source != "runtime" or data.get("capture") != capture.mode):
        raise ValueError("Tool event lacks trusted capture metadata")
    if set(data) != {"capture", "is_error", "receipt"} or type(data["is_error"]) is not bool:
        raise ValueError("Invalid tool event envelope")
    receipt = ToolResult.model_validate(data["receipt"], strict=True)
    _request(ctx, receipt.request_id, event)
    if (receipt.source_event_id != event.event_id or receipt.request_id != capture.request_id
            or receipt.tool_result_id in ctx.seen_receipt_ids or capture.call_id in ctx.call_ids):
        raise ValueError("Ambiguous or reused tool identity")
    ctx.call_ids.add(capture.call_id)
    ctx.seen_receipt_ids.add(receipt.tool_result_id)
    if data["is_error"] or receipt.error is not None:
        return "Tool invocation failed; no mathematical evidence was added"
    if capture.mode == "direct_python":
        return "Direct Python result is not MCP evidence"
    validate_math_receipt(receipt)
    eid = record_id(ctx.scope, "receipt", event.version, capture.call_id)
    content = {"capture": capture.mode, "tool_name": receipt.tool_name, "call_id": capture.call_id,
               "tool_result_id": receipt.tool_result_id, "request_id": receipt.request_id,
               "arguments": receipt.arguments, "result": receipt.result, "unit": capture.unit}
    keys = {"verify_same_perimeter_counterexample": {"target_perimeter": "perimeter"},
            "rectangle_from_perimeter": {"length": "length", "perimeter": "perimeter"}}.get(receipt.tool_name, {})
    premises = [ctx.condition_nodes.get(key, ctx.conditions[key].id) for arg, key in keys.items()
                if key in ctx.conditions and receipt.arguments[arg] == ctx.conditions[key].value
                and capture.unit == ctx.conditions[key].unit]
    scoped = bool(keys) and len(premises) == len(keys)
    ctx.graph.add(Evidence(id=eid, version=event.version, source_type="tool", source_id=event.event_id,
                           content=content, status="PENDING" if scoped else "VERIFIED",
                           reason="Validated tool receipt", dependency_ids=[], evidence_ids=[]))
    if scoped:
        add_proof(ctx, eid, "support", dependencies=premises)
    ctx.receipts[receipt.tool_result_id] = TrustedReceipt(capture, receipt, eid)
    return None


def _accept_result(ctx: EvidenceContext, event: DialogueEvent) -> None:
    data = event.payload
    if data.keys() - AgentResult.model_fields.keys() - {"decision"}:
        raise ValueError("Unexpected agent result fields")
    result = AgentResult.model_validate({key: data[key] for key in AgentResult.model_fields if key in data},
                                        strict=True)
    req = _request(ctx, result.request_id, event)
    if (result.agent_id != req.agent_id or event.source != req.agent_id or result.version != req.version
            or result.error is not None or result.result_id in ctx.results or result.artifact is None
            or result.result_id in ctx.aliases or result.result_id in ctx.graph.nodes
            or len(set(result.tool_result_ids)) != len(result.tool_result_ids)):
        raise ValueError("Agent result does not match its request or is duplicated")
    if "decision" in data:
        decision = ScheduleDecision.model_validate(data["decision"], strict=True)
        if (decision.version, decision.agent_id, decision.action, decision.target_id) != (
                req.version, req.agent_id, req.action, req.target_id):
            raise ValueError("Agent decision does not match its request")
    if result.artifact_type not in {"challenge", "review", "calculation"} and not result.proposed_claims:
        raise ValueError("No supported structured artifact")
    if result.artifact_type == "calculation" and req.action == "CORRECT":
        target = (ctx.judgments or {}).get(req.target_id)
        if (req.agent_id != "role_model" or target is None or target.version != req.version
                or target.status != "REJECTED" or _goal(target) != "calculation"):
            raise ValueError("Correction must target a rejected calculation in its current version")
    ctx.results[result.result_id] = result
    ctx.result_events[result.result_id] = event.event_id


def _register_propositions(ctx: EvidenceContext, result: AgentResult) -> None:
    for slot, payload in enumerate(result.proposed_claims):
        proposition = parse_proposition(payload)
        rid = record_id(ctx.scope, "claim", result.version, result.result_id, slot)
        ctx.graph.add(Claim(id=rid, version=result.version, source_type=result.agent_id, source_id=result.result_id,
                            content=payload, status="PENDING", reason="Awaiting matching tool evidence",
                            dependency_ids=[], evidence_ids=[]))
        candidates = {}
        for tool_id in result.tool_result_ids:
            trusted = ctx.receipts.get(tool_id)
            if trusted is None:
                if tool_id not in ctx.seen_receipt_ids:
                    ctx.pending_by_receipt.setdefault(tool_id, set()).add(result.result_id)
                continue
            if trusted.receipt.request_id != result.request_id or trusted.capture.version != result.version:
                continue
            relation = match_receipt(proposition, trusted.receipt, unit=trusted.capture.unit)
            if relation is not None:
                candidates.setdefault(relation, trusted.evidence_id)
        for polarity, eid in candidates.items():
            if polarity not in ctx.graph.by_conclusion.get(rid, {}):
                add_proof(ctx, rid, polarity, evidence=(eid,), rule=proposition.rule.id)


def _refresh(state: DialogueState, ctx: EvidenceContext, previous: DialogueState,
             before: EvidenceContext):
    ctx.pending_by_receipt.clear()
    ctx.graph.withdrawn.update(entry.evidence_id for entry in ctx.receipts.values()
                               if entry.receipt.request_id in ctx.revoked_requests)
    retired = {(result.agent_id, result.result_id) for result in ctx.results.values()
               if result.request_id in ctx.revoked_requests}
    if retired:
        ctx.graph.withdrawn.update(node.id for node in ctx.graph.nodes.values() if isinstance(node, Claim)
                                   and (node.source_type, node.source_id) in retired)
    active = [result for result in ctx.results.values() if result.version == ctx.version
              and result.request_id not in ctx.revoked_requests]
    for result in active:
        if result.artifact_type == "challenge":
            challenge(ctx, result)
        elif result.artifact_type == "calculation":
            calculation(ctx, result)
        _register_propositions(ctx, result)
    current, first = maintain(ctx.graph, ctx.version, ctx.maintenance_mode,
                              before.graph, before.version, before.judgments)
    reports = [first]
    cards = [x for x in current.values() if x.status == "VERIFIED" and _goal(x) == "valid_pair"]
    q = ctx.aliases.get("question")
    add_refutation = bool(cards) and q is not None and "refute" not in ctx.graph.by_conclusion.get(q, {})
    reviews = [result for result in active if result.artifact_type == "review"]
    graph_before_review = (ctx.graph.snapshot() if ctx.maintenance_mode == "incremental"
                           and (reviews or add_refutation) else None)
    counts_before_review = len(ctx.graph.nodes), len(ctx.graph.justifications)
    for result in reviews:
        if state.goal == "solve":
            check_calculation(ctx, result, current)
        else:
            review(ctx, result, current)
    if add_refutation:
        add_proof(ctx, q, "refute", dependencies=(min(x.id for x in cards),))
    if counts_before_review != (len(ctx.graph.nodes), len(ctx.graph.justifications)):
        current, second = maintain(ctx.graph, ctx.version, ctx.maintenance_mode,
                                    graph_before_review, ctx.version, current)
        reports.append(second)
    ctx.judgments = current
    state.claims = [current[key].model_copy(deep=True) for key in sorted(current) if isinstance(current[key], Claim)]
    state.evidence = [current[key].model_copy(deep=True) for key in sorted(current) if isinstance(current[key], Evidence)]
    _update_work(state, ctx, current, cards, q)
    before_records = {(x.id, x.status, tuple(x.dependency_ids), tuple(x.evidence_ids))
              for x in previous.claims + previous.evidence if x.status != "PENDING" and x.source_type != "tool"}
    after = {(x.id, x.status, tuple(x.dependency_ids), tuple(x.evidence_ids))
             for x in state.claims + state.evidence if x.status != "PENDING" and x.source_type != "tool"}
    if (before_records != after or previous.completed_subgoals != state.completed_subgoals
            or previous.issues != state.issues):
        state.progress.stagnant_steps = 0
    return tuple(reports)


def _goal(record):
    return record.content.get("goal_key") if isinstance(record.content, dict) else None


def _update_work(state, ctx, current, cards, question):
    managed = {"CHALLENGE", "PEER_REVIEW", "CHECK", "ERROR", "CONFLICT", "EXPLAIN", "STALE"}
    work = [issue for issue in state.issues if issue.kind not in managed]
    done = []
    corrected = set()
    if state.goal == "counterexample" and question is not None:
        if cards:
            completed = {card.id: {"valid_pair"} for card in cards}
            for record in current.values():
                if record.status == "VERIFIED" and _goal(record) in {"peer_review", "delivered"}:
                    for target in record.dependency_ids:
                        if target in completed:
                            completed[target].add(_goal(record))
            key = min(completed, key=lambda cid: (-len(completed[cid]), cid))
            done = [goal for goal in ("valid_pair", "peer_review", "delivered") if goal in completed[key]]
            if state.constraints.get("require_review") is True and "peer_review" not in done:
                work.append(_issue(ctx, "PEER_REVIEW", key, ctx.result_events[current[key].source_id]))
        elif not any(_goal(node) == "valid_pair" and node.version == ctx.version
                     and node.status != "INVALIDATED" for node in current.values()):
            work.append(_issue(ctx, "CHALLENGE", question, current[question].source_id))
    elif state.goal == "solve":
        calculations = [node for node in current.values() if _goal(node) == "calculation"
                        and node.version == ctx.version and node.status != "INVALIDATED"]
        valid = [node for node in calculations if node.status == "VERIFIED"]
        if valid:
            corrected = {node.content["corrects"] for node in valid if "corrects" in node.content}
            checked = {node.dependency_ids[0]: node for node in current.values()
                       if _goal(node) == "checked" and node.status == "VERIFIED" and node.dependency_ids}
            delivered = [node for node in current.values() if _goal(node) == "delivered" and node.status == "VERIFIED"]
            delivered_targets = {target for node in delivered for target in node.dependency_ids}
            selected = min(valid, key=lambda node: (node.id not in delivered_targets, node.id not in checked, node.id))
            done.append("calculation")
            if selected.id in checked:
                done.append("checked")
                if selected.id in delivered_targets:
                    done.append("delivered")
            else:
                work.append(_issue(ctx, "CHECK", selected.id, ctx.result_events[selected.source_id]))
        elif not calculations:
            if ctx.revision_target:
                audit = ctx.version_history[ctx.version - 1]
                work.append(_issue(ctx, "STALE", ctx.revision_target, audit.source_event_id))
            else:
                work.append(_issue(ctx, "EXPLAIN", question, ctx.conditions["length"].source_event_id))
    for node in state.claims:
        if node.id == question or node.id in corrected or node.version != ctx.version:
            continue
        if isinstance(node.content, dict) and node.content.get("kind") in {"width", "area"}:
            continue  # The enclosing calculation is the actionable artifact.
        source = ctx.result_events.get(node.source_id, node.source_id)
        if node.status in {"CONFLICT", "REJECTED"}:
            kind = "CONFLICT" if node.status == "CONFLICT" else "ERROR"
            work.append(_issue(ctx, kind, node.id, source))
        elif (node.status == "PENDING" and _goal(node) is None and node.source_id in ctx.results
              and not any(node.source_id in pending for pending in ctx.pending_by_receipt.values())):
            if isinstance(node.content, dict) and node.content.get("kind") != "challenge_attempt":
                work.append(_issue(ctx, "CHECK", node.id, source))
    state.issues = sorted(work, key=lambda issue: issue.id)
    state.completed_subgoals = done


def _unchanged(state, context, event_id, disposition, diagnostic=None) -> UpdatePlan:
    return UpdatePlan(context.scope, context.revision, event_id, disposition, state.model_copy(deep=True),
                      context, (diagnostic,) if diagnostic else ())


def plan_update(state: DialogueState, event: DialogueEvent, context: EvidenceContext,
                *, capture: Capture | None = None) -> UpdatePlan:
    """Stage a bounded state update without writing a session or contacting tools."""
    if ((event.run_id, event.task_id) != context.scope or state.task_id != event.task_id
            or state.version != context.version):
        return _unchanged(state, context, event.event_id, "stale", "Outside the current task scope")
    try:
        fingerprint = canonical_json(event.model_dump(mode="json"))
    except (TypeError, ValueError) as exc:
        return _unchanged(state, context, event.event_id, "invalid", str(exc))
    if event.event_id in context.processed:
        same = context.processed[event.event_id][0] == fingerprint
        return _unchanged(state, context, event.event_id, "duplicate" if same else "integrity_conflict")
    if event.version != state.version or state.progress.stopped:
        return _unchanged(state, context, event.event_id, "stale", "Inactive task version")
    if any(record.id not in context.graph.nodes for record in state.claims + state.evidence):
        return _unchanged(state, context, event.event_id, "invalid", "State has records outside its evidence context")
    if event.type not in {"USER_INPUT", "USER_CONSTRAINT_CHANGED", "AGENT_RESULT", "TOOL_RESULT", "AGENT_ERROR"}:
        return _unchanged(state, context, event.event_id, "invalid", "Event is outside the bounded reducer scope")
    ctx, updated = deepcopy(context), state.model_copy(deep=True)
    note = None
    try:
        if event.type == "USER_INPUT":
            content = event.payload.get("text")
            if event.source != "student" or not isinstance(content, str) or not content.strip():
                raise ValueError("Expected student input with a question")
            requested = event.payload.get("requested_agent")
            if requested is not None and requested not in {"mischief", "clever", "role_model"}:
                raise ValueError("Invalid requested agent")
            if not (start_question(updated, ctx, event.event_id, content)
                    or start_solve(updated, ctx, event.event_id, content)):
                raise ValueError("Unsupported starting question")
            updated.progress.requested_agent = requested
        elif event.type == "USER_CONSTRAINT_CHANGED":
            note = revise(updated, ctx, event)
        elif event.type == "TOOL_RESULT":
            note = _accept_receipt(ctx, event, capture)
        elif event.type == "AGENT_RESULT":
            _accept_result(ctx, event)
        else:
            req = _request(ctx, event.payload.get("request_id"), event)
            if req.agent_id != event.source or not isinstance(event.payload.get("error"), str):
                raise ValueError("Agent error is not attributable to this request")
            note = "Agent execution failed; no mathematical evidence was added"
        reports = () if event.type == "USER_CONSTRAINT_CHANGED" and note else _refresh(updated, ctx, state, context)
    except (TypeError, ValueError) as exc:
        return _unchanged(state, context, event.event_id, "invalid", str(exc))
    disposition = "accepted"
    if event.type == "AGENT_RESULT":
        if any(event.payload["result_id"] in pending for pending in ctx.pending_by_receipt.values()):
            disposition = "buffered"
        if updated == state:
            updated.progress.stagnant_steps += 1
    ctx.processed[event.event_id] = (fingerprint, disposition)
    ctx.revision += 1
    return UpdatePlan(ctx.scope, context.revision, event.event_id, disposition, updated, ctx,
                      (note,) if note else (), reports)


def plan_fixture_delivery(state: DialogueState, context: EvidenceContext, delivery_id: str,
                          card_id: str) -> UpdatePlan:
    """Testing only. No production delivery event is defined by this function."""
    if not context.allow_fixture_inputs:
        raise ValueError("Fixture delivery is disabled")
    current, _ = maintain(context.graph, state.version, context.maintenance_mode,
                          context.graph, context.version, context.judgments)
    card = current.get(card_id)
    if (state.task_id != context.scope[1] or state.version != context.version or state.progress.stopped
            or card is None or card.status != "VERIFIED" or _goal(card) not in {"valid_pair", "calculation"}):
        raise ValueError("Fixture delivery requires a current verified artifact")
    dependencies = [card_id]
    if _goal(card) == "calculation":
        checked = sorted(node.id for node in current.values() if node.status == "VERIFIED"
                         and _goal(node) == "checked" and card_id in node.dependency_ids)
        if not checked:
            raise ValueError("Fixture calculation delivery requires a checked calculation")
        dependencies.append(checked[0])
    key = f"fixture-delivery:{delivery_id}"
    fingerprint = canonical_json({"card": card_id, "version": state.version})
    if key in context.processed:
        same = context.processed[key][0] == fingerprint
        return _unchanged(state, context, key, "duplicate" if same else "integrity_conflict")
    ctx, updated = deepcopy(context), state.model_copy(deep=True)
    eid = record_id(ctx.scope, "delivery", state.version, delivery_id)
    ctx.graph.add(Evidence(id=eid, version=state.version, source_type="delivery", source_id=key,
                           content={"goal_key": "delivered", "fixture_only": True}, status="PENDING",
                           reason="Awaiting card proof", dependency_ids=[], evidence_ids=[]))
    add_proof(ctx, eid, "support", dependencies=dependencies)
    reports = _refresh(updated, ctx, state, context)
    ctx.processed[key] = (fingerprint, "accepted")
    ctx.revision += 1
    return UpdatePlan(ctx.scope, context.revision, key, "accepted", updated, ctx, maintenance=reports)


class EvidenceStateUpdater:
    """Bridge the current A signature to an injected session transaction.

    stage queues a plan, and must not durably apply it before the corresponding
    SessionSnapshot is saved. No production transaction adapter exists here.
    """

    def __init__(self, load: Callable[[Scope], EvidenceContext], stage: Callable[[UpdatePlan], None],
                 capture: Callable[[DialogueEvent], Capture | None] | None = None):
        self._load = load
        self._stage = stage
        self._capture = capture

    def update_state(self, state: DialogueState, event: DialogueEvent) -> DialogueState:
        context = self._load((event.run_id, event.task_id))
        capture = self._capture(event) if self._capture and event.type == "TOOL_RESULT" else None
        plan = plan_update(state, event, context, capture=capture)
        self._stage(plan)
        return plan.next_state
