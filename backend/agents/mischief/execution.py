"""T2 planning and receipt-aware challenge projection for the mischief executor."""
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError, model_validator

from backend.agents.role_model.schemas import RectangleSides
from backend.knowledge.evidence import TrustedReceipt, record_id
from backend.knowledge.math_claims import canonical_json, validate_math_receipt
from backend.shared.common import Contract
from backend.shared.runtime import AgentRequest, ToolResult
from backend.shared.state import DialogueState
from .agent import Rectangle, parse_card
from .schemas import ChallengeCard


_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.IGNORECASE | re.DOTALL)
_SAFE_FIELDS = {"candidates", "length", "width", "reason", "question"}
_NONRETRYABLE_CONSTRAINTS = {"too_long", "greater_than", "value_error"}
_PLAN_EXAMPLE = '{"candidates":[{"length":7,"width":4},{"length":8,"width":3}],"reason":"尝试两组不同边长。"}'
_QUESTION_EXAMPLE = '{"question":"你能用周长公式再检查这两组长方形吗？"}'
PLAN_RETRY = "请只发一个 JSON 对象，使用表中必填字段并按本题周长选候选。格式示例：" + _PLAN_EXAMPLE
TEACHING_RETRY = "请只发一个 JSON 对象，question 是一句以问号结尾的自查问题。格式示例：" + _QUESTION_EXAMPLE
_REVIEW = "请好榜样用新的工具回执独立复核同一张反例卡。"


class CandidatePlan(Contract):
    candidates: list[RectangleSides] = Field(max_length=2)
    reason: str

    @model_validator(mode="after")
    def pair_or_unresolved(self):
        if len(self.candidates) not in {0, 2}:
            raise ValueError("Plan must propose two rectangles or explicitly remain unresolved")
        return self


class ChallengeTeaching(Contract):
    question: str = Field(max_length=160, pattern=r"[？?]$")


class MischiefOutputError(ValueError):
    def __init__(self, stage: str, *, retryable: bool = True, **details):
        super().__init__(stage)
        self.stage = stage
        self.retryable = retryable
        self.details = details


def _require_unique_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise MischiefOutputError("duplicate_field")
        data[key] = value
    return data


def _reject_constant(_value):
    raise MischiefOutputError("non_finite_number")


