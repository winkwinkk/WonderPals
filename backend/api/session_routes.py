from fastapi import APIRouter

from backend.shared.runtime import SessionSnapshot
from .schemas import CreateSession, CreatedSession


def build_router(service):
    router = APIRouter(tags=["sessions"])

    @router.post("/sessions", status_code=201)
    def create(body: CreateSession) -> CreatedSession:
        return service.create(body)

    @router.get("/sessions/{id}")
    def get(id: str) -> SessionSnapshot:
        return service.read(id)

    return router
