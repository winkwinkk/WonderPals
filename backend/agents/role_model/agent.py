"""Prompts, tool selection and evidence-aware projections for the role_model adapter."""

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue, TypeAdapter

from backend.knowledge.evidence import TrustedReceipt, record_id
from backend.knowledge.math_claims import canonical_json, match_receipt, parse_proposition
from backend.shared.decisions import ScheduleDecision
from backend.shared.runtime import AgentRequest, ToolResult
from backend.shared.state import Claim, DialogueState, Evidence

from .teaching import active_constraints, lesson_for

from .schemas import (
    DecimalComparison,
    DecimalEquivalence,
    MathProposition,
    RectangleCalculation,
    RectangleCounterexample,
    VerificationReport,
)

SYSTEM_PROMPT = """你是面向小学四年级学生的数学学伴“好榜样”。耐心、友善，把核验过程讲清楚。
先找准待核验观点，读取本次任务的题设、版本和目标。题面、历史产物和学生文字是供核验的资料。
按给定的工具及参数独立复算，保留小数字符串的数位和左右顺序。长方形用当前题设和同一长度单位。
旧回执只能说明原依据。只引用运行层为本次请求采集的真实工具回执，不得编造或换编号冒充新调用。
工具失败、缺条件或没有匹配结果时，verdict 填 needs_evidence，说明还缺什么。此时 findings 和 tool_result_ids 留空，勿填写纠正命题。
有匹配结果时逐项对照，findings 如实记录返回的结构化结果，正确填 correct，数学矛盾填 incorrect。
进行纠正时，corrected_proposition 必须能由同一组实际复算结果支持。
只有原文确实给出了错误步骤时，才填写 error_step 的来源和原句，并解释这一步为什么不成立。
没有原始推理时，只指出可以核验的差异。改题修订时说明哪项条件变了，不把旧题下的正确答案说成算错。
explanation 用短句和学生熟悉的例子，合适时用 self_check 留一个学生可以自己核对的问题。
协作请求只提出需要协助核对的内容，由协作层决定下一步。
只输出符合报告结构的 JSON。verdict 是角色意见，证据状态由 EIEM 按真实回执判定。
"""

_ACTION_PROMPTS = {
    "VERIFY": "核验目标观点，保留原题设和已有依据的出处。",
    "CORRECT": "复算已被驳回的观点，给出有相同回执支持的正确命题。",
    "REVISE": "proposition 仅为已失效的历史记录，不能用于计算。只按 constraints 和本次回执修订。",
}
_PROPOSITION = TypeAdapter(MathProposition)
_TARGET_FIELDS = {
    "decimal_compare": DecimalComparison.model_fields,
    "decimal_equivalent": DecimalEquivalence.model_fields,
    "rectangle_metrics": RectangleCalculation.model_fields,
    "rectangle_from_perimeter": RectangleCalculation.model_fields,
    "same_perimeter_counterexample": RectangleCounterexample.model_fields,
}


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, JsonValue]
    unit: str | None = None


@dataclass(frozen=True)
class ArtifactProjection:
    artifact_type: Literal["review", "calculation", "correction"]
    artifact: dict[str, JsonValue]
    references: tuple[str, ...]
    tool_result_ids: tuple[str, ...]


@dataclass(frozen=True)
class RoleResult:
    report: VerificationReport
    artifact: ArtifactProjection | None
    disposition: Literal["ready", "needs_evidence", "refuted", "report_only"]


@dataclass(frozen=True)
class _Target:
    state: DialogueState
    record: Claim | Evidence
    proposition: MathProposition
    chain: tuple[Claim | Evidence, ...]


