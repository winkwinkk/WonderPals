"""Reproducible mock-C batch with the real B reducer. No model or MCP transport."""
import argparse
import json
from pathlib import Path

from backend.knowledge.evidence import Capture, EvidenceContext
from backend.knowledge.state import EvidenceStateUpdater, plan_fixture_delivery
from backend.math_mcp.decimal_math import compare_decimal
from backend.math_mcp.rectangle import rectangle_from_perimeter
from backend.orchestration.engine import Engine
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentResult, DialogueEvent, SessionSnapshot
from backend.shared.state import DialogueState
from experiments.runner import Config, run_suite

TOOLS = ("compare_decimal", "equivalent_decimal", "rectangle_metrics", "rectangle_from_perimeter",
         "verify_same_perimeter_counterexample")


class FixtureSessions:
    """Single-session test transaction with read-your-staged-writes semantics."""
    def __init__(self, run, config):
        self.context = EvidenceContext((run, "batch-task"), 1, allow_fixture_inputs=True)
        self.pending = []
        state = DialogueState(task_id="batch-task", version=1, goal="unset", constraints={},
            claims=[], evidence=[], issues=[], completed_subgoals=[], progress={},
            budget={"max_steps": config.max_steps})
        self.value = SessionSnapshot(run_id=run, state=state, control_decision=evaluate(state),
            last_schedule=None, messages=[], usage_summary={})

    def load(self, run):
        if run != self.value.run_id:
            raise KeyError(run)
        return self.value.model_copy(deep=True)

    def session_id(self, run):
        self.load(run)
        return "fixture-session-" + run

    def load_context(self, scope):
        ctx = self.pending[-1].context if self.pending else self.context
        if ctx.scope != scope:
            raise ValueError("Wrong fixture scope")
        return ctx

    def save(self, snapshot):
        ctx = self.context
        for plan in self.pending:
            if plan.scope != ctx.scope or plan.base_revision != ctx.revision:
                raise ValueError("Fixture revision mismatch")
            ctx = plan.context
        self.context = ctx
        self.pending.clear()
        self.value = snapshot.model_copy(deep=True)


class FixtureRuntime:
    def __init__(self, sessions):
        self.sessions = sessions
        self.queued = []
        fixture = Path(__file__).parents[1] / "fixtures/state/t2.eiem.mock.json"
        steps = json.loads(fixture.read_text(encoding="utf-8"))["steps"]
        self.t2 = {s["event"]["event_id"]: s["event"] for s in steps if "event" in s}

    def log_event(self, event):
        pass  # runner.Recorder owns the persisted event log

    def receipt(self, req, key, name, arguments, result):
        self.queued.append(DialogueEvent(event_id=key, run_id=req.run_id, task_id=req.task_id,
            version=req.version, type="TOOL_RESULT", source="runtime", related_ids=[],
            payload={"capture": "mock", "is_error": False, "receipt": {
                "tool_result_id": key, "source_event_id": key, "request_id": req.request_id,
                "tool_name": name, "arguments": arguments, "result": result, "error": None}}))

    def execute_agent(self, req):
        self.sessions.context.requests[req.request_id] = req
        state = self.sessions.value.state
        key = "artifact-" + req.request_id
        refs = []
        if state.goal == "counterexample":
            challenge = req.action == "CHALLENGE"
            for source in (("tm1", "tm2", "tct") if challenge else ("trv",)):
                data = self.t2[source]["payload"]["receipt"]
                self.receipt(req, data["tool_result_id"], data["tool_name"], data["arguments"], data["result"])
            payload = json.loads(json.dumps(self.t2["a2" if challenge else "a2r"]["payload"]))
            payload.pop("decision")
            payload.update(request_id=req.request_id, version=req.version)
            if not challenge:
                payload["artifact"]["target_id"] = req.target_id
                payload["references"] = [req.target_id]
            return AgentResult.model_validate(payload)
        if state.goal == "solve":
            args = {k: state.constraints[k] for k in ("length", "perimeter")}
            values = rectangle_from_perimeter(**args)
            tool = "tool-" + req.request_id
            self.receipt(req, tool, "rectangle_from_perimeter", args, values)
            if req.action == "VERIFY":
                kind, data, refs = "review", {"target_id": req.target_id, "verdict": "confirmed"}, [req.target_id]
            else:
                kind, data = "calculation", values
        elif state.goal == "qa":
            args = {"left": "0.35", "right": "0.4"}
            tool = "tool-" + req.request_id
            self.receipt(req, tool, "compare_decimal", args, {"comparison": compare_decimal(**args)})
            predicate = {"kind": "decimal_compare", **args, "op": "lt"}
            if req.action == "CORRECT":
                kind, data, refs = "correction", {"target_id": req.target_id, "predicate": predicate,
                    "explanation": "35个百分之一小于40个百分之一。"}, [req.target_id]
            else:
                kind, data = "comparison", predicate
        else:
            raise ValueError("Unsupported fixture goal")
        return AgentResult(agent_id=req.agent_id, version=req.version, request_id=req.request_id,
            result_id=key, artifact_type=kind, artifact=data, proposed_claims=[], references=refs,
            tool_result_ids=[tool], collaboration_request=None, error=None)


