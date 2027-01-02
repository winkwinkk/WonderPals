"""Bounded clever tool routing and legacy structured-card validation."""
import json
from typing import Annotated, Literal

from pydantic import Field, StrictInt

from backend.agents.role_model.schemas import DecimalComparison, DecimalEquivalence
from backend.shared.common import Contract
from backend.shared.state import DialogueState
from .agent import SYSTEM_PROMPT
from .schemas import ExplanationCard
from .output import decode

PositiveInt = Annotated[StrictInt, Field(gt=0)]


class Calculation(Contract):
    kind: Literal["rectangle_from_perimeter", "rectangle_metrics"]
    length: PositiveInt
    width: PositiveInt
    perimeter: PositiveInt
    area: PositiveInt


class StructuredCard(ExplanationCard):
    business: Annotated[Calculation | DecimalComparison | DecimalEquivalence, Field(discriminator="kind")] | None = None
    tool_result_ids: list[str] = Field(default_factory=list)


def current_state(request):
    state = DialogueState.model_validate(request.context["state"], strict=True)
    if ((state.task_id, state.version) != (request.task_id, request.version)
            or state.progress.stopped or request.agent_id != "clever"
            or request.action not in {"EXPLAIN", "REVISE"}):
        raise ValueError("Unsupported structured clever request")
    if request.action == "REVISE":
        target = next((n for n in state.claims + state.evidence if n.id == request.target_id), None)
        if (state.goal != "solve" or target is None or target.source_type != "clever"
                or not any(i.kind == "STALE" and i.target_id == target.id for i in state.issues)):
            raise ValueError("Revision must target clever's stale calculation")
    return state


def tool_plan(request):
    state = current_state(request)
    kind = state.constraints.get("problem_kind")
    if kind == "decimal_equivalent" and state.goal == "qa":
        return "equivalent_decimal", {k: state.constraints[k] for k in ("left", "right")}
    if kind == "rectangle_metrics" and state.goal == "solve":
        return "rectangle_metrics", {k: state.constraints[k] for k in ("length", "width")}
    if kind is not None:
        raise ValueError("Unsupported problem_kind")
    if state.goal == "solve":
        return "rectangle_from_perimeter", {k: state.constraints[k] for k in ("length", "perimeter")}
    if state.goal == "qa":
        # B's current decimal task stores the exact operand strings in constraints.
        return "compare_decimal", {k: state.constraints[k] for k in ("left", "right")}
    raise ValueError("Only bounded T3/T4 tasks have a business projection")


def build_prompts(request, receipts):
    current_state(request)
    system = SYSTEM_PROMPT.replace(
        "本阶段为文本解释调用，没有接入数学工具。不要声称调用 MCP、完成工具复算或同伴复核。",
        "运行层已提供本次真实工具回执，只能引用这些回执；不得声称同伴已经复核。")
    system += "\n按本次题设在 business 显式填写 rectangle_from_perimeter、rectangle_metrics、decimal_compare 或 decimal_equivalent 字段。"
    system += "无法形成计算结论时 business=null、tool_result_ids=[]，说明缺什么证据。REVISE 使用当前新版条件。"
    system += "只输出一个符合以下结构的 JSON 对象：\n" + json.dumps(StructuredCard.model_json_schema(), ensure_ascii=False)
    data = request.model_dump(mode="json")
    data["tool_receipts"] = [r.model_dump(mode="json") for r in receipts]
    return system, json.dumps(data, ensure_ascii=False)


def parse_card(raw, request, receipts):
    state = current_state(request)
    card = StructuredCard.model_validate(decode(raw), strict=True)
    if card.mode != "explain":
        raise ValueError("Business output must be an explanation")
    available = {r.tool_result_id for r in receipts if r.request_id == request.request_id and r.error is None}
    sources = {n.id for n in state.claims + state.evidence if n.version == state.version and n.status != "INVALIDATED"}
    if set(card.references) - (available | sources):
        raise ValueError("Unknown source reference")
    if card.business is None:
        if card.tool_result_ids:
            raise ValueError("Unresolved card cannot assert mathematical evidence")
        return card, None
    if len(card.tool_result_ids) != 1 or not set(card.tool_result_ids) <= available:
        raise ValueError("Business output must cite its actual successful tool call")
    if state.goal == "solve" and isinstance(card.business, Calculation):
        expected = "rectangle_metrics" if state.constraints.get("problem_kind") == "rectangle_metrics" else "rectangle_from_perimeter"
        keys = ("length", "width") if expected == "rectangle_metrics" else ("length", "perimeter")
        if card.business.kind != expected or any(getattr(card.business, k) != state.constraints[k] for k in keys):
            raise ValueError("Calculation uses a different task's conditions")
        return card, ("calculation", card.business.model_dump(exclude={"kind"}))
    if state.goal == "qa" and isinstance(card.business, (DecimalComparison, DecimalEquivalence)):
        if isinstance(card.business, DecimalEquivalence) != (state.constraints.get("problem_kind") == "decimal_equivalent"):
            raise ValueError("Wrong decimal business kind")
        if any(getattr(card.business, k) != state.constraints[k] for k in ("left", "right")):
            raise ValueError("Comparison uses a different task's operands")
        return card, ("comparison", card.business.model_dump(exclude_none=True))
    raise ValueError("Business kind does not match the current task")
