"""Expose WonderPals math tools over MCP stdio."""

from typing import Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, StrictStr

from .decimal_math import compare_decimal


mcp = FastMCP("WonderPals Math MCP Server")


class ComparisonResult(BaseModel):
    comparison: Literal[-1, 0, 1]


@mcp.tool(name="compare_decimal", structured_output=True)
def compare_decimal_tool(left: StrictStr, right: StrictStr) -> ComparisonResult:
    r"""Compare two finite non-negative decimal strings exactly.

    Inputs must match [0-9]+(?:\.[0-9]+)? using ASCII digits. Integers and
    leading or trailing zeros are allowed. Signs, exponents, and whitespace
    are invalid. The comparison is -1 if left < right, 0 if equal, or 1 if
    left > right.
    """
    return ComparisonResult(comparison=compare_decimal(left, right))


def main() -> None:
    """Run the server on standard input and output."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
