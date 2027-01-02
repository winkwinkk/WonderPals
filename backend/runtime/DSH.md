# 机灵鬼 DSH 实际调用

## 当前验证结果

- 本机全局 npm DSH CLI：0.2.2-rc.5，保留原配置，不用于本批 Python 调用。
- 项目 .venv：deepseek-harness-sdk 和配套 runtime-bin 均为 0.3.0rc2。
- 已实际启动 bundled sdk-minimal，完成 Python SDK 初始化握手和正常关闭。
- 已验证 clever-text.patch.yml 能解析并合并。
- 本批新增的离线测试使用明确的测试替身，不计作真实模型实测。
- 支持 ecnu-chat（ChatECNU）与 deepseek-official 两条明确路由。
- ChatECNU 的 sdk-minimal + llm-pi-ai 路由已完成真实 EXPLAIN 回归；三组修复后样本的 JSON 和数学讲解经逐项核对通过。
- 本次真实模型为 ecnu-plus；密钥从本地配置读取，不写入报告。详见 docs/C_ChatECNU_EXPLAIN_Regression.md。
- 默认真实应用已接入 DSH→Math MCP；配置、事件与实际验证见 [C_DSH_MCP.md](../../docs/C_DSH_MCP.md)。文本 CLI 仍是无工具解释入口。

## 安装和配置

在仓库根目录使用 PowerShell：

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/runtime/requirements-dsh.txt
# 仅在 .env 尚不存在时执行，已有配置不要覆盖：
Copy-Item .env.example .env
```

当前 .env.example 优先使用本机原 DSH Web 已配置的 ChatECNU 服务：

```dotenv
DSH_PROVIDER=ecnu-chat
DSH_MODEL=ecnu-plus
ECNU_CHAT_BASE_URL=https://chat.ecnu.edu.cn/open/api/v1
ECNU_CHAT_API_KEY=在本地填写你的学校服务密钥
```

该路由通过 DSH 内置的 llm-pi-ai、openai-completions 协议访问 ChatECNU，
不需要 DEEPSEEK_API_KEY。运行时仅生成不含密钥的 Provider 补丁，并关闭直接 DeepSeek 路由。
仍由官方 DSH Python SDK 发起模型调用，不直接请求模型 HTTP API。

只有主动选择官方服务时才填写：

```dotenv
DSH_PROVIDER=deepseek-official
DSH_MODEL=实际官方模型ID
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=在本地填写官方密钥
```

环境变量优先于 .env。未指定 Provider 时默认 ecnu-chat（模型默认 ecnu-plus）；
兼容旧配置：只有 DEEPSEEK_API_KEY 而没有 ECNU_CHAT_API_KEY 时，自动选择官方路由。
指定 Provider 后不会跨服务借用密钥。当前未实现百炼路由。
此配置不会自动解密或导入全局 ~/.dsh 的保存密钥，也不改用户已有登录信息。
如果原来的 ECNU_CHAT_API_KEY 已在当前进程的环境变量中，无需再次填写；
如果原来仅保存在 DSH 的凭证存储中，还需另做明确的凭证存储适配。
不要在聊天、截图、命令行参数或仓库中暴露密钥。

## 两个真实任务

```powershell
.\.venv\Scripts\python.exe -X utf8 -m backend.runtime.run_clever "为什么 0.4 等于 0.40？"
.\.venv\Scripts\python.exe -X utf8 -m backend.runtime.run_clever --action HINT "提示我怎样比较 0.35 和 0.4，先不要告诉我答案。"
```

成功退出码为 0；调用/产物失败为 1；本地配置缺失为 2。
日志位于 runs/<run_id>/events.jsonl，保持 Git 忽略。
验收时检查解释是否适龄、数学是否正确、提示是否未泄题；再换一组数字实测。
若失败，保留失败日志；不会退回 mock 或改成直接请求模型 API。

## 运行边界

链路：AgentRequest → clever Prompt → DshAdapter → Python worker → 官方 SDK
→ bundled DSH runtime → 模型 → 讲解卡严格校验 → AgentResult + JSONL。

SDK 采用 sdk-minimal；DSH_PROVIDER 决定模型路由，DSH_SYSTEM_PROMPT 设置系统指令。补丁关闭 shell、
图片读取、日志上传、包清单上传、自动压缩和 SDK 模型重试。run_clever 仍是文本模式；
FastAPI 的真实默认路径增加 MCP 插件补丁并采集真实 SDK 工具事件，详见 docs/C_DSH_MCP.md。

每次调用使用独立 dsh session ID 和工作目录，仅传入明确的共享 context；
不会恢复其他角色或旧请求历史。共享 DSH home 为 runs/dsh-home。
同步契约不变；worker 子进程隔离完整活动的超时，超时终止本次 worker 树，
不自动重试，避免多次收费或重复产物。服务接入时仍需使用会话锁和版本检查。

上面的“不自动重试”指模型执行异常和超时。C 讲解输出格式不合法时允许额外请求
一次模型，最多两次；严格 JSON 解析不猜补未转义引号。后端数学工具只运行一次。
两次格式尝试的模型事件和 Token 均计入日志。

模型次数从 assistant/message 和失败的 assistant/attempt 事件统计；
缺事件或缺 Token 样本时为 null。成功运行后原始回答及经过裁剪的事件可追溯，
不复制 reasoning 内容。中途崩溃/超时可能缺用量，不能把缺失记为零。

来源：
- https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/guide/python-sdk.md
- https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md

文档主分支可能更新；具体调用参数以已安装 0.3.0rc2 的公开 API 为准。
