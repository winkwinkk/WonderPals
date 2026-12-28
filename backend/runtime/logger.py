"""Thread-safe UTF-8 JSONL logging. One process per output file."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from backend.shared.runtime import DialogueEvent


def _redact(value):
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if any(word in re.sub(r"[^a-z0-9]", "", key.lower())
                                         for word in ("apikey", "authorization", "password", "secret", "accesstoken", "refreshtoken"))
            else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        value = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [REDACTED]", value)
        return re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", value)
    return value


class JsonlLogger:
    """Reuse this instance for all writers to a file; failures propagate to caller.

    Redaction is best effort: callers must never put credentials in free text.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = Lock()

    def log_event(self, event: DialogueEvent) -> None:
        record = _redact(event.model_dump(mode="json"))
        record["logged_at"] = datetime.now(timezone.utc).isoformat()
        line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line)
