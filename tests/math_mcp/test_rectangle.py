import unittest

from backend.math_mcp.rectangle import (
    rectangle_from_perimeter,
    rectangle_metrics,
    verify_same_perimeter_counterexample,
)


class RectangleMetricsTests(unittest.TestCase):
    def test_rectangle_and_square(self):
        for length, width, perimeter, area in ((5, 3, 16, 15), (3, 5, 16, 15), (4, 4, 16, 16)):
            with self.subTest(length=length, width=width):
                self.assertEqual(
                    rectangle_metrics(length, width),
                    {"length": length, "width": width, "perimeter": perimeter, "area": area},
                )

    def test_large_integer_sides_are_exact(self):
        size = 10**60
        self.assertEqual(rectangle_metrics(size, size + 1), {
            "length": size, "width": size + 1,
            "perimeter": 4 * size + 2, "area": 10**120 + size,
        })

    def test_rejects_invalid_sides(self):
        for value, error in ((0, ValueError), (-1, ValueError), (True, TypeError),
                             (2.0, TypeError), ("2", TypeError)):
            with self.subTest(value=value):
                with self.assertRaisesRegex(error, r"^length\b"):
                    rectangle_metrics(value, 3)
                with self.assertRaisesRegex(error, r"^width\b"):
                    rectangle_metrics(3, value)


class RectangleFromPerimeterTests(unittest.TestCase):
    def test_t3_before_and_after_perimeter_changes(self):
        for perimeter, width, area in ((20, 4, 24), (24, 6, 36)):
            with self.subTest(perimeter=perimeter):
                self.assertEqual(rectangle_from_perimeter(6, perimeter), {
                    "length": 6, "width": width, "perimeter": perimeter, "area": area,
                })

    def test_recovers_small_width_from_large_integer_perimeter(self):
        length = 10**60
        perimeter = 2 * length + 2
        self.assertEqual(rectangle_from_perimeter(length, perimeter), {
            "length": length, "width": 1, "perimeter": perimeter, "area": length,
        })

    def test_rejects_impossible_perimeters(self):
        for perimeter, reason in ((21, "must be even"), (12, "greater than twice length"),
                                  (10, "greater than twice length")):
            with self.subTest(perimeter=perimeter):
                with self.assertRaisesRegex(ValueError, reason):
                    rectangle_from_perimeter(6, perimeter)

    def test_rejects_invalid_length_and_perimeter(self):
        for value, error in ((0, ValueError), (-2, ValueError), (False, TypeError),
                             (20.0, TypeError), ("20", TypeError)):
            with self.subTest(value=value):
                with self.assertRaisesRegex(error, r"^length\b"):
                    rectangle_from_perimeter(value, 20)
                with self.assertRaisesRegex(error, r"^perimeter\b"):
                    rectangle_from_perimeter(6, value)


class CounterexampleTests(unittest.TestCase):
    def test_t2_valid_counterexample_and_swapped_rectangles(self):
        first = {"length": 5, "width": 3, "perimeter": 16, "area": 15}
        second = {"length": 6, "width": 2, "perimeter": 16, "area": 12}
        for left, right in ((first, second), (second, first)):
            with self.subTest(first=left, second=right):
                result = verify_same_perimeter_counterexample(
                    left["length"], left["width"], right["length"], right["width"], 16
                )
                self.assertEqual(result, {
                    "first": left, "second": right, "target_perimeter": 16,
                    "matches_target_perimeter": True, "areas_differ": True,
                    "is_counterexample": True, "reason": "different_areas",
                })

    def test_equal_areas_do_not_refute_the_claim(self):
        result = verify_same_perimeter_counterexample(5, 3, 3, 5, 16)
        self.assertTrue(result["matches_target_perimeter"])
        self.assertFalse(result["areas_differ"])
        self.assertFalse(result["is_counterexample"])
        self.assertEqual(result["reason"], "equal_area")

    def test_one_or_both_perimeters_fail_to_match(self):
        for first, second, target, actual_perimeters in (
            ((5, 3), (6, 3), 16, (16, 18)),
            ((6, 3), (5, 3), 16, (18, 16)),
            ((5, 3), (6, 2), 17, (16, 16)),
        ):
            with self.subTest(first=first, second=second, target=target):
                result = verify_same_perimeter_counterexample(*first, *second, target)
                self.assertEqual(
                    (result["first"]["perimeter"], result["second"]["perimeter"]), actual_perimeters
                )
                self.assertFalse(result["matches_target_perimeter"])
                self.assertTrue(result["areas_differ"])
                self.assertFalse(result["is_counterexample"])
                self.assertEqual(result["reason"], "perimeter_mismatch")

    def test_rejects_invalid_inputs_in_every_position(self):
        for index in range(5):
            for value, error in ((0, ValueError), (-1, ValueError), (True, TypeError),
                                 (3.0, TypeError), ("3", TypeError)):
                with self.subTest(index=index, value=value):
                    arguments = [5, 3, 6, 2, 16]
                    arguments[index] = value
                    with self.assertRaises(error):
                        verify_same_perimeter_counterexample(*arguments)
