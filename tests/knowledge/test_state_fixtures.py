import json
import unittest
from unittest.mock import Mock

from backend.knowledge.state import EvidenceStateUpdater, plan_update
from backend.orchestration.engine import Engine
from backend.orchestration.scheduler import schedule
from backend.orchestration.termination import evaluate
from backend.shared.decisions import ControlDecision, ScheduleDecision
from backend.shared.runtime import DialogueEvent, SessionSnapshot
from backend.shared.state import DialogueState
from experiments.evidence_benchmark_replay import CASES, Replay
from experiments.state_fixtures import FIXTURE, generate
from tests.knowledge.test_eiem_t2 import Replay as T2Replay


def no_candidate(run, *, key="no-candidate", policy="dynamic", empty_slot=False):
    decision = schedule(run.state, policy)
    if decision.action != "NO_CANDIDATE":
        raise AssertionError(decision)
    return DialogueEvent(event_id=key, run_id=run.context.scope[0], task_id=run.context.scope[1],
                         version=run.state.version, type="NO_CANDIDATE", source="engine",
                         related_ids=decision.trigger_ids,
                         payload={"decision": decision.model_dump(mode="json"), "empty_slot": empty_slot})


class NoCandidateTests(unittest.TestCase):
    def test_normal_event_only_advances_ledger_and_is_idempotent(self):
        run = T2Replay()
        run.card()
        run.play("trv")
        run.play("a2r")
        event = no_candidate(run)
        state, context = run.state, run.context
        plan = run.apply(event)
        audit = plan.context.no_candidates[event.event_id]
        self.assertEqual(plan.disposition, "accepted")
        self.assertEqual(plan.next_state, state)
        self.assertEqual(plan.context.graph, context.graph)
        self.assertEqual(plan.context.revision, context.revision + 1)
        self.assertEqual(plan.maintenance, ())
        self.assertTupleEqual((audit.source, audit.version, audit.reason, audit.pending_receipt_ids),
                              ("engine", state.version, event.payload["decision"]["reason"], ()))
        self.assertNotIn(event.event_id, context.no_candidates)
        self.assertEqual(run.apply(event).disposition, "duplicate")
        reused = event.model_copy(deep=True)
        reused.payload["empty_slot"] = True
        self.assertEqual(run.apply(reused).disposition, "integrity_conflict")
        self.assertEqual(run.context.no_candidates, plan.context.no_candidates)

    def test_waiting_receipts_and_recovery(self):
        run = T2Replay()
        run.start()
        self.assertEqual(run.play("a2").disposition, "buffered")
        event = no_candidate(run)
        plan = run.apply(event)
        audit = plan.context.no_candidates[event.event_id]
        self.assertEqual(audit.pending_receipt_ids, ("ct", "m1", "m2"))
        self.assertIn("Tool receipts are still pending", plan.diagnostics)
        self.assertEqual(run.record("k").status, "PENDING")
        self.assertEqual(run.state.completed_subgoals, [])
        for key in ("tm1", "tm2", "tct"):
            run.play(key)
        self.assertEqual(run.record("k").status, "VERIFIED")
        self.assertEqual(run.context.pending_by_receipt, {})
        self.assertEqual(run.context.no_candidates[event.event_id], audit)

    def test_old_version_and_invalid_event_are_not_recorded(self):
        run = Replay("T3", "incremental", "latency")
        old = no_candidate(run, key="old")
        case = CASES["T3"]
        run.apply(run.event("question", "USER_INPUT", "student", {"text": case["input"]}))
        run.apply(run.event("revision", case["type"], "experiment", {"text": case["text"], "injected": True}))
        self.assertEqual(run.apply(old).disposition, "stale")
        self.assertEqual(run.context.no_candidates, {})
        for change in ({"source": "student"}, {"related_ids": ["mismatch"]}):
            event = old.model_copy(update={"version": 2, **change})
            self.assertEqual(run.apply(event).disposition, "invalid")
        self.assertFalse(run.context.no_candidates)

    def test_round_robin_slot_does_not_increment_engine_counters(self):
        run = T2Replay()
        run.start()
        event = no_candidate(run, policy="round_robin", empty_slot=True)
        plan = plan_update(run.state, event, run.context)
        self.assertEqual(plan.disposition, "accepted")
        self.assertTrue(plan.context.no_candidates[event.event_id].empty_slot)
        self.assertEqual(plan.context.no_candidates[event.event_id].trigger_ids, tuple(event.related_ids))
        self.assertEqual(plan.next_state.progress, run.state.progress)

    def test_actual_engine_keeps_its_pause_rule_while_reducer_records_waiting(self):
        run = T2Replay()
        run.start()
        run.play("a2")
        state = run.state
        snapshot = SessionSnapshot(run_id="r2", state=state, control_decision=evaluate(state),
                                   last_schedule=None, messages=[], usage_summary={})
        sessions, runtime = Mock(), Mock()
        sessions.load.return_value = snapshot
        staged = []
        updater = EvidenceStateUpdater(lambda scope: run.context, staged.append)
        result = Engine(updater, runtime, sessions).step("r2")
        [plan] = staged
        audit = plan.context.no_candidates[plan.event_id]
        self.assertEqual(result.control_decision.status, "PAUSED")
        self.assertEqual(result.state, state)
        self.assertEqual(audit.pending_receipt_ids, ("ct", "m1", "m2"))
        runtime.execute_agent.assert_not_called()
        self.assertEqual(runtime.log_event.call_args.args[0].event_id, audit.event_id)


class FixtureTests(unittest.TestCase):
    def test_checked_in_examples_reproduce_and_validate_against_shared_models(self):
        documented = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(documented, generate())
        self.assertFalse(documented["official_run"])
        for name, row in documented["snapshots"].items():
            with self.subTest(name=name):
                state = DialogueState.model_validate(row["state"], strict=True)
                control = ControlDecision.model_validate(row["control"], strict=True)
                decision = ScheduleDecision.model_validate(row["schedule"], strict=True)
                self.assertEqual((control.version, decision.version), (state.version, state.version))
                if name == "no_candidate":
                    event = DialogueEvent.model_validate(row["event"], strict=True)
                    self.assertEqual((event.type, decision.action), ("NO_CANDIDATE", "NO_CANDIDATE"))
        rows = documented["snapshots"]
        self.assertEqual(rows["t3_before_revision"]["state"]["version"], 1)
        self.assertEqual(rows["t3_after_revision"]["state"]["version"], 2)
        self.assertTrue(any(item["status"] == "INVALIDATED" for item in rows["t3_after_revision"]["state"]["claims"]))
        self.assertTrue(any(item["status"] == "PENDING" for item in rows["t3_pending_recalculation"]["state"]["claims"]))
        self.assertEqual(rows["t3_reverified"]["state"]["completed_subgoals"], ["calculation", "checked"])
        self.assertTrue(rows["t4_refuted"]["refutations"])
        self.assertEqual(rows["conflict"]["capture"], "mock_and_synthetic_rule")
        self.assertTrue(any(item["status"] == "CONFLICT" for item in rows["conflict"]["state"]["claims"]))
