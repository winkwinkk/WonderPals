# A 分支交接：A/B/C 运行接口已接线

## 当前停止节点

A 的调度、编排、实验框架已与真实 B、本地真实 MCP 和 C 的会话基础设施接线。IntegratedRuntime 提供 DSH 模型入口；自动化验证使用明确的模型替身，会话为单进程内存事务，交付仍使用测试信号。当前全量 226 项测试通过，下一阶段是确认真实模型回答和正式交付流程。

目前提供：

- Engine 支持 S1/S2，默认 S1；固定轮询 S0 不启用覆盖排序。
- T2/T3/T4 已覆盖真实 B 的挑战、独立复核、改题重算、错误纠正和完成证据。
- MathMcpClient 通过本地 stdio 实际调用五个数学工具，捕获原始响应，独立登记可信 Capture。
- 两种批跑入口分别使用模拟工具或真实 MCP。真实 MCP 两批十二次均通过，原始调用共 36 次；角色和交付仍为测试实现。
- GET /sessions/{id}/feedback 提供可读提示和 can_step 建议，独立于公共 SessionSnapshot，不修改 B 状态。

## 安装与检查

在仓库根目录使用 Python 3.12、PowerShell：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
.\.venv\Scripts\python.exe -m unittest discover
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m experiments.eiem_mcp_batch
```

当前检查：226 项全量测试通过，pip check 无冲突；历史批跑报告保留各自运行时的测试数量。模拟工具结果见 experiments/EIEM_Batch_Report.md，真实 MCP 结果见 experiments/MCP_Integration_Report.md。费用不估算，模型用量为 null。runs/、.env、.venv 和原始日志均不提交。

## C 接入顺序

1. 创建独立 session_id/run_id 和初始 SessionSnapshot，设置 max_steps。为 Web 使用每进程共享的 Engine，挂载 build_router；鉴权和会话访问控制由应用提供。
2. 将 execute_agent 接到真实模型。捣蛋鬼调用 build_prompts/parse_card，再映射 AgentResult；机灵鬼输出 calculation/comparison，好榜样输出 review/correction。字段以 backend/shared/runtime.py 和 B 开发手册为准。
3. 已由 Engine + EvidenceSessionAdapter 在执行前登记 AgentRequest，确保 B 能把产物和工具回执与本次请求关联。只信任真实调用适配器提供的 Capture，不从事件 payload 的来源标签生成 Capture。
4. 使用 EvidenceSessionStore/EvidenceSessionAdapter 将公开快照和 EvidenceContext 作为同一内存事务保存，检查会话 revision 与证据 revision；同事务后续事件可读取暂存账本。数据库持久化仍需另接，FixtureSessions 仅保留为旧测试范例。
5. 约定实际答案交付信号，并替换 plan_fixture_delivery。现有公共事件尚无正式交付事件，不把 AGENT_RESULT 自动等同于已交付。
6. 页面读取 control_decision 和 feedback；仅在 CONTINUE 且 can_step=true 时自动请求下一步。can_step 是展示建议，不是执行接口的强制拦截。无效长方形应提示编辑条件；后台沿用三次连续失败暂停。
7. 先实测 T2，再接 T3/T4。最后才开展真实模型的 S1/S2 对照实验，独立核对数学结果、工具日志和真实用量。

## 需要保持的约定

- counterexample 需要 valid_pair、delivered，要求复核时还需要 peer_review；solve 需要 calculation、checked、delivered；qa 需要 answer、delivered。
- T2 的复核与交付直接关联同一挑战卡，独立复核使用原卡未用过的实际工具调用，不能混用两张卡的证据。
- T3/T4 首轮使用 EXPLAIN；人工干预在初次产物归约之后、完成判断之前执行。改题由 B 升版，保留适用条件，旧结果仅记日志。
- A 维护执行步数、空步与错误计数，B 维护语义进展。无合法候选时暂停；回执到齐后重新评估并恢复。停止或完成后不追加角色调用。
- 本地 MathMcpClient 使用 with 管理生命周期；调用 UUID 是实际适配器调用身份，不是 JSON-RPC wire ID。正常退出会关闭服务子进程。

## 待 C 到位后的工作

- 真实角色、DSH 和页面端到端联调，模型错误及工具超时处理。
- 生产存储的并发冲突、回滚和进程恢复验证。
- 正式交付信号、用量汇总、费用预算和无新依据时的重复调度过滤。
- 超出受控 T2/T3/T4 的题面处理，以及正式教学效果评价。

现有结果证明受控流程能正确配合，不证明真实模型教学效果，也不足以说明 S2 优于 S1。

## A/B/C 运行接口已接线

最新入口为 IntegratedRuntime + EvidenceSessionStore/EvidenceSessionAdapter，详细组装、报告语义和边界见 [三方接线说明](docs/ABC_Runtime_Integration.md)。已接通机灵鬼的 calculation/comparison、快照与证据账本原子保存，以及 needs_evidence/refuted/report_only 的正常报告投递。原 DshExecutor 文本入口保留。正式模型验收、生产交付和持久化仍待后续联调。

捣蛋鬼执行器已接入 IntegratedRuntime，T2 可从题面直接启动挑战，再转好榜样独立复核。委托执行器的工具事件会统一收取、隔离并转交，部分失败时保留实际回执。详见 docs/ABC_Runtime_Integration.md；模型回答仍待真实配置验收。

上传前已同步 main 的 7b0f496（B 的证据查询、指标与三方离线 T2 更新），合并后全量 226 项通过，pip check 无冲突。无候选事件采用 B 的专用审计路径，同时保留 A 的 AGENT_REPORT 与 USER_STOP 支持；请求统一由 Engine 登记，离线运行层不再重复登记。最新测试日志为 runs/upload-integration-tests.txt（不提交）。
