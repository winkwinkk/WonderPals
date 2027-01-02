import json
from copy import deepcopy
from unittest import TestCase
from backend.runtime.model_input import project_current_conditions
from tests.runtime.helpers import request


class CurrentConditionTests(TestCase):
    def test_separates_old_text_from_new_constraints_without_mutating_request(self):
        constraints={'length':6,'perimeter':24,'problem_text':'长6，周长20，求面积。'}
        state={'goal':'solve','constraints':constraints}
        req=request().model_copy(update={'version':2,'context':{'state':state}})
        before=deepcopy(req.model_dump())
        for data in ({'constraints':constraints,'proposition':{'perimeter':24}},
                     {'context':{'state':state,'question':'周长20'},'problem':'周长20','facts':{'area':36}}):
            system, raw=project_current_conditions('base',json.dumps(data),req)
            result=json.loads(raw)
            self.assertEqual(result['current_task'],{'version':2,'goal':'solve','constraints':{'length':6,'perimeter':24}})
            self.assertEqual(result['historical_material']['stored_problem_text'],constraints['problem_text'])
            self.assertIn('不是当前题设',system)
            if 'constraints' in result:self.assertNotIn('problem_text',result['constraints'])
            if 'context' in result:
                self.assertNotIn('problem_text',result['context']['state']['constraints'])
                self.assertEqual(result['facts'],data['facts'])
                self.assertNotIn('周长20',result['problem'])
            self.assertEqual(req.model_dump(),before)

    def test_non_rectangle_inputs_are_unchanged(self):
        req=request().model_copy(update={'context':{'state':{'goal':'qa','constraints':{'left':'0.35','right':'0.4'}}}})
        self.assertEqual(project_current_conditions('system','{"question":"x"}',req),('system','{"question":"x"}'))

    def test_runtime_verify_receives_projected_current_version(self):
        from tests.integration.test_runtime_bridge import harness,incoming,ScriptedModel
        model=ScriptedModel()
        with harness(model) as (engine, store, sessions, runtime, adapter, tools):
            engine.submit_event('run1',incoming('长方形长6，周长20，求面积。'))
            engine.step('run1')
            engine.submit_event('run1',incoming('周长改为24，长仍为6。',kind='USER_CONSTRAINT_CHANGED'))
            engine.step('run1');engine.step('run1')
            data=model.verify_inputs[-1]
            self.assertEqual(data['constraints']['perimeter'],24)
            self.assertNotIn('problem_text',data['constraints'])
            self.assertEqual(data['current_task']['version'],2)
            self.assertIn('周长20',data['historical_material']['stored_problem_text'])
            self.assertIn('周长20',sessions.load('run1').state.constraints['problem_text'])
