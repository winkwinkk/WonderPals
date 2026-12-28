"""B-08.3 test-only role verification over official MCP SDK stdio.

Default mode parses hand-authored reference reports. The optional model mode
uses an explicitly configured OpenAI-compatible endpoint without tool access.
"""

import argparse
import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlparse
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import JSONRPCRequest

from backend.agents.role_model.agent import SYSTEM_PROMPT, build_prompts, parse_report, plan_tool_call
from backend.knowledge.evidence import Capture, TrustedReceipt, record_id
from backend.knowledge.math_claims import canonical_json
from backend.shared.runtime import AgentRequest, ToolResult


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "experiments/cases/role_model_unseen.json"
MODEL_CONFIG = ("WONDERPALS_MODEL_BASE_URL", "WONDERPALS_MODEL_NAME", "WONDERPALS_MODEL_API_KEY")


class RecordingMcpSender:
    """Record the actual JSON-RPC IDs emitted by the official client SDK."""

    def __init__(self, sender):
        self.sender = sender
        self.calls = []

    async def __aenter__(self):
        await self.sender.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return await self.sender.__aexit__(exc_type, exc_value, traceback)

    async def send(self, envelope):
        message = envelope.message.root
        if isinstance(message, JSONRPCRequest) and message.method == "tools/call":
            self.calls.append(message.id)
        await self.sender.send(envelope)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _model_config():
    missing = [name for name in MODEL_CONFIG if not os.environ.get(name)]
    if missing:
        raise ValueError("Missing model configuration: " + ", ".join(missing))
    base, model, key = (os.environ[name] for name in MODEL_CONFIG)
    url = urlparse(base)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Use an HTTPS base URL without credentials, query or fragment")
    return base.rstrip("/") + "/chat/completions", model, key


