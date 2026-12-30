"""Scoped challenge assembly using explicitly synthetic receipt attestations."""

import json
from dataclasses import replace
from unittest import TestCase

from backend.agents.mischief.execution import CandidatePlan, ChallengeTeaching, prepare_challenge
from backend.knowledge.evidence import TrustedReceipt, record_id
from backend.shared.runtime import ToolResult
from tests.knowledge.test_eiem_t2 import Replay


class TrustedChallengeTests(TestCase):
    def setUp(self):
        replay = Replay()
        replay.start()
        request = replay.context.requests["r2-ch"]
        self.request = request.model_copy(update={"context": {"state": replay.state.model_dump(mode="json")}})
        self.plan = CandidatePlan(candidates=[{"length": 5, "width": 3}, {"length": 6, "width": 2}],
                                  reason="尝试两组边长。")
        entries = []
        for key in ("tm1", "tm2", "tct"):
            event = replay.get_event(key)
            capture = replay.capture(event, mode="mcp_stdio")
            receipt = ToolResult.model_validate(event.payload["receipt"], strict=True)
            entries.append(TrustedReceipt(capture, receipt,
                record_id(capture.scope, "receipt", capture.version, capture.call_id)))
        self.entries = tuple(entries)

    def test_card_uses_trusted_values_and_does_not_send_receipt_ids_to_model(self):
        facts = prepare_challenge(self.request, self.plan, self.entries)
        _, user = facts.teaching_prompts()
        supplied = json.loads(user)["verified_counterexample"]
        self.assertEqual(supplied["perimeter"], 16)
        self.assertTrue(all("tool_result_id" not in row for row in supplied["rectangles"]))
        card = facts.build_card(self.request, ChallengeTeaching(question="你能再算一次周长吗？"))
        self.assertEqual(card.constraints, {"perimeter": 16})
        self.assertEqual(card.references, ["m1", "m2", "ct"])
        self.assertEqual([row["area"] for row in card.candidates], [15, 12])
        self.assertIn("面积分别是 15 和 12", card.conclusion)

    def test_rejects_forged_numeric_contents_reuse_scope_and_argument_order(self):
        first, second, verified = self.entries
        changed = first.receipt.model_copy(update={"result": {**first.receipt.result, "area": 999}})
        fixtures = {
            "modified math": (replace(first, receipt=changed), second, verified),
            "same call reused": (first, replace(second, capture=replace(second.capture, call_id=first.capture.call_id)), verified),
            "wrong scope": (replace(first, capture=replace(first.capture, scope=("other", "t2"))), second, verified),
            "wrong version": (replace(first, capture=replace(first.capture, version=2)), second, verified),
            "wrong event": (replace(first, capture=replace(first.capture, event_id="other")), second, verified),
            "mock capture": (replace(first, capture=replace(first.capture, mode="mock")), second, verified),
            "unattributed record": (replace(first, evidence_id="invented"), second, verified),
            "swapped inputs": (second, first, verified),
        }
        for case, entries in fixtures.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                prepare_challenge(self.request, self.plan, entries)
