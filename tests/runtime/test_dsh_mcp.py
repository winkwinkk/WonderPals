import json
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from backend.runtime.dsh_mcp import DshMcpClient
from backend.runtime.dsh_adapter import DshError, DshAdapter, DshSettings, ROOT
from backend.runtime.dsh_worker import project_event
from tests.runtime.helpers import request


def response(error=False):
    return {'session_id': 'native-session', 'events': [
        {'type': 'assistant/message', 'usage': {'inputTokens': 5, 'outputTokens': 2}},
        {'type': 'tool/call', 'seq': 3, 'data': {'callId': 'rpc1',
            'name': 'mcp__math__compare_decimal', 'arguments': '{"left":"0.35","right":"0.4"}'}},
        {'type': 'tool/result', 'seq': 4, 'data': {'message': {'toolCallId': 'rpc1',
            'isError': error, 'content': [{'type': 'text', 'text': 'failed' if error else '{"comparison":-1}'}]}}}]}


class NativeMcpTests(TestCase):
    def test_native_application_records_sdk_events_and_total_usage(self):
        from fastapi.testclient import TestClient
        from backend.api.app import create_app
        class SdkDouble(DshAdapter):
            def __init__(self): pass
            def run_math(self, request, name, arguments):
                result=response()
                result['events'][1]['data'].update(name='mcp__math__'+name, arguments=json.dumps(arguments))
                result['events'][2]['data']['message']['content'][0]['text']=json.dumps({'equivalent':True,'rule':'trailing_zeros'})
                result['events'].append({'type':'assistant/message','usage':{'inputTokens':2,'outputTokens':1}})
                return result
            def run(self, *args, **kwargs):
                return {'final_response':'{"explanation":"4 个十分之一等于 40 个百分之一。"}',
                    'events':[{'type':'assistant/message','usage':{'inputTokens':3,'outputTokens':2}}]}
        with TemporaryDirectory() as folder:
            path=Path(folder)/'events.jsonl'
            with TestClient(create_app(adapter=SdkDouble(),log_path=path)) as client:
                sid=client.post('/sessions',json={}).json()['session_id']
                client.post(f'/sessions/{sid}/messages',json={'text':'为什么 0.4 等于 0.40？'})
                result=client.post(f'/sessions/{sid}/step').json()
                self.assertEqual(result['control_decision']['status'],'COMPLETED')
            rows=[json.loads(line) for line in path.read_text('utf-8').splitlines()]
            audit=next(row['payload'] for row in rows if row['source']=='runtime.dsh')
            self.assertEqual(audit['usage'],{'model_requests':3,'input_tokens':10,'output_tokens':5})
            self.assertEqual(len([e for e in audit['runtime_events'] if e['type']=='tool/result']),1)

    def test_adapter_native_patch_uses_existing_b_server_and_no_secret(self):
        with TemporaryDirectory() as folder:
            adapter=DshAdapter(DshSettings(model='test', api_key='private-key', home=Path(folder)))
            child=Mock(returncode=0)
            observed=[]
            def communicate(raw, **kwargs):
                payload=json.loads(raw);observed.append(payload)
                return json.dumps({'session_id':payload['session_id'],'finish_reason':'completed','events':[]}), ''
            child.communicate.side_effect=communicate
            with patch('backend.runtime.dsh_adapter.subprocess.Popen',return_value=child):
                adapter.run_math(request(), 'compare_decimal', {'left':'0.35','right':'0.4'})
            payload=observed[0]
            self.assertNotEqual(payload['config']['cwd'], str(ROOT))
            native=Path(payload['config']['patches'][-1]).read_text('utf-8')
            self.assertNotIn('private-key',native)
            config=json.loads(native)[0]['insert'][0]['config']
            self.assertEqual(config['args'], ['-B','-m','backend.math_mcp.server'])
            self.assertEqual(config['cwd'], str(ROOT))
            self.assertFalse(config['reconnect']['enabled'])

    def test_actual_sdk_pair_builds_bound_receipt_and_drains_usage_once(self):
        adapter = Mock(); adapter.run_math.return_value = response()
        with DshMcpClient(adapter) as tools:
            event = tools.call(request(), 'compare_decimal', {'left': '0.35', 'right': '0.4'})
            self.assertEqual(event.payload['receipt']['result'], {'comparison': -1})
            self.assertEqual(tools.capture(event).scope, ('run1', 'task1'))
            self.assertEqual(tools.capture(event).call_id, 'native-session:rpc1')
            self.assertIsNone(tools.capture(event.model_copy(update={'version': 2})))
            self.assertEqual(len(tools.take_model_events('req1')), 3)
            self.assertEqual(tools.take_model_events('req1'), [])
            with self.assertRaises(DshError):
                tools.call(request(), 'compare_decimal', {'left': '0.35', 'right': '0.4'})

    def test_missing_mismatched_and_extra_calls_are_rejected(self):
        for kind in ('missing', 'id', 'arguments', 'extra', 'order', 'namespace'):
            data = response()
            if kind == 'missing': data['events'].pop()
            elif kind == 'id': data['events'][2]['data']['message']['toolCallId'] = 'invented'
            elif kind == 'arguments': data['events'][1]['data']['arguments'] = '{}'
            elif kind == 'extra': data['events'].append(data['events'][1])
            elif kind == 'order': data['events'][2]['seq'] = 1
            else: data['events'][1]['data']['name'] = 'python_compare_decimal'
            adapter = Mock(); adapter.run_math.return_value = data
            with self.subTest(kind=kind), self.assertRaises(DshError):
                DshMcpClient(adapter).call(request(), 'compare_decimal', {'left':'0.35','right':'0.4'})

    def test_error_is_not_success_and_model_self_report_is_not_receipt(self):
        adapter=Mock(); adapter.run_math.return_value=response(True)
        event=DshMcpClient(adapter).call(request(), 'compare_decimal', {'left':'0.35','right':'0.4'})
        self.assertTrue(event.payload['is_error'])
        self.assertIsNotNone(event.payload['receipt']['error'])
        adapter.run_math.return_value={'session_id':'s','events':[], 'final_response':'I called MCP'}
        with self.assertRaises(DshError):
            DshMcpClient(adapter).call(request(), 'compare_decimal', {'left':'0.35','right':'0.4'})

    def test_projection_does_not_copy_unrelated_streams(self):
        raw={'type':'tool/call','seq':3,'data':{'callId':'rpc','name':'mcp__math__compare_decimal','arguments':'{}','reasoning':'private'}}
        self.assertNotIn('private', json.dumps(project_event(raw)))
