"""python -m experiments.offline > ... (UTF-8 CSV on stdout)."""

import csv
import sys
from .offline_cases import cases, state, record
from backend.orchestration.scheduler import schedule, candidates
from backend.orchestration.termination import evaluate


def rows():
    for name, s, expected, allowed in cases():
        e0 = evaluate(s, evidence=False).status
        e1 = evaluate(s).status
        row = dict(case=name, expected=expected, E0=e0, E1=e1, allowed=str(allowed))
        for mode in ["S0", "S1", "S2"]:
            if e1 != "CONTINUE":
                row[mode] = row[mode + "_hit"] = ""
                continue
            d = schedule(
                s, "round_robin" if mode == "S0" else "dynamic", coverage=mode == "S2"
            )
            choice = (d.agent_id, d.action, d.target_id)
            row[mode] = str(choice)
            row[mode + "_hit"] = int(choice in allowed)
        yield row


def trace(mode, patience, tasks, start=0, success=True):
    """Synthetic executor: remove every issue on selected target, or simulate failure."""
    s = state(
        *tasks, steps=start, data=[record("K", "mischief"), record("Z", "mischief")]
    )
    path = []
    while s.issues and evaluate(s, patience=patience).status == "CONTINUE":
        d = schedule(
            s, "round_robin" if mode == "S0" else "dynamic", coverage=mode == "S2"
        )
        if not candidates(s):
            break
        path.append(d.target_id or "-")
        s.progress.steps += 1
        if success and d.target_id:
            s.issues = [i for i in s.issues if i.target_id != d.target_id]
            s.progress.stagnant_steps = 0
        else:
            s.progress.stagnant_steps += 1
    return path, len(s.issues)


if __name__ == "__main__":
    data = list(rows())
    writer = csv.DictWriter(sys.stdout, fieldnames=data[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(data)


def trials():
    for mode in ("S0", "S1", "S2"):
        for k in (2, 3):
            for kind in ("CHECK", "CHALLENGE", "HELP", "FAIL", "PAIR"):
                for start in range(3):
                    tasks = (
                        [("CHECK", "K"), ("CHECK", "Z"), ("PEER_REVIEW", "Z")]
                        if kind == "PAIR"
                        else [("CHECK" if kind == "FAIL" else kind, "K")]
                    )
                    path, left = trace(mode, k, tasks, start, success=kind != "FAIL")
                    yield dict(
                        mode=mode,
                        patience=k,
                        kind=kind,
                        start=start,
                        path=" ".join(path),
                        empty=path.count("-"),
                        remaining=left,
                    )
