"""Project current numeric constraints for models without editing stored facts."""
import json


def project_current_conditions(system, user, request):
    state = request.context.get('state', {})
    if state.get('goal') != 'solve':
        return system, user
    constraints = state.get('constraints', {})
    current = {key: value for key, value in constraints.items() if key != 'problem_text'}
    # json.loads makes an independent prompt copy. Never mutate request.context,
    # B's DialogueState, receipts, propositions or archived evidence.
    data = json.loads(user)
    if isinstance(data.get('constraints'), dict):
        data['constraints'] = dict(current)
    nested = data.get('context', {}).get('state')
    if isinstance(nested, dict):
        nested['constraints'] = dict(current)
    data['current_task'] = {'version': request.version, 'goal': state['goal'],
                            'constraints': current}
    data['historical_material'] = {'stored_problem_text': constraints.get('problem_text'),
        'usage': '原始题面仅供历史追溯，改题后不得据此恢复已被替换的旧条件。'}
    description = '当前版本 ' + str(request.version) + ' 的题设条件：' + json.dumps(current, ensure_ascii=False)
    if 'problem' in data:
        data['problem'] = description
    if 'question' in data.get('context', {}):
        data['context']['question'] = description
    system += ('\n本次教学以 current_task.constraints 中的当前结构化条件为准。'
        'historical_material 是历史题面，不是当前题设；proposition 或历史产物也不能覆盖当前条件。'
        '改题后的旧结果只是在新条件下失效，不表示旧题当时算错。'
        '讲解、举例和向学生提出的问题均须清楚区分当前条件与历史条件，不得把旧周长当作当前周长。')
    return system, json.dumps(data, ensure_ascii=False)