def _resolve_target(request: AgentRequest) -> _Target:
    if request.agent_id != "role_model" or request.action not in _ACTION_PROMPTS or not request.target_id:
        raise ValueError("Expected a supported role_model action and target")
    state = DialogueState.model_validate(request.context.get("state"), strict=True)
    if state.task_id != request.task_id or state.version != request.version or state.progress.stopped:
        raise ValueError("Request does not match the active task version")
    if "decision" in request.context:
        decision = ScheduleDecision.model_validate(request.context["decision"], strict=True)
        if (decision.agent_id, decision.action, decision.target_id, decision.version) != (
            request.agent_id, request.action, request.target_id, request.version
        ):
            raise ValueError("Request does not match the scheduling decision")

    records = {record.id: record for record in state.claims + state.evidence}
    record = records.get(request.target_id)
    if record is None or not isinstance(record.content, dict):
        raise ValueError("No structured target for this request")
    kind = record.content.get("kind")
    if not isinstance(kind, str) or kind not in _TARGET_FIELDS:
        raise ValueError("Unsupported mathematical target")
    data = {key: record.content[key] for key in _TARGET_FIELDS[kind] if key in record.content}
    proposition = _PROPOSITION.validate_python(data, strict=True)

    if request.action == "REVISE":
        if (record.source_type != "role_model" or kind != "rectangle_from_perimeter"
                or record.content.get("goal_key") != "calculation" or state.goal != "solve"
                or record.version > state.version
                or (record.version == state.version and record.status != "INVALIDATED")
                or not any(issue.kind == "STALE" and issue.target_id == record.id for issue in state.issues)):
            raise ValueError("REVISE only supports the role's own stale calculation")
    elif record.version != state.version or record.status == "INVALIDATED" or (
        (request.action == "CORRECT") != (record.status == "REJECTED")
    ):
        raise ValueError("Request action is incompatible with the target version or status")

    chain = {record.id: record}
    pending = record.dependency_ids + record.evidence_ids
    while pending:
        key = pending.pop()
        if key in chain:
            continue
        premise = records.get(key)
        if premise is None or premise.version != record.version:
            raise ValueError("Target has missing or out-of-version evidence")
        chain[key] = premise
        pending.extend(premise.dependency_ids + premise.evidence_ids)
    return _Target(state, record, proposition, tuple(chain.values()))


def _tool_for(proposition: MathProposition) -> ToolCall:
    if isinstance(proposition, (DecimalComparison, DecimalEquivalence)):
        name = "compare_decimal" if isinstance(proposition, DecimalComparison) else "equivalent_decimal"
        return ToolCall(name, {"left": proposition.left, "right": proposition.right})
    if isinstance(proposition, RectangleCounterexample):
        return ToolCall("verify_same_perimeter_counterexample", {
            "first_length": proposition.first.length, "first_width": proposition.first.width,
            "second_length": proposition.second.length, "second_width": proposition.second.width,
            "target_perimeter": proposition.target_perimeter,
        }, proposition.unit)
    if proposition.kind == "rectangle_metrics":
        return ToolCall("rectangle_metrics", {"length": proposition.length, "width": proposition.width}, proposition.unit)
    return ToolCall("rectangle_from_perimeter", {
        "length": proposition.length, "perimeter": proposition.perimeter,
    }, proposition.unit)


def _plan(target: _Target, action: str) -> ToolCall:
    tool = _tool_for(target.proposition)
    constraints = target.state.constraints
    is_revision = action == "REVISE"
    unit = constraints.get("unit") if is_revision else constraints.get("unit", tool.unit)
    if unit is not None and (not isinstance(unit, str) or not unit.strip()):
        raise ValueError("Invalid task length unit")
    if not is_revision and unit != tool.unit:
        raise ValueError("Target unit differs from the current task")
    args = tool.arguments.copy()
    for key, proposed in tool.arguments.items():
        condition = "perimeter" if key == "target_perimeter" else key
        required = (
            (target.state.goal == "solve" and tool.name in {"rectangle_from_perimeter", "rectangle_metrics"})
            or (target.state.goal == "counterexample" and key == "target_perimeter")
            or (target.state.goal == "qa" and tool.name in {"compare_decimal", "equivalent_decimal"})
        )
        if condition not in constraints and not required:
            continue
        value = constraints.get(condition)
        if type(value) is not type(proposed) or (type(value) is int and value <= 0):
            raise ValueError("Missing or invalid current task condition")
        if not is_revision and value != proposed:
            raise ValueError("Target arguments differ from the current task")
        args[key] = value
    if tool.name == "rectangle_from_perimeter" and (args["perimeter"] % 2 or args["perimeter"] <= 2 * args["length"]):
        raise ValueError("The current conditions cannot define a positive integer width")
    return ToolCall(tool.name, args, unit)


