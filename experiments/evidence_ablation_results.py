"""Join the frozen EIEM baseline with the current ablation results."""

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
from statistics import median

from .evidence_benchmark import ABLATIONS, write_csv


KEYS = ("dataset", "shape", "size", "target", "density", "alternatives", "update", "event")
METRICS = ("mean_ms", "median_ms", "p95_ms")


def read(path, name):
    with (path / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def key(row):
    return tuple(row.get(name, "") for name in KEYS)


def grouped_metric(rows, field, scale=1.0):
    groups = defaultdict(list)
    for row in rows:
        if row.get(field):
            groups[key(row), row["mode"]].append(float(row[field]) / scale)
    return {index: median(values) for index, values in groups.items()}


def compare(previous, current):
    frozen = json.loads((previous / "environment.json").read_text(encoding="utf-8"))
    experiment = json.loads((current / "environment.json").read_text(encoding="utf-8"))
    for parameter in ("seeds", "repeats", "warmups", "preset"):
        if frozen["parameters"][parameter] != experiment["parameters"][parameter]:
            raise ValueError(f"Measurement parameter differs: {parameter}")
    if frozen["matrix"] != experiment["matrix"]:
        raise ValueError("The scenario matrix differs from the frozen baseline")

    previous_summary = {key(row): row for row in read(previous, "summary.csv")}
    current_summary = {key(row): row for row in read(current, "summary.csv")}
    if previous_summary.keys() != current_summary.keys():
        raise ValueError("The compared workload keys differ")
    previous_memory = grouped_metric(read(previous, "memory.csv"), "peak_bytes", 2**20)
    current_memory = grouped_metric(read(current, "memory.csv"), "peak_bytes", 2**20)
    old_latency = read(previous, "latency.csv")
    new_latency = read(current, "latency.csv")
    visits = {field: grouped_metric(new_latency, field)
              for field in ("search_nodes", "rejudged_nodes", "rejudged_justifications", "rejudged_edges", "count_changes")}
    def graph_updates(rows):
        return {(key(row), row["seed"], row["target_node"], row["affected_nodes"])
                for row in rows if row["dataset"] == "graph"}
    if graph_updates(old_latency) != graph_updates(new_latency):
        raise ValueError("Affected seed choices or region sizes differ from the original matrix")

    result = []
    for index, old in previous_summary.items():
        new = current_summary[index]
        row = {name: new[name] for name in KEYS}
        row["actual_affected_ratio"] = new["affected_ratio"]
        for mode in ("full", "incremental"):
            for metric in METRICS:
                row[f"historical_{mode}_{metric}"] = old[f"{mode}_{metric}"]
            row[f"historical_{mode}_peak_mib"] = previous_memory.get((index, mode), "")
        row["historical_speedup"] = old["speedup"]
        for mode in ABLATIONS:
            for metric in METRICS:
                row[f"{mode}_{metric}"] = new[f"{mode}_{metric}"]
            row[f"{mode}_peak_mib"] = current_memory.get((index, mode), "")
            for field, measures in visits.items():
                row[f"{mode}_{field}"] = measures[index, mode]
            row[f"{mode}_vs_original"] = float(new["incremental_median_ms"]) / float(new[f"{mode}_median_ms"])
            row[f"{mode}_vs_full"] = float(new["full_median_ms"]) / float(new[f"{mode}_median_ms"])
        result.append(row)
    return result


def chart(path, rows):
    graphs = [row for row in rows if row["dataset"] == "graph"]
    groups = [(0, .10, "<10%"), (.10, .50, "10 to <50%"), (.50, 1, "50 to <100%"), (1, 2, "100%")]
    modes = ("changeset", "copy", "combined")
    colors = ("#4158a8", "#247f65", "#ad5424")
    bars = []
    for low, high, label in groups:
        bucket = [r for r in graphs if low <= float(r["actual_affected_ratio"]) < high]
        values = [median(r[f"{mode}_vs_original"] for r in bucket) for mode in modes]
        bars.append((label, len(bucket), values))
    ceiling = max(1.2, max(value for _, _, values in bars for value in values) * 1.1)
    x = lambda value: 180 + value / ceiling * 550
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="830" height="430" viewBox="0 0 830 430">',
             '<rect width="100%" height="100%" fill="#fff"/>',
             '<g font-family="Segoe UI,Arial,sans-serif" font-size="13" fill="#243041">',
             '<text x="40" y="35" font-size="22" font-weight="600">EIEM ablation by affected share</text>',
             '<text x="40" y="62">Median speedup relative to the contemporaneous original incremental group</text>']
    for group, (label, count, values) in enumerate(bars):
        y = 100 + group * 69
        label = label.replace("<", "&lt;")
        lines.append(f'<text x="40" y="{y + 24}">{label} (n={count})</text>')
        for slot, (color, value) in enumerate(zip(colors, values)):
            yy = y + slot * 16
            lines.append(f'<rect x="180" y="{yy}" width="{x(value)-180:.2f}" height="12" fill="{color}"/>')
            lines.append(f'<text x="{x(value)+7:.2f}" y="{yy+11}">{value:.2f}×</text>')
    lines.append(f'<line x1="{x(1):.2f}" x2="{x(1):.2f}" y1="87" y2="361" stroke="#232a36" stroke-dasharray="5 5"/>')
    for i, (label, color) in enumerate(zip(("ChangeSet only", "Copy only", "Both"), colors)):
        xx = 180 + i * 160
        lines.append(f'<rect x="{xx}" y="395" width="10" height="10" fill="{color}"/>'
                     f'<text x="{xx+16}" y="404">{label}</text>')
    lines.extend(("</g>", "</svg>"))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("ablation", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--chart", type=Path)
    args = parser.parse_args()
    if args.output.exists() or (args.chart and args.chart.exists()):
        parser.error("The comparison output already exists")
    rows = compare(args.baseline, args.ablation)
    write_csv(args.output, rows)
    if args.chart:
        chart(args.chart, rows)
    print(f"Matched and exported {len(rows)} workload rows")


if __name__ == "__main__":
    main()
