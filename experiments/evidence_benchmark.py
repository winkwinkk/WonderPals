"""Run reproducible EIEM graph and teaching-replay benchmarks from the repository root."""

import argparse
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import csv
from dataclasses import asdict, dataclass
from functools import wraps
from importlib.metadata import version as package_version
import json
from math import ceil
import os
from pathlib import Path
import platform
from random import Random
import statistics
import subprocess
import time
import tracemalloc
from xml.sax.saxutils import escape

from backend.knowledge import evidence, rectangle_task, state
from backend.knowledge.evidence import EvidenceContext, EvidenceGraph, Justification, VisitCounts, maintain
from backend.shared.state import Claim, DialogueState, Evidence


MODES = ("full", "incremental")
ABLATIONS = ("full", "incremental", "changeset", "copy", "combined")


def strategy_flags(variant):
    return {
        "maintenance_mode": "full" if variant in {"full", "full_copy"} else "incremental",
        "use_changeset": variant in {"changeset", "combined"},
        "local_copy": variant in {"copy", "combined", "full_copy"},
    }


def interleaved(modes, turn):
    if len(modes) == 2:
        return modes[::(-1 if turn % 2 else 1)]
    offset, direction = turn % len(modes), -1 if (turn // len(modes)) % 2 else 1
    return tuple(modes[(offset + direction * step) % len(modes)] for step in range(len(modes)))

SHAPES = ("chain", "tree", "diamond", "fanout", "components", "multi", "conflict")
UPDATES = ("withdraw", "restore", "remove_proof", "add_proof", "version", "noop")


@dataclass(frozen=True)
class Scenario:
    shape: str
    size: int
    target: float
    density: int = 0
    alternatives: int = 2
    update: str = "withdraw"


def scenarios(preset):
    if preset == "pilot":
        return [Scenario(shape, n, target) for shape in SHAPES
                for n in (50, 500) for target in (.05, 1)]
    base = [Scenario(shape, n, target) for shape in SHAPES
            for n in (100, 1000) for target in (.01, .10, .50, 1)]
    base += [Scenario(shape, 5000, target) for shape in ("chain", "fanout", "components", "multi")
             for target in (.01, .25, 1)]
    base += [Scenario("chain", n, target) for n in (50, 500) for target in (.05, .25, 1)]
    base += [Scenario("multi", 500, .25, density, 3, update)
             for density in (0, 2) for update in UPDATES]
    return base


def graph_for(spec, seed):
    graph = EvidenceGraph()
    rng = Random(seed)
    for number in range(spec.size):
        key = str(number)
        start = (number // 20) * 20 if spec.shape == "components" else 0
        root = number == start or (spec.shape in {"multi", "conflict"} and number < 8)
        graph.add((Evidence if root else Claim)(
            id=key, version=1, source_type="tool" if root else "fixture", source_id=f"source-{key}",
            content={"call_id": f"call-{key}"} if root else {}, status="VERIFIED" if root else "PENDING",
            reason="Synthetic graph", dependency_ids=[], evidence_ids=[]))
        if root:
            continue
        match spec.shape:
            case "tree":
                parents = ((number - 1) // 2,)
            case "fanout":
                parents = (0,)
            case "diamond":
                parents = ((number - 1, number - 2) if number % 3 == 0
                           else (number - number % 3,))
            case "multi" | "conflict":
                parents = (number - 1,)
            case _:
                parents = (number - 1,)
        extra = rng.sample(range(max(start, number - 7), number), min(spec.density, number - start, 7))
        dependencies = tuple(map(str, sorted(set(parents) | set(extra))))
        graph.justify(Justification(f"p{key}", key, "support", dependencies))
        if spec.shape in {"multi", "conflict"}:
            for slot in range(spec.alternatives):
                base = (number + slot) % 8
                polarity = "refute" if spec.shape == "conflict" and slot % 2 == 0 else "support"
                graph.justify(Justification(f"alt{slot}-{key}", key, polarity, evidence=(str(base),)))
    return graph


def prepare(spec, seed):
    graph = graph_for(spec, seed)
    candidates = list(graph.nodes) if spec.size <= 100 else [str(i) for i in range(0, spec.size, max(1, spec.size // 24))]
    candidates += [str(min(spec.size - 1, max(0, spec.size - round(spec.target * spec.size))))]
    if spec.update in {"remove_proof", "add_proof"}:
        candidates = [node for node in candidates if node in graph.by_conclusion]
    rng = Random(seed)
    rng.shuffle(candidates)
    target = min(candidates, key=lambda x: abs(evidence.affected_region(graph, graph, {x})[1].nodes / spec.size - spec.target))
    proof = None
    if spec.update in {"remove_proof", "add_proof"}:
        proof = graph.justifications[min(graph.by_conclusion[target])]
    if spec.update == "restore":
        graph.withdrawn.add(target)
    if spec.update == "add_proof":
        graph.remove_justification(proof.id)
    prior, _ = maintain(graph, 1, "full")
    return graph, prior, target, proof


def clone_synthetic(ctx, public):
    return state.copy_for_update(ctx, public)


def synthetic_update(ctx, public, spec, target, proof):
    next_ctx, updated = clone_synthetic(ctx, public)
    graph = next_ctx.graph
    if next_ctx.use_changeset:
        graph.begin_changes()
    match spec.update:
        case "withdraw":
            graph.set_withdrawn((target,))
        case "restore":
            graph.set_withdrawn((target,), withdrawn=False)
        case "remove_proof":
            graph.remove_justification(proof.id)
        case "add_proof":
            graph.justify(proof)
        case "version":
            graph.change_version(next_ctx.version, next_ctx.version + 1)
            next_ctx.version += 1
    updated.version = next_ctx.version
    judged, stats = maintain(graph, next_ctx.version, next_ctx.maintenance_mode, ctx.graph, ctx.version,
                             next_ctx.judgments, changes=graph.take_changes())
    next_ctx.judgments = judged
    state._publish_judgment(updated, judged.records)
    return next_ctx, updated, (stats,)


@contextmanager
def observe_phases():
    times = defaultdict(int)

    def observer(fn, name):
        @wraps(fn)
        def timed(*args, **kwargs):
            start = time.perf_counter_ns()
            try:
                return fn(*args, **kwargs)
            finally:
                times[name] += time.perf_counter_ns() - start
        return timed

    with ExitStack() as stack:
        targets = (
            (evidence, "affected_region", "bfs"), (rectangle_task, "affected_region", "bfs"),
            (evidence, "_affected_seeds", "diff"), (EvidenceGraph, "_rejudge_nodes", "rejudge"),
            (EvidenceGraph, "_live_arguments", "basis"), (evidence, "_project", "verdict_projection"),
            (EvidenceGraph, "justify", "index"), (EvidenceGraph, "remove_justification", "index"),
            (EvidenceGraph, "snapshot", "snapshot_copy"), (state, "deepcopy", "ledger_copy"),
            (DialogueState, "model_copy", "state_copy"), (state, "_publish_judgment", "public_projection"),
            (__import__(__name__, fromlist=[""]), "clone_synthetic", "synthetic_copy"),
        )
        for module, key, name in targets:
            original = getattr(module, key)
            setattr(module, key, observer(original, name))
            stack.callback(setattr, module, key, original)
        yield times


def measured(function, kind):
    if kind == "phases":
        with observe_phases() as phases:
            result = function()
        return result, {**phases}
    if kind == "memory":
        tracemalloc.start()
        try:
            baseline = tracemalloc.get_traced_memory()[0]
            result = function()
            peak = tracemalloc.get_traced_memory()[1] - baseline
        finally:
            tracemalloc.stop()
        return result, {"peak_bytes": peak}
    start = time.perf_counter_ns()
    result = function()
    return result, {"elapsed_ns": time.perf_counter_ns() - start}


def counters(reports):
    return {**{f"{stage}_{name}": sum(getattr(getattr(item, stage), name) for item in reports)
               for stage in ("search", "rejudged") for name in asdict(VisitCounts())},
            "count_changes": sum(item.count_changes for item in reports),
            "fallback": "|".join(item.fallback for item in reports if item.fallback),
            "seed_source": "|".join(item.seed_source for item in reports)}


def synthetic_rows(spec, seed, repeats, warmups, memory, modes=MODES):
    initial, prior, target, proof = prepare(spec, seed)
    public = DialogueState(task_id="graph", version=1, goal="unset", constraints={}, claims=[], evidence=[],
                           issues=[], completed_subgoals=[], progress={}, budget={})
    state._publish_judgment(public, prior.records)
    metadata = {**asdict(spec), "dataset": "graph", "seed": seed, "target_node": target,
                "initial_proofs": len(initial.justifications),
                "initial_edges": sum(len(proof.premises) for proof in initial.justifications.values())}

    def trial(kind, repeat):
        group = {}
        for mode in interleaved(modes, repeat + seed):
            ctx = EvidenceContext(("graph", "graph"), 1, graph=deepcopy(initial),
                                  judgments=deepcopy(prior), **strategy_flags(mode))
            snapshot = public.model_copy(deep=True)
            result, data = measured(lambda: synthetic_update(ctx, snapshot, spec, target, proof), kind)
            updated, published, stats = result
            group[mode] = updated.judgments, published, {**metadata, **data, **counters(stats), "mode": mode,
                                                        "kind": kind, "repeat": repeat}
        full, local = group["full"], group["incremental"]
        for variant, measured_row in group.items():
            if full[:2] != measured_row[:2] or full[2]["count_changes"] != measured_row[2]["count_changes"]:
                raise AssertionError(f"Graph mode mismatch: {metadata}, {kind}, {repeat}, {variant}")
            if variant in {"changeset", "combined"} and measured_row[2]["seed_source"] != "changeset":
                raise AssertionError(f"Unexpected seed source: {metadata}, {kind}, {repeat}, {variant}")
            if variant not in {"full", "full_copy"}:
                for key in ("search_nodes", "search_justifications", "search_edges", "rejudged_nodes",
                            "rejudged_justifications", "rejudged_edges"):
                    assert local[2][key] == measured_row[2][key], (metadata, variant, key)
        if spec.update == "version":
            assert all(record.status == "INVALIDATED" for record in full[0].records.values())
        if spec.update == "noop":
            assert full[0] == prior
        if spec.shape == "chain" and not spec.density and spec.update == "withdraw":
            assert all(full[0].records[str(i)].status ==
                       ("VERIFIED" if i < int(target) else "INVALIDATED" if i == int(target) else "PENDING")
                       for i in range(spec.size))
        if spec.shape in {"fanout", "components"} and not spec.density and spec.update == "withdraw":
            blocked = (range(1, spec.size) if spec.shape == "fanout" and target == "0" else
                       range(int(target) + 1, min(spec.size, (int(target) // 20 + 1) * 20))
                       if spec.shape == "components" else ())
            assert all(full[0].records[str(i)].status ==
                       ("INVALIDATED" if i == int(target) else "PENDING" if i in blocked else "VERIFIED")
                       for i in range(spec.size))
        for _, _, row in group.values():
            yield {**row, "affected_nodes": local[2]["search_nodes"], "affected_proofs": local[2]["search_justifications"],
                   "affected_edges": local[2]["search_edges"], "affected_ratio": local[2]["search_nodes"] / spec.size,
                   "consistent": True}

    for repeat in range(-warmups, 0):
        list(trial("latency", repeat))
    for repeat in range(repeats):
        yield from trial("latency", repeat)
    yield from trial("phases", 0)
    if memory:
        yield from trial("memory", 0)


def write_csv(path, rows):
    if not rows:
        return
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, keys)
        writer.writeheader()
        writer.writerows(rows)


def summaries(rows):
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["kind"] == "latency":
            key = tuple(row.get(name, "") for name in ("dataset", "shape", "size", "target", "density",
                                                       "alternatives", "update", "event"))
            groups[key][row["mode"]].append(row)
    result = []
    for key, variants in groups.items():
        combined = dict(zip(("dataset", "shape", "size", "target", "density", "alternatives", "update", "event"), key))
        for mode, samples in variants.items():
            times = sorted(x["elapsed_ns"] / 1e6 for x in samples)
            combined.update({f"{mode}_mean_ms": statistics.mean(times),
                             f"{mode}_median_ms": statistics.median(times),
                             f"{mode}_p95_ms": times[ceil(.95 * len(times)) - 1],
                             f"{mode}_n": len(times)})
        delta = variants.get("incremental", [])
        combined["affected_ratio"] = statistics.median(row["affected_ratio"] for row in delta) if delta else ""
        combined["speedup"] = (combined["full_median_ms"] / combined["incremental_median_ms"]
                               if set(MODES) <= variants.keys() else "")
        for mode in ("changeset", "copy", "combined", "full_copy"):
            if mode in variants:
                combined[f"{mode}_vs_original"] = combined["incremental_median_ms"] / combined[f"{mode}_median_ms"]
                combined[f"{mode}_vs_full"] = combined["full_median_ms"] / combined[f"{mode}_median_ms"]
        if "full_copy" in variants and "combined" in variants:
            combined["combined_vs_full_copy"] = combined["full_copy_median_ms"] / combined["combined_median_ms"]
        result.append(combined)
    return result


def chart(path, rows):
    points = [r for r in rows if r["dataset"] == "graph" and r["speedup"] != ""]
    if not points:
        return
    width, height = 880, 485
    left, top, plot_w, plot_h = 76, 50, 730, 355
    limit = max(1.2, max(r.get("combined_vs_full", r["speedup"]) for r in points) * 1.1)
    colors = dict(zip(SHAPES, ("#2541b2", "#1f7a46", "#73358d", "#bc4c00", "#008289", "#a11c46", "#596579")))
    x = lambda value: left + value * plot_w
    y = lambda value: top + plot_h * (1 - value / limit)
    elements = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
                '<rect width="100%" height="100%" fill="white"/>',
                '<g font-family="Segoe UI, Arial, sans-serif" font-size="13" fill="#243041">',
                '<text x="76" y="28" font-size="20" font-weight="600">EIEM update latency by affected share</text>']
    for index in range(6):
        xt, yt = x(index / 5), y(limit * index / 5)
        elements.append(f'<line x1="{left}" x2="{x(1)}" y1="{yt}" y2="{yt}" stroke="#e1e5eb"/>')
        elements.append(f'<text x="65" y="{yt + 4}" text-anchor="end">{limit * index / 5:.2f}×</text>')
        elements.append(f'<text x="{xt}" y="{y(0) + 23}" text-anchor="middle">{index * 20}%</text>')
    elements.append(f'<line x1="{left}" x2="{x(1)}" y1="{y(1)}" y2="{y(1)}" stroke="#555" stroke-dasharray="5 4"/>')
    for row in points:
        color = colors[row["shape"]]
        value = row.get("combined_vs_full", row["speedup"])
        title = escape(f'{row["shape"]} / N={row["size"]} / {row["update"]}: {value:.2f}x')
        elements.append(f'<circle cx="{x(row["affected_ratio"]):.2f}" cy="{y(value):.2f}" r="4"'
                        f' fill="{color}" fill-opacity="0.68"><title>{title}</title></circle>')
    elements.append('<text x="440" y="454" text-anchor="middle">Actual affected share · y = Full median / Incremental median</text>')
    for index, (shape, color) in enumerate(colors.items()):
        xx = left + index * 108
        elements.append(f'<circle cx="{xx}" cy="475" r="4" fill="{color}"/><text x="{xx + 8}" y="479">{shape}</text>')
    elements += ["</g>", "</svg>"]
    path.write_text("\n".join(elements) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=("pilot", "matrix"), default="pilot")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seeds", nargs="+", type=int, default=[8474, 8751])
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--shape", choices=SHAPES)
    parser.add_argument("--nodes", type=int)
    parser.add_argument("--affected", type=float, default=.10)
    parser.add_argument("--density", type=int, default=0)
    parser.add_argument("--alternatives", type=int, default=2)
    parser.add_argument("--update", choices=UPDATES, default="withdraw")
    parser.add_argument("--mode", choices=("both", *MODES), default="both",
                        help="Choose emitted rows; both modes still run for correctness.")
    replay = parser.add_mutually_exclusive_group()
    replay.add_argument("--replay", action="store_true")
    replay.add_argument("--replay-only", action="store_true")
    parser.add_argument("--no-memory", action="store_true")
    parser.add_argument("--ablation", action="store_true", help="Measure all four incremental variants and full control.")
    parser.add_argument("--matched-copy", action="store_true", help="Also measure full rejudgment with the optimized copy.")
    args = parser.parse_args()
    if args.repeats < 1 or args.warmups < 0 or not 0 < args.affected <= 1 or args.density < 0 or args.alternatives < 1:
        parser.error("Invalid sampling or graph parameter")
    if args.nodes is not None and args.nodes < 10:
        parser.error("--nodes must be at least 10")
    matrix = ([Scenario(args.shape or "chain", args.nodes or 100, args.affected, args.density,
                        args.alternatives, args.update)] if args.shape or args.nodes else scenarios(args.preset))
    if args.replay_only:
        if args.shape or args.nodes:
            parser.error("--replay-only cannot select a synthetic graph")
        matrix = []
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Output directory must be new or empty to preserve previous measurements")
    args.output.mkdir(parents=True, exist_ok=True)
    modes = ABLATIONS if args.ablation or args.matched_copy else MODES
    if args.matched_copy:
        modes += ("full_copy",)
    rows = []
    for index, spec in enumerate(matrix):
        for seed_index, seed in enumerate(args.seeds):
            rows.extend(synthetic_rows(spec, seed, args.repeats, args.warmups,
                                       not args.no_memory and seed_index == 0 and (index % 4 == 0 or len(matrix) == 1), modes))
        if (index + 1) % 10 == 0:
            print(f"Measured {index + 1}/{len(matrix)} graph configurations", flush=True)
    if args.replay or args.replay_only:
        from .evidence_benchmark_replay import replay_rows
        rows.extend(replay_rows(args.repeats, args.warmups, not args.no_memory, modes))
    if args.mode != "both":
        rows = [row for row in rows if row["mode"] == args.mode]
    for kind in ("latency", "phases", "memory"):
        write_csv(args.output / f"{kind}.csv", [r for r in rows if r["kind"] == kind])
    summary = summaries(rows)
    write_csv(args.output / "summary.csv", summary)
    chart(args.output / "speedup.svg", summary)
    version_data = {"python": platform.python_version(), "platform": platform.platform(),
                    "machine": platform.machine(), "processor": platform.processor(),
                    "cpu_count": os.cpu_count(), "process_cpu_count": os.process_cpu_count(),
                    "dependencies": {name: package_version(name) for name in ("mcp", "pydantic", "anyio")},
                    "clock": vars(time.get_clock_info("perf_counter")), "matrix": [asdict(spec) for spec in matrix],
                    "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                    "git_status": subprocess.check_output(["git", "status", "--short"], text=True).splitlines(),
                    "parameters": {**vars(args), "output": str(args.output)}}
    (args.output / "environment.json").write_text(json.dumps(version_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(rows)} rows, {len(summary)} aggregate rows in {args.output}")


if __name__ == "__main__":
    main()
