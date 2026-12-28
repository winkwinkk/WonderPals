import json
from pathlib import Path
from collections.abc import Iterable

from backend.shared.runtime import AgentRequest
from .schemas import ExplanationCard


SYSTEM_PROMPT = Path(__file__).with_name("prompt.md").read_text(encoding="utf-8")


def build_prompts(request: AgentRequest) -> tuple[str, str]:
    if request.agent_id != "clever" or request.action not in ("EXPLAIN", "HINT"):
        raise ValueError("机灵鬼当前只支持 clever 的 EXPLAIN/HINT 请求")
    system = SYSTEM_PROMPT + "\n讲解卡 schema：\n" + json.dumps(
        ExplanationCard.model_json_schema(), ensure_ascii=False)
    return system, request.model_dump_json(include={"action", "target_id", "version", "context"})


def parse_card(raw: str, request: AgentRequest, *, source_ids: Iterable[str] = ()) -> ExplanationCard:
    build_prompts(request)  # 校验角色/动作，与独立和群聊入口保持一致。
    card = ExplanationCard.model_validate_json(raw, strict=True)
    if card.mode != ("hint" if request.action == "HINT" else "explain"):
        raise ValueError("讲解卡模式与请求动作不一致")
    if set(card.references) - set(source_ids):
        raise ValueError("讲解卡引用了本次未提供的来源")
    return card
