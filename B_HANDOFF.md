# B 分支联调交接 · 知识、证据与好榜样

给成员 A、C。先联通 T2 的同卡独立复核，再验证 T3 改题和 T4 纠偏。五个 Math MCP 工具已通过官方 Python MCP SDK 的 stdio 往返。好榜样换题验证使用人工参考报告，实际模型请求为 0。真实模型报告、DSH→Math MCP→可信证据闭环及三案两策略正式实验均待验证。

详细资料见 [EIEM 开发手册](docs/B_EIEM_Developer_Handbook.md)、[好榜样角色接入](B_ROLE_MODEL_HANDOFF.md)、[证据查询 API](docs/B_Evidence_Query_API.md)、[B-10 联调准备](docs/B_Final_Integration_Readiness.md)和 [A 分支交接](A_HANDOFF.md)。

## V3.0 的 B1–B7

| 分工 | 已交付 | 待联调 |
| --- | --- | --- |
| B1 好榜样 | `VERIFY`、`CORRECT`、有限 `REVISE`，报告校验及兼容产物投影，已通过离线换题。 | C 路由真实执行器，验证真实报告和现场换题。 |
| B2 状态与证据 | 事件归约、公开状态和内部账本、图及版本追溯、无候选登记、离线状态夹具。 | 部署端请求登记及账本与会话快照原子保存。 |
| B3 纠偏与改题 | 同版证据、失效传播、备用论证、冲突、T3/T4 回放。 | 真实工具回执、迟到事件、实际纠偏交付及等待恢复。 |
| B4 数学工具 | 五个纯函数与完整参数、边界、数学测试。 | 在真实角色调用中确认工具权限、精确入参与适用单位。 |
| B5 Math MCP | 一个 FastMCP stdio Server，含结构化结果与真实 SDK 直连测试。 | 配置 C 的 DSH 工具链并采集真实调用身份。 |
| B6 证据查询 | 只读服务和路由，支持历史、依赖、支持和反证。 | C 挂载路由并接入授权会话读取，Web 显示证据。 |
| B7 验收与实验 | 证据完整率、T3 修订、T4 纠偏评价和可复现离线回放。 | T3 两种策略正式轨迹、三案指标互评、真实交付与最终报告。 |

## Math MCP 和角色调用

从仓库根目录启动 Server。依赖和 SDK 的实测版本见 [Math MCP README](backend/math_mcp/README.md)。运行层使用专用 stdio 子进程；stdout 用于协议通信。

```powershell
.\.venv\Scripts\python.exe -m backend.math_mcp.server
```

| 工具 | 入参 | 结果 |
| --- | --- | --- |
| `compare_decimal` | `left`、`right`，非负 ASCII 定点小数字符串。 | `comparison=-1/0/1`。 |
| `equivalent_decimal` | 同样的字符串，保留数位和零。 | `equivalent`、`rule`，区分末尾零与普通等值。 |
| `rectangle_metrics` | 正整数 `length`、`width`。 | `length`、`width`、`perimeter`、`area`。 |
| `rectangle_from_perimeter` | 正整数 `length`、`perimeter`，周长为偶数且大于两倍长。 | 同上，整数反算宽度。 |
| `verify_same_perimeter_counterexample` | 两组正整数边长及 `target_perimeter`。字段为 `first_length`、`first_width`、`second_length`、`second_width`、`target_perimeter`。 | 两组度量、周长约束、面积差异、反例判断及 `reason`。 |

C 在统一执行器用 `AgentRequest.agent_id="role_model"` 路由到 [好榜样适配器](backend/agents/role_model/agent.py)。按 `build_prompts(request)`、`plan_tool_call(request)`、实际工具执行与可信回执登记、`parse_report(raw, request, receipts)` 的顺序工作。`ready` 才转换为带 `review`、`calculation` 或 `correction` 的 `AgentResult`。教学报告需有单独的投递路径。主版本 `15e6332` 的 `DshExecutor` 只接机灵鬼，其 `explanation_card` 不满足 T3/T4 所需的 `calculation` 或 `comparison` 产物契约。业务产物的适配由 C 与 B 确认后接入。

## EIEM 接入与事务边界

