"""Expose WonderPals math tools over MCP stdio."""

from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field, StrictInt, StrictStr

from .decimal_math import compare_decimal, equivalent_decimal
from .rectangle import (
    CounterexampleReason,
    rectangle_from_perimeter,
    rectangle_metrics,
    verify_same_perimeter_counterexample,
)


mcp = FastMCP("WonderPals Math MCP Server")
PositiveInteger = Annotated[StrictInt, Field(gt=0)]


class ComparisonResult(BaseModel):
    comparison: Literal[-1, 0, 1]


class EquivalenceResult(BaseModel):
    equivalent: bool
    rule: Literal["trailing_zeros", "numeric_equivalence", "not_equivalent"]


class RectangleMetricsResult(BaseModel):
    length: int
    width: int
    perimeter: int
    area: int


class CounterexampleResult(BaseModel):
    first: RectangleMetricsResult
    second: RectangleMetricsResult
    target_perimeter: int
    matches_target_perimeter: bool
    areas_differ: bool
    is_counterexample: bool
    reason: CounterexampleReason


@mcp.tool(name="compare_decimal", structured_output=True)
def compare_decimal_tool(left: StrictStr, right: StrictStr) -> ComparisonResult:
    r"""Compare two finite non-negative decimal strings exactly.

    Inputs must match [0-9]+(?:\.[0-9]+)? using ASCII digits. Integers and
    leading or trailing zeros are allowed. Signs, exponents, and whitespace
    are invalid. The comparison is -1 if left < right, 0 if equal, or 1 if
    left > right.
    """
    return ComparisonResult(comparison=compare_decimal(left, right))


@mcp.tool(name="equivalent_decimal", structured_output=True)
def equivalent_decimal_tool(left: StrictStr, right: StrictStr) -> EquivalenceResult:
    r"""Check equality of two non-negative decimal strings matching [0-9]+(?:\.[0-9]+)?.

    trailing_zeros indicates that only trailing fractional zeros differ, including
    a decimal point introduced with those zeros. numeric_equivalence covers other
    equal inputs, including identical strings. not_equivalent indicates different values.
    """
    if not equivalent_decimal(left, right):
        return EquivalenceResult(equivalent=False, rule="not_equivalent")

    # Equal values with identical integer text can only differ by fractional zeros.
    if left != right and left.partition(".")[0] == right.partition(".")[0]:
        return EquivalenceResult(equivalent=True, rule="trailing_zeros")
    return EquivalenceResult(equivalent=True, rule="numeric_equivalence")


@mcp.tool(name="rectangle_metrics", structured_output=True)
def rectangle_metrics_tool(length: PositiveInteger, width: PositiveInteger) -> RectangleMetricsResult:
    """Return dimensions, perimeter and area for positive integer sides in one unit."""
    return RectangleMetricsResult(**rectangle_metrics(length, width))


@mcp.tool(name="rectangle_from_perimeter", structured_output=True)
def rectangle_from_perimeter_tool(
    length: PositiveInteger, perimeter: PositiveInteger
) -> RectangleMetricsResult:
    """Recover width and area from length and an even perimeter greater than twice length."""
    return RectangleMetricsResult(**rectangle_from_perimeter(length, perimeter))


@mcp.tool(name="verify_same_perimeter_counterexample", structured_output=True)
def verify_same_perimeter_counterexample_tool(
    first_length: PositiveInteger,
    first_width: PositiveInteger,
    second_length: PositiveInteger,
    second_width: PositiveInteger,
    target_perimeter: PositiveInteger,
) -> CounterexampleResult:
    """Check whether both rectangles match the target perimeter and have different areas.

    All arguments are positive integers in one length unit. A well-formed pair
    that fails the check returns is_counterexample=false and a reason.
    """
    result = verify_same_perimeter_counterexample(
        first_length, first_width, second_length, second_width, target_perimeter
    )
    return CounterexampleResult.model_validate(result)


def main() -> None:
    """Run the server on standard input and output."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
