from typing import Protocol

from .runtime import AgentRequest, AgentResult, DialogueEvent
from .state import DialogueState


class StateUpdater(Protocol):
    def update_state(self, state: DialogueState, event: DialogueEvent) -> DialogueState: ...


class Runtime(Protocol):
    def execute_agent(self, request: AgentRequest) -> AgentResult: ...

    def log_event(self, event: DialogueEvent) -> None: ...
