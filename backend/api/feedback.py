"""Read-only student-facing feedback. B remains authoritative for state changes."""
from typing import Literal

from backend.shared.common import Contract
from backend.shared.runtime import SessionSnapshot


class Feedback(Contract):
    code: str
    message: str
    next_action: Literal["step", "edit_problem", "wait", "review", "none"]
    can_step: bool


def describe(snapshot: SessionSnapshot) -> Feedback:
    state, control = snapshot.state, snapshot.control_decision

    def result(code, message, action="none", can_step=False):
        return Feedback(code=code, message=message, next_action=action, can_step=can_step)

    if state.progress.stopped or control.status == "STOPPED":
        return result("STOPPED", "本次讨论已停止。可以新建一次讨论继续学习。")
    if state.goal == "solve" and {"length", "perimeter"} <= state.constraints.keys():
        length, perimeter = state.constraints["length"], state.constraints["perimeter"]
        if type(length) is int and type(perimeter) is int:
            if length <= 0 or perimeter <= 0:
                return result("INVALID_RECTANGLE", "长和周长都需要大于零，请检查题目中的数字。", "edit_problem")
            if perimeter % 2:
                return result("INVALID_RECTANGLE", "目前按整数边长计算，周长需要是偶数，请检查周长。", "edit_problem")
            if perimeter <= 2 * length:
                return result("INVALID_RECTANGLE", "按这些条件算出的宽不大于零，请检查长和周长。", "edit_problem")
    if control.status == "COMPLETED":
        return result("COMPLETED", "这一题的必要检查已完成。")
    if control.status == "WAIT_USER":
        return result("WAIT_USER", "请补充题目条件，或先写下你的尝试。", "edit_problem")
    if control.status == "PAUSED":
        if state.progress.steps >= state.budget.get("max_steps", float("inf")):
            return result("STEP_LIMIT", "本轮讨论已达到步数上限，请先查看已有结论。", "review")
        if snapshot.last_schedule and snapshot.last_schedule.action == "NO_CANDIDATE":
            return result("WAIT_RESULT", "暂时没有可以继续的步骤，正在等待计算结果或答案交付。", "wait")
        return result("PAUSED", "讨论暂时暂停，请先查看题目条件和已有结果。", "review")
    return result("READY", "可以继续下一步讨论。", "step", True)
