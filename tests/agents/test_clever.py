import json
import unittest

from backend.agents.clever.agent import build_prompts, parse_card
from tests.runtime.helpers import request


def card(mode="explain"):
    return {"mode": mode, "topic": "小数的位值", "steps": [
        {"explanation": "把十分之一换成百分之一来理解。", "question": None}],
        "example": None, "final_answer": None if mode == "hint" else "表示的数量相同。",
        "next_question": "你想先把哪一个数改写一下？" if mode == "hint" else None,
        "references": [], "pending_checks": ["数学解释待核验"], "collaboration_request": None}


class CleverTests(unittest.TestCase):
    def test_prompt_and_card(self):
        req = request()
        system, user = build_prompts(req)
        self.assertIn("小学四年级", system)
        self.assertIn("没有接入数学工具", system)
        self.assertEqual(json.loads(user)["context"], req.context)
        self.assertEqual(parse_card(json.dumps(card()), req).mode, "explain")

    def test_hint_preserves_student_answer(self):
        req = request().model_copy(update={"action": "HINT"})
        self.assertIsNone(parse_card(json.dumps(card("hint")), req).final_answer)
        for change in ({"final_answer": "0.35小于0.4"}, {"next_question": None}, {"mode": "explain"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_card(json.dumps(card("hint") | change), req)

    def test_rejects_invalid_sources_and_output(self):
        req = request()
        data = card() | {"references": ["E1"]}
        with self.assertRaises(ValueError):
            parse_card(json.dumps(data), req)
        self.assertEqual(parse_card(json.dumps(data), req, source_ids=["E1"]).references, ["E1"])
        for data in (card() | {"steps": []}, card() | {"extra": "unexpected"},
                     card() | {"pending_checks": [], "collaboration_request": "请复核"}):
            with self.assertRaises(ValueError):
                parse_card(json.dumps(data), req)
        with self.assertRaises(ValueError):
            parse_card("```json\n{}\n```", req)

    def test_unsupported_role_and_action(self):
        for req in (request("mischief"), request().model_copy(update={"action": "VERIFY"})):
            with self.assertRaises(ValueError):
                build_prompts(req)
