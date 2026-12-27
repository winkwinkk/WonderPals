import unittest
from decimal import Decimal, localcontext

from backend.math_mcp.decimal_math import compare_decimal, equivalent_decimal


class CompareDecimalTests(unittest.TestCase):
    def test_less_than(self):
        self.assertEqual(compare_decimal("0.35", "0.4"), -1)

    def test_greater_than_with_operands_reversed(self):
        self.assertEqual(compare_decimal("0.4", "0.35"), 1)

    def test_equal_with_trailing_zero(self):
        self.assertEqual(compare_decimal("0.4", "0.40"), 0)

    def test_equal_zero_with_leading_and_trailing_zeros(self):
        self.assertEqual(compare_decimal("0", "000.000"), 0)

    def test_integer_and_decimal(self):
        self.assertEqual(compare_decimal("2", "2.01"), -1)
        self.assertEqual(compare_decimal("2", "2.00"), 0)

    def test_leading_and_trailing_zeros_on_nonzero_value(self):
        for value in ("002.0300", "02.030", "2.03000"):
            with self.subTest(value=value):
                self.assertEqual(compare_decimal(value, "2.03"), 0)
                self.assertEqual(compare_decimal(value, "2.029"), 1)
                self.assertEqual(compare_decimal(value, "2.031"), -1)

    def test_long_decimals_differing_only_at_last_digit(self):
        self.assertEqual(
            compare_decimal("0.1234567890123456789012345678901",
                            "0.1234567890123456789012345678902"),
            -1,
        )

    def test_low_decimal_context_precision(self):
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(compare_decimal("9.991", "9.992"), -1)

    def test_order_across_integer_digit_boundaries(self):
        for left, right in (("9.999", "10"), ("99.99", "100")):
            with self.subTest(left=left, right=right):
                self.assertEqual(compare_decimal(left, right), -1)

    def test_tiny_positive_decimal_is_greater_than_zero(self):
        tiny = "0." + "0" * 60 + "1"
        self.assertEqual(compare_decimal(tiny, "0"), 1)

    def test_large_values_with_small_differences(self):
        large = "1" + "0" * 60
        next_integer = "1" + "0" * 59 + "1"
        slightly_larger = large + "." + "0" * 60 + "1"
        for right in (next_integer, slightly_larger):
            with self.subTest(right=right):
                self.assertEqual(compare_decimal(large, right), -1)

    def test_reflexivity(self):
        for value in ("0", "000.000", "42", "002.0300", "0.000000001"):
            with self.subTest(value=value):
                self.assertEqual(compare_decimal(value, value), 0)

    def test_reversing_operands_negates_the_result(self):
        for left, right, expected in (
            ("12.005", "12.05", -1),
            ("8.500", "08.5", 0),
            ("12", "2.5", 1),
        ):
            with self.subTest(left=left, right=right):
                self.assertEqual(compare_decimal(left, right), expected)
                self.assertEqual(compare_decimal(right, left), -expected)

    def test_less_than_is_transitive(self):
        for first, second, third in (
            ("0.0001", "0.001", "0.01"),
            ("8.99", "9", "9.01"),
        ):
            with self.subTest(first=first, second=second, third=third):
                self.assertEqual(compare_decimal(first, second), -1)
                self.assertEqual(compare_decimal(second, third), -1)
                self.assertEqual(compare_decimal(first, third), -1)

    def test_rejects_non_strings_on_either_side(self):
        for value in (None, True, 1, 1.2, Decimal("1.2"), b"1.2", [], {}):
            with self.subTest(value=value):
                with self.assertRaisesRegex(TypeError, r"^left\b"):
                    compare_decimal(value, "0")
                with self.assertRaisesRegex(TypeError, r"^right\b"):
                    compare_decimal("0", value)

    def test_rejects_invalid_strings_on_either_side(self):
        for value in (
            "", " ", " 1", "1 ", "1\t", "1\n", "-1", "-0", "+1",
            "1e2", ".5", "1.", "1..2", "1,2", "1_000", "NaN", "Infinity",
            "１２", "1.٢", "1．2", "−1",
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, r"^left\b"):
                    compare_decimal(value, "0")
                with self.assertRaisesRegex(ValueError, r"^right\b"):
                    compare_decimal("0", value)


class EquivalentDecimalTests(unittest.TestCase):
    def test_equivalent_representations_in_both_orders(self):
        for left, right in (
            ("0.4", "0.40"), ("2.3", "2.300"), ("2", "2.000"),
            ("0", "0.000"), ("02.3", "2.30"),
        ):
            with self.subTest(left=left, right=right):
                self.assertIs(equivalent_decimal(left, right), True)
                self.assertIs(equivalent_decimal(right, left), True)

    def test_different_values_in_both_orders(self):
        self.assertIs(equivalent_decimal("0.35", "0.4"), False)
        self.assertIs(equivalent_decimal("0.4", "0.35"), False)

    def test_high_precision_equality_and_inequality(self):
        prefix = "0." + "0" * 60
        value = prefix + "1"
        self.assertIs(equivalent_decimal(value, value + "0"), True)
        self.assertIs(equivalent_decimal(value, prefix + "2"), False)

    def test_inherits_validation_on_either_side(self):
        for value, error in ((None, TypeError), (True, TypeError),
                             ("1e2", ValueError), ("-1", ValueError)):
            with self.subTest(value=value):
                with self.assertRaisesRegex(error, r"^left\b"):
                    equivalent_decimal(value, "0")
                with self.assertRaisesRegex(error, r"^right\b"):
                    equivalent_decimal("0", value)