def decode_reply[Model: BaseModel](response: object, schema: type[Model]) -> tuple[Model, dict]:
    """Decode one JSON object and expose only redacted diagnostics."""
    if not isinstance(response, Mapping):
        raise MischiefOutputError("response_envelope")
    raw = response.get("final_response")
    if response.get("finish_reason") in ("length", "max_tokens", "max_output_tokens"):
        raise MischiefOutputError("output_truncated")
    if not isinstance(raw, str):
        raise MischiefOutputError("response_envelope")
    body = raw.strip()
    if not body:
        raise MischiefOutputError("empty_response")
    fence = _FENCE.fullmatch(body)
    if fence is not None:
        body = fence[1]
    diagnostics = {"markdown_fence": fence is not None}
    try:
        data = json.loads(body, object_pairs_hook=_require_unique_keys, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        incomplete = (exc.pos == len(body.rstrip()) or exc.msg.startswith("Unterminated string")
                      or (body.startswith("```") and body.count("```") == 1))
        raise MischiefOutputError("json_syntax", line=exc.lineno, column=exc.colno,
                                  possibly_incomplete=incomplete, **diagnostics) from None
    except MischiefOutputError:
        raise
    except (ValueError, RecursionError):
        raise MischiefOutputError("json_value", **diagnostics) from None
    if schema is CandidatePlan and isinstance(data, dict) and isinstance(data.get("candidates"), list):
        diagnostics["candidate_count"] = len(data["candidates"])
    try:
        return schema.model_validate(data, strict=True), diagnostics
    except ValidationError as exc:
        errors = [{"loc": [p if type(p) is int or p in _SAFE_FIELDS else "<unknown>" for p in error["loc"]],
                   "type": error["type"]}
                  for error in exc.errors(include_input=False, include_context=False, include_url=False)[:12]]
        constraint = schema is CandidatePlan and any(e["type"] in _NONRETRYABLE_CONSTRAINTS for e in errors)
        raise MischiefOutputError("invalid_candidates" if constraint else "schema", retryable=not constraint,
                                  errors=errors, **diagnostics) from None


def current_state(request):
    state = DialogueState.model_validate(request.context["state"], strict=True)
    perimeter = state.constraints.get("perimeter")
    if (request.agent_id != "mischief" or request.action != "CHALLENGE" or state.goal != "counterexample"
            or (state.task_id, state.version) != (request.task_id, request.version)
            or state.progress.stopped or type(perimeter) is not int or perimeter <= 0
            or not any(i.kind == "CHALLENGE" and i.target_id == request.target_id for i in state.issues)):
        raise ValueError("Challenge request does not match the current T2 work")
    target = next((n for n in state.claims if n.id == request.target_id and n.version == state.version), None)
    if (target is None or target.content.get("kind") != "same_perimeter_implies_same_area"
            or target.content.get("target_perimeter") != perimeter):
        raise ValueError("Missing current conjecture")
    return state


def planning_prompts(request):
    state = current_state(request)
    system = """你是小学数学学伴捣蛋鬼。按本题 perimeter 提出两组不同长方形的正整数边长。
两组的周长都应该等于本题给定的周长。交换长宽不算新组合。
只输出一个 JSON 对象，包含 candidates 和简短 reason。候选只能有 length 和 width。
找不到两组时 candidates 用空数组，reason 说明限制，不能据此断言猜想成立。
只提出候选，数学工具随后核验。不要输出 Markdown、回执或额外字段。
下例仅说明周长为 22 时的输出格式。请按本题周长重新选择：
""" + _PLAN_EXAMPLE
    data = request.model_dump(mode="json", include={"request_id", "task_id", "version", "target_id"})
    data["perimeter"] = state.constraints["perimeter"]
    return system, json.dumps(data, ensure_ascii=False)


@dataclass(frozen=True)
class VerifiedChallenge:
    perimeter: int
    rows: tuple[Rectangle, Rectangle]
    receipts: tuple[ToolResult, ToolResult, ToolResult]

    def teaching_prompts(self) -> tuple[str, str]:
        system = """你是小学数学学伴捣蛋鬼。后端已经核验两组长方形。
给出一句适合四年级学生的自查问题，邀请学生核对周长或比较面积。不要重新写题目、数字或计算结果。
只输出一个 JSON 对象和 question 字段，以问号结尾。例：
""" + _QUESTION_EXAMPLE
        data = {"verified_counterexample": {
            "perimeter": self.perimeter,
            "rectangles": [row.model_dump(exclude={"tool_result_id"}) for row in self.rows],
        }}
        return system, json.dumps(data, ensure_ascii=False)

    def build_card(self, request: AgentRequest, teaching: ChallengeTeaching) -> ChallengeCard:
        first, second = self.rows
        card = ChallengeCard(
            proposition="同周长的长方形面积一定相同",
            constraints={"perimeter": self.perimeter},
            candidates=[row.model_dump() for row in self.rows],
            references=[receipt.tool_result_id for receipt in self.receipts],
            conclusion=(f"两组长方形的周长都是 {self.perimeter}，面积分别是 {first.area} 和 {second.area}。"
                        f"所以周长相同，面积不一定相同。{teaching.question}"),
            pending_checks=["独立核对两组周长与面积"],
            collaboration_request=_REVIEW,
        )
        return parse_challenge(card.model_dump_json(), request, self.receipts)


def counterexample_arguments(plan: CandidatePlan, perimeter: int) -> dict[str, int]:
    first, second = plan.candidates
    return {"first_length": first.length, "first_width": first.width,
            "second_length": second.length, "second_width": second.width, "target_perimeter": perimeter}


def prepare_challenge(request: AgentRequest, plan: CandidatePlan,
                      trusted: tuple[TrustedReceipt, TrustedReceipt, TrustedReceipt]) -> VerifiedChallenge | None:
    """Bind the card to three distinct, successful invocations for this request."""
    perimeter = current_state(request).constraints["perimeter"]
    expected = [("rectangle_metrics", candidate.model_dump()) for candidate in plan.candidates]
    expected.append(("verify_same_perimeter_counterexample", counterexample_arguments(plan, perimeter)))
    scope = (request.run_id, request.task_id)
    receipts = tuple(entry.receipt for entry in trusted)
    captures = tuple(entry.capture for entry in trusted)
    if (len({item.call_id for item in captures}) != 3 or len({item.event_id for item in captures}) != 3
            or len({item.tool_result_id for item in receipts}) != 3):
        raise ValueError("Challenge requires three distinct tool calls and receipts")
    for entry, (name, arguments) in zip(trusted, expected, strict=True):
        capture, receipt = entry.capture, entry.receipt
        if (capture.scope != scope or capture.version != request.version or capture.mode != "mcp_stdio"
                or capture.request_id != request.request_id or receipt.request_id != request.request_id
                or receipt.source_event_id != capture.event_id or not capture.call_id or not capture.event_id
                or entry.evidence_id != record_id(scope, "receipt", request.version, capture.call_id)
                or capture.unit is not None or receipt.tool_name != name
                or canonical_json(receipt.arguments) != canonical_json(arguments)):
            raise ValueError("Challenge receipt does not match the planned, scoped MCP invocation")
        validate_math_receipt(receipt)
    first, second, verified = receipts
    if verified.result["is_counterexample"] is not True:
        return None
    rows = (Rectangle.model_validate({**first.result, "tool_result_id": first.tool_result_id}, strict=True),
            Rectangle.model_validate({**second.result, "tool_result_id": second.tool_result_id}, strict=True))
    return VerifiedChallenge(perimeter, rows, (first, second, verified))


def parse_challenge(raw, request, receipts):
    state = current_state(request)
    source_ids = [n.id for n in state.claims + state.evidence
                  if n.version == state.version and n.status != "INVALIDATED"]
    card = parse_card(raw, request, receipts, source_ids=source_ids)
    if type(card.constraints.get("perimeter")) is not int or card.constraints["perimeter"] != state.constraints["perimeter"]:
        raise ValueError("Challenge uses a different perimeter")
    by_id = {r.tool_result_id: r for r in receipts}
    for candidate in card.candidates:
        receipt = by_id[candidate["tool_result_id"]]
        if any(candidate[k] != receipt.arguments[k] for k in ("length", "width")):
            raise ValueError("Candidate dimensions differ from their actual invocation")
    return card
