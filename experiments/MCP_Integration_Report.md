# 真实 MCP stdio 与 B 接入报告

本轮真实启动本地 backend.math_mcp.server 子进程，使用官方 mcp==1.30.0 SDK 完成初始化、五工具发现与调用，再将原始响应转换为 B 的 TOOL_RESULT。角色仍为确定性脚本、会话为测试内存事务、交付为 plan_fixture_delivery，所以报告保持 simulated=true；不代表真实模型或 C 的完整生产实现。

## 实验结果

S1/S0、S2/S0 各六次，共十二次全部 COMPLETED / PASS，共 36 次真实 MCP 工具调用。每批原始响应保存在 mcp-audit.json，包含客户端调用 UUID、事件、原始 structuredContent / content / isError。调用 UUID 是适配器对真实调用分配的身份，不是 JSON-RPC wire request id。

| 动态策略批次 | 案例 | 实际策略 | 步数 | 角色调用 | 空步 | 工具调用 | 结果 |
|---|---|---|---:|---:|---:|---:|---|
| S1 | T2 | S1 | 2 | 2 | 0 | 4 | PASS |
| S1 | T2 | S0 | 3 | 2 | 1 | 4 | PASS |
| S1 | T3 | S1 | 3 | 3 | 0 | 3 | PASS |
| S1 | T3 | S0 | 6 | 3 | 3 | 3 | PASS |
| S1 | T4 | S1 | 2 | 2 | 0 | 2 | PASS |
| S1 | T4 | S0 | 3 | 2 | 1 | 2 | PASS |
| S2 | T2 | S2 | 2 | 2 | 0 | 4 | PASS |
| S2 | T2 | S0 | 3 | 2 | 1 | 4 | PASS |
| S2 | T3 | S2 | 3 | 3 | 0 | 3 | PASS |
| S2 | T3 | S0 | 6 | 3 | 3 | 3 | PASS |
| S2 | T4 | S2 | 2 | 2 | 0 | 2 | PASS |
| S2 | T4 | S0 | 3 | 2 | 1 | 2 | PASS |

结果与上轮模拟工具实验一致：S1/S2 均为 T2 两步、T3 三步、T4 两步；固定轮询分别三步、六步、三步。差异仍是空步，实际角色调用不变。本轮没有发现 S2 优于 S1 的证据。未调用模型，用量保持 null，不报告模型成本收益。

## 错误与可信来源验证

- 奇数周长、零宽和负宽真实返回 isError=true；B 不建立工具数学证据，不填入完成子目标。
- 同一连接在错误后可再次成功调用，成功回执可被 B 接收。
- 当执行层把真实工具错误上报为 AGENT_ERROR 时，连续三次失败后引擎暂停，之后不追加工具或角色调用。
- Capture 从适配器私有登记表读取，只有实际捕获且内容相同的事件才返回可信信息；未知事件 ID、被修改的响应及仅伪造标签的事件不能建立证据。
- 重复事件不推进账本 revision；上下文退出后客户端拒绝新调用。
- 现有服务测试验证五工具 Schema、正常及错误响应、错误恢复，以及 stdio 关闭后服务入口正常返回。

## 验证和复现

全量 unittest：128 项通过。pip check：No broken requirements found。依赖已安装在项目 .venv，公共 requirements.txt 保持原状，新增可选 requirements-mcp.txt。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
.\.venv\Scripts\python.exe -m experiments.eiem_mcp_batch
.\.venv\Scripts\python.exe -m unittest discover
.\.venv\Scripts\python.exe -m pip check
```

## 本机原始报告

runs/ 由 git 忽略，其他环境需重新运行。

- S1/S0：[汇总](../runs/eiem_mcp/mock/7f8cdc42263b4a5c8bffb4a4faae1f91/summary.csv)、[真实 MCP 原始响应](../runs/eiem_mcp/mock/7f8cdc42263b4a5c8bffb4a4faae1f91/mcp-audit.json)
- S2/S0：[汇总](../runs/eiem_mcp/mock/6d72eb72d06f4201848a95e76bbfe296/summary.csv)、[真实 MCP 原始响应](../runs/eiem_mcp/mock/6d72eb72d06f4201848a95e76bbfe296/mcp-audit.json)

后续仍需 C 接入真实 Agent、生产事务存储、业务鉴权和生产交付信号。MathMcpClient 当前面向本地同步 Engine，使用独立线程承载异步 SDK，会话生命周期由 with 显式管理。
