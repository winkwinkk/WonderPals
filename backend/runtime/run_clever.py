"""Manual real DSH smoke test; no key or model fallback."""
import argparse
import json
from uuid import uuid4

from backend.shared.runtime import AgentRequest
from .dsh_adapter import DshAdapter, DshError, DshSettings
from .executor import DshExecutor
from .logger import JsonlLogger


def main():
    parser = argparse.ArgumentParser(description="经真实 DSH SDK 独立执行机灵鬼")
    parser.add_argument("question")
    parser.add_argument("--action", choices=("EXPLAIN", "HINT"), default="EXPLAIN")
    args = parser.parse_args()
    try:
        settings = DshSettings.from_env()
    except (DshError, ValueError) as exc:
        # Settings validation reports field names only, never supplied values.
        print(json.dumps({"error": str(exc) if isinstance(exc, DshError) else "配置数值无效"}, ensure_ascii=False))
        return 2
    run_id = uuid4().hex
    logger = JsonlLogger(f"runs/{run_id}/events.jsonl")
    request = AgentRequest(request_id=uuid4().hex, run_id=run_id, task_id=uuid4().hex,
                           session_id=uuid4().hex, agent_id="clever", version=1,
                           action=args.action, target_id=None, context={"question": args.question})
    result = DshExecutor(DshAdapter(settings), logger).execute_agent(request)
    print(json.dumps({"result": result.model_dump(mode="json"), "log_path": str(logger.path)}, ensure_ascii=False))
    return 1 if result.error else 0


if __name__ == "__main__":
    raise SystemExit(main())
