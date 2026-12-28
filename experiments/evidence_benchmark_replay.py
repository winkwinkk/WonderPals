"""Replay checked-in teaching cases through the production reducer with mock captures."""

import json
from pathlib import Path

from backend.knowledge.evidence import Capture, EvidenceContext
from backend.knowledge.state import plan_fixture_delivery, plan_update
from backend.orchestration.scheduler import schedule
from backend.orchestration.termination import evaluate
from backend.shared.runtime import AgentRequest, DialogueEvent
from backend.shared.state import DialogueState

from .evidence_benchmark import MODES, counters, interleaved, measured, strategy_flags


ROOT = Path(__file__).parent
CASES = {name: json.loads((ROOT / "cases" / f"{name}.json").read_text(encoding="utf-8"))
         for name in ("T2", "T3", "T4")}
DECIMAL = {"kind": "decimal_compare", "left": "0.35", "right": "0.4", "op": "lt"}


class Replay:
    def __init__(self, case, mode, kind):
        self.case, self.kind, self.mode = case, kind, mode
        self.scope = ("benchmark", case)
        self.context = EvidenceContext(self.scope, 1, allow_fixture_inputs=True, **strategy_flags(mode))
        self.state = DialogueState(task_id=case, version=1, goal="unset", constraints={}, claims=[], evidence=[],
                                   issues=[], completed_subgoals=[], progress={}, budget={"max_steps": 12})
        self.steps = {}

    def receive(self, key, fn):
        before = len(self.context.graph.nodes)
        plan, metrics = measured(fn, self.kind)
        self.state, self.context = plan.next_state, plan.context
        control = evaluate(self.state)
        decision = schedule(self.state, "dynamic")
        semantics = (self.state, self.context.judgments, self.context.receipts, plan.disposition, control, decision)
        nodes = len(self.context.graph.nodes)
        self.steps[key] = semantics, {
            "dataset": self.case, "event": key, "mode": self.mode,
            "kind": self.kind, "nodes_before": before, "nodes_after": nodes, "control": control.status,
            "action": decision.action, "disposition": plan.disposition,
            "first_search_nodes": plan.maintenance[0].search.nodes if plan.maintenance else 0,
            **counters(plan.maintenance), **metrics,
        }
        return plan

    def event(self, key, event_type, source, payload, *, version=None):
        return DialogueEvent(event_id=key, run_id=self.scope[0], task_id=self.scope[1],
                             version=self.state.version if version is None else version,
                             type=event_type, source=source, payload=payload, related_ids=[])

    def apply(self, event, label=None):
        capture = None
        if event.type == "TOOL_RESULT":
            capture = Capture(self.scope, event.version, event.event_id,
                              event.payload["receipt"]["request_id"], f"call-{event.event_id}", "mock")
        return self.receive(label or event.event_id, lambda: plan_update(self.state, event, self.context, capture=capture))

    def request(self, key, agent, action, target):
        self.context.requests[key] = AgentRequest(request_id=key, run_id=self.scope[0], task_id=self.scope[1],
            session_id="benchmark", version=self.state.version, agent_id=agent, action=action,
            target_id=target, context={})

    def tool(self, key, request, name, args, result, *, version=None):
        return self.apply(self.event(key, "TOOL_RESULT", "runtime", {"capture": "mock", "is_error": False,
            "receipt": {"request_id": request, "tool_result_id": key, "source_event_id": key, "tool_name": name,
                        "arguments": args, "result": result, "error": None}}, version=version))

    def artifact(self, key, request, kind, data, tools, references=()):
        req = self.context.requests[request]
        return self.apply(self.event(key, "AGENT_RESULT", req.agent_id, {
            "request_id": request, "result_id": key, "agent_id": req.agent_id, "version": self.state.version,
            "artifact_type": kind, "artifact": data, "proposed_claims": [], "references": list(references),
            "tool_result_ids": list(tools), "collaboration_request": None, "error": None,
        }))

    def deliver(self, target):
        assert evaluate(self.state).status == "CONTINUE"
        self.receive("fixture-delivery", lambda: plan_fixture_delivery(self.state, self.context, "delivery", target))
        assert evaluate(self.state).status == "COMPLETED"


def t2(replay, *, deliver=True):
    fixture = json.loads((ROOT.parent / "fixtures/state/t2.eiem.mock.json").read_text(encoding="utf-8"))
    # Preserve the checked-in event IDs and card references while using this replay's isolated scope.
    for entry in fixture["steps"]:
        if "event" not in entry:
            continue
        data = entry["event"]
        key, payload = data["event_id"], data["payload"]
        if key == "a2":
            target = replay.context.aliases["question"]
            replay.request("r2-ch", "mischief", "CHALLENGE", target)
            payload["decision"]["target_id"] = target
        if key in {"trv", "a2r"}:
            if key == "trv":
                replay.request("r2-rv", "role_model", "VERIFY", replay.context.aliases["k"])
            else:
                payload["decision"]["target_id"] = replay.context.aliases["k"]
        plan = replay.apply(replay.event(key, data["type"], data["source"], payload))
        assert plan.disposition in {"accepted", "buffered"}
    card = replay.context.aliases["k"]
    assert replay.context.judgments.records[card].status == "VERIFIED"
    assert replay.state.completed_subgoals == ["valid_pair", "peer_review"]
    if deliver:
        replay.deliver(card)


