"""Cost counters are cumulative values from C, never estimated from steps."""


def summarize(trace, usage):
    costs = {
        k: usage.get(k) for k in ("input_tokens", "output_tokens", "model_requests")
    }
    a, b = costs["input_tokens"], costs["output_tokens"]
    costs["total_tokens"] = a + b if a is not None and b is not None else None
    seen = set()
    repeats = 0
    for row in trace:
        d = row["decision"]
        if d and d["agent_id"]:
            key = (d["version"], d["agent_id"], d["action"], d["target_id"])
            repeats += int(key in seen)
            if row["stalled"]:
                seen.add(key)
        if not row["stalled"]:
            seen.clear()
    return dict(
        costs,
        steps=len(trace),
        calls=sum(bool(r["decision"] and r["decision"]["agent_id"]) for r in trace),
        empty_slots=sum(r["empty"] for r in trace),
        stagnant=sum(r["stalled"] for r in trace),
        repeated_after_stall=repeats,
    )
