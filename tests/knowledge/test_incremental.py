import unittest

from backend.knowledge.evidence import EvidenceGraph, Justification, affected_region, maintain
from backend.shared.state import Claim, Evidence
from tests.knowledge.test_eiem import node


def graph_of(arcs):
    graph = EvidenceGraph()
    names = {name for edge in arcs for name in edge}
    dependent = {child for _, child in arcs}
    for name in sorted(names):
        graph.add(node(name, Claim if name in dependent else Evidence))
    for child in sorted(dependent):
        graph.justify(Justification("proof-" + child, child, "support",
                                    tuple(parent for parent, target in arcs if target == child)))
    return graph


class IncrementalTests(unittest.TestCase):
    def compare(self, old, new, old_version=1, new_version=1):
        baseline, _ = maintain(old, old_version, "full")
        full, full_stats = maintain(new, new_version, "full", old, old_version, baseline)
        local, local_stats = maintain(new, new_version, "incremental", old, old_version, baseline)
        self.assertEqual(full, local)
        self.assertIsNone(local_stats.fallback)
        return local.records, full_stats, local_stats

    def test_chain_tree_diamond_and_independent_branches(self):
        for name, arcs, count in (
            ("chain", [("c", "a"), ("a", "b"), ("b", "d")], 4),
            ("tree", [("c", "a"), ("c", "b"), ("b", "d"), ("b", "e")], 5),
            ("diamond", [("c", "a"), ("c", "b"), ("a", "d"), ("b", "d")], 4),
        ):
            with self.subTest(shape=name):
                old = graph_of(arcs + [("unrelated", "kept")])
                new = old.snapshot()
                new.withdrawn.add("c")
                state, full, delta = self.compare(old, new)
                self.assertEqual(state["c"].status, "INVALIDATED")
                self.assertEqual(state["d"].status, "PENDING")
                self.assertEqual(state["kept"].status, "VERIFIED")
                self.assertEqual(delta.search.nodes, count)
                self.assertEqual(delta.search.justifications, count - 1)
                self.assertEqual(delta.search.edges, len(arcs))
                self.assertEqual(delta.rejudged.nodes, count)
                self.assertEqual(full.rejudged.nodes, count + 2)

    def test_multiple_seeds_and_refutation_changes(self):
        old = graph_of([("c", "a"), ("d", "b"), ("a", "q")])
        old.justify(Justification("negative", "q", "refute", ("b",)))
        self.assertEqual(old.rejudge(1)["q"].status, "CONFLICT")
        new = old.snapshot()
        new.withdrawn.update({"c", "d"})
        result, _, stats = self.compare(old, new)
        self.assertEqual(result["q"].status, "PENDING")
        self.assertEqual((stats.search.nodes, stats.search.justifications, stats.search.edges), (5, 4, 4))
        new = old.snapshot()
        new.withdrawn.add("c")
        self.assertEqual(self.compare(old, new)[0]["q"].status, "REJECTED")

    def test_removed_edges_and_replacement_proof(self):
        old = graph_of([("c", "a"), ("a", "q"), ("independent", "spare")])
        new = old.snapshot()
        new.remove_justification("proof-a")
        new.justify(Justification("alternative", "a", "support", ("spare",)))
        new.withdrawn.add("c")
        result, _, stats = self.compare(old, new)
        self.assertIn("proof-a", new.archived_justifications)
        self.assertEqual(result["a"].dependency_ids, ["spare"])
        self.assertEqual(result["q"].status, "VERIFIED")
        self.assertEqual(stats.search.edges, 2)
        self.assertEqual(affected_region(old, new, {"c", "spare"})[0], {"c", "spare", "a", "q"})
        removed = new.snapshot()
        removed.remove_justification("alternative")
        self.assertEqual(self.compare(new, removed)[0]["q"].status, "PENDING")

    def test_invalid_edges_do_not_corrupt_the_index(self):
        graph = graph_of([("c", "a"), ("a", "q")])
        for proof in (Justification("cycle", "a", "refute", ("q",)),
                      Justification("missing", "q", "refute", ("unknown",))):
            before = graph.snapshot()
            with self.assertRaises(ValueError):
                graph.justify(proof)
            _, _, stats = self.compare(before, graph)
            self.assertEqual(stats.rejudged.nodes, 0)

    def test_incomplete_baseline_falls_back_explicitly(self):
        graph = graph_of([("root", "child")])
        verdicts, stats = maintain(graph, 1, "incremental", graph, 1)
        self.assertEqual(verdicts.records, graph.rejudge(1))
        self.assertIsNotNone(stats.fallback)
