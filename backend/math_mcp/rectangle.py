"""Exact whole-number rectangle calculations."""

from typing import Literal, TypedDict


class RectangleMetrics(TypedDict):
    length: int
    width: int
    perimeter: int
    area: int


CounterexampleReason = Literal["perimeter_mismatch", "equal_area", "different_areas"]


class CounterexampleCheck(TypedDict):
    first: RectangleMetrics
    second: RectangleMetrics
    target_perimeter: int
    matches_target_perimeter: bool
    areas_differ: bool
    is_counterexample: bool
    reason: CounterexampleReason


def _require_positive_integer(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value <= 0:
        raise ValueError(f"{name} must be positive")


def rectangle_metrics(length: int, width: int) -> RectangleMetrics:
    """Calculate perimeter and area for positive sides in the same unit."""
    _require_positive_integer(length, "length")
    _require_positive_integer(width, "width")
    return {
        "length": length,
        "width": width,
        "perimeter": 2 * (length + width),
        "area": length * width,
    }


def rectangle_from_perimeter(length: int, perimeter: int) -> RectangleMetrics:
    """Find the positive integer width for a length and an even perimeter."""
    _require_positive_integer(length, "length")
    _require_positive_integer(perimeter, "perimeter")
    if perimeter % 2 != 0:
        raise ValueError("perimeter must be even")
    width = perimeter // 2 - length
    if width <= 0:
        raise ValueError("perimeter must be greater than twice length")
    return rectangle_metrics(length, width)


def verify_same_perimeter_counterexample(
    first_length: int,
    first_width: int,
    second_length: int,
    second_width: int,
    target_perimeter: int,
) -> CounterexampleCheck:
    """Check whether two rectangles meet the target perimeter and differ in area."""
    _require_positive_integer(target_perimeter, "target_perimeter")
    first = rectangle_metrics(first_length, first_width)
    second = rectangle_metrics(second_length, second_width)
    matches_target_perimeter = first["perimeter"] == second["perimeter"] == target_perimeter
    areas_differ = first["area"] != second["area"]
    reason: CounterexampleReason
    if not matches_target_perimeter:
        reason = "perimeter_mismatch"
    elif not areas_differ:
        reason = "equal_area"
    else:
        reason = "different_areas"

    return {
        "first": first,
        "second": second,
        "target_perimeter": target_perimeter,
        "matches_target_perimeter": matches_target_perimeter,
        "areas_differ": areas_differ,
        "is_counterexample": matches_target_perimeter and areas_differ,
        "reason": reason,
    }
