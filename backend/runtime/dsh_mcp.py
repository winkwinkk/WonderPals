"""Trusted SDK tool-event boundary; never infer calls from model final text."""
import json
from uuid import uuid4
from threading import RLock
from backend.knowledge.evidence import Capture
from backend.shared.runtime import DialogueEvent
from .dsh_adapter import DshError

NAMES = {'compare_decimal', 'equivalent_decimal', 'rectangle_metrics',
         'rectangle_from_perimeter', 'verify_same_perimeter_counterexample'}


class DshMcpClient:
    def __init__(self, adapter):
        self.adapter = adapter
        self._lock = RLock()
        self._captures, self._events, self._model_events = {}, {}, {}
        self.audit = []
        self.tools = set(NAMES)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False  # DshAdapter owns and reaps each worker and MCP subtree.

    def take_model_events(self, request_id):
        with self._lock:
            return self._model_events.pop(request_id, [])

    def capture(self, event):
        with self._lock:
            return self._captures.get(event.event_id) if self._events.get(event.event_id) == event else None

    def call(self, request, tool_name, arguments, *, unit=None):
        if tool_name not in NAMES:
            raise DshError('Unsupported math tool')
        response = self.adapter.run_math(request, tool_name, arguments)
        events = response.get('events', [])
        with self._lock:
            self._model_events.setdefault(request.request_id, []).extend(
                {**e, 'sdk_session_id': response.get('session_id')} for e in events)
        calls = [e for e in events if e.get('type') == 'tool/call']
        results = [e for e in events if e.get('type') == 'tool/result']
        if len(calls) != 1 or len(results) != 1:
            raise DshError('Expected exactly one native MCP call and result')
        call, result = calls[0], results[0]
        data, message = call['data'], result['data']['message']
        if (data['name'] != 'mcp__math__' + tool_name or not data.get('callId')
                or message['toolCallId'] != data['callId']
                or type(call.get('seq')) is not int or type(result.get('seq')) is not int
                or result['seq'] <= call['seq']
                or json.loads(data['arguments']) != arguments
                or type(message.get('isError')) is not bool):
            raise DshError('Native MCP identity or arguments mismatch')
        content = message.get('content')
        if not isinstance(content, list) or not content or any(c.get('type') != 'text' for c in content):
            raise DshError('Unsupported native MCP result content')
        text = '\n'.join(c['text'] for c in content)
        failed = message['isError']
        value = {} if failed else json.loads(text)
        session = response.get('session_id')
        if not isinstance(session, str) or not session:
            raise DshError('Missing native DSH session')
        call_id = session + ':' + data['callId']
        event_id = uuid4().hex
        event = DialogueEvent(event_id=event_id, run_id=request.run_id, task_id=request.task_id,
            version=request.version, type='TOOL_RESULT', source='runtime', related_ids=[],
            payload={'capture': 'mcp_stdio', 'is_error': failed, 'receipt': {
                'tool_result_id': call_id, 'source_event_id': event_id, 'request_id': request.request_id,
                'tool_name': tool_name, 'arguments': arguments, 'result': value,
                'error': 'DSH MCP tool failed' if failed else None}})
        with self._lock:
            if any(row['call_id'] == call_id for row in self.audit):
                raise DshError('Replayed native MCP call')
            self._captures[event_id] = Capture((request.run_id, request.task_id), request.version,
                event_id, request.request_id, call_id, 'mcp_stdio', unit)
            self._events[event_id] = event.model_copy(deep=True)
            self.audit.append({'call_id': call_id, 'event': event.model_dump(mode='json'),
                'transport': 'dsh_mcp_stdio', 'sdk_tool_events': [call, result]})
        return event
