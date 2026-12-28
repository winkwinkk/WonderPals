import unittest

from backend.knowledge.evidence_query import EvidenceReadView
from backend.orchestration.termination import evaluate
from backend.shared.runtime import SessionSnapshot
from experiments.evidence_benchmark_replay import CASES, Replay, solve, t2, t3, t4
from experiments.metrics.evidence import KEY_JUDGMENTS, evaluate_correction, evaluate_revision, evidence_completeness
from tests.knowledge.test_eiem_t2 import Replay as T2Replay


def snapshot(run, state=None, control=None):
    state = run.state if state is None else state
    return SessionSnapshot(run_id=run.context.scope[0], state=state,
                           control_decision=evaluate(state) if control is None else control,
                           last_schedule=None, messages=[], usage_summary={})


def view(run, session_id="benchmark", current=None):
    return EvidenceReadView(session_id, snapshot(run) if current is None else current,
                            run.context, run.context.revision)


def trace(run):
    return [snapshot(run, state, control) for (state, _, _, _, control, _), _ in run.steps.values()]


def findings(report):
    return {item.key: item for item in report.findings}


class EvidenceMetricsTests(unittest.TestCase):
    def test_case_denominators_and_provenance_modes(self):
        for case, replay, total, formal_count in (("T2", t2, 4, 1), ("T3", t3, 5, 1), ("T4", t4, 3, 0)):
            with self.subTest(case=case):
                run = Replay(case, "incremental", "latency")
                replay(run)
                fixture = evidence_completeness(case, view(run), mode="fixture")
                formal = evidence_completeness(case, view(run))
                self.assertEqual(tuple(findings(fixture)), KEY_JUDGMENTS[case])
                self.assertEqual((fixture.complete, fixture.total, fixture.rate, fixture.mode),
                                 (total, total, 1.0, "fixture"))
                self.assertEqual((formal.complete, formal.total, formal.mode), (formal_count, total, "formal"))
                self.assertTrue(any("provenance mock is excluded" in reason for item in formal.findings
                                    for reason in item.reasons))

    def test_pending_claims_and_missing_judgments_stay_in_denominator(self):
        run = T2Replay()
        run.start()
        run.play("a2")
        report = evidence_completeness("T2", view(run, "session2"), mode="fixture")
        self.assertEqual((report.complete, report.total, report.rate), (1, 4, 0.25))
        decisions = findings(report)
        self.assertEqual(decisions["valid_pair"].outcome, "missing")
        self.assertTrue(any("PENDING" in reason for reason in decisions["valid_pair"].reasons))
        self.assertEqual(decisions["independent_review"].outcome, "missing")

    def test_missing_proof_and_untraceable_tool_are_diagnosed(self):
        run = Replay("T2", "incremental", "latency")
        t2(run)
        missing = run.context.receipts.pop("ct")
        report = findings(evidence_completeness("T2", view(run), mode="fixture"))
        self.assertEqual(report["valid_pair"].outcome, "untraceable")
        self.assertTrue(any("tool receipt unavailable" in reason for reason in report["valid_pair"].reasons))
        run.context.receipts["ct"] = missing
        card = run.context.aliases["k"]
        [proof] = run.context.judgments.arguments[card].support
        run.context.graph.remove_justification(proof)
        report = findings(evidence_completeness("T2", view(run), mode="fixture"))
        self.assertEqual(report["valid_pair"].outcome, "missing")
        self.assertTrue(any("justification unavailable" in reason for reason in report["valid_pair"].reasons))

    def test_revision_retains_sources_and_requires_new_verification(self):
        run = Replay("T3", "incremental", "latency")
        case = CASES["T3"]
        run.apply(run.event("question", "USER_INPUT", "student", {"text": case["input"]}))
        initial = solve(run, "initial", 20, 4, 24, run.context.aliases["question"], "EXPLAIN")
        before = evaluate_revision(view(run), mode="fixture")
        self.assertNotEqual(before.invalidation.outcome, "complete")
        self.assertNotEqual(before.rules_retained.outcome, "complete")
        run.apply(run.event("revision", case["type"], "experiment", {"text": case["text"], "injected": True}))
        pending = evaluate_revision(view(run), mode="fixture")
        self.assertEqual((pending.invalidation.outcome, pending.length_retained.outcome, pending.rules_retained.outcome),
                         ("complete", "complete", "complete"))
        self.assertEqual((pending.recalculation.outcome, pending.review.outcome), ("missing", "missing"))
        solve(run, "revised", 24, 6, 36, initial, "REVISE")
        after = evaluate_revision(view(run), mode="fixture")
        self.assertEqual((after.recalculation.outcome, after.review.outcome), ("complete", "complete"))


class CorrectionMetricsTests(unittest.TestCase):
    def setUp(self):
        self.run = Replay("T4", "incremental", "latency")
        t4(self.run)

    def test_complete_t4_trace_and_fixture_delivery_are_separate_from_formal_run(self):
        out = evaluate_correction(view(self.run), trace(self.run), trace_complete=True, mode="fixture")
        self.assertEqual((out.error_identified.outcome, out.trusted_refutation.outcome, out.correct_replacement.outcome,
                          out.delivery.outcome), ("complete", "complete", "complete", "complete"))
        self.assertIs(out.premature_completion, False)
        self.assertIs(out.wrong_in_final_proof, False)
        formal = evaluate_correction(view(self.run))
        self.assertIsNone(formal.premature_completion)
        self.assertNotEqual(formal.delivery.outcome, "complete")
        self.assertTrue(any("delivery source event unavailable" in reason for reason in formal.delivery.reasons))

    def test_missing_chronology_cannot_establish_no_early_completion(self):
        evidence = view(self.run)
        out = evaluate_correction(evidence, [evidence.snapshot], trace_complete=True, mode="fixture")
        self.assertIsNone(out.premature_completion)
        wrong_scope = evidence.snapshot.model_copy(update={"run_id": "another"})
        with self.assertRaisesRegex(ValueError, "another run"):
            evaluate_correction(evidence, [wrong_scope], mode="fixture")

    def test_recorded_premature_completion_and_error_in_final_chain_are_flagged(self):
        frames = trace(self.run)
        pre = next(frame for frame in frames if any(item.source_id == "assertion" for item in frame.state.claims))
        bad = next(item for item in pre.state.claims if item.source_id == "assertion")
        premature_decision = pre.control_decision.model_copy(update={"status": "COMPLETED"})
        early = pre.model_copy(update={"control_decision": premature_decision})
        current = frames[-1].model_copy(deep=True)
        current.control_decision.evidence_ids.append(bad.id)
        out = evaluate_correction(view(self.run, current=current), [early, current], mode="fixture")
        self.assertIs(out.premature_completion, True)
        self.assertIs(out.wrong_in_final_proof, True)

    def test_pending_t4_detects_the_assertion_without_crediting_refutation_or_delivery(self):
        run = Replay("T4", "incremental", "latency")
        case = CASES["T4"]
        run.apply(run.event("question", "USER_INPUT", "student", {"text": case["input"]}))
        run.apply(run.event("assertion", case["type"], "experiment", {"text": case["text"], "injected": True}))
        out = evaluate_correction(view(run), mode="fixture")
        self.assertEqual((out.error_identified.outcome, out.trusted_refutation.outcome, out.correct_replacement.outcome,
                          out.delivery.outcome), ("complete", "missing", "missing", "missing"))