1. 调度生成的 `AgentRequest` 含 `request_id`、`run_id`、`task_id`、`session_id`、`version`、角色、动作、目标及 `context.state`、`context.decision`。在登记工具或产物前，将完整请求登记到同一 `(run_id, task_id)` 的 `EvidenceContext.requests`。
2. 工具事件为 `DialogueEvent(type="TOOL_RESULT", source="runtime")`，payload 含 `capture`、`is_error`、`receipt`。`ToolResult` 含 `tool_result_id`、`request_id`、`tool_name`、`arguments`、结构化 `result`、`error`、`source_event_id`。`Capture(scope, version, event_id, request_id, call_id, mode, unit)` 由可信执行端在事件 payload 之外传入。`scope=(run_id, task_id)`，`event_id` 对应 `source_event_id`，`call_id` 绑定一次实际调用，独立于回执和事件 ID。`mcp_stdio`、`direct_python`、`mock` 含义各自独立，只有成功且适用的可信 MCP 回执用于正式核验。
3. `plan_update(state, event, context, capture=...)` 返回 `UpdatePlan`，包含 `next_state`、新 `context`、`base_revision`、处理结论及诊断。A 可通过 `EvidenceStateUpdater(load, stage, capture)` 使用 `update_state(state, event)`。工具先到可先登记；产物先到会等待对应回执。真实运行仍需确定工具事件由谁送进 Engine，以及在什么时候向 `execute_agent` 的调用方返回。
4. `stage` 暂存请求与更新。将 `SessionSnapshot`、`EvidenceContext`、和快照关联的 EIEM `context.revision` 一起提交，同时核对会话存储的 CAS revision 与任务版本。C 的 `SessionStore.read` 目前返回快照和会话 revision；这两个 revision 各有用途。生产环境需要原子保存和读取该配对视图。若只有快照或账本一侧可用，暂拒证据读取，避免拼接不同提交的数据。

## API、状态与交付