def _ask_model(config, system, user, capture_data):
    url, model, key = config
    request = Request(url, data=json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user + "\n本轮 MCP 回执由测试端提供：" + canonical_json(capture_data)},
        ],
    }, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, method="POST")
    try:
        with build_opener(NoRedirect()).open(request, timeout=45) as stream:
            reply = json.load(stream)
        answer = reply["choices"][0]["message"]["content"]
        if not isinstance(answer, str):
            raise ValueError("No textual report")
        actual = reply.get("model", model)
        actual = actual if isinstance(actual, str) and re.fullmatch(r"[A-Za-z0-9_./:@-]{1,120}", actual) else model
        return answer, actual
    except HTTPError as exc:
        raise ValueError(f"Model HTTP {exc.code}") from None
    except (URLError, TimeoutError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ValueError(f"Model request failed: {type(exc).__name__}") from None


def _request(case, run_id):
    config = case["task"]
    key = case["id"]
    task_id = f"unseen-{key}"
    target_id = f"target-{key}"
    source_id = f"original-{key}"
    action = config["action"]
    version = 2 if action == "REVISE" else 1
    status = {"VERIFY": "VERIFIED", "CORRECT": "REJECTED", "REVISE": "INVALIDATED"}[action]
    content = config["proposition"].copy()
    if config["goal_key"]:
        content["goal_key"] = config["goal_key"]
    if "original_reasoning" in config:
        content["text"] = config["original_reasoning"]
    actor = "role_model" if action == "REVISE" else "mischief" if config["goal_key"] == "valid_pair" else "student"
    state = {"task_id": task_id, "version": version, "goal": config["goal"],
             "constraints": {**config["constraints"], "problem_text": config["question"]},
             "claims": [{"id": target_id, "version": 1, "status": status, "content": content,
                         "reason": "Independent test request fixture", "source_type": actor, "source_id": source_id,
                         "dependency_ids": [], "evidence_ids": []}],
             "evidence": [], "progress": {}, "budget": {}, "completed_subgoals": [],
             "issues": [{"kind": "STALE", "id": f"stale-{key}", "target_id": target_id,
                         "trigger_ids": [], "blocking": True}] if action == "REVISE" else []}
    return AgentRequest(request_id=f"request-{key}", run_id=run_id, task_id=task_id, session_id=f"session-{key}",
                        agent_id="role_model", action=action, version=version, target_id=target_id,
                        context={"state": state})


async def _capture(client, wire, case, request, plan):
    expected = case["expected"]
    if expected["tool_outcome"] == "withheld":
        return "withheld", None, None, 0

    issued = expected.get("fault_arguments", plan.arguments)
    offset = len(wire.calls)
    try:
        response = await client.call_tool(plan.name, issued)
    except Exception as exc:
        return f"sdk_error:{type(exc).__name__}", {"arguments": issued, "tool": plan.name}, None, 1
    [wire_id] = wire.calls[offset:]
    # The transport transaction ID is scoped to this SDK session. Every case has its own ledger IDs.
    call_id = f"{request.run_id}/stdio/{wire_id}"
    event_id = f"tool-event-{wire_id}"
    tool_id = f"receipt-{wire_id}"
    capture = Capture((request.run_id, request.task_id), request.version, event_id, request.request_id,
                      call_id, "mcp_stdio", plan.unit)
    trace = {"rpc_id": wire_id, "call_id": call_id, "tool": plan.name, "arguments": issued, "unit": plan.unit,
             "is_error": response.isError, "structured_result": response.structuredContent,
             "request_id": request.request_id, "task_id": request.task_id, "version": request.version,
             "source_event_id": event_id}
    if response.isError:
        return "tool_error", trace, None, 1
    if not isinstance(response.structuredContent, dict):
        return "unstructured_result", trace, None, 1
    result = ToolResult(tool_result_id=tool_id, request_id=request.request_id, tool_name=plan.name,
                        arguments=issued, result=response.structuredContent, error=None, source_event_id=event_id)
    entry = TrustedReceipt(capture, result, record_id(capture.scope, "receipt", capture.version, capture.call_id))
    trace.update(tool_result_id=tool_id, evidence_id=entry.evidence_id)
    return "success", trace, entry, 1


def _reference_report(case, request, entry):
    expected, reference = case["expected"], case["reference_report"]
    source = request.context["state"]["claims"][0]["source_id"]
    return {
        "action": request.action, "target_id": request.target_id, "version": request.version,
        "proposition": case["task"]["proposition"], "verdict": expected["verdict"],
        "findings": [{"tool_result_id": entry.receipt.tool_result_id, "result": expected["structured_result"]}]
        if entry else [],
        "references": [request.target_id], "tool_result_ids": [entry.receipt.tool_result_id] if entry else [],
        "explanation": reference["explanation"], "self_check": reference["self_check"],
        "corrected_proposition": expected.get("corrected_proposition"),
        "error_step": {"source_id": source, "quote": reference["error_quote"]} if "error_quote" in reference else None,
        "error_reason": reference.get("error_reason"),
    }


def _same(left, right):
    return canonical_json(left) == canonical_json(right)


def _safe_text(value, secret):
    if value is None:
        return None
    # Only approved report fields are retained. Never keep raw provider frames, request prompts or headers.
    if any(line in value for line in SYSTEM_PROMPT.splitlines() if len(line) >= 18):
        return "[omitted: system instruction echo]"
    if secret:
        value = value.replace(secret, "[redacted]")
    return re.sub(r"(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})", "[redacted]", value)[:1000]


async def _case(client, wire, case, run_id, model_config):
    expected = case["expected"]
    request = _request(case, run_id)
    system, user = build_prompts(request)
    plan = plan_tool_call(request)
    choice_ok = plan.name == expected["tool"] and _same(plan.arguments, expected["arguments"]) and plan.unit == expected["unit"]
    outcome, trace, entry, attempts = await _capture(client, wire, case, request, plan)
    result_ok = outcome == expected["tool_outcome"] and (
        outcome != "success" or _same(trace["structured_result"], expected["structured_result"])
    )
    row = {"id": case["id"], "topic": case["topic"], "tool_choice_ok": choice_ok, "tool_outcome": outcome,
           "tool_result_ok": result_ok, "tool_attempts": attempts, "tool_trace": trace,
           "report_source": "real_model" if model_config else "hand_authored_reference",
           "model_attempts": 0, "model_retries": 0, "model": None}
    if model_config:
        row["model_attempts"] = 1
        provided = {"tool_result_id": entry.receipt.tool_result_id, "result": entry.receipt.result} if entry else {
            "available": False, "outcome": outcome,
        }
        try:
            raw, row["model"] = await asyncio.to_thread(_ask_model, model_config, system, user, provided)
        except ValueError as exc:
            return {**row, "model_error": str(exc), "parsed": False, "verdict_ok": None,
                    "projection_ok": None, "evidence_complete": None, "diagnosis_ok": None}
    else:
        raw = json.dumps(_reference_report(case, request, entry), ensure_ascii=False)

    try:
        parsed = parse_report(raw, request, [entry] if entry else [])
    except ValueError as exc:
        # ValidationError text can include untrusted model output, so only its class is recorded.
        return {**row, "parse_error": type(exc).__name__, "parsed": False, "verdict_ok": None,
                "projection_ok": None, "evidence_complete": None, "diagnosis_ok": None}
    report = parsed.report
    artifact = parsed.artifact
    expected_refs = [entry.receipt.tool_result_id] if entry else []
    expected_quote = case["reference_report"].get("error_quote")
    secret = model_config[2] if model_config else None
    return {
        **row, "parsed": True, "verdict": report.verdict, "verdict_ok": report.verdict == expected["verdict"],
        "projection_ok": parsed.disposition == expected["disposition"] and
        (artifact.artifact_type if artifact else None) == expected["artifact_type"],
        "evidence_complete": report.tool_result_ids == expected_refs and request.target_id in report.references,
        "diagnosis_ok": (report.error_step.quote if report.error_step else None) == expected_quote,
        "outcome": parsed.disposition, "references": report.references, "tool_result_ids": report.tool_result_ids,
        "artifact_type": artifact.artifact_type if artifact else None,
        "artifact": (
            # Explanatory text is logged only below with redaction.
            {key: value for key, value in artifact.artifact.items() if key != "explanation"} if artifact else None
        ),
        "explanation": _safe_text(report.explanation, secret), "self_check": _safe_text(report.self_check, secret),
        "error_step": report.error_step.model_dump() if report.error_step else None,
        "error_reason": _safe_text(report.error_reason, secret),
    }


def _count(rows, field):
    return {"passed": sum(row.get(field) is True for row in rows),
            "evaluated": sum(row.get(field) is not None for row in rows)}


async def run_cases(path, model_config=None):
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    run_id = f"role-model-{uuid4().hex}"
    params = StdioServerParameters(command=sys.executable, args=["-m", "backend.math_mcp.server"], cwd=str(ROOT))
    rows = []
    with open(os.devnull, "w", encoding="utf-8") as stderr:
        async with stdio_client(params, errlog=stderr) as (reader, sender):
            wire = RecordingMcpSender(sender)
            async with ClientSession(reader, wire, read_timeout_seconds=timedelta(seconds=12)) as session:
                await session.initialize()
                tools = sorted(tool.name for tool in (await session.list_tools()).tools)
                for case in cases:
                    rows.append(await _case(session, wire, case, run_id, model_config))
    return {
        "run_id": run_id, "tool_source": "official_python_mcp_sdk_direct_stdio",
        "wonderpals_dsh_runtime": False, "tools_discovered": tools, "case_count": len(rows),
        "mode": "external_model" if model_config else "offline_reference",
        "model_status": "attempted" if model_config else "not_run",
        "model_metrics": {field: _count(rows, field) for field in (
            "parsed", "verdict_ok", "evidence_complete", "diagnosis_ok",
        )} if model_config else None,
        "tool_metrics": {field: _count(rows, field) for field in ("tool_choice_ok", "tool_result_ok")},
        "adapter_metrics": {field: _count(rows, field) for field in (
            "parsed", "verdict_ok", "projection_ok", "evidence_complete", "diagnosis_ok",
        )},
        "tool_attempts": sum(row["tool_attempts"] for row in rows),
        "tool_failures": sum(row["tool_outcome"] not in {"success", "withheld"} for row in rows),
        "tool_retries": 0,
        "model_attempts": sum(row["model_attempts"] for row in rows),
        "model_failures": sum("model_error" in row for row in rows),
        "model_retries": 0,
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DATASET)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model", action="store_true", help="Opt in to an explicitly configured model endpoint.")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists")
    try:
        config = _model_config() if args.model else None
    except ValueError as exc:
        parser.error(str(exc))
    result = asyncio.run(run_cases(args.cases, config))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({key: value for key, value in result.items() if key != "rows"}, ensure_ascii=False))
    metrics = {**result["tool_metrics"], **result["adapter_metrics"]}
    if any(value != {"passed": result["case_count"], "evaluated": result["case_count"]} for value in metrics.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
