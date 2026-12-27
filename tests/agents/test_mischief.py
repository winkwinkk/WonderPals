"""离线模拟回执，仅测试捣蛋鬼输入输出，不计入独立任务实测。"""
import json
import unittest

from backend.agents.mischief.agent import build_prompts, parse_card
from backend.shared.runtime import AgentRequest, ToolResult


class MischiefTests(unittest.TestCase):
    def setUp(self):
        self.req = AgentRequest(request_id="r", run_id="run", task_id="t", session_id="s",
                                version=1, agent_id="mischief", action="CHALLENGE",
                                target_id="p", context={"question": "周长16，面积一定相同吗？请复核"})
        rows = [dict(length=5, width=3, perimeter=16, area=15, tool_result_id="a"),
                dict(length=6, width=2, perimeter=16, area=12, tool_result_id="b")]
        self.tools = [
            ToolResult(tool_result_id=i, request_id="r", source_event_id=i, arguments={},
                       tool_name=name, result=result, error=None)
            for i, name, result in [("a", "rectangle_metrics", rows[0]),
                                    ("b", "rectangle_metrics", rows[1]),
                                    ("v", "verify_same_perimeter_counterexample", True)]
        ]
        self.card = dict(proposition="同周长面积一定相同", constraints={"perimeter": 16},
                         candidates=rows, references=["p", "a", "b", "v"],
                         conclusion="周长都是16，面积却一个是15，一个是12。", pending_checks=["同伴复核"],
                         collaboration_request="请检查两组长方形的周长和面积。")

    def parse(self):
        return parse_card(json.dumps(self.card), self.req, self.tools, source_ids=["p"])

    def test_prompt_and_card(self):
        system, data = build_prompts(self.req)
        self.assertIn("rectangle_metrics", system)
        self.assertEqual(json.loads(data)["context"], self.req.context)
        self.assertEqual(self.parse().model_dump(), self.card)

    def test_no_counterexample(self):
        self.tools.clear()
        self.card.update(constraints={"perimeter": 4}, candidates=[], references=[],
                         conclusion="暂未找到第二种组合。", pending_checks=["检查边长限制"],
                         collaboration_request=None)
        self.assertEqual(self.parse().candidates, [])

    def test_invalid_receipts(self):
        for change in ({"request_id": "old"}, {"error": "timeout"}, {"tool_name": "other"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                original = self.tools[2]
                self.tools[2] = original.model_copy(update=change)
                try:
                    self.parse()
                finally:
                    self.tools[2] = original

    def test_unknown_reference(self):
        self.card["references"].append("made-up")
        with self.assertRaises(ValueError):
            self.parse()

    def test_reused_receipt(self):
        self.card["candidates"][1]["tool_result_id"] = "a"
        with self.assertRaises(ValueError):
            self.parse()
