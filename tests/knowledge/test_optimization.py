import unittest
from copy import deepcopy
from random import Random

from backend.knowledge.evidence import ChangeSet, EvidenceGraph, Justification, maintain
from backend.knowledge.state import plan_update
from backend.shared.state import Claim, Evidence
from experiments.evidence_benchmark import ABLATIONS
from experiments.evidence_benchmark_replay import replay_rows
from tests.knowledge.test_eiem import node
from tests.knowledge.test_eiem_t2 import Replay
from tests.knowledge.test_eiem_t3 import T3Replay, event


class ChangeSetTests(unittest.TestCase):
    def compare(self, old, new, prior, version, previous_version, journal):
        scanned, scan_stats = maintain(new, version, "incremental", old, previous_version, prior)
        explicit, stats = maintain(new, version, "incremental", old, previous_version, prior,
                                   changes=journal, verify_changes=True)
        full, _ = maintain(new, version, "full", old, previous_version, prior)
        self.assertEqual(explicit, scanned)
        self.assertEqual(explicit, full)
        self.assertEqual(stats.search, scan_stats.search)
        self.assertEqual(stats.rejudged, scan_stats.rejudged)
        self.assertEqual(stats.count_changes, scan_stats.count_changes)
        self.assertEqual(stats.seed_source, "changeset")
        self.assertIsNone(stats.fallback)
        return explicit

    def test_seed_journal_matches_scan_on_seeded_dag_sequences(self):
        for seed in (8474, 8751, 9931, 13733):
            rng = Random(seed)
            graph = EvidenceGraph()
            ids = [f"node-{i}" for i in range(18)]
            for i, key in enumerate(ids):
                graph.add(node(key, Evidence if i < 4 else Claim))
                if i >= 4:
                    for slot in range(2):
                        polarity = ("support", "support", "refute")[rng.randrange(3)]
                        premises = tuple(rng.sample(ids[:i], rng.choice((1, 2))))
                        graph.justify(Justification(f"{i}/{slot}", key, polarity, dependencies=premises))
            version = 1
            prior, _ = maintain(graph, version, "full")
            for step in range(28):
                with self.subTest(seed=seed, step=step):
                    old = graph.snapshot()
                    previous_version = version
                    graph.begin_changes()
                    key = rng.choice(ids)
                    graph.set_withdrawn((key,), withdrawn=key not in graph.withdrawn)
                    if step % 4 == 0:
                        proof_id = rng.choice(sorted(graph.justifications))
                        proof = graph.justifications[proof_id]
                        graph.remove_justification(proof_id)
                        if step % 8 == 0:
                            graph.justify(proof)
                    elif step % 4 == 1:
                        key = f"temporary-{step}"
                        graph.add(node(key, Evidence, version=version))
                        graph.replace_node(graph.nodes[key].model_copy(update={"reason": "changed"}))
                    elif step % 4 == 2:
                        graph.remove_node(f"temporary-{step - 1}")
                    elif step % 4 == 3:
                        version += 1
                        graph.change_version(previous_version, version)
                        graph.replace_node(graph.nodes[key].model_copy(update={"version": version}))
                    prior = self.compare(old, graph, prior, version, previous_version, graph.take_changes())

    def test_explicit_revision_conditions_and_cancelled_mutations(self):
        graph = EvidenceGraph()
        condition = node("c", Evidence).model_copy(update={"content": {"kind": "condition", "value": 20}})
        graph.add(condition)
        graph.add(node("q"))
        proof = Justification("proof", "q", "support", conditions=("c",))
        graph.justify(proof)
        old = graph.snapshot()
        prior, _ = maintain(old, 1, "full")
        graph.begin_changes()
        graph.remove_justification("proof")
        graph.justify(proof)
        graph.change_version(1, 2)
        graph.replace_node(condition.model_copy(update={"version": 2, "content": {"kind": "condition", "value": 24}}))
        changes = graph.take_changes()
        self.assertFalse(changes.proofs)
        self.assertEqual(changes.conditions, {"c"})
        self.assertEqual(changes.version_records, {"c", "q"})
        self.compare(old, graph, prior, 2, 1, changes)

    def test_debug_and_missing_revision_fallback_match_scan(self):
        graph = EvidenceGraph()
        graph.add(node("a", Evidence))
        graph.add(node("b"))
        graph.justify(Justification("support", "b", "support", ("a",)))
        prior, _ = maintain(graph, 1, "full")
        new = graph.snapshot()
        new.set_withdrawn(("a",))
        result, stats = maintain(new, 1, "incremental", graph, 1, prior,
                                 changes=ChangeSet(), verify_changes=True)
        self.assertEqual(result.records, new.rejudge(1))
        self.assertEqual(stats.seed_source, "scan")
        self.assertIn("disagrees", stats.fallback)
        result, stats = maintain(new, 2, "incremental", graph, 1, prior, changes=ChangeSet())
        self.assertEqual(result.records, new.rejudge(2))
        self.assertEqual(stats.seed_source, "scan")


