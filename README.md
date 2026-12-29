# WonderPals · 奇趣学伴

面向小学数学的多智能体学习系统。已完成调度编排、B 的证据维护与数学工具，以及 T2/T3/T4 的真实 B + 本地 MCP 集成验证。已接入 C 的 DSH 执行接口和内存会话，真实模型回答验收、数据库持久化及 Web 页面仍待后续联调。

## 分工

- A（a）：捣蛋鬼、调度、终止、编排与实验框架。
- B（b）：好榜样、状态、证据、纠偏与数学工具。
- C（c）：机灵鬼、模型执行、会话与 Web 页面。

## 本地 API 应用

安装 requirements.txt 中的项目依赖后，运行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8000
```

打开 http://127.0.0.1:8000/docs。应用提供创建/查询会话、独立执行三个角色，
并挂载群聊控制、证据查询及学生反馈路由。真实模型调用需另安装
`backend/runtime/requirements-dsh.txt` 并配置本地 `.env`；未配置时仍可创建和读取会话。
请求格式、受控题面与当前验收边界见 [C 的 FastAPI 应用说明](docs/C_FastAPI_Application.md)。

## 本地验证

在仓库根目录使用 PowerShell 和 Python 3.12，无需模型密钥：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
.\.venv\Scripts\python.exe -m unittest discover
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m experiments.eiem_mcp_batch
```

requirements-mcp.txt 包含公共依赖和固定版本 MCP SDK。实验使用脚本角色与测试交付，工具通过真实本地 MCP 调用，仍标记 simulated=true；结果保存在被忽略的 runs/。

- [A 交接与当前停止节点](A_HANDOFF.md)
- [B 证据维护开发手册](docs/B_EIEM_Developer_Handbook.md)
- [批跑配置、接口与使用说明](experiments/README.md)
- [真实 MCP 接入结果](experiments/MCP_Integration_Report.md)
- [面向学生的状态提示](docs/Student_Feedback.md)

- [A/B/C 运行接口接线与正常报告语义](docs/ABC_Runtime_Integration.md)
