"""Read-only cost accounting for C runtime JSONL audits; no budget decisions."""
import argparse
from collections.abc import Iterable, Mapping
import json
import math
from pathlib import Path
import sys


class CostDataError(ValueError):
    """Malformed or contradictory accounting data, with no raw content echoed."""


FIELDS = ("model_requests", "input_tokens", "output_tokens", "latency_seconds", "retry_attempts")
SOURCES = {"dsh", "runtime.dsh"}
KINDS = {"AGENT_RESULT", "AGENT_REPORT", "AGENT_ERROR"}


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise CostDataError("运行审计缺少必要的标识字段")
    return value


def _number(value, *, integer=True):
    if value is None:
        return None
    if type(value) not in ((int,) if integer else (int, float)) or value < 0:
        raise CostDataError("用量必须是非负数，计数和 Token 必须是整数")
    if isinstance(value, float) and not math.isfinite(value):
        raise CostDataError("耗时必须为有限数")
    return value


def _entry(event):
    payload = event.get("payload")
    if not isinstance(payload, Mapping) or not isinstance(payload.get("usage"), Mapping):
        raise CostDataError("运行审计缺少 usage 对象")
    result = payload.get("result", {})
    request = payload.get("request", {})
    if not isinstance(result, Mapping) or not isinstance(request, Mapping):
        raise CostDataError("运行审计的请求或结果结构无效")
    candidates = [x for x in (result.get("request_id"), request.get("request_id")) if x is not None]
    related = event.get("related_ids", [])
    if not isinstance(related, list):
        raise CostDataError("related_ids 必须是数组")
    if related:
        candidates.append(related[0])
    if not candidates or any(x != candidates[0] for x in candidates):
        raise CostDataError("运行审计的请求关联缺失或不一致")
    request_id = _identifier(candidates[0])
    result_id = _identifier(payload.get("result_id") or result.get("result_id"))
    version = event.get("version")
    if type(version) is not int or version < 1:
        raise CostDataError("任务版本必须为正整数")
    for item in (request, result):
        if "version" in item and item["version"] != version:
            raise CostDataError("请求或结果版本与事件不一致")
    for key in ("run_id", "task_id"):
        if key in request and request[key] != event.get(key):
            raise CostDataError("请求与事件不属于同一运行或任务")
    usage = payload["usage"]
    values = {key: _number(usage.get(key), integer=key != "latency_seconds") for key in FIELDS[:-1]}
    if values["model_requests"] == 0 and any((values[k] or 0) > 0 for k in ("input_tokens", "output_tokens")):
        raise CostDataError("零模型请求与正 Token 用量矛盾")
    # Only DshExecutor emits the projected attempt stream today. Absence is unknown.
    stream = payload.get("runtime_events")
    if stream is not None:
        if not isinstance(stream, list) or any(not isinstance(e, Mapping) for e in stream):
            raise CostDataError("runtime_events 必须是事件对象数组")
        attempts = [e for e in stream if e.get("type") in {"assistant/message", "assistant/attempt"}]
        if values["model_requests"] is not None and len(attempts) != values["model_requests"]:
            raise CostDataError("汇总请求数与运行事件数量不一致")
        values["retry_attempts"] = sum(e.get("type") == "assistant/attempt" for e in attempts) if attempts else None
    else:
        values["retry_attempts"] = None
    failed = event.get("type") == "AGENT_ERROR" or result.get("error") is not None or payload.get("error") is not None
    # Distinct result IDs under a reused request ID remain distinct executions.
    key = (_identifier(event.get("task_id")), version, request_id, result_id)
    return key, {"values": values, "role_failed": failed, "source": event["source"]}


