from backend.shared.common import Policy
from backend.shared.decisions import ScheduleDecision
from backend.shared.state import DialogueState


def schedule(state: DialogueState, policy: Policy) -> ScheduleDecision:
    raise NotImplementedError("D2 实现动态调度，D4 接入固定轮询")
