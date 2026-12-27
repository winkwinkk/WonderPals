import json
import unittest
from pathlib import Path

from backend.knowledge.evidence import Capture, EvidenceContext
from backend.knowledge.state import EvidenceStateUpdater, plan_fixture_delivery, plan_update
from backend.orchestration.scheduler import schedule
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentRequest, DialogueEvent
from backend.shared.state import DialogueState


FIXTURE = Path(__file__).parents[2] / "fixtures/state/t2.eiem.mock.json"


class Replay:
    """Explicit in-memory unit of work for tests, not a production session store."""

    def __init__(self):
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.state = DialogueState.model_validate(self.fixture["initial_state"])
        self.context = EvidenceContext(("r2", "t2"), 1, allow_fixture_inputs=True)
        self.steps = {x["event"]["event_id"]: x for x in self.fixture["steps"] if "event" in x}

    def known_id(self, alias):
        return self.context.aliases["question" if alias == "q" else alias]

    def register_request(self, key, alias, agent, action):
        self.context.requests[key] = AgentRequest(request_id=key, run_id="r2", task_id="t2",
            session_id="session2", version=1, agent_id=agent, action=action,
            target_id=self.known_id(alias), context={})

    def get_event(self, key):
        data = json.loads(json.dumps(self.steps[key]["event"]))
        result = data["payload"]
        if data["type"] == "AGENT_RESULT":
            target = self.known_id(result["decision"]["target_id"])
            result["decision"]["target_id"] = target
            data["related_ids"] = [target]
        return DialogueEvent.model_validate(data)

    def capture(self, event, mode="mock", call_id=None):
        return Capture(self.context.scope, event.version, event.event_id,
                       event.payload["receipt"]["request_id"], call_id or event.event_id, mode)

    def commit(self, plan):
        assert plan.scope == self.context.scope and plan.base_revision == self.context.revision
        self.context, self.state = plan.context, plan.next_state
        return plan

    def apply(self, event, capture=None):
        return self.commit(plan_update(self.state, event, self.context, capture=capture))

    def play(self, key):
        if key == "d2":
            return self.commit(plan_fixture_delivery(self.state, self.context, key, self.known_id("k")))
        event = self.get_event(key)
        return self.apply(event, self.capture(event) if event.type == "TOOL_RESULT" else None)

    def start(self):
        self.play("u2")
        self.register_request("r2-ch", "q", "mischief", "CHALLENGE")

    def card(self, order=("a2", "tm1", "tm2", "tct")):
        self.start()
        for key in order:
            self.play(key)
        self.register_request("r2-rv", "k", "role_model", "VERIFY")

    def record(self, alias):
        rid = self.known_id(alias)
        return next(x for x in self.state.claims + self.state.evidence if x.id == rid)


