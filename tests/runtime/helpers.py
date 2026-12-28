from backend.shared.runtime import AgentRequest, DialogueEvent, SessionSnapshot


def snapshot(run_id="run1"):
    return SessionSnapshot.model_validate({
        "run_id": run_id,
        "state": {"version": 1, "task_id": "task1", "goal": "联调任务",
                  "constraints": {}, "claims": [], "evidence": [], "issues": [],
                  "completed_subgoals": [], "progress": {}, "budget": {}},
        "control_decision": {"version": 1, "status": "CONTINUE", "reason": "mock 初始状态",
                             "pending_issue_ids": [], "evidence_ids": []},
        "last_schedule": None, "messages": [], "usage_summary": {},
    })


def request(agent="clever", request_id="req1"):
    return AgentRequest(request_id=request_id, run_id="run1", task_id="task1",
                        session_id="session1", version=1, agent_id=agent,
                        action="EXPLAIN", target_id=None, context={"question": "接口测试"})


def event(payload=None, event_id="event1"):
    return DialogueEvent(event_id=event_id, run_id="run1", task_id="task1", version=1,
                         type="USER_INPUT", source="user", payload=payload or {}, related_ids=[])
