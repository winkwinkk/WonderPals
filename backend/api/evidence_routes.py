"""C mounts this router with an authorized, read-only session evidence provider."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from backend.knowledge.evidence_query import (
    EvidenceQuery,
    EvidenceReadView,
    EvidenceResponse,
    EvidenceUnavailable,
    query_evidence,
)


class _EvidenceRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def validate(request: Request):
            try:
                return await handle(request)
            except RequestValidationError:
                # Validation data may contain pasted credentials in values or field names.
                return JSONResponse(status_code=422, content={"detail": [{
                    "loc": ["query"], "msg": "无效的证据查询参数", "type": "value_error",
                }]})

        return validate


def build_router(read_evidence: Callable[[str], EvidenceReadView]) -> APIRouter:
    router = APIRouter(tags=["evidence"], route_class=_EvidenceRoute)

    @router.get("/sessions/{id}/evidence", responses={404: {"description": "会话、版本或证据不存在"},
                                                     409: {"description": "证据快照暂不可用"}})
    def evidence(id: str, query: Annotated[EvidenceQuery, Query()]) -> EvidenceResponse:
        try:
            view = read_evidence(id)
            return query_evidence(id, view, query)
        except KeyError:
            raise HTTPException(404, "会话、版本或证据不存在") from None
        except EvidenceUnavailable:
            raise HTTPException(409, "证据快照暂不可用") from None

    return router
