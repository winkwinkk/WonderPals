"""Local math MCP transport and trusted captures for synchronous orchestration."""
from contextlib import asynccontextmanager, ExitStack
from datetime import timedelta
from pathlib import Path
import sys
from uuid import uuid4

from anyio.from_thread import start_blocking_portal
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from backend.knowledge.evidence import Capture
from backend.shared.runtime import DialogueEvent


@asynccontextmanager
async def _connect():
    params = StdioServerParameters(command=sys.executable,
        args=["-B", "-m", "backend.math_mcp.server"], cwd=Path(__file__).resolve().parents[2])
    async with stdio_client(params) as streams:
        async with ClientSession(*streams, read_timeout_seconds=timedelta(seconds=10)) as session:
            initialized = await session.initialize()
            if initialized.serverInfo.name != "WonderPals Math MCP Server":
                raise ValueError("Unexpected math MCP server")
            yield session


class MathMcpClient:
    """Own one local server process; use as a context manager, outside async code.

    Invocation UUIDs identify actual client calls, not JSON-RPC wire IDs.
    Captures come from the adapter registry, never from event payload labels.
    """
    def __init__(self):
        self._session = None

    def __enter__(self):
        self._stack = ExitStack()
        try:
            self._portal = self._stack.enter_context(start_blocking_portal())
            self._session = self._stack.enter_context(self._portal.wrap_async_context_manager(_connect()))
            self.tools = {tool.name for tool in self._portal.call(self._session.list_tools).tools}
            self._captures = {}
            self._events = {}
            self.audit = []
            return self
        except BaseException:
            self._stack.close()
            raise

    def __exit__(self, *exc):
        try:
            # Close the transport normally; don't inject a caller's exception
            # into SDK task groups, which would wrap it in an ExceptionGroup.
            self._stack.close()
            return False
        finally:
            self._session = None

    def call(self, request, tool_name, arguments, *, receipt_id=None, unit=None):
        if self._session is None:
            raise RuntimeError("MCP client is closed")
        if tool_name not in self.tools:
            raise ValueError("Unknown math MCP tool")
        call_id, event_id = uuid4().hex, uuid4().hex
        response = self._portal.call(self._session.call_tool, tool_name, arguments)
        raw = response.model_dump(mode="json")
        error = "\n".join(item.text for item in response.content if item.type == "text") if response.isError else None
        event = DialogueEvent(event_id=event_id, run_id=request.run_id, task_id=request.task_id,
            version=request.version, type="TOOL_RESULT", source="runtime", related_ids=[],
            payload={"capture": "mcp_stdio", "is_error": bool(response.isError), "receipt": {
                "tool_result_id": receipt_id or call_id, "source_event_id": event_id,
                "request_id": request.request_id, "tool_name": tool_name, "arguments": arguments,
                "result": response.structuredContent or {}, "error": error}})
        self._captures[event_id] = Capture((request.run_id, request.task_id), request.version,
            event_id, request.request_id, call_id, "mcp_stdio", unit)
        self._events[event_id] = event.model_copy(deep=True)
        self.audit.append({"call_id": call_id, "event": event.model_dump(mode="json"), "raw_response": raw})
        return event

    def capture(self, event):
        if self._events.get(event.event_id) == event:
            return self._captures.get(event.event_id)
        return None
