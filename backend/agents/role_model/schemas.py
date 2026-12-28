"""Private input and output models for the role_model adapter."""

import re
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, JsonValue, StrictInt

from backend.shared.common import Contract, Versioned


def _decimal_string(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value) is None:
        raise ValueError("Expected a plain non-negative decimal string")
    return value


DecimalString = Annotated[str, BeforeValidator(_decimal_string)]
Length = Annotated[StrictInt, Field(gt=0)]
RoleAction = Literal["VERIFY", "CORRECT", "REVISE"]


class DecimalComparison(Contract):
    kind: Literal["decimal_compare"]
    left: DecimalString
    right: DecimalString
    op: Literal["lt", "eq", "gt"]


class DecimalEquivalence(Contract):
    kind: Literal["decimal_equivalent"]
    left: DecimalString
    right: DecimalString
    expected: bool
    rule: Literal["trailing_zeros", "numeric_equivalence", "not_equivalent"] | None = None


class RectangleSides(Contract):
    length: Length
    width: Length


class RectangleCalculation(RectangleSides):
    kind: Literal["rectangle_metrics", "rectangle_from_perimeter"]
    perimeter: Length
    area: Length
    unit: str | None = None


class RectangleCounterexample(Contract):
    kind: Literal["same_perimeter_counterexample"]
    first: RectangleSides
    second: RectangleSides
    target_perimeter: Length
    expected: bool
    unit: str | None = None


MathProposition = Annotated[
    DecimalComparison | DecimalEquivalence | RectangleCalculation | RectangleCounterexample,
    Field(discriminator="kind"),
]


class MathematicalFinding(Contract):
    tool_result_id: str
    result: dict[str, JsonValue]


class ErrorStep(Contract):
    source_id: str
    quote: str


class VerificationReport(Versioned):
    """A teaching report. Its verdict is an opinion until checked against receipts."""

    action: RoleAction
    target_id: str
    proposition: MathProposition
    verdict: Literal["correct", "incorrect", "needs_evidence"]
    findings: list[MathematicalFinding] = Field(default_factory=list)
    error_step: ErrorStep | None = None
    error_reason: str | None = None
    corrected_proposition: MathProposition | None = None
    explanation: str
    self_check: str | None = None
    references: list[str] = Field(default_factory=list)
    tool_result_ids: list[str] = Field(default_factory=list)
    collaboration_request: str | None = None
