from dataclasses import dataclass

from backend.shared.runtime import DialogueEvent, SessionSnapshot
from backend.shared.services import Runtime, StateUpdater


@dataclass
class Engine:
    updater: StateUpdater
    runtime: Runtime

    def submit_event(self, run_id: str, event: DialogueEvent) -> SessionSnapshot:
        raise NotImplementedError("D3 接入会话、状态更新与终止判断")

    def step(self, run_id: str) -> SessionSnapshot:
        raise NotImplementedError("D3 每次最多执行一个角色")
