"""手工标注的模拟快照。无模型、无数学工具调用。"""

from backend.shared.state import DialogueState, Evidence, Issue, Progress


def record(key, role="tool", deps=(), refs=(), version=1, status="VERIFIED", goal=None):
    return Evidence(
        id=key,
        source_type=role,
        source_id="event-" + key,
        version=version,
        content={"goal_key": goal or key, "agent_id": role},
        dependency_ids=list(deps),
        evidence_ids=list(refs),
        status=status,
        reason="模拟",
    )


def state(
    *tasks,
    goal="counterexample",
    done=(),
    data=(),
    steps=0,
    version=1,
    named=None,
    stop=False,
    idle=0,
    limit=9,
):
    issues = [
        Issue(
            id=f"I{i}",
            kind=k,
            target_id=t,
            trigger_ids=[f"U{i}"],
            blocking=not rest or rest[0],
        )
        for i, (k, t, *rest) in enumerate(tasks)
    ]
    return DialogueState(
        task_id="mock",
        version=version,
        goal=goal,
        constraints={"require_review": True},
        issues=issues,
        claims=[],
        evidence=list(data),
        completed_subgoals=list(done),
        progress=Progress(
            steps=steps, stagnant_steps=idle, stopped=stop, requested_agent=named
        ),
        budget={"max_steps": limit},
    )


def cases():
    m, r, c = "mischief", "role_model", "clever"
    check = ("CHECK", "K")
    review = ("PEER_REVIEW", "K")
    verify = (r, "VERIFY", "K")
    pair = [
        record("a"),
        record("K", m, refs=["a"], goal="valid_pair"),
        record("delivered", "delivery", ["K"]),
    ]
    partial = ["valid_pair", "delivered"]
    full = partial + ["peer_review"]
    good = pair + [record("b"), record("peer_review", r, ["K"], ["b"])]

    def ready(**kw):
        return state(done=full, data=good, **kw)

    yield "T2-start", state(("CHALLENGE", "Q")), "CONTINUE", [(m, "CHALLENGE", "Q")]
    yield "T2-student", state(
        check, data=[record("K", "student", status="PENDING")]
    ), "CONTINUE", [verify]
    yield "T2-101", state(review, steps=1, done=partial, data=pair), "CONTINUE", [
        verify
    ]
    yield "T2-111", ready(), "COMPLETED", []
    yield "last", ready(steps=9), "COMPLETED", []
    yield "stop", ready(stop=True), "STOPPED", []
    yield "idle", state(check, data=pair, steps=3, idle=3), "PAUSED", []
    yield "self-try", state(("SELF_TRY", "Q")), "WAIT_USER", []
    yield "missing", state(("NEED_INPUT", "Q")), "WAIT_USER", []
    yield "hint", state(("HELP", "Q"), goal="hint"), "CONTINUE", [(c, "HINT", "Q")]
    yield "hint-done", state(
        goal="hint", done=["safe_hint"], data=[record("safe_hint", "delivery")]
    ), "COMPLETED", []
    wait = ("AWAIT_ANSWER", "Q")
    yield "quiz-wait", state(wait, goal="quiz"), "WAIT_USER", []
    yield "quiz-help", state(wait, ("HELP", "Q"), goal="quiz"), "CONTINUE", [
        (c, "HINT", "Q")
    ]
    quiz = [
        record("student_attempt", "student"),
        record("t"),
        record("checked", r, ["student_attempt"], ["t"]),
        record("feedback", "delivery", ["checked"]),
    ]
    yield "quiz-done", state(
        goal="quiz", done=["student_attempt", "checked", "feedback"], data=quiz
    ), "COMPLETED", []

    def solve(v):
        return [
            record("length", "student", version=v),
            record("t", version=v),
            record("calculation", c, ["length"], ["t"], v),
            record("checked", r, ["calculation"], ["t"], v),
            record("delivered", "delivery", ["checked"], version=v),
        ]

    keys = ["calculation", "checked", "delivered"]
    yield "T3-before", state(goal="solve", done=keys, data=solve(1)), "COMPLETED", []
    old = [
        record("old", c, status="INVALIDATED"),
        record("length", "student", version=2),
    ]
    for n in [1, 9]:
        s = state(("STALE", "old"), goal="solve", steps=n, version=2, data=old)
        yield f"T3-change-{n}", s, "PAUSED" if n == 9 else "CONTINUE", (
            [] if n == 9 else [(c, "REVISE", "old")]
        )
    yield "T3-check", state(
        ("CHECK", "calculation"), goal="solve", version=2, data=solve(2)[:3], steps=2
    ), "CONTINUE", [(r, "VERIFY", "calculation")]
    yield "T3-after", state(
        goal="solve", done=keys, version=2, data=solve(2)
    ), "COMPLETED", []
    for kind, status, action in [
        ("CONFLICT", "CONFLICT", "VERIFY"),
        ("ERROR", "REJECTED", "CORRECT"),
    ]:
        s = state(
            (kind, "K"),
            ("EXPLAIN", "Q", False),
            goal="solve",
            done=keys,
            data=solve(1) + [record("K", "student", status=status)],
            named=c,
            steps=1,
        )
        yield "T4-" + kind, s, "CONTINUE", [(r, action, "K")]
    yield "T4-resolved", state(
        goal="solve",
        done=keys,
        data=solve(1) + [record("K", "student", status="REJECTED")],
    ), "COMPLETED", []
    yield "named", state(("HELP", "Q"), check, data=pair, named=c), "CONTINUE", [
        (c, "HINT", "Q")
    ]
    for target in ["K", "Z"]:
        s = state(
            check,
            ("CHECK", "Z"),
            ("PEER_REVIEW", target),
            check,
            data=pair + [record("Z", m)],
        )
        yield "competition-" + target, s, "CONTINUE", [verify, (r, "VERIFY", "Z")]
    for name, data in [
        ("self", pair + [record("b"), record("peer_review", m, ["K"], ["b"])]),
        ("reuse", pair + [record("peer_review", r, ["K"], ["a"])]),
        ("missing", good[1:]),
        ("cycle", [record("a", deps=["K"])] + good[1:]),
        ("consensus", [record("a", c)] + good[1:]),
    ]:
        yield "fault-" + name, state(
            (*review, False), done=full, data=data
        ), "CONTINUE", [verify]
    yield "fault-late", state(
        ("STALE", "calculation", False),
        goal="solve",
        version=2,
        done=keys,
        data=solve(1),
    ), "CONTINUE", [(c, "REVISE", "calculation")]
