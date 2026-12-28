# 机灵鬼 DSH 实际调用

## 当前验证结果

- 本机全局 npm DSH CLI：0.2.2-rc.5，保留原配置，不用于本批 Python 调用。
- 项目 .venv：deepseek-harness-sdk 和配套 runtime-bin 均为 0.3.0rc2。
- 已实际启动 bundled sdk-minimal，完成 Python SDK 初始化握手和正常关闭。
- 已验证 clever-text.patch.yml 能解析并合并。
- 本批新增的离线测试使用明确的测试替身，不计作真实模型实测。
- 项目尚缺 DSH_MODEL、DEEPSEEK_API_KEY；真实模型回答未验证。
- 当前没有 DSH→Math MCP 连接，不把 Python 的 MCP Server 测试当作这条链路。

## 安装和配置

在仓库根目录使用 PowerShell：

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/runtime/requirements-dsh.txt
# 仅在 .env 尚不存在时执行，已有配置不要覆盖：
Copy-Item .env.example .env
```

在本地 .env 填写 DEEPSEEK_API_KEY、DSH_MODEL 和实际 DEEPSEEK_BASE_URL。
环境变量优先于 .env。默认地址为 DeepSeek 官方端点，不默认指定模型。
兼容服务（例如 ChatECNU）必须确认真实地址、模型 ID 以及 DeepSeek 协议兼容性；
此配置不会自动读取全局 ~/.dsh 的密钥或更改用户已有登录信息。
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

SDK 采用 sdk-minimal；DSH_SYSTEM_PROMPT 设置真实系统指令。补丁关闭 shell、
图片读取、日志上传、包清单上传、自动压缩和模型重试。本批仅文本模式，数学
解释仍待 B 核验。后续接 MCP 时需显式修改 C 的 profile，并采集真实工具事件。

每次调用使用独立 dsh session ID 和工作目录，仅传入明确的共享 context；
不会恢复其他角色或旧请求历史。共享 DSH home 为 runs/dsh-home。
同步契约不变；worker 子进程隔离完整活动的超时，超时终止本次 worker 树，
不自动重试，避免多次收费或重复产物。服务接入时仍需使用会话锁和版本检查。

模型次数从 assistant/message 和失败的 assistant/attempt 事件统计；
缺事件或缺 Token 样本时为 null。成功运行后原始回答及经过裁剪的事件可追溯，
不复制 reasoning 内容。中途崩溃/超时可能缺用量，不能把缺失记为零。

来源：
- https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/guide/python-sdk.md
- https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md

文档主分支可能更新；具体调用参数以已安装 0.3.0rc2 的公开 API 为准。
