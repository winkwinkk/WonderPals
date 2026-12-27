"""Deterministic matching of bounded mathematical claims and tool receipts."""

import json
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from backend.math_mcp.decimal_math import compare_decimal, equivalent_decimal
from backend.math_mcp.rectangle import (
    rectangle_from_perimeter,
    rectangle_metrics,
    verify_same_perimeter_counterexample,
)
from backend.shared.runtime import ToolResult


@dataclass(frozen=True)
class Rule:
    id: str
    tool_name: str
    argument_keys: tuple[str, ...]
    result_keys: tuple[str, ...]


@dataclass(frozen=True)
class Proposition:
    """A typed-by-rule claim. Expected values need not be mathematically true."""

    rule: Rule
    arguments: dict[str, JsonValue]
    expected: dict[str, JsonValue]
    unit: str | None = None


_RECTANGLE_FIELDS = ("length", "width", "perimeter", "area")
COMPARE = Rule("decimal.compare@1", "compare_decimal", ("left", "right"), ("comparison",))
EQUIVALENT = Rule("decimal.equivalent@1", "equivalent_decimal", ("left", "right"), ("equivalent", "rule"))
METRICS = Rule("rect.metrics@1", "rectangle_metrics", ("length", "width"), _RECTANGLE_FIELDS)
FROM_PERIMETER = Rule("rect.width_from_perimeter@1", "rectangle_from_perimeter",
                      ("length", "perimeter"), _RECTANGLE_FIELDS)
COUNTEREXAMPLE = Rule(
    "rect.counterexample@1", "verify_same_perimeter_counterexample",
    ("first_length", "first_width", "second_length", "second_width", "target_perimeter"),
    ("first", "second", "target_perimeter", "matches_target_perimeter", "areas_differ",
     "is_counterexample", "reason"),
)
_RULES = (COMPARE, EQUIVALENT, METRICS, FROM_PERIMETER, COUNTEREXAMPLE)


def canonical_json(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _calculate(rule: Rule, args: dict[str, JsonValue]) -> dict[str, JsonValue]:
    if set(args) != set(rule.argument_keys):
        raise ValueError("Unexpected tool arguments")
    match rule.tool_name:
        case "compare_decimal":
            return {"comparison": compare_decimal(args["left"], args["right"])}
        case "equivalent_decimal":
            left, right = args["left"], args["right"]
            equal = equivalent_decimal(left, right)
            if not equal:
                reason = "not_equivalent"
            elif left != right and left.partition(".")[0] == right.partition(".")[0]:
                reason = "trailing_zeros"
            else:
                reason = "numeric_equivalence"
            return {"equivalent": equal, "rule": reason}
        case "rectangle_metrics":
            return rectangle_metrics(**args)
        case "rectangle_from_perimeter":
            return rectangle_from_perimeter(**args)
        case "verify_same_perimeter_counterexample":
            return verify_same_perimeter_counterexample(**args)
        case _:
            raise ValueError("Unsupported math tool")


def validate_math_receipt(receipt: ToolResult) -> None:
    """Check an already attributed receipt, without asserting how it was obtained."""
    rule = next((rule for rule in _RULES if rule.tool_name == receipt.tool_name), None)
    if rule is None or receipt.error is not None or not isinstance(receipt.result, dict):
        raise ValueError("No successful supported tool result")
    if (set(receipt.result) != set(rule.result_keys)
            or canonical_json(receipt.result) != canonical_json(_calculate(rule, receipt.arguments))):
        raise ValueError("Receipt result does not match the tool contract")


def _fields(data: dict, required: set[str], optional: set[str] = frozenset()) -> None:
    if required - data.keys() or data.keys() - required - optional:
        raise ValueError("Unexpected proposition fields")


def parse_proposition(data: JsonValue) -> Proposition:
    if not isinstance(data, dict):
        raise ValueError("A structured proposition is required")
    kind = data.get("kind")
    unit = data.get("unit")
    if unit is not None and (not isinstance(unit, str) or not unit or unit != unit.strip()):
        raise ValueError("Invalid length unit")
    if kind == "decimal_compare":
        _fields(data, {"kind", "left", "right", "op"})
        op = data["op"]
        if not isinstance(op, str) or op not in {"lt", "eq", "gt"}:
            raise ValueError("Invalid comparison operator")
        rule, args = COMPARE, {key: data[key] for key in COMPARE.argument_keys}
        expected = {"comparison": {"lt": -1, "eq": 0, "gt": 1}[op]}
    elif kind == "decimal_equivalent":
        _fields(data, {"kind", "left", "right", "expected"}, {"rule"})
        if type(data["expected"]) is not bool:
            raise ValueError("Expected equivalence must be a boolean")
        rule, args = EQUIVALENT, {key: data[key] for key in EQUIVALENT.argument_keys}
        expected = {"equivalent": data["expected"]}
        if "rule" in data:
            label = data["rule"]
            if label not in ("trailing_zeros", "numeric_equivalence", "not_equivalent"):
                raise ValueError("Invalid equivalence rule")
            if (label == "not_equivalent") == data["expected"]:
                raise ValueError("Equivalence assertion contradicts its rule")
            expected["rule"] = label
    elif kind in ("rectangle_metrics", "rectangle_from_perimeter"):
        _fields(data, {"kind", *_RECTANGLE_FIELDS}, {"unit"})
        rule = METRICS if kind == "rectangle_metrics" else FROM_PERIMETER
        args = {key: data[key] for key in rule.argument_keys}
        expected = {key: data[key] for key in _RECTANGLE_FIELDS}
        if any(type(value) is not int or value <= 0 for value in expected.values()):
            raise ValueError("Rectangle fields must be positive integers")
    elif kind == "same_perimeter_counterexample":
        _fields(data, {"kind", "first", "second", "target_perimeter", "expected"}, {"unit"})
        args = {"target_perimeter": data["target_perimeter"]}
        for side in ("first", "second"):
            pair = data[side]
            if not isinstance(pair, dict):
                raise ValueError("A rectangle pair is required")
            _fields(pair, {"length", "width"})
            args.update({f"{side}_{key}": value for key, value in pair.items()})
        if type(data["expected"]) is not bool:
            raise ValueError("Expected counterexample must be a boolean")
        rule, expected = COUNTEREXAMPLE, {"is_counterexample": data["expected"]}
    else:
        raise ValueError("Unsupported proposition kind")
    _calculate(rule, args)  # Input validation only. Truth requires a matching receipt.
    return Proposition(rule, args, expected, unit)


def match_receipt(
    proposition: Proposition, receipt: ToolResult, *, unit: str | None = None,
) -> Literal["support", "refute"] | None:
    """Select polarity for a matching receipt, or ignore an unrelated receipt."""
    if (receipt.tool_name != proposition.rule.tool_name or unit != proposition.unit
            or canonical_json(receipt.arguments) != canonical_json(proposition.arguments)):
        return None
    validate_math_receipt(receipt)
    for key, value in proposition.expected.items():
        if canonical_json(receipt.result[key]) != canonical_json(value):
            return "refute"
    return "support"
