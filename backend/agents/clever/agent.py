import json
from pathlib import Path
from collections.abc import Iterable

from backend.shared.runtime import AgentRequest
from .schemas import ExplanationCard
from .output import CleverOutputError, decode, render_teaching, teaching_instructions
from pydantic import ValidationError


SYSTEM_PROMPT = Path(__file__).with_name("prompt.md").read_text(encoding="utf-8")


def build_prompts(request: AgentRequest) -> tuple[str, str]:
    if request.agent_id != "clever" or request.action not in ("EXPLAIN", "HINT"):
        raise ValueError("机灵鬼当前只支持 clever 的 EXPLAIN/HINT 请求")
    system = SYSTEM_PROMPT + "\n" + teaching_instructions(hint=request.action == "HINT")
    return system, request.model_dump_json(include={"action", "target_id", "version", "context"})


def parse_card(raw: str, request: AgentRequest, *, source_ids: Iterable[str] = ()) -> ExplanationCard:
    build_prompts(request)  # 校验角色/动作，与独立和群聊入口保持一致。
    data = decode(raw)
    if "mode" not in data:
        card = render_teaching(data, mode="hint" if request.action == "HINT" else "explain")
    else:
        try:
            card = ExplanationCard.model_validate(data, strict=True)
        except ValidationError:
            raise CleverOutputError("card_schema", retryable=True) from None
    if card.mode != ("hint" if request.action == "HINT" else "explain"):
        raise CleverOutputError("mode_mismatch")
    if set(card.references) - set(source_ids):
        raise CleverOutputError("unknown_reference")
    return card
