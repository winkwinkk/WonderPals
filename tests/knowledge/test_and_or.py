import unittest

from backend.knowledge.evidence import EvidenceGraph, Justification, maintain
from backend.shared.state import Claim, Evidence
from tests.knowledge.test_eiem import node


def tool(key, call, version=1):
    return node(key, Evidence, version).model_copy(
        update={"source_type": "tool", "source_id": "event-" + key, "content": {"call_id": call}}
    )


class AndOrTests(unittest.TestCase):
    def compare(self, before, after, version=1, previous_version=1):
        previous, _ = maintain(before, previous_version, "full")
        full, full_stats = maintain(after, version, "full", before, previous_version, previous)
        local, local_stats = maintain(after, version, "incremental", before, previous_version, previous)
        self.assertEqual(local, full)
        self.assertIsNone(local_stats.fallback)
        self.assertEqual(local_stats.count_changes, full_stats.count_changes)
        return local, local_stats

    def test_alternatives_withdraw_recover_and_switch_public_proof(self):
        graph = EvidenceGraph()
        for record in (node("condition", Evidence), tool("r1", "call1"), tool("r2", "call2"),
                       node("answer"), node("downstream"), node("independent", Evidence)):
            graph.add(record)
        proof_a = Justification("a", "answer", "support", evidence=("r1",), conditions=("condition",))
        proof_b = Justification("b", "answer", "support", evidence=("r2",), conditions=("condition",))
        graph.justify(proof_a)
        graph.justify(Justification("down", "downstream", "support", ("answer",)))
        one, _ = maintain(graph, 1, "full")
        self.assertEqual(one.arguments["answer"].live_support_count, 1)

        before = graph.snapshot()
        graph.justify(proof_b)
        two, _ = self.compare(before, graph)
        self.assertEqual(two.arguments["answer"].live_support_count, 2)
        self.assertEqual(two.records["answer"].evidence_ids, ["r1"])

        before = graph.snapshot()
        graph.withdrawn.add("r1")
        switched, stats = self.compare(before, graph)
        self.assertEqual(switched.records["answer"].status, "VERIFIED")
        self.assertEqual(switched.records["answer"].dependency_ids, ["condition"])
        self.assertEqual(switched.records["answer"].evidence_ids, ["r2"])
        self.assertEqual(switched.arguments["downstream"].tool_calls, {"call2"})
        self.assertEqual(switched.arguments["answer"].live_support_count, 1)
        self.assertEqual((stats.search.nodes, stats.search.justifications, stats.search.edges), (3, 2, 2))
        self.assertEqual((stats.rejudged.nodes, stats.rejudged.justifications, stats.rejudged.edges), (3, 3, 5))
        self.assertEqual(stats.count_changes, 1)

        before = graph.snapshot()
        graph.remove_justification("b")
        lost, _ = self.compare(before, graph)
        self.assertEqual(lost.records["answer"].status, "PENDING")
        self.assertEqual(lost.records["downstream"].status, "PENDING")
        self.assertEqual(lost.arguments["answer"].live_support_count, 0)
        self.assertEqual(graph.archived_justifications["b"], proof_b)

        before = graph.snapshot()
        graph.justify(proof_b)
        recovered, _ = self.compare(before, graph)
        self.assertEqual(recovered.records["answer"].status, "VERIFIED")
        self.assertEqual(recovered.records["downstream"].status, "VERIFIED")
        before = graph.snapshot()
        graph.withdrawn.remove("r1")
        graph.withdrawn.add("condition")
        hidden, _ = self.compare(before, graph)
        self.assertEqual(hidden.records["answer"].status, "PENDING")
        self.assertEqual(hidden.arguments["answer"].live_support_count, 0)

    def test_conflict_counts_refutations_and_clears_incrementally(self):
        graph = EvidenceGraph()
        for record in (node("q"), tool("yes", "support"), tool("no1", "refute1"), tool("no2", "refute2")):
            graph.add(record)
        graph.justify(Justification("positive", "q", "support", evidence=("yes",)))
        before = graph.snapshot()
        graph.justify(Justification("negative1", "q", "refute", evidence=("no1",)))
        graph.justify(Justification("negative2", "q", "refute", evidence=("no2",)))
        conflict, stats = self.compare(before, graph)
        self.assertEqual(conflict.records["q"].status, "CONFLICT")
        self.assertEqual(conflict.records["q"].evidence_ids, [])
        self.assertEqual(conflict.arguments["q"].live_refutation_count, 2)
        self.assertEqual(stats.count_changes, 1)

        before = graph.snapshot()
        graph.withdrawn.update(("yes", "no1"))
        rejected, _ = self.compare(before, graph)
        self.assertEqual(rejected.records["q"].status, "REJECTED")
        self.assertEqual(rejected.arguments["q"].refutations, {"negative2"})

        before = graph.snapshot()
        graph.withdrawn.remove("yes")
        graph.withdrawn.add("no2")
        cleared, _ = self.compare(before, graph)
        self.assertEqual(cleared.records["q"].status, "VERIFIED")
        self.assertEqual(cleared.arguments["q"].live_refutation_count, 0)

    def test_diamond_and_receipt_wrappers_do_not_inflate_counts(self):
        graph = EvidenceGraph()
        for record in (tool("receipt", "one-call"), tool("copy", "one-call"), tool("other", "second-call"),
                       node("left"), node("right"), node("root")):
            graph.add(record)
        graph.justify(Justification("left-path", "left", "support", evidence=("receipt",)))
        graph.justify(Justification("right-path", "right", "support", evidence=("copy",)))
        graph.justify(Justification("a", "root", "support", ("left", "right")))
        graph.justify(Justification("b", "root", "support", ("right",)))
        graph.justify(Justification("c", "root", "support", evidence=("receipt",)))
        graph.justify(Justification("c", "root", "support", evidence=("receipt",)))
        graph.justify(Justification("d", "root", "support", evidence=("other",)))
        with self.assertRaisesRegex(ValueError, "Cyclic"):
            graph.justify(Justification("cycle", "left", "support", ("root",)))
        with self.assertRaisesRegex(ValueError, "Unknown"):
            graph.justify(Justification("foreign", "root", "support", evidence=("other-task/receipt",)))
        judged, _ = maintain(graph, 1, "full")
        self.assertEqual(judged.arguments["root"].support, {"a", "d"})

        before = graph.snapshot()
        graph.withdrawn.add("receipt")
        after, stats = self.compare(before, graph)
        self.assertEqual(after.arguments["root"].support, {"b", "d"})
        self.assertEqual(after.records["root"].dependency_ids, ["right"])
        self.assertEqual(after.records["root"].status, "VERIFIED")
        self.assertEqual(stats.search.nodes, 3)

    def test_review_checks_independence_after_a_verified_proof_switch(self):
        graph = EvidenceGraph()
        for record in (tool("original", "a"), tool("backup", "b"), tool("review-copy", "b"),
                       node("card"), node("review")):
            graph.add(record)
        graph.justify(Justification("a", "card", "support", evidence=("original",)))
        graph.justify(Justification("b", "card", "support", evidence=("backup",)))
        with self.assertRaisesRegex(ValueError, "depend on its reviewed"):
            graph.justify(Justification("detached", "review", "support", evidence=("review-copy",),
                                        independent_of="card"))
        graph.justify(Justification("review", "review", "support", ("card",), ("review-copy",),
                                    independent_of="card"))
        initial, _ = maintain(graph, 1, "full")
        self.assertEqual(initial.records["review"].status, "VERIFIED")
        before = graph.snapshot()
        graph.withdrawn.add("original")
        new, _ = self.compare(before, graph)
        self.assertEqual(new.records["card"].status, "VERIFIED")
        self.assertEqual(new.records["review"].status, "PENDING")
        self.assertEqual(new.arguments["review"].live_support_count, 0)

    def test_shared_receipt_preserves_different_necessary_conditions(self):
        graph = EvidenceGraph()
        for record in (node("q"), node("left", Evidence), node("right", Evidence), tool("r", "shared")):
            graph.add(record)
        for condition in ("left", "right"):
            graph.justify(Justification(condition, "q", "support", evidence=("r",), conditions=(condition,)))
        graph.justify(Justification("left-copy", "q", "support", evidence=("r",), conditions=("left",)))
        before = graph.snapshot()
        graph.withdrawn.add("left")
        initial, _ = maintain(before, 1, "full")
        self.assertEqual(initial.arguments["q"].support, {"left", "right"})
        switched, _ = self.compare(before, graph)
        self.assertEqual(switched.arguments["q"].support, {"right"})
        self.assertEqual(switched.records["q"].dependency_ids, ["right"])
        self.assertEqual(switched.records["q"].status, "VERIFIED")

    def test_old_version_refutation_has_no_effect_on_a_current_answer(self):
        graph = EvidenceGraph()
        graph.add(tool("old", "old-call"))
        graph.add(tool("current", "new-call", version=2))
        graph.add(node("answer", Claim, version=2))
        graph.justify(Justification("refute", "answer", "refute", evidence=("old",)))
        graph.justify(Justification("support", "answer", "support", evidence=("current",)))
        result, _ = self.compare(graph.snapshot(), graph, version=2)
        self.assertEqual(result.records["answer"].status, "VERIFIED")
        self.assertEqual(result.arguments["answer"].live_refutation_count, 0)
        self.assertEqual(result.records["old"].status, "INVALIDATED")
