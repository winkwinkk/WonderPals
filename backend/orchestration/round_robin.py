from backend.shared.common import AgentId

ORDER: tuple[AgentId, ...] = ("clever", "mischief", "role_model")


def next_agent(turn_index: int) -> AgentId:
    """每个实验会话独立计数，首轮为 0。"""
    if turn_index < 0:
        raise ValueError("轮次不能为负")
    return ORDER[turn_index % len(ORDER)]
