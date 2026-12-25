import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from backend.orchestration.engine import Engine
from backend.orchestration.round_robin import next_agent
from backend.shared.decisions import ControlDecision, ScheduleDecision

DATA = json.loads((Path(__file__).parents[1] / "fixtures/decisions/t2.mock.json").read_text("utf-8"))


class ContractTests(unittest.TestCase):
    def test_decisions(self):
        self.assertTrue(DATA["mock"])
        for model, key in [(ScheduleDecision, "schedule"), (ControlDecision, "control")]:
            for row in DATA[key]:
                self.assertEqual(model.model_validate(row).model_dump(), row)

    def test_invalid_agent(self):
        for index, agent in [(0, None), (2, "clever"), (1, "unknown")]:
            with self.assertRaises(ValidationError):
                ScheduleDecision(**(DATA["schedule"][index] | {"agent_id": agent}))

    def test_version(self):
        with self.assertRaises(ValidationError):
            ControlDecision(**(DATA["control"][0] | {"version": 0}))

    def test_rotation(self):
        self.assertEqual([next_agent(i) for i in range(6)],
                         ["clever", "mischief", "role_model"] * 2)
