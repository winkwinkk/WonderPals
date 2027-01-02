import json
import unittest

from backend.agents.clever.agent import build_prompts, parse_card
from backend.agents.clever.output import CleverOutputError, RETRY_FORMAT, teaching_instructions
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

    def test_prompt_uses_one_teaching_shape_and_distinguishes_explain_from_hint(self):
        system, _ = build_prompts(request())
        self.assertIn("1 个十分之一等于 10 个百分之一", system)
        self.assertIn("可以明确说明原题答案", system)
        self.assertNotIn("mode=", system)
        self.assertNotIn("列入 pending_checks", system)
        self.assertNotIn("讲解不能泄露原题答案", system)
        self.assertIn("未转义的英文双引号", system)
        self.assertIn("只保留核对正确的教学步骤", system)
        hint, _ = build_prompts(request().model_copy(update={"action": "HINT"}))
        self.assertIn("必须提供 self_check", hint)
        self.assertIn("不揭示原题答案", hint)
        self.assertIn("未转义的英文双引号", RETRY_FORMAT)
        self.assertIn("学生的一个问题", teaching_instructions())

    def test_unescaped_quotes_are_rejected_and_valid_chinese_or_escaped_quotes_work(self):
        req = request()
        with self.assertRaises(CleverOutputError):
            parse_card('{"explanation":"0.4表示"十分之四"。"}', req)
        for text in ('0.4表示「十分之四」。', '0.4表示"十分之四"。'):
            raw = json.dumps({"explanation": text}, ensure_ascii=False)
            self.assertEqual(parse_card(raw, req).steps[0].explanation, text)