def summarize_cost(events: Iterable, *, run_id: str, task_id: str | None = None,
                   version: int | None = None, include_mock: bool = False) -> dict:
    """Aggregate one selected run, including old-version/failed execution costs.

    Accepts DialogueEvent models or JSON mappings. Producer-declared sources are
    accounting labels, not proof of real model execution. See C_Cost_Accounting.md.
    """
    _identifier(run_id)
    if task_id is not None:
        _identifier(task_id)
    if version is not None and (type(version) is not int or version < 1):
        raise CostDataError("筛选版本必须为正整数")
    executions, event_ids = {}, {}
    duplicates = excluded_mock = 0
    for event in events:
        if hasattr(event, "model_dump"):
            event = event.model_dump(mode="json")
        if not isinstance(event, Mapping):
            raise CostDataError("每条日志必须为 JSON 对象")
        if event.get("run_id") != run_id:
            continue
        if task_id is not None and event.get("task_id") != task_id:
            continue
        if version is not None and event.get("version") != version:
            continue
        kind = event.get("type")
        if not isinstance(kind, str):
            raise CostDataError("日志事件类型必须为字符串")
        if kind not in KINDS:
            continue
        source = event.get("source")
        if not isinstance(source, str):
            raise CostDataError("日志事件来源必须为字符串")
        if source == "mock" and not include_mock:
            excluded_mock += 1
            continue
        if source not in SOURCES and not (source == "mock" and include_mock):
            continue  # Engine business events are never a second billable observation.
        key, entry = _entry(event)
        event_id = _identifier(event.get("event_id"))
        if event_id in event_ids and event_ids[event_id] != (key, entry):
            raise CostDataError("同一事件编号出现矛盾的成本记录")
        event_ids[event_id] = (key, entry)
        if key in executions:
            if executions[key] != entry:
                raise CostDataError("同一执行出现矛盾的用量或状态，不能静默覆盖")
            duplicates += 1
        else:
            executions[key] = entry
    rows = list(executions.values())
    known = {key: sum(row["values"][key] for row in rows if row["values"][key] is not None) for key in FIELDS}
    unknown = {key: sum(row["values"][key] is None for row in rows) for key in FIELDS}
    totals = {key: known[key] if rows and unknown[key] == 0 else None for key in FIELDS}
    # Known total is paired per execution: unmatched input/output samples cannot be added.
    paired = [r["values"] for r in rows if r["values"]["input_tokens"] is not None and r["values"]["output_tokens"] is not None]
    known["total_tokens"] = sum(v["input_tokens"] + v["output_tokens"] for v in paired)
    unknown["total_tokens"] = len(rows) - len(paired)
    totals["total_tokens"] = known["total_tokens"] if rows and not unknown["total_tokens"] else None
    return {"run_id": run_id, "task_id": task_id, "version": version,
            "include_mock": include_mock, "role_calls": len(rows),
            "role_failures": sum(r["role_failed"] for r in rows),
            **totals, "known_subtotals": known, "unknown_executions": unknown,
            "duplicate_audits": duplicates, "excluded_mock_audits": excluded_mock,
            "source_counts": {source: sum(r["source"] == source for r in rows) for source in sorted({r["source"] for r in rows})},
            "monetary_cost": None}


def read_jsonl(path: str | Path):
    """Strict input: malformed/truncated lines must not silently lower costs."""
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line, parse_constant=_reject_constant)
                if not isinstance(value, dict):
                    raise ValueError()
            except ValueError:
                raise CostDataError(f"JSONL 第 {line_number} 行无效；未回显原始内容") from None
            yield value


def _reject_constant(_value):
    raise ValueError("Non-finite JSON constant")


def main(argv=None):
    parser = argparse.ArgumentParser(description="统计 C 运行层 JSONL 的请求、Token、耗时和执行失败")
    parser.add_argument("path", type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--task-id")
    parser.add_argument("--version", type=int)
    parser.add_argument("--include-mock", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = summarize_cost(read_jsonl(args.path), run_id=args.run_id, task_id=args.task_id,
                                version=args.version, include_mock=args.include_mock)
    except (OSError, CostDataError):
        print("成本统计失败：请检查日志格式、标识关联、数值或重复记录冲突。", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
