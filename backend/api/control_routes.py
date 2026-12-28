"""C mounts build_router(engine, resolve_run_id) on its FastAPI app."""

from typing import Callable
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import PositiveInt

from backend.orchestration.engine import Engine
from backend.shared.common import AgentId, Contract
from backend.shared.runtime import DialogueEvent, SessionSnapshot
from backend.runtime.session import SessionConflict, StepInProgress
from backend.runtime.evidence_session import EvidenceUpdateRejected
from .feedback import Feedback, describe

POST_PATHS = ("/sessions/{id}/messages", "/sessions/{id}/step", "/sessions/{id}/stop")


class Message(Contract):
    text: str
    requested_agent: AgentId | None = None
    change_constraints: bool = False
    version: PositiveInt | None = None


def build_router(engine: Engine, resolve_run_id: Callable[[str], str]) -> APIRouter:
    router = APIRouter(tags=["control"])

    def perform(operation, *args):
        try:
            return operation(*args)
        except StepInProgress:
            raise HTTPException(409, "正在执行这次讨论，请等待结果") from None
        except SessionConflict:
            raise HTTPException(409, "会话已更新，请刷新后重试") from None
        except EvidenceUpdateRejected:
            raise HTTPException(422, "暂不支持这道题或条件表述，请检查题目后重试") from None

    def resolve(id):
        try:
            run = resolve_run_id(id)
            if engine.sessions.session_id(run) != id:
                raise KeyError(id)
            return run
        except KeyError:
            raise HTTPException(404, "会话不存在") from None

    def submit(id, msg=None):
        run = resolve(id)
        with engine._lock:
            state = engine.sessions.load(run).state
            kind = "USER_STOP"
            payload = {}
            if msg:
                if msg.version is not None and msg.version != state.version:
                    raise HTTPException(409, "题目已更新，请刷新")
                if state.progress.stopped:
                    raise HTTPException(409, "会话已停止")
                kind = (
                    "USER_CONSTRAINT_CHANGED"
                    if msg.change_constraints
                    else "USER_INPUT"
                )
                payload = msg.model_dump(
                    exclude={"version", "change_constraints"}, exclude_none=True
                )
            return engine.submit_event(
                run,
                DialogueEvent(
                    event_id=uuid4().hex,
                    run_id=run,
                    task_id=state.task_id,
                    version=state.version,
                    type=kind,
                    source="student",
                    payload=payload,
                    related_ids=[],
                ),
            )

    @router.post(POST_PATHS[0])
    def messages(id: str, message: Message) -> SessionSnapshot:
        return perform(submit, id, message)

    @router.post(POST_PATHS[1])
    def step(id: str) -> SessionSnapshot:
        return perform(engine.step, resolve(id))

    @router.post(POST_PATHS[2])
    def stop(id: str) -> SessionSnapshot:
        return perform(submit, id)

    @router.get("/sessions/{id}/feedback")
    def feedback(id: str) -> Feedback:
        run = resolve(id)
        with engine._lock:
            return describe(engine.sessions.load(run))

    return router
