"""Paired runs using an injected session factory and independent case reviewer."""

import csv
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from uuid import uuid4

from backend.orchestration.engine import Engine
from backend.shared.runtime import DialogueEvent
from .metrics.scheduler import summarize

CASES = ("T2", "T3", "T4")
POLICIES = ("dynamic", "round_robin")


@dataclass(frozen=True)
class Config:
    model: str
    tools: tuple[str, ...]
    max_steps: int = 12
    temperature: float = 0
    dynamic_strategy: Literal["S1", "S2"] = "S1"

    def __post_init__(self):
        if self.dynamic_strategy not in {"S1", "S2"}:
            raise ValueError("动态策略必须为 S1 或 S2")


@dataclass
class Recorder:
    runtime: object
    events: list

    def execute_agent(self, request):
        return self.runtime.execute_agent(request)

    def take_tool_events(self, request_id):
        take = self.runtime.take_tool_events if callable(getattr(type(self.runtime), "take_tool_events", None)) else None
        return take(request_id) if take is not None else []

    def log_event(self, event):
        self.events.append(event.model_dump(mode="json"))
        self.runtime.log_event(event)


def run_suite(
    factory,
    review,
    config: Config,
    output="runs",
    *,
    cases=CASES,
    simulated=True,
    eligible=None,
):
    """factory(run_id, config) creates a fresh Engine. review(report) returns a verdict dict.
    eligible(case_id,state,event) validates the business artifact using B's schema.
    """
    if config.max_steps < 1 or not set(cases) <= set(CASES):
        raise ValueError("无效案例或步数")
    folder = Path(output) / ("mock" if simulated else "formal") / uuid4().hex
    folder.mkdir(parents=True)
    reports = []
    sessions = set()
    for cid in cases:
        case = json.loads(
            (Path(__file__).parent / "cases" / f"{cid}.json").read_text(
                encoding="utf-8-sig"
            )
        )
        for policy in POLICIES:
            run = uuid4().hex
            path = folder / f"{cid}-{policy}.json"
            report = dict(
                case_id=cid,
                run_id=run,
                policy=policy,
                strategy=config.dynamic_strategy if policy == "dynamic" else "S0",
                simulated=simulated,
                config=vars(config).copy(),
                case=case,
                events=[],
                trace=[],
                log_path=str(path),
                intervention="pending" if "trigger" in case else "N/A",
                verdict="FAIL",
            )
            try:
                engine = factory(run, config)
                sid = engine.sessions.session_id(run)
                if not sid or sid in sessions:
                    raise ValueError("未创建独立会话")
                sessions.add(sid)
                report["session_id"] = sid
                play(engine, report, eligible)
                if report["intervention"] == "pending":
                    report["reason"] = "未触发干预"
                elif report["final"]["control_decision"]["status"] != "COMPLETED":
                    report["reason"] = report["final"]["control_decision"]["reason"]
                else:
                    grade = review(report)
                    report["assessment"] = grade
                    report["reason"] = grade["reason"]
                    if grade["passed"] is True:
                        report["verdict"] = "PASS"
            except Exception as exc:
                report["reason"] = f"运行异常 {type(exc).__name__}"
            report["metrics"] = summarize(
                report["trace"], report.get("final", {}).get("usage_summary", {})
            )
            path.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            reports.append(report)
    if reports:
        rows = [
            {
                **{
                    k: r[k]
                    for k in (
                        "case_id",
                        "policy",
                        "strategy",
                        "run_id",
                        "simulated",
                        "verdict",
                        "reason",
                        "intervention",
                        "log_path",
                    )
                },
                **r["metrics"],
            }
            for r in reports
        ]
        with (folder / "summary.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as out:
            writer = csv.DictWriter(out, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return reports


def play(engine: Engine, report, eligible):
    case = report["case"]
    run = report["run_id"]
    limit = report["config"]["max_steps"]
    events = report["events"]

    def message(state, kind, text, related=None):
        return DialogueEvent(
            event_id=uuid4().hex,
            run_id=run,
            task_id=state.task_id,
            version=state.version,
            type=kind,
            source="experiment" if related else "student",
            payload={"text": text, "injected": bool(related)},
            related_ids=[related] if related else [],
        )

    def checkpoint(state, event):
        if report["intervention"] != "pending":
            return None
        if event.payload["artifact_type"] != case["trigger"]:
            return None
        if not eligible(report["case_id"], state, event):
            return None
        extra = message(state, case["type"], case["text"], event.event_id)
        report["intervention"] = extra.event_id
        return extra

    if "trigger" in case and eligible is None:
        raise ValueError("需要业务产物检查函数")
    engine = replace(
        engine,
        policy=report["policy"],
        dynamic_strategy=report["config"].get("dynamic_strategy", "S1"),
        runtime=Recorder(engine.runtime, events),
        checkpoint=checkpoint,
    )
    initial = engine.sessions.load(run)
    if initial.run_id != run or initial.state.progress.steps:
        raise ValueError("会话未初始化")
    snap = engine.submit_event(run, message(initial.state, "USER_INPUT", case["input"]))
    report["final"] = snap.model_dump(mode="json")
    for _ in range(limit):
        if snap.state.budget.get("max_steps") != limit:
            raise ValueError("会话预算与实验配置不一致")
        if snap.control_decision.status != "CONTINUE":
            break
        index = len(events)
        snap = engine.step(run)
        report["final"] = snap.model_dump(mode="json")
        batch = events[index:]
        if not batch:
            raise RuntimeError("缺少执行记录")
        executions = [e for e in batch if e["type"] in {
            "AGENT_RESULT", "AGENT_REPORT", "AGENT_ERROR", "NO_CANDIDATE"
        } and "decision" in e["payload"]]
        if len(executions) != 1:
            raise RuntimeError("每步必须有且仅有一条调度执行记录")
        payload = executions[0]["payload"]
        report["trace"].append(
            dict(
                decision=payload["decision"],
                event_ids=[e["event_id"] for e in batch],
                empty=payload.get("empty_slot", False),
                stalled=snap.state.progress.stagnant_steps > 0,
                control=report["final"]["control_decision"],
                version=snap.state.version,
            )
        )
