import re
from decimal import Decimal


_DECIMAL_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def compare_decimal(left: str, right: str) -> int:
    """Compare non-negative decimal strings, returning -1, 0, or 1.

    Raise TypeError for non-string arguments and ValueError for invalid format.
    """
    for name, value in (("left", left), ("right", right)):
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a string")
        if _DECIMAL_PATTERN.fullmatch(value) is None:
            raise ValueError(f"{name} must be a non-negative fixed-point decimal string")

    # Construct from strings and compare directly to preserve every digit.
    left_decimal = Decimal(left)
    right_decimal = Decimal(right)
    if left_decimal < right_decimal:
        return -1
    if left_decimal > right_decimal:
        return 1
    return 0


def equivalent_decimal(left: str, right: str) -> bool:
    """Return whether two strings represent the same non-negative decimal.

    Input validation and exceptions follow compare_decimal.
    """
    return compare_decimal(left, right) == 0