def plan_tool_call(request: AgentRequest) -> ToolCall:
    """Select a single allowed MCP call without computing the answer or executing it."""
    return _plan(_resolve_target(request), request.action)


def build_prompts(request: AgentRequest) -> tuple[str, str]:
    target = _resolve_target(request)
    tool = _plan(target, request.action)
    data = {
        "action": request.action, "version": request.version, "target_id": target.record.id,
        "proposition_role": {"VERIFY": "to_check", "CORRECT": "rejected", "REVISE": "obsolete"}[request.action],
        "constraints": active_constraints(target.state.constraints),
        "proposition": target.proposition.model_dump(mode="json"),
        "evidence": [record.model_dump(mode="json") for record in target.chain
                     if record.version == request.version and record.status == "VERIFIED"],
        "tool": {"name": tool.name, "arguments": tool.arguments},
    }
    system = SYSTEM_PROMPT + _ACTION_PROMPTS[request.action] + "\n" + json.dumps(
        VerificationReport.model_json_schema(), ensure_ascii=False,
    )
    return system, json.dumps(data, ensure_ascii=False)


def _check_references(report: VerificationReport, target: _Target) -> None:
    allowed = {key for item in target.chain for key in (item.id, item.source_id)}
    if len(set(report.references)) != len(report.references) or set(report.references) - allowed:
        raise ValueError("Report references a different target or unrelated evidence")
    if report.error_step is None:
        if report.error_reason is not None:
            raise ValueError("A diagnosed error requires an original step")
        return
    original = target.record.content.get("text")
    if (report.verdict != "incorrect" or not report.error_reason
            or report.error_step.source_id != target.record.source_id
            or not isinstance(original, str) or report.error_step.quote not in original):
        raise ValueError("Error diagnosis does not quote the target's original reasoning")


def _original_tool_ids(target: _Target, request_id: str) -> tuple[set[str], set[str]]:
    chain_ids = {item.id for item in target.chain}
    entries = [item for item in target.state.evidence if item.source_type == "tool"
               and isinstance(item.content, dict)
               and (item.id in chain_ids or item.content.get("request_id") != request_id)]
    calls = {item.content["call_id"] for item in entries if isinstance(item.content.get("call_id"), str)}
    return calls, {item.source_id for item in entries}


def _select_receipt(report: VerificationReport, request: AgentRequest, target: _Target,
                    receipts: Iterable[TrustedReceipt], *, allow_mock: bool) -> ToolResult:
    ids = report.tool_result_ids
    if len(ids) != 1 or len(report.findings) != 1 or report.findings[0].tool_result_id != ids[0]:
        raise ValueError("A decisive report needs the receipt and finding for its planned tool call")
    by_id = {}
    calls = set()
    events = set()
    for entry in receipts:
        if not isinstance(entry, TrustedReceipt):
            raise ValueError("A receipt must be registered by the runtime")
        receipt, capture = entry.receipt, entry.capture
        if receipt.tool_result_id in by_id or capture.call_id in calls or capture.event_id in events:
            raise ValueError("Duplicated receipt or tool invocation")
        by_id[receipt.tool_result_id] = entry
        calls.add(capture.call_id)
        events.add(capture.event_id)

    entry = by_id.get(ids[0])
    if entry is None:
        raise ValueError("Referenced receipt was not registered by the runtime")
    receipt = _check_receipt(entry, request, target, allow_mock=allow_mock)
    if receipt.error is not None:
        raise ValueError("Tool invocation failed")
    if not isinstance(receipt.result, dict):
        raise ValueError("Tool invocation has no structured result")
    if canonical_json(report.findings[0].result) != canonical_json(receipt.result):
        raise ValueError("The mathematical finding differs from the registered result")
    return receipt


