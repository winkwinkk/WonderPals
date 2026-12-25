from backend.shared.decisions import ControlDecision
from backend.shared.state import DialogueState


def evaluate(state: DialogueState) -> ControlDecision:
    raise NotImplementedError("D2 根据当前版本的子目标、证据和预算判断")
