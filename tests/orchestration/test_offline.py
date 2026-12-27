import unittest
from experiments.offline import rows, trace
from experiments.offline_cases import cases, record, state
from backend.orchestration.scheduler import schedule, candidates
from backend.orchestration.termination import evaluate


class CardConsistency(unittest.TestCase):
    def setUp(self):
        self.s = next(s for name, s, *_ in cases() if name == "T2-111")
        self.review = self.s.evidence[-1]
        self.delivery = self.s.evidence[2]
        self.other = record("Z", "mischief", refs=["z"], goal="valid_pair")
        self.s.evidence.extend([record("z"), self.other])

    def test_review_of_unsupported_card(self):
        self.other.evidence_ids = []
        self.review.dependency_ids = ["Z"]
        self.assertEqual(evaluate(self.s).status, "CONTINUE")

    def test_two_valid_cards_but_split_proofs(self):
        self.review.dependency_ids = ["Z"]
        for _ in range(2):
            self.assertEqual(evaluate(self.s).status, "CONTINUE")
            self.s.evidence.reverse()

    def test_ambiguous_review(self):
        self.review.dependency_ids = ["K", "Z"]
        self.assertEqual(evaluate(self.s).status, "CONTINUE")

    def test_unlinked_delivery(self):
        self.delivery.dependency_ids = []
        self.assertEqual(evaluate(self.s).status, "CONTINUE")

    def test_second_card_has_complete_chain(self):
        self.review.dependency_ids = ["Z"]
        self.s.evidence.append(record("final", "delivery", ["Z"], goal="delivered"))
        for _ in range(2):
            decision = evaluate(self.s)
            self.assertEqual(decision.status, "COMPLETED")
            self.assertEqual(set(decision.evidence_ids), {"Z", "z", "b", "peer_review", "final"})
            self.s.evidence.reverse()


class Decisions(unittest.TestCase):
    def test_snapshots(self):
        for row in rows():
            with self.subTest(case=row["case"]):
                self.assertEqual(row["expected"], row["E1"])
                if row["expected"] == "CONTINUE":
                    self.assertEqual((1, 1), (row["S1_hit"], row["S2_hit"]))

    def test_order_invariance_and_sources(self):
        for name, s, expected, _ in cases():
            if expected != "CONTINUE":
                continue
            for cover in (False, True):
                d = schedule(s, "dynamic", coverage=cover)
                s.issues.reverse()
                self.assertEqual(d, schedule(s, "dynamic", coverage=cover), name)
                self.assertEqual(s.version, d.version)
                self.assertTrue(
                    any(
                        i.target_id == d.target_id
                        and set(i.trigger_ids) <= set(d.trigger_ids)
                        for i in s.issues
                    )
                )

    def test_coverage(self):
        for name, s, _, _ in cases():
            if name.startswith("competition"):
                self.assertEqual(
                    schedule(s, "dynamic", coverage=True).target_id, name[-1]
                )
                self.assertEqual(schedule(s, "dynamic").target_id, "K")

    def test_invalid_targets(self):
        for s in [
            state(("CHECK", "K")),
            state(("ERROR", "K"), data=[record("K")]),
            state(("EXPLAIN", "Q"), goal="hint"),
            state(("PEER_REVIEW", "K"), data=[record("K", "role_model")]),
        ]:
            self.assertFalse(candidates(s))
            self.assertIsNone(schedule(s, "dynamic").agent_id)

    def test_round_robin_empty_slot(self):
        s = state(("CHECK", "K"), data=[record("K")])
        self.assertTrue(candidates(s))
        self.assertEqual(schedule(s, "round_robin").action, "NO_CANDIDATE")

    def test_stagnation(self):
        for k in (2, 3):
            path, left = trace("S0", k, [("CHECK", "K")])
            self.assertEqual(left, int(k == 2))
            self.assertEqual(len(trace("S1", k, [("CHECK", "K")], success=False)[0]), k)

    def test_budget_required(self):
        s = state()
        s.budget.clear()
        self.assertEqual(evaluate(s).status, "PAUSED")
