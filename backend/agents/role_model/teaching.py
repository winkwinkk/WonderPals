"""Current teaching inputs and explanations derived from a scoped, successful call."""

from dataclasses import dataclass

from backend.knowledge.math_claims import validate_math_receipt
from backend.shared.runtime import ToolResult
from backend.shared.state import DialogueState


def active_constraints(constraints: dict) -> dict:
    keys = ("problem_kind", "length", "width", "perimeter", "unit", "left", "right")
    return {key: constraints[key] for key in keys if key in constraints}


def revision_note(previous: DialogueState, current: DialogueState) -> str:
    """Explicit audit view only. Read adjacent snapshots from the same EIEM task."""
    if (previous.task_id != current.task_id or previous.version + 1 != current.version
            or previous.goal != "solve" or current.goal != "solve"
            or not all({"length", "perimeter"} <= state.constraints.keys() for state in (previous, current))):
        raise ValueError("Expected consecutive versions of one rectangle problem")
    changes = []
    for key, label in (("length", "长"), ("perimeter", "周长")):
        old, new = previous.constraints[key], current.constraints[key]
        if old != new:
            changes.append(f"原来的{label}{old}已失效，现在的{label}是{new}")
    return "。".join(changes) + "。" if changes else ""


@dataclass(frozen=True)
class Lesson:
    steps: tuple[str, ...]
    question: str
    confirmation: str | None = None

    @property
    def text(self) -> str:
        return "".join(self.steps)

    def accepts(self, explanation: str, verdict: str) -> bool:
        # Accept only whole, ordered statements. Substring matches can invert a verdict.
        for intro in ("", "我们一起检查。", "先看现在的条件。"):
            if explanation == intro + self.text:
                return True
            if (verdict == "correct" and self.confirmation
                    and explanation == intro + self.text + self.confirmation):
                return True
        return False

    def accepts_teaching(self, explanation: str, self_check: str | None, verdict: str) -> bool:
        """Shared conservative gate for any role using these verified steps."""
        return self_check in (None, self.question) and self.accepts(explanation, verdict)


def lesson_for(receipt: ToolResult, unit: str | None = None) -> Lesson:
    validate_math_receipt(receipt)
    args, result = receipt.arguments, receipt.result
    if receipt.tool_name == "compare_decimal":
        relation = {-1: "小于", 0: "等于", 1: "大于"}[result["comparison"]]
        return Lesson(("对齐小数点，从高位逐位比较。",
                       f"{args['left']}{relation}{args['right']}。"), "你先比较了哪一位？")
    if receipt.tool_name == "equivalent_decimal":
        reason = {
            "trailing_zeros": "在小数末尾添上或去掉零，大小不变。",
            "numeric_equivalence": "对齐小数点，两个数在相同数位上的值都相等。",
            "not_equivalent": "对齐小数点，有数位上的数字不同。",
        }[result["rule"]]
        relation = "等于" if result["equivalent"] else "不等于"
        return Lesson((reason, f"{args['left']}{relation}{args['right']}。"), "对齐小数点后，你发现了什么？")

    units = {"mm": "毫米", "cm": "厘米", "dm": "分米", "m": "米"}
    if unit is not None and unit not in units and unit not in units.values():
        raise ValueError("Unsupported teaching unit")
    length_unit = units.get(unit, unit or "")
    area_unit = f"平方{length_unit}" if length_unit else ""
    if receipt.tool_name == "verify_same_perimeter_counterexample":
        rows = (result["first"], result["second"])
        steps = tuple(f"第{i}组长{row['length']}{length_unit}、宽{row['width']}{length_unit}，"
                      f"周长是{row['perimeter']}{length_unit}，面积是{row['area']}{area_unit}。"
                      for i, row in enumerate(rows, 1))
        match = "两组周长都符合要求" if result["matches_target_perimeter"] else "有周长不符合要求"
        areas = "面积不同" if result["areas_differ"] else "面积相同"
        conclusion = "周长相同，面积不一定相同" if result["is_counterexample"] else "这两组不能作为反例"
        summary = f"目标周长是{result['target_perimeter']}{length_unit}。{match}，{areas}。{conclusion}。"
        return Lesson((*steps, summary), "你能分别核对两组的周长和面积吗？")

    length, width = result["length"], result["width"]
    perimeter, area = result["perimeter"], result["area"]
    if receipt.tool_name == "rectangle_from_perimeter":
        first = f"长是{length}{length_unit}，周长是{perimeter}{length_unit}。"
        second = f"周长的一半是长与宽的和，宽是{perimeter}÷2−{length}={width}{length_unit}。"
    else:
        first = f"长是{length}{length_unit}，宽是{width}{length_unit}。"
        second = f"长与宽的和乘以2，周长是（{length}+{width}）×2={perimeter}{length_unit}。"
    return Lesson((first, second, f"长乘以宽，面积是{length}×{width}={area}{area_unit}。"),
                  "你能用长和宽再算一次周长吗？",
                  f"所以这个长方形的面积确实是{area}{area_unit}，答案正确！")