C 在现有 FastAPI app 中执行 `app.include_router(build_router(read_evidence))`，`build_router` 来自 [证据路由](backend/api/evidence_routes.py)。`read_evidence(session_id)` 做授权并返回 `EvidenceReadView(session_id, snapshot, context, ledger_revision)`，查不到抛 `KeyError`，证据视图不一致抛 `EvidenceUnavailable`。以下响应仅展示主要字段，完整 T4 JSON 见 [实测响应样例](docs/B_Evidence_Query_API.md#复现)。示例路径使用实际 `session_id` 和 `claim_id` 替换占位符。

```http
GET /sessions/{session_id}/evidence?version=1&claim_id={claim_id}
```

```json
{
  "current_version": 2,
  "available_versions": [1, 2],
  "versions": [{"version": 1, "records": [{"status": "VERIFIED", "current_status": "INVALIDATED", "affected_by_revision": true}]}]
}
```

| 状态 | 边界 |
| --- | --- |
| `NO_CANDIDATE` | B 登记当时的来源、轮询空位与待回执。暂停、恢复、步数和停滞由 A 管理。现有 Engine 在确无候选且 `evaluate` 为 `CONTINUE` 时可能置 `PAUSED`；外部合法事件可以触发重新评估。 |
| `needs_evidence` | 好榜样返回缺依据的报告，等待可信回执。 |
| `refuted` | 有依据驳回观点，某些题型由 EIEM 从工具事件更新状态，再由 A 触发纠偏。 |
| `report_only` | 有教学报告，现有契约中没有相应业务产物。 |

后面三种可返回空产物，当前 `Engine._execute` 会把空产物报成 `AGENT_ERROR`。A、C 需约定非肯定结果的投递及计数，才可接入生产链路。`plan_fixture_delivery` 只用于离线测试。正式交付应由可信的消息交付端确认目标、版本及证据关联，再由 A 判断完成。

## 首次联调与验收

1. T2 用同一会话与同一张卡验证。学生询问周长 16 的长方形面积是否相同，捣蛋鬼产出两组边长，C 登记两条度量和一条反例核验，好榜样独立取得第四条回执。A 检查 `CHALLENGE`、`VERIFY`、同卡交付前 `CONTINUE`、交付后 `COMPLETED`，以及完成后不追加角色调用。B 检查每次保存后可查询同版证据和来源。
2. A 确认工具事件回传、等待恢复、非肯定结果及终止；C 接单次工具调用身份、会话事务、角色投递、可信交付及 Web 路由；B 复核工具与数学命题匹配、旧版隔离和可追溯证据链。
3. 真实运行前锁定同一获授权模型、SDK、工具权限、配置、预算与注入时机。三角色各完成独立实测，T2 同卡复核、T3 周长 `20→24`、T4 注入错误观点各跑动态和固定轮询。保留失败、干预、调度、工具调用、用量与最终证据，避免把测试回放当正式结果。

```powershell
.\.venv\Scripts\python.exe -m experiments.state_fixtures
.\.venv\Scripts\python.exe -m experiments.state_fixtures --check
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -m pip check
```

`experiments.metrics.evidence` 提供 `evidence_completeness(case, view)`、`evaluate_revision(view)`、`evaluate_correction(view, trace, trace_complete=True)`。`view` 使用配对读取的快照与账本，`trace` 按时间传入实际控制快照，只有轨迹确实完整时才传 `trace_complete=True`。正式模式拒绝 `mock` 工具作为证明和测试交付计分。离线回放显式传 `mode="fixture"`。夹具使用测试回执；合成冲突用例的假设有明确标记。更多验收口径见 [B-10 联调准备](docs/B_Final_Integration_Readiness.md)。

## B-11.1 离线联调结果

[T2 联调测试](tests/integration/test_abc_offline_t2.py)使用实际控制路由、A Engine、C `SessionStore` 与 `EngineSessionAdapter`、B reducer、好榜样解析器以及证据查询路由。测试执行器提供角色报告和四条模拟回执。测试适配器暂存请求和 EIEM 更新，C 的快照 CAS 保存成功后才发布配对账本。测试交付也通过 Engine 提交，明确转给 `plan_fixture_delivery`。实际模型请求为 0，未调用 DSH 和 MCP。

| 事件 | 实测结果 |
| --- | --- |
| 学生输入 `USER_INPUT` | 版次 1，猜想待核验，产生 `CHALLENGE`，A 返回 `CONTINUE`。 |
| 捣蛋鬼返回挑战卡 | `AGENT_RESULT` 先到。卡片 `PENDING`，等待 `m1/m2/ct`。 |
| `NO_CANDIDATE` | B 登记待回执，A 返回 `PAUSED`，没有新增角色调用。 |
| 两条度量回执 `m1/m2` | 周长均为 16，面积为 15、12；A 收到外部事件后重新评估为 `CONTINUE`，卡片仍待反例核验。 |
| 反例核验回执 `ct` | 卡片 `VERIFIED`、原猜想被驳回，完成 `valid_pair`，产生同卡 `PEER_REVIEW`。 |
| 好榜样回执 `rv` 和复核产物 | 新工具调用先登记，再通过实际 `parse_report` 注册 `review`。完成 `peer_review`，A 仍为 `CONTINUE`。通过查询 API 可追溯同一张卡及四次独立标识的模拟调用。 |
| 标记测试交付 | 同卡 `delivered` 成立，A 返回 `COMPLETED`。之后再请求推进，仍只有两次角色调用。 |

共核验 11 次快照保存和 9 次 EIEM 修订，全部处于任务版本 1。两次仅预留步数的快照保存不会推进 EIEM 修订。另一用例注入真实 `SessionStore` CAS 冲突，确认暂存账本没有发布，证据读取因配对不一致而拒绝。

运行命令为 `.\.venv\Scripts\python.exe -m unittest tests.integration.test_abc_offline_t2 -v`。

| 接口 | 已验证及下一步 |
| --- | --- |
| `Engine.step → Runtime.execute_agent` | 同步请求和 `AgentResult` 已兼容。C 的真实执行器需按角色分派，并区分教学报告和可核验产物。 |
| 请求登记与双向投递 | B 支持两种到达顺序。生产中需由 A、C 约定请求何时登记、谁提交工具事件，以及如何与返回的产物去重。C 现有 worker 的对外事件投影未包含工具回执。 |
| 快照及账本 | C 会话 CAS 已可复用。测试配对证明了接入契约可行；C 仍需提供统一的生产读写事务和鉴权后的证据读取器。 |
| 好榜样无产物 | `needs_evidence`、`refuted`、`report_only` 走现有 Engine 会被视为执行错误。由 A、C 共同决定合法投递方式及停滞计数。 |
| 机灵鬼产物 | `explanation_card` 用于讲解。T3、T4 还需结构化 `calculation`、`comparison` 和本次回执。C 提供适配，B 复核字段和证明目标。 |
| 等待及恢复 | 当前会因无候选而 `PAUSED`；接受外部回执后可恢复。A 确认等待中的自动推进及恢复条件。 |
| 用户交付 | 测试信号已验证终止门槛。A、C 需确认实际消息投递成功的可信事件，B 将其绑定为同任务、同版及同卡证据。 |
