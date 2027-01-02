"""One SDK process per request. Parent bounds the full activity lifetime."""
import json
import logging
import sys
from pathlib import Path


def configure_launch(config, path=Path(__file__).resolve().parents[2] / "runs/dsh-launch.json"):
    """Optional local Node launcher for SDK 0.3.0rc2."""
    if not path.exists():
        return
    local = json.loads(path.read_text(encoding="utf-8-sig"))
    node, cli = Path(local["node"]), Path(local["cli"])
    if not all(p.is_absolute() and p.is_file() for p in (node, cli)):
        raise ValueError("Expected absolute Node and CLI file paths")
    # _launch_args bypasses the SDK's profile, patch and DSH_HOME setup.
    config["env"]["DSH_HOME"] = config["dsh_home"]
    patches = [arg for patch in config["patches"] for arg in ("--patch", patch)]
    config["_launch_args"] = (str(node), str(cli), "--profile", config["profile"], *patches)


def project_event(event: dict) -> dict | None:
    """Keep attempt accounting, without copying reasoning/message streams."""
    kind = event.get("type")
    data = event.get("data", {})
    if kind in ("assistant/message", "assistant/attempt"):
        usage = data.get("usage")
        if usage is None:
            for chunk in reversed(data.get("stream", [])):
                if isinstance(chunk, dict) and chunk.get("type") == "usage":
                    usage = chunk.get("usage")
                    break
        return {"type": kind, "usage": usage, "seq": event.get("seq")}
    if kind == "tool/call":
        return {"type": kind, "seq": event.get("seq"), "data": {
            k: data.get(k) for k in ("callId", "name", "arguments")}}
    if kind == "tool/result":
        message = data.get("message", {})
        return {"type": kind, "seq": event.get("seq"), "data": {"message": {
            k: message.get(k) for k in ("toolCallId", "content", "isError")}}}
    if kind in ("turn/start", "step/start", "step/end", "turn/end"):
        return {"type": kind, "seq": event.get("seq")}
    return None


def main():
    # SDK stderr can carry provider diagnostics; do not print arbitrary exceptions/secrets.
    logging.getLogger("deepseek_harness.runtime").disabled = True
    try:
        from deepseek_harness import DeepSeekHarness
        payload = json.load(sys.stdin)
        config = payload["config"]
        config["env"] = {"DSH_SYSTEM_PROMPT": payload["system"]}
        configure_launch(config)
        with DeepSeekHarness(**config) as harness:
            result = harness.run(payload["user"], session_id=payload["session_id"])
        events = [p for e in result.events if (p := project_event(e)) is not None]
        print(json.dumps({"final_response": result.final_response,
                          "finish_reason": result.finish_reason,
                          "session_id": result.session_id, "events": events}, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