class T2ReplayTests(unittest.TestCase):
    def assert_control(self, replay, status, action=None, target=None):
        control = evaluate(replay.state)
        self.assertEqual(control.status, status)
        if action is not None:
            decision = schedule(replay.state, "dynamic")
            self.assertEqual(decision.action, action)
            if target:
                self.assertEqual(decision.target_id, replay.known_id(target))
                self.assertEqual(decision.agent_id, {"CHALLENGE": "mischief", "VERIFY": "role_model"}[action])
        return control

    def test_t2_real_reducer_with_a_evaluation(self):
        r = Replay()
        r.start()
        self.assert_control(r, "CONTINUE", "CHALLENGE", "q")
        self.assertEqual(r.record("q").status, "PENDING")
        self.assertEqual(r.play("a2").disposition, "buffered")
        self.assertEqual(r.record("k").status, "PENDING")
        self.assertFalse(r.record("k").evidence_ids)
        self.assertEqual(r.state.completed_subgoals, [])
        for key in ("tm1", "tm2"):
            self.assertEqual(r.play(key).disposition, "accepted")
            self.assertEqual(r.record("k").status, "PENDING")
        r.play("tct")
        self.assertEqual(r.record("q").status, "REJECTED")
        self.assertEqual(r.record("k").status, "VERIFIED")
        self.assertEqual(r.state.completed_subgoals, ["valid_pair"])
        self.assertEqual([i.kind for i in r.state.issues], ["PEER_REVIEW"])
        tool_ids = {r.context.receipts[rid].evidence_id for rid in ("m1", "m2", "ct")}
        self.assertEqual(set(r.record("k").evidence_ids), tool_ids)
        self.assert_control(r, "CONTINUE", "VERIFY", "k")
        r.register_request("r2-rv", "k", "role_model", "VERIFY")
        r.play("trv")
        self.assert_control(r, "CONTINUE", "VERIFY", "k")
        r.play("a2r")
        self.assertEqual(r.record("review").dependency_ids, [r.known_id("k")])
        self.assertEqual(r.record("review").evidence_ids, [r.context.receipts["rv"].evidence_id])
        self.assertEqual(r.state.completed_subgoals, ["valid_pair", "peer_review"])
        self.assertEqual(r.state.issues, [])
        self.assert_control(r, "CONTINUE", "NO_CANDIDATE")
        r.play("d2")
        self.assertEqual(r.state.completed_subgoals, ["valid_pair", "peer_review", "delivered"])
        decision = self.assert_control(r, "COMPLETED")
        self.assertTrue(tool_ids <= set(decision.evidence_ids))
        self.assertEqual(r.state.progress.steps, 0)

    def test_tool_first_and_review_first(self):
        r = Replay()
        r.card(("tm2", "tct", "tm1", "a2"))
        self.assertEqual(r.record("k").status, "VERIFIED")
        self.assertEqual(r.play("a2r").disposition, "buffered")
        self.assertEqual(r.record("review").status, "PENDING")
        r.play("trv")
        r.play("d2")
        self.assert_control(r, "COMPLETED")

    def test_non_independent_review_cannot_complete(self):
        r = Replay()
        r.card()
        event = r.get_event("a2r")
        event.payload["tool_result_ids"] = ["ct"]
        r.apply(event)
        r.play("d2")
        self.assertEqual(r.record("review").status, "PENDING")
        self.assert_control(r, "CONTINUE", "VERIFY", "k")
        duplicate_call = r.get_event("trv")
        self.assertEqual(r.apply(duplicate_call, r.capture(duplicate_call, call_id="tct")).disposition, "invalid")

    def test_mixing_two_verified_cards_does_not_complete(self):
        r = Replay()
        r.card()
        r.register_request("r2-other", "q", "mischief", "CHALLENGE")
        for key in ("tm1", "tm2", "tct"):
            event = r.get_event(key)
            event.event_id += "-other"
            receipt = event.payload["receipt"]
            receipt.update(request_id="r2-other", source_event_id=event.event_id)
            receipt["tool_result_id"] += "-other"
            r.apply(event, r.capture(event))
        other = r.get_event("a2")
        other.event_id = "other-card-event"
        other.payload.update(request_id="r2-other", result_id="other-card")
        other.payload["tool_result_ids"] = [x + "-other" for x in other.payload["tool_result_ids"]]
        other.payload["artifact"]["references"] = other.payload["tool_result_ids"]
        for row in other.payload["artifact"]["candidates"]:
            row["tool_result_id"] += "-other"
        r.apply(other)
        self.assertEqual(r.record("other-card").status, "VERIFIED")
        qid = r.known_id("q")
        self.assertEqual(r.context.judgments.arguments[qid].live_refutation_count, 2)
        bad_review = r.get_event("a2r")
        bad_review.payload["artifact"]["target_id"] = "other-card"
        self.assertEqual(r.apply(bad_review).disposition, "invalid")
        r.play("trv")
        r.play("a2r")
        r.commit(plan_fixture_delivery(r.state, r.context, "wrong-card-delivery", r.known_id("other-card")))
        self.assert_control(r, "CONTINUE")
        self.assertIsNotNone(r.record("review"))

        r.context.revoked_requests.add("r2-other")
        r.play("d2")
        self.assertEqual(r.record("other-card").status, "INVALIDATED")
        self.assertEqual(r.record("q").status, "REJECTED")
        self.assertEqual(r.context.judgments.arguments[qid].live_refutation_count, 1)
        self.assert_control(r, "COMPLETED")

    def test_adapter_uses_existing_two_argument_signature(self):
        r = Replay()
        staged = []
        updater = EvidenceStateUpdater(lambda scope: r.context, staged.append, r.capture)
        returned = updater.update_state(r.state, r.get_event("u2"))
        self.assertEqual(r.state.issues, [])
        self.assertEqual(r.context.revision, 0)
        r.commit(staged.pop())
        self.assertEqual(returned, r.state)
        self.assert_control(r, "CONTINUE", "CHALLENGE", "q")