class CopyIsolationTests(unittest.TestCase):
    def staged_t2(self):
        replay = Replay()
        replay.context.local_copy = replay.context.use_changeset = replay.context.verify_changeset = True
        return replay

    def test_new_public_and_nested_ledger_records_cannot_modify_previous_context(self):
        replay = self.staged_t2()
        replay.card()
        old_state, old_context = replay.state, replay.context
        plan = replay.play("trv")
        for stats in plan.maintenance:
            self.assertIsNone(stats.fallback)
        old_id = old_context.receipts["ct"].evidence_id
        current_public = next(record for record in replay.state.evidence if record.id == old_id)
        old_public = next(record for record in old_state.evidence if record.id == old_id)
        current_public.content["result"]["first"]["area"] = -1
        self.assertEqual(old_public.content["result"]["first"]["area"], 15)
        self.assertEqual(replay.context.judgments.records[old_id].content["result"]["first"]["area"], 15)
        replay.context.judgments.records[old_id].content["result"]["first"]["area"] = -2
        replay.context.graph.nodes[old_id].content["result"]["first"]["area"] = -3
        self.assertEqual(old_context.judgments.records[old_id].content["result"]["first"]["area"], 15)
        self.assertEqual(old_context.graph.nodes[old_id].content["result"]["first"]["area"], 15)
        self.assertEqual(old_context.receipts["ct"].receipt.result["first"]["area"], 15)
        self.assertIsNone(replay.context.graph.take_changes())

    def test_historical_versions_and_prior_state_are_isolated(self):
        replay = T3Replay("incremental")
        replay.context.local_copy = replay.context.use_changeset = replay.context.verify_changeset = True
        replay.apply(event("question", 1, "USER_INPUT", "student", {"text": "长方形长6，周长20，求面积。"}))
        replay.state.constraints["nested"] = {"items": [0]}
        original = replay.state
        replay.apply(event("revise-1", 1, "USER_CONSTRAINT_CHANGED", "student", {"text": "周长改为24。"}))
        two = replay.state
        replay.apply(event("revise-2", 2, "USER_CONSTRAINT_CHANGED", "student", {"text": "周长改为26。"}))
        replay.state.constraints["nested"]["items"].append(3)
        replay.context.version_history[2].snapshot.constraints["nested"]["items"].append(2)
        self.assertEqual(replay.context.version_history[1].snapshot.constraints["nested"]["items"], [0])
        self.assertEqual(original.constraints["nested"]["items"], [0])
        self.assertEqual(two.constraints["nested"]["items"], [0])
        self.assertEqual(replay.state.version, 3)

    def test_other_task_or_run_and_failed_events_leave_original_ledger_untouched(self):
        replay = self.staged_t2()
        replay.start()
        ctx = replay.context
        baseline = deepcopy(ctx)
        public = replay.state.model_copy(deep=True)
        for data in ({"task_id": "other-task"}, {"run_id": "other-run"}):
            foreign = replay.get_event("a2").model_copy(update=data)
            plan = plan_update(replay.state, foreign, ctx)
            self.assertEqual(plan.disposition, "stale")
            self.assertEqual(plan.context, baseline)
            plan.next_state.constraints["perimeter"] = 1000
            self.assertEqual(replay.state, public)
        bad = replay.get_event("a2")
        bad.payload["artifact"]["candidates"] = "invalid"
        plan = plan_update(replay.state, bad, ctx)
        self.assertEqual(plan.disposition, "invalid")
        self.assertEqual(ctx, baseline)
        self.assertEqual(replay.state, public)

    def test_all_teaching_events_match_across_ablation_variants(self):
        rows = list(replay_rows(1, 0, False, ABLATIONS))
        latency = [row for row in rows if row["kind"] == "latency"]
        self.assertEqual(len(latency), 28 * len(ABLATIONS))
        self.assertTrue(all(row["consistent"] for row in latency))
        self.assertTrue(any(row["disposition"] == "duplicate" for row in latency))
        self.assertTrue(any(row["disposition"] == "stale" for row in latency))
        self.assertTrue(any(row["disposition"] == "buffered" for row in latency))
        for scenario in ("T2", "T3", "T4"):
            self.assertTrue(all(row["control"] == "COMPLETED" for row in latency
                                if row["dataset"] == scenario and row["event"] == "fixture-delivery"))
