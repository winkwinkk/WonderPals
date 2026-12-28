"""机灵鬼可检查的讲解卡；数学正确性仍由 B 的核验层处理。"""
from typing import Literal, Self

from pydantic import Field, model_validator

from backend.shared.common import Contract


class ExplanationStep(Contract):
    explanation: str
    question: str | None


class ExplanationCard(Contract):
    mode: Literal["explain", "hint"]
    topic: str
    steps: list[ExplanationStep] = Field(min_length=1, max_length=6)
    example: str | None
    final_answer: str | None
    next_question: str | None
    references: list[str]
    pending_checks: list[str]
    collaboration_request: str | None

    @model_validator(mode="after")
    def hint_leaves_work_for_student(self) -> Self:
        if self.mode == "hint" and (self.final_answer is not None or self.next_question is None):
            raise ValueError("提示卡必须保留学生作答问题，final_answer 必须为 null")
        if self.collaboration_request and not self.pending_checks:
            raise ValueError("协作请求需要列出待核验事项")
        return self
