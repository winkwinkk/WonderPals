from pydantic import JsonValue

from backend.shared.common import Contract


class ChallengeCard(Contract):
    proposition: str
    constraints: dict[str, JsonValue]
    candidates: list[dict[str, JsonValue]]
    references: list[str]
    conclusion: str
    pending_checks: list[str]
    collaboration_request: str | None