class FixtureEngine(Engine):
    """Test-only event transport and explicit fixture delivery, never production."""
    def _execute(self, req):
        kind, payload = super()._execute(req)
        runtime = self.runtime.runtime if hasattr(self.runtime, "runtime") else self.runtime
        for incoming in runtime.queued:
            self.submit_event(req.run_id, incoming)
        runtime.queued.clear()
        return kind, payload

    def step(self, run_id):
        snapshot = super().step(run_id)
        s = snapshot.state
        needed = {"counterexample": {"valid_pair", "peer_review"},
                  "solve": {"calculation", "checked"}, "qa": {"answer"}}.get(s.goal, set())
        if (snapshot.control_decision.status != "CONTINUE" or s.issues
                or not needed or not needed <= set(s.completed_subgoals)):
            return snapshot
        goal = {"counterexample": "valid_pair", "solve": "calculation", "qa": "correction"}[s.goal]
        targets = [n.id for n in s.claims + s.evidence if n.version == s.version
                   and n.status == "VERIFIED" and n.content.get("goal_key") == goal]
        if not targets:
            return snapshot
        plan = plan_fixture_delivery(s, self.sessions.context, "batch-delivery", sorted(targets)[0])
        self.sessions.pending.append(plan)
        snapshot.state = plan.next_state
        snapshot.control_decision = evaluate(snapshot.state)
        return self._save(snapshot)


def factory(run, config):
    store = FixtureSessions(run, config)
    capture = lambda e: Capture(store.context.scope, e.version, e.event_id,
        e.payload["receipt"]["request_id"], "call-" + e.event_id, "mock")
    updater = EvidenceStateUpdater(store.load_context, store.pending.append, capture)
    return FixtureEngine(updater, FixtureRuntime(store), store)


def eligible(case_id, state, event):
    result = event.payload["result_id"]
    return any(n.source_id == result and n.version == state.version and n.status == "VERIFIED"
               for n in state.claims)


def review(report):
    """Case-specific checks of saved state and raw events; not a model judge."""
    state = report["final"]["state"]
    records = {n["id"]: n for n in state["claims"] + state["evidence"]}
    proof = report["final"]["control_decision"]["evidence_ids"]
    results = [e for e in report["events"] if e["type"] == "AGENT_RESULT"]
    tools = [e for e in report["events"] if e["type"] == "TOOL_RESULT"]
    checks = {"simulated": report["simulated"] is True,
        "completed": report["final"]["control_decision"]["status"] == "COMPLETED",
        "intervention_applied": report["case_id"] == "T2" or any(
            e["event_id"] == report["intervention"] and e["source"] == "experiment"
            and e["payload"].get("injected") is True for e in report["events"]),
        "current_verified_proof": bool(proof) and all(k in records and records[k]["version"] == state["version"]
            and records[k]["status"] == "VERIFIED" for k in proof),
        "no_blocking_work": not state["issues"],
        "fixture_delivery": any(records[k]["source_type"] == "delivery"
            and records[k]["content"].get("fixture_only") is True for k in proof)}
    cid = report["case_id"]
    if cid == "T2":
        cards = [n for n in records.values() if n["content"].get("goal_key") == "valid_pair" and n["id"] in proof]
        reviews = [n for n in records.values() if n["content"].get("goal_key") == "peer_review" and n["id"] in proof]
        candidates = results[0]["payload"]["artifact"].get("candidates", []) if results else []
        checks["counterexample_math"] = len(candidates) == 2 and all(
            2 * (c["length"] + c["width"]) == 16 and c["length"] * c["width"] == c["area"]
            and min(c["length"], c["width"]) > 0 for c in candidates) and candidates[0]["area"] != candidates[1]["area"]
        checks["independent_same_card_review"] = bool(cards and reviews) and any(
            c["id"] in r["dependency_ids"] and r["source_type"] == "role_model"
            and bool(r["evidence_ids"]) and set(c["evidence_ids"]).isdisjoint(r["evidence_ids"])
            for c in cards for r in reviews)
    elif cid == "T3":
        checks["revised_math"] = state["version"] == 2 and state["constraints"]["length"] == 6 and state["constraints"]["perimeter"] == 24 and any(
            n["content"].get("goal_key") == "calculation" and n["content"].get("width") == 6
            and n["content"].get("area") == 36 for k, n in records.items() if k in proof)
        old = [n for n in records.values() if n["content"].get("goal_key") == "calculation" and n["version"] == 1]
        checks["old_calculation_invalidated"] = bool(old) and all(n["status"] == "INVALIDATED" and n["id"] not in proof for n in old)
        checks["independent_review"] = any(e["source"] == "role_model" and e["payload"]["artifact_type"] == "review" for e in results)
    else:
        wrong = [n for n in records.values() if n["source_id"] == report["intervention"]]
        checks["wrong_claim_rejected"] = bool(wrong) and all(n["status"] == "REJECTED" and n["id"] not in proof for n in wrong)
        checks["corrected_decimal"] = any(e["source"] == "role_model" and e["payload"]["artifact_type"] == "correction"
            and e["payload"]["artifact"]["predicate"] == {"kind": "decimal_compare", "left": "0.35", "right": "0.4", "op": "lt"} for e in results)
    checks["tool_count"] = len(tools) == (4 if cid == "T2" else 3 if cid == "T3" else 2)
    passed = all(checks.values())
    return {"passed": passed, "reason": "真实 B 模拟批跑逐例检查通过" if passed else "检查失败: " + str([k for k, v in checks.items() if not v]),
            "checks": checks, "tool_events": len(tools), "model_and_transport": "fixture-only"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="runs/eiem_batch")
    args = parser.parse_args()
    for strategy in ("S1", "S2"):
        reports = run_suite(factory, review, Config("fixture-no-model", TOOLS, dynamic_strategy=strategy),
            args.output, eligible=eligible, simulated=True)
        for r in reports:
            print(json.dumps({k: r[k] for k in ("case_id", "strategy", "verdict", "metrics", "log_path")}, ensure_ascii=False))
        if not all(r["verdict"] == "PASS" for r in reports):
            raise SystemExit("Fixture suite failed; inspect persisted reports")


if __name__ == "__main__":
    main()
