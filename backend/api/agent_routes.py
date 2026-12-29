from fastapi import APIRouter

from backend.shared.common import AgentId
from .schemas import AgentRunResponse, RunAgent


def build_router(service):
    router = APIRouter(tags=["agents"])

    @router.post("/agents/{agent_id}/run")
    def run(agent_id: AgentId, body: RunAgent) -> AgentRunResponse:
        return service.run_agent(agent_id, body)

    return router