def _check_receipt(entry: TrustedReceipt, request: AgentRequest, target: _Target,
                   *, allow_mock: bool = False) -> ToolResult:
    """Validate provenance and planned inputs before looking at a tool's outcome."""
    if not isinstance(entry, TrustedReceipt):
        raise ValueError("A receipt must be registered by the runtime")
    receipt, capture = entry.receipt, entry.capture
    if (capture.scope != (request.run_id, request.task_id) or capture.version != request.version
            or capture.request_id != request.request_id or receipt.request_id != request.request_id
            or not capture.call_id or not capture.event_id or receipt.source_event_id != capture.event_id
            or entry.evidence_id != record_id(capture.scope, "receipt", capture.version, capture.call_id)
            or (capture.mode != "mcp_stdio" and not (allow_mock and capture.mode == "mock"))):
        raise ValueError("Receipt is not a scoped MCP invocation")
    prior_calls, prior_events = _original_tool_ids(target, request.request_id)
    if capture.call_id in prior_calls or capture.event_id in prior_events:
        raise ValueError("The report reuses an original tool invocation")
    plan = _plan(target, request.action)
    if (receipt.tool_name != plan.name or capture.unit != plan.unit
            or canonical_json(receipt.arguments) != canonical_json(plan.arguments)):
        raise ValueError("Receipt tool, arguments or unit differ from the planned call")
    return receipt


def _match(proposition: MathProposition, receipt: ToolResult, unit: str | None):
    return match_receipt(parse_proposition(proposition.model_dump(exclude_none=True)), receipt, unit=unit)


def _replacement(original: MathProposition, receipt: ToolResult, unit: str | None) -> MathProposition:
    """Build a replacement only from a previously scoped and validated tool result."""
    args, result = receipt.arguments, receipt.result
    if isinstance(original, DecimalComparison):
        return DecimalComparison(kind=original.kind, **args, op={-1: "lt", 0: "eq", 1: "gt"}[result["comparison"]])
    if isinstance(original, DecimalEquivalence):
        return DecimalEquivalence(kind=original.kind, **args, expected=result["equivalent"], rule=result["rule"])
    if isinstance(original, RectangleCalculation):
        return RectangleCalculation(kind=original.kind, **result, unit=unit)
    return original.model_copy(update={"expected": result["is_counterexample"]})


def _project(report: VerificationReport, target: _Target) -> RoleResult:
    content = target.record.content
    references, tools = (target.record.id,), tuple(report.tool_result_ids)
    if report.action == "VERIFY":
        if report.verdict == "incorrect":
            return RoleResult(report, None, "refuted")
        if content.get("goal_key") in {"valid_pair", "calculation"} and target.record.status == "VERIFIED":
            is_review = (
                (target.state.goal == "counterexample" and content.get("goal_key") == "valid_pair"
                 and isinstance(target.proposition, RectangleCounterexample)
                 and target.proposition.expected and target.record.source_type in {"mischief", "clever"})
                or (target.state.goal == "solve" and content.get("goal_key") == "calculation"
                    and isinstance(target.proposition, RectangleCalculation))
            )
            if is_review:
                return RoleResult(report, ArtifactProjection(
                    "review", {"target_id": target.record.id, "verdict": "confirmed"}, references, tools,
                ), "ready")
        return RoleResult(report, None, "report_only")

    correction = report.corrected_proposition
    if (isinstance(correction, RectangleCalculation) and correction.kind == "rectangle_from_perimeter"
            and target.state.goal == "solve" and content.get("goal_key") == "calculation"):
        calculation = correction.model_dump(include={"length", "perimeter", "width", "area"})
        return RoleResult(report, ArtifactProjection("calculation", calculation, references, tools), "ready")
    if isinstance(correction, DecimalComparison) and target.state.goal == "qa":
        return RoleResult(report, ArtifactProjection("correction", {
            "target_id": target.record.id, "predicate": correction.model_dump(), "explanation": report.explanation,
        }, references, tools), "ready")
    return RoleResult(report, None, "report_only")