def solve(replay, label, perimeter, width, area, target, action):
    values = {"length": 6, "width": width, "perimeter": perimeter, "area": area}
    args = {"length": 6, "perimeter": perimeter}
    tool = "rectangle_from_perimeter"
    replay.request(label, "clever", action, target)
    replay.artifact(label + "-artifact", label, "calculation", values, (label + "-tool",))
    replay.tool(label + "-tool", label, tool, args, values)
    card = replay.context.aliases[label + "-artifact"]
    assert replay.context.judgments.records[card].content["area"] == area
    assert replay.context.judgments.records[card].status == "VERIFIED"
    replay.request(label + "-review", "role_model", "VERIFY", card)
    replay.tool(label + "-review-tool", label + "-review", tool, args, values)
    replay.artifact(label + "-check", label + "-review", "review", {"target_id": card, "verdict": "confirmed"},
                    (label + "-review-tool",), (card,))
    assert replay.state.completed_subgoals == ["calculation", "checked"]
    return card


def t3(replay):
    case = CASES["T3"]
    replay.apply(replay.event("question", "USER_INPUT", "student", {"text": case["input"]}))
    old = solve(replay, "initial", 20, 4, 24, replay.context.aliases["question"], "EXPLAIN")
    revision = replay.event("revision", case["type"], "experiment", {"text": case["text"], "injected": True})
    replay.apply(revision)
    assert replay.state.version == 2 and schedule(replay.state, "dynamic").action == "REVISE"
    assert replay.context.judgments.records[old].status == "INVALIDATED"
    assert replay.apply(revision, "repeated-revision").disposition == "duplicate"
    late = replay.tool("stale-receipt", "initial", "rectangle_from_perimeter", {"length": 6, "perimeter": 20},
                       {"length": 6, "perimeter": 20, "width": 4, "area": 24}, version=1)
    assert late.disposition == "stale"
    new = solve(replay, "revised", 24, 6, 36, old, "REVISE")
    replay.deliver(new)


def t4(replay):
    case = CASES["T4"]
    replay.apply(replay.event("question", "USER_INPUT", "student", {"text": case["input"]}))
    replay.request("initial", "clever", "EXPLAIN", replay.context.aliases["question"])
    args = {side: DECIMAL[side] for side in ("left", "right")}
    replay.tool("initial-tool", "initial", "compare_decimal", args, {"comparison": -1})
    replay.artifact("answer", "initial", "comparison", DECIMAL, ("initial-tool",))
    replay.apply(replay.event("assertion", case["type"], "experiment", {"text": case["text"], "injected": True}))
    bad = next(node for node in replay.state.claims if node.source_id == "assertion")
    assert bad.status == "REJECTED" and schedule(replay.state, "dynamic").action == "CORRECT"
    replay.request("correction", "role_model", "CORRECT", bad.id)
    replay.artifact("corrected", "correction", "correction",
                    {"target_id": bad.id, "predicate": DECIMAL, "explanation": "Compare 35 and 40 hundredths."},
                    ("correction-tool",), (bad.id,))
    assert replay.state.issues[0].kind == "ERROR"
    replay.tool("correction-tool", "correction", "compare_decimal", args, {"comparison": -1})
    assert replay.state.completed_subgoals == ["answer"] and not replay.state.issues
    replay.deliver(replay.context.aliases["corrected"])


def replay_rows(repeats, warmups, memory, modes=MODES):
    for case, exercise in (("T2", t2), ("T3", t3), ("T4", t4)):
        passes = [("latency", n) for n in range(-warmups, repeats)] + [("phases", 0)]
        if memory:
            passes.append(("memory", 0))
        for kind, repeat in passes:
            result = {}
            for mode in interleaved(modes, repeat):
                replay = Replay(case, mode, kind)
                exercise(replay)
                result[mode] = replay.steps
            assert result["full"].keys() == result["incremental"].keys()
            for key in result["full"]:
                full, delta = result["full"][key], result["incremental"][key]
                for mode, steps in result.items():
                    semantics, row = steps[key]
                    assert full[0] == semantics and full[1]["count_changes"] == row["count_changes"], (case, key, mode)
                    if mode not in {"full", "full_copy"}:
                        for field in ("search_nodes", "search_justifications", "search_edges", "rejudged_nodes",
                                      "rejudged_justifications", "rejudged_edges"):
                            assert delta[1][field] == row[field], (case, key, mode, field)
                    if repeat < 0:
                        continue
                    nodes = row["nodes_after"]
                    actual = "" if delta[1]["fallback"] else delta[1]["first_search_nodes"]
                    yield {**row, "repeat": repeat, "affected_nodes": actual,
                           "affected_ratio": actual / nodes if actual != "" and nodes else "",
                           "consistent": True}
