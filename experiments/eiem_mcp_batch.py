"""Real local MCP stdio + B batch. Roles and delivery remain fixtures."""
import argparse
import json
from pathlib import Path

from backend.knowledge.state import EvidenceStateUpdater
from backend.runtime.math_mcp import MathMcpClient
from backend.shared.runtime import DialogueEvent
from experiments.eiem_batch import FixtureSessions, FixtureRuntime, FixtureEngine, TOOLS, eligible, review
from experiments.runner import Config, run_suite


class McpRuntime(FixtureRuntime):
    def __init__(self, store, client):
        super().__init__(store)
        self.client = client

    def receipt(self, req, key, name, arguments, result):
        # Deliberately discard fixture results; only actual server output is evidence.
        self.queued.append(self.client.call(req, name, arguments, receipt_id=key))


def run_batches(output="runs/eiem_mcp"):
    all_reports = []
    with MathMcpClient() as client:
        def factory(run, config):
            store = FixtureSessions(run, config)
            updater = EvidenceStateUpdater(store.load_context, store.pending.append, client.capture)
            return FixtureEngine(updater, McpRuntime(store, client), store)

        def grade(report):
            result = review(report)
            tools = [e for e in report["events"] if e["type"] == "TOOL_RESULT"]
            result["checks"]["real_stdio_capture"] = bool(tools) and all(
                e["payload"]["capture"] == "mcp_stdio"
                and client.capture(DialogueEvent.model_validate(e)) is not None for e in tools)
            result["passed"] = all(result["checks"].values())
            result["reason"] = "真实 MCP + B 检查通过" if result["passed"] else "真实 MCP + B 检查失败"
            result["model_and_transport"] = "fixture-roles-and-delivery; real-mcp-stdio"
            return result

        for strategy in ("S1", "S2"):
            start = len(client.audit)
            reports = run_suite(factory, grade, Config("fixture-no-model", TOOLS, dynamic_strategy=strategy),
                output, simulated=True, eligible=eligible)
            folder = Path(reports[0]["log_path"]).parent
            (folder / "mcp-audit.json").write_text(json.dumps({"transport": "mcp_stdio",
                "roles": "fixture", "delivery": "fixture", "calls": client.audit[start:]},
                ensure_ascii=False, indent=2), encoding="utf-8")
            all_reports.extend(reports)
    return all_reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="runs/eiem_mcp")
    args = parser.parse_args()
    reports = run_batches(args.output)
    for r in reports:
        print(json.dumps({k: r[k] for k in ("case_id", "strategy", "verdict", "metrics", "reason", "log_path")}, ensure_ascii=False))
    if not all(r["verdict"] == "PASS" for r in reports):
        raise SystemExit("Real MCP batch failed")


if __name__ == "__main__":
    main()