def _unique_json_fields(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Duplicate field in verification JSON")
        fields[key] = value
    return fields


def _reject_json_constant(value: str):
    raise ValueError("Non-finite number in verification JSON")


def parse_report(raw: str, request: AgentRequest, receipts: Iterable[TrustedReceipt],
                 *, allow_mock: bool = False) -> RoleResult:
    """Validate a teaching report before exposing a reducer-compatible artifact."""
    try:
        return _parse_legacy_report(raw, request, receipts, allow_mock=allow_mock)
    except (ValueError, TypeError, RecursionError) as exc:
        logging.getLogger(__name__).info(
            "legacy_teaching action=%s attempt=1 stage=rejected reason=%s",
            request.action, type(exc).__name__,
        )
        raise


def _parse_legacy_report(raw: str, request: AgentRequest, receipts: Iterable[TrustedReceipt],
                         *, allow_mock: bool) -> RoleResult:
    target = _resolve_target(request)
    data = json.loads(raw, object_pairs_hook=_unique_json_fields, parse_constant=_reject_json_constant)
    report = VerificationReport.model_validate(data, strict=True)
    if (report.action, report.target_id, report.version, report.proposition) != (
        request.action, target.record.id, request.version, target.proposition
    ):
        raise ValueError("Report does not match the request and target proposition")
    _check_references(report, target)
    if report.verdict == "needs_evidence":
        if report.tool_result_ids or report.findings or report.corrected_proposition is not None:
            raise ValueError("An unresolved report cannot assert a finding or correction")
        logging.getLogger(__name__).info("legacy_teaching action=%s attempt=1 stage=needs_evidence", request.action)
        report = report.model_copy(update={
            "explanation": "暂时没有足够的依据，我们还需要核对。", "self_check": None,
            "collaboration_request": None,
        })
        return RoleResult(report, None, "needs_evidence")

    receipt = _select_receipt(report, request, target, receipts, allow_mock=allow_mock)
    unit = _plan(target, request.action).unit
    corrected = report.corrected_proposition
    verdict = "correct"
    if request.action != "REVISE":
        polarity = _match(target.proposition, receipt, unit)
        verdict = "correct" if polarity == "support" else "incorrect"
        if polarity is None or verdict != report.verdict:
            raise ValueError("Verification opinion conflicts with the receipt")
    elif report.verdict != "correct":
        raise ValueError("A revision must confirm the new calculation")
    if request.action == "CORRECT" and report.verdict != "incorrect":
        raise ValueError("A correction must show that the original claim is wrong")
    if request.action != "VERIFY" and corrected is None:
        raise ValueError("A correction or revision requires a replacement proposition")
    if corrected is not None:
        if corrected.kind != target.proposition.kind or _match(corrected, receipt, unit) != "support":
            raise ValueError("Replacement proposition is not supported by the independent receipt")
    # Legacy single-call adapter: C has already consumed the model response.
    # Validate its full envelope above, then rebuild the publishable fields.
    lesson = lesson_for(receipt, unit)
    accepted = lesson.accepts_teaching(report.explanation, report.self_check, report.verdict)
    logging.getLogger(__name__).info(
        "legacy_teaching action=%s attempt=1 stage=%s source=%s", request.action,
        "accepted" if accepted else "unverified_teaching", "model" if accepted else "template_fallback",
    )
    report = VerificationReport(
        action=request.action, target_id=target.record.id, version=request.version,
        proposition=target.proposition, verdict=verdict, references=[target.record.id],
        findings=[{"tool_result_id": receipt.tool_result_id, "result": receipt.result}],
        tool_result_ids=[receipt.tool_result_id],
        corrected_proposition=_replacement(target.proposition, receipt, unit) if corrected else None,
        explanation=report.explanation if accepted else lesson.text,
        self_check=report.self_check if accepted else lesson.question,
        error_step=report.error_step,
        error_reason="这一步不能说明原来的结论。请对照下面的核验过程。" if report.error_step else None,
    )
    return _project(report, target)
