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
    provider: str = "deepseek-official"

    @property
    def key_env(self):
        return {"deepseek-official": "DEEPSEEK_API_KEY", "ecnu-chat": "ECNU_CHAT_API_KEY"}[self.provider]

    def __post_init__(self):
        if self.provider not in {"deepseek-official", "ecnu-chat"}:
            raise DshError("DSH_PROVIDER 当前支持 ecnu-chat 或 deepseek-official")
        if not self.model.strip() or not self.api_key.strip():
            raise DshError("需要配置 DSH_MODEL 和 " + self.key_env)
        url = urlsplit(self.base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query:
            raise DshError("模型接口地址必须是不含凭证或查询参数的 HTTP(S) 地址")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0 or self.max_tokens <= 0:
            raise DshError("超时和 max_tokens 必须为正数")

    @classmethod
    def from_env(cls, env_file: Path | None = None):
        from dotenv import dotenv_values
        env = {**dotenv_values(env_file or ROOT / ".env"), **os.environ}
        provider = (env.get("DSH_PROVIDER") or (
            "deepseek-official" if env.get("DEEPSEEK_API_KEY") and not env.get("ECNU_CHAT_API_KEY") else "ecnu-chat")).strip()
        routes = {"ecnu-chat": ("ECNU_CHAT_API_KEY", "ECNU_CHAT_BASE_URL", "https://chat.ecnu.edu.cn/open/api/v1", "ecnu-plus"),
                  "deepseek-official": ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "https://api.deepseek.com", "")}
        if provider not in routes:
            raise DshError("DSH_PROVIDER 当前支持 ecnu-chat 或 deepseek-official")
        key, url_key, default_url, default_model = routes[provider]
        model = env.get("DSH_MODEL") or default_model
        missing = (["DSH_MODEL"] if not model.strip() else []) + ([key] if not (env.get(key) or "").strip() else [])
        if missing:
            raise DshError("缺少本地配置：" + ", ".join(missing))
        return cls(model=model, api_key=env[key], provider=provider,
                   base_url=env.get(url_key) or default_url,
                   timeout_seconds=float(env.get("DSH_TIMEOUT_SECONDS") or 90),
                   max_tokens=int(env.get("DSH_MAX_TOKENS") or 2048))


class DshAdapter:
    def __init__(self, settings: DshSettings):
        self.settings = settings

    def run(self, system: str, user: str, *, agent_id: str) -> dict:
        return self._run(system, user, agent_id=agent_id)

    def run_math(self, request, name, arguments):
        system = '必须调用指定的 MCP 数学工具一次，不要自行计算替代，不调用其他工具。工具返回后只回复完成。'
        user = json.dumps({'tool': 'mcp__math__' + name, 'arguments': arguments}, ensure_ascii=False)
        return self._run(system, user, agent_id=request.agent_id, native_math=True)

    def _run(self, system, user, *, agent_id, native_math=False):
        settings = self.settings
        # Independent request/role history. Shared context is explicitly supplied by caller.
        session_id = f"wonderpals-{agent_id}-{uuid4().hex}"
        workspace = settings.home.resolve() / "workspaces" / session_id
        workspace.mkdir(parents=True, exist_ok=True)
        patches = [str(Path(__file__).with_name("clever-text.patch.yml"))]
        if settings.provider == "ecnu-chat":
            route_patch = workspace / "provider.patch.json"
            # YAML accepts JSON. Only public routing configuration is written here.
            route_patch.write_text(json.dumps([
                {"id": "llm-deepseek", "disabled": True},
                {"insert": [{"id": "wonderpals-llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai",
                             "config": {"providers": {"ecnu-chat": {
                                 "apiKeyEnv": "ECNU_CHAT_API_KEY", "api": "openai-completions",
                                 "baseURL": settings.base_url, "models": [{"id": settings.model}]}}}}]},
            ]), encoding="utf-8")
            patches.append(str(route_patch))
        if native_math:
            native_patch = workspace / 'math.patch.json'
            native_patch.write_text(json.dumps([{'insert': [{'id': 'wonderpals-math',
                'name': '@deepseek-ai/dsh-mcp-client', 'config': {'serverName': 'math',
                'transport': 'stdio', 'command': sys.executable,
                'args': ['-B', '-m', 'backend.math_mcp.server'], 'cwd': str(ROOT),
                'startupTimeoutMs': 15000, 'toolCallTimeoutMs': 10000,
                'failOnStartupError': True, 'reconnect': {'enabled': False}}}]}]), encoding='utf-8')
            patches.append(str(native_patch))
        payload = {
            "system": system, "user": user, "session_id": session_id,
            "config": {"provider": settings.provider, "model": settings.model,
                       "profile": "sdk-minimal", "dsh_home": str(settings.home.resolve()),
                       "cwd": str(workspace), "runtime_cwd": str(workspace),
                       "max_tokens": settings.max_tokens,
                       "patches": patches,
                       "initialize_timeout_seconds": min(30, settings.timeout_seconds),
                       "request_timeout_seconds": settings.timeout_seconds},
        }
        if settings.provider == "deepseek-official":
            payload["config"]["base_url"] = settings.base_url
        env = {**os.environ, "PYTHONUTF8": "1", settings.key_env: settings.api_key}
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
