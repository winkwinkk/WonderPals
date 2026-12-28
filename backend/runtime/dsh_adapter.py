"""Real Python SDK adapter. No fallback to mock or direct model APIs."""
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


class DshError(RuntimeError):
    pass


@dataclass(frozen=True)
class DshSettings:
    model: str
    api_key: str = field(repr=False)
    base_url: str = "https://api.deepseek.com"
    timeout_seconds: float = 90
    max_tokens: int = 2048
    home: Path = ROOT / "runs" / "dsh-home"

    def __post_init__(self):
        if not self.model.strip() or not self.api_key.strip():
            raise DshError("需要配置 DSH_MODEL 和 DEEPSEEK_API_KEY")
        url = urlsplit(self.base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query:
            raise DshError("DEEPSEEK_BASE_URL 必须是不含凭证或查询参数的 HTTP(S) 地址")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0 or self.max_tokens <= 0:
            raise DshError("超时和 max_tokens 必须为正数")

    @classmethod
    def from_env(cls, env_file: Path | None = None):
        from dotenv import dotenv_values
        env = {**dotenv_values(env_file or ROOT / ".env"), **os.environ}
        missing = [k for k in ("DSH_MODEL", "DEEPSEEK_API_KEY") if not (env.get(k) or "").strip()]
        if missing:
            raise DshError("缺少本地配置：" + ", ".join(missing))
        return cls(model=env["DSH_MODEL"], api_key=env["DEEPSEEK_API_KEY"],
                   base_url=env.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com",
                   timeout_seconds=float(env.get("DSH_TIMEOUT_SECONDS") or 90),
                   max_tokens=int(env.get("DSH_MAX_TOKENS") or 2048))


class DshAdapter:
    def __init__(self, settings: DshSettings):
        self.settings = settings

    def run(self, system: str, user: str, *, agent_id: str) -> dict:
        settings = self.settings
        # Independent request/role history. Shared context is explicitly supplied by caller.
        session_id = f"wonderpals-{agent_id}-{uuid4().hex}"
        workspace = settings.home.resolve() / "workspaces" / session_id
        workspace.mkdir(parents=True, exist_ok=True)
        payload = {
            "system": system, "user": user, "session_id": session_id,
            "config": {"provider": "deepseek-official", "model": settings.model,
                       "profile": "sdk-minimal", "dsh_home": str(settings.home.resolve()),
                       "cwd": str(workspace), "runtime_cwd": str(workspace),
                       "base_url": settings.base_url, "max_tokens": settings.max_tokens,
                       "patches": [str(Path(__file__).with_name("clever-text.patch.yml"))],
                       "initialize_timeout_seconds": min(30, settings.timeout_seconds),
                       "request_timeout_seconds": settings.timeout_seconds},
        }
        env = {**os.environ, "PYTHONUTF8": "1", "DEEPSEEK_API_KEY": settings.api_key}
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        process = subprocess.Popen(
            [sys.executable, "-m", "backend.runtime.dsh_worker"], cwd=ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", **options)
        try:
            stdout, _ = process.communicate(json.dumps(payload, ensure_ascii=False), timeout=settings.timeout_seconds)
        except BaseException:
            # Only terminate this request's owned worker tree, never global DSH processes.
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.kill()
            process.communicate()
            raise
        try:
            response = json.loads(stdout)
        except (ValueError, TypeError):
            raise DshError("DSH worker 返回了无效协议数据") from None
        if process.returncode or response.get("error"):
            # Never expose arbitrary provider exception strings (they may contain secrets).
            raise DshError("DSH SDK 调用失败：" + str(response.get("error", "WorkerError")))
        if response.get("session_id") != session_id or response.get("finish_reason") != "completed":
            raise DshError("DSH 未正常完成当前会话")
        return response
