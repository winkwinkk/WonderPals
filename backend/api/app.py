"""Run locally: python -m uvicorn backend.api.app:app --host 127.0.0.1"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.runtime.dsh_adapter import DshAdapter, DshSettings, DshError
from backend.runtime.evidence_session import EvidenceUpdateRejected
from backend.runtime.executor import DshExecutor
from backend.runtime.integrated import IntegratedRuntime
from backend.runtime.logger import JsonlLogger
from backend.runtime.math_mcp import MathMcpClient
from backend.runtime.dsh_mcp import DshMcpClient
from backend.runtime.session import SessionConflict, StepInProgress
from . import agent_routes, session_routes, control_routes, evidence_routes
from .service import ApplicationService, InvalidAgentTask, RuntimeUnavailable


class LazyDshAdapter:
    def check_ready(self):
        try:
            DshSettings.from_env()
        except (DshError, ValueError):
            raise RuntimeUnavailable() from None

    def run_math(self, *args, **kwargs):
        return DshAdapter(DshSettings.from_env()).run_math(*args, **kwargs)

    def run(self, *args, **kwargs):
        return DshAdapter(DshSettings.from_env()).run(*args, **kwargs)


def create_app(*, service=None, tools_factory=None, adapter=None,
               log_path: str | Path = "runs/web/events.jsonl", cors_origins=()):
    @asynccontextmanager
    async def lifespan(app):
        if service is not None:
            app.state.service = service
            yield
        else:
            model = adapter or LazyDshAdapter()
            logger = JsonlLogger(log_path)
            if tools_factory is not None:
                factory = tools_factory
            elif isinstance(model, (DshAdapter, LazyDshAdapter)):
                factory = lambda: DshMcpClient(model)
            else:
                factory = MathMcpClient
            with factory() as tools:
                app.state.service = ApplicationService(IntegratedRuntime(model, logger, tools), tools,
                    text_runtime=DshExecutor(model, logger),
                    check_ready=model.check_ready if isinstance(model, LazyDshAdapter) else None)
                yield
            del app.state.service

    app = FastAPI(title="WonderPals", version="0.1.0", lifespan=lifespan)
    if cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(cors_origins),
                           allow_methods=["GET", "POST"], allow_headers=["Content-Type"])

    # Resolve the service at request time: lifespan owns runtime resources.
    class ServiceProxy:
        def __getattr__(self, name):
            return getattr(app.state.service, name)
    proxy = ServiceProxy()
    app.include_router(session_routes.build_router(proxy))
    app.include_router(agent_routes.build_router(proxy))
    app.include_router(control_routes.build_router(proxy, lambda sid: proxy.resolve_run_id(sid)))
    app.include_router(evidence_routes.build_router(lambda sid: proxy.read_evidence(sid)))

    async def invalid(_request: Request, _exc):
        return JSONResponse(status_code=422, content={"detail": "请求参数或题目无效，请检查后重试"})

    async def missing(_request: Request, _exc):
        return JSONResponse(status_code=404, content={"detail": "会话不存在"})

    async def conflict(_request: Request, _exc):
        return JSONResponse(status_code=409, content={"detail": "会话正在执行或已更新，请刷新后重试"})

    async def unavailable(_request: Request, _exc):
        return JSONResponse(status_code=503, content={"detail": "模型服务尚未配置，请检查后端本地设置"})

    async def internal(_request: Request, _exc):
        return JSONResponse(status_code=500, content={"detail": "服务暂时无法处理请求"})

    for kind in (RequestValidationError, EvidenceUpdateRejected, InvalidAgentTask):
        app.add_exception_handler(kind, invalid)
    app.add_exception_handler(KeyError, missing)
    for kind in (SessionConflict, StepInProgress):
        app.add_exception_handler(kind, conflict)
    app.add_exception_handler(RuntimeUnavailable, unavailable)
    app.add_exception_handler(Exception, internal)
    return app


app = create_app()
