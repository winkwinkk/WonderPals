"""Regenerate the B-10 public state examples from deterministic offline replays."""

import argparse
import json
from pathlib import Path

from backend.knowledge.evidence import Justification
from backend.orchestration.scheduler import schedule
from backend.shared.runtime import DialogueEvent
from backend.shared.state import Evidence

from .evidence_benchmark_replay import Replay, t2, t3, t4


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/state/b10.eiem.offline.json"


def _snapshot(case, replay, step, *, capture="mock"):
    (state, judgment, _, disposition, control, decision), _ = replay.steps[step]
    proofs = [] if judgment is None else [
        {"claim_id": key, "refutation_ids": sorted(judgment.arguments[key].refutations),
         "evidence_ids": sorted({ref for pid in judgment.arguments[key].refutations
                                 for ref in replay.context.graph.justifications[pid].evidence})}
        for key in sorted(judgment.records) if judgment.arguments[key].refutations
    ]
    return {"case": case, "checkpoint": step, "capture": capture, "disposition": disposition,
            "state": state.model_dump(mode="json"), "control": control.model_dump(mode="json"),
            "schedule": decision.model_dump(mode="json"), "refutations": proofs}


def _no_candidate(replay):
    # T2 has verified the card and review. The replay state just before the test-only delivery
    # has no remaining action. Replay without delivery keeps the real reducer context aligned.
    t2(replay, deliver=False)
    decision = schedule(replay.state, "dynamic")
    if decision.action != "NO_CANDIDATE":
        raise ValueError("Expected T2 without delivery to have no legal candidate")
    event = DialogueEvent(event_id="no-candidate", run_id=replay.scope[0], task_id=replay.scope[1],
                          version=replay.state.version, type="NO_CANDIDATE", source="engine",
                          related_ids=decision.trigger_ids,
                          payload={"decision": decision.model_dump(mode="json"), "empty_slot": False})
    plan = replay.apply(event)
    if plan.disposition != "accepted":
        raise ValueError(plan.diagnostics)
    return _snapshot("T2", replay, event.event_id) | {
        "event": event.model_dump(mode="json"), "diagnostics": list(plan.diagnostics),
    }


def _conflict(replay):
    t4(replay)
    wrong = next(item for item in replay.state.claims if item.source_id == "assertion")
    # Deterministic compare_decimal cannot provide contradictory valid receipts. This explicitly
    # synthetic premise exercises EIEM's conflict handling, never masquerading as a tool result.
    premise = "fixture-rule-supporting-wrong-assertion"
    graph = replay.context.graph
    graph.add(Evidence(id=premise, version=replay.state.version, source_type="rule", source_id=premise,
                       content={}, dependency_ids=[], evidence_ids=[], status="VERIFIED",
                       reason="Test-only assumption"))
    graph.justify(Justification("fixture-conflicting-proof", wrong.id, "support", dependencies=(premise,)))
    event = replay.event("synthetic-conflict", "AGENT_ERROR", "role_model",
                         {"request_id": "correction", "error": "Fixture-only reducer trigger"})
    plan = replay.apply(event)
    if plan.disposition != "accepted" or replay.context.judgments.records[wrong.id].status != "CONFLICT":
        raise ValueError("Controlled conflict did not reach the reducer projection")
    return _snapshot("T4", replay, event.event_id, capture="mock_and_synthetic_rule")


def generate():
    normal = Replay("T2", "incremental", "latency")
    t2(normal)
    revised = Replay("T3", "incremental", "latency")
    t3(revised)
    correction = Replay("T4", "incremental", "latency")
    t4(correction)
    return {"source": "offline_eiem_reducer_replay", "official_run": False, "snapshots": {
        "verified": _snapshot("T2", normal, "a2r"),
        "t3_before_revision": _snapshot("T3", revised, "initial-check"),
        "t3_after_revision": _snapshot("T3", revised, "revision"),
        "t3_pending_recalculation": _snapshot("T3", revised, "revised-artifact"),
        "t3_reverified": _snapshot("T3", revised, "revised-check"),
        "t4_refuted": _snapshot("T4", correction, "assertion"),
        "conflict": _conflict(Replay("T4", "full", "latency")),
        "no_candidate": _no_candidate(Replay("T2", "incremental", "latency")),
    }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify the checked-in example without writing.")
    options = parser.parse_args()
    generated = json.dumps(generate(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if options.check:
        if FIXTURE.read_text(encoding="utf-8") != generated:
            parser.error("Fixture differs from the reducer replay")
    else:
        FIXTURE.write_text(generated, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
