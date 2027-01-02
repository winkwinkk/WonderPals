# B 分支联调交接 · 知识、证据与好榜样

给成员 A、C。五个 Math MCP 工具均已通过 Python SDK stdio 验证。应用服务已接入 T2、T3、小数等值和已知长宽的发布流程。普通小数比较和纠偏已具备 B 的发布接口，生产 `/step` 仍需 C 接线。B-12 使用脚本模型、本地真实 MCP 和测试交付接线，未执行真实模型、DSH 原生 MCP 或正式双策略实验。

详细资料见 [EIEM 开发手册](docs/B_EIEM_Developer_Handbook.md)、[好榜样角色接入](B_ROLE_MODEL_HANDOFF.md)、[证据查询 API](docs/B_Evidence_Query_API.md)、[B-10 联调准备](docs/B_Final_Integration_Readiness.md)和 [A 分支交接](A_HANDOFF.md)。

## V3.0 的 B1–B7

| 分工 | 已交付 | 待联调 |
| --- | --- | --- |
| B1 好榜样 | `VERIFY`、`CORRECT`、有限 `REVISE`，报告校验及业务产物投影。已完成独立 `VERIFY` 和 T2 真实模型联调。 | 新题型和 T3 用生产执行器完成端到端验收。 |
| B2 状态与证据 | 事件归约、公开状态和内部账本、图及版本追溯、无候选登记、离线状态夹具。 | 部署端请求登记及账本与会话快照原子保存。 |
| B3 纠偏与改题 | 同版证据、失效传播、备用论证、冲突、T3/T4 回放和可信交付接口。 | 将普通比较和纠偏接入生产 `/step`，验收真实轨迹。 |
| B4 数学工具 | 五个纯函数与完整参数、边界、数学测试。 | 在真实角色调用中确认工具权限、精确入参与适用单位。 |
| B5 Math MCP | 一个 FastMCP stdio Server，含结构化结果与真实 SDK 直连测试。 | 配置 C 的 DSH 工具链并采集真实调用身份。 |
| B6 证据查询 | 只读服务和路由，支持历史、依赖、支持和反证。当前应用可读配对的会话和账本。 | 前端展示及部署端会话授权验收。 |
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

C 的 [统一执行器](backend/runtime/integrated.py) 按 `AgentRequest.agent_id` 分派角色。好榜样的 `VERIFY` 先用 `plan_tool_call(request)` 确定参数，执行工具并建立可信回执，再由 `prepare_verify` 根据回执和目标组装核验事实。模型生成教学字段，经 [好榜样适配器](backend/agents/role_model/agent.py) 校验后，`ready` 可产生 `review`、`calculation` 或 `correction`，视动作而定。其余情况通过 `AgentResult.disposition` 和 `report` 表达。机灵鬼的结构化产物契约及新增路由见下节。

## 群聊数学题型和业务产物

先 `POST /sessions`，再将题面作为 `POST /sessions/{session_id}/messages` 的 JSON 正文发送。两个新增题型均返回 HTTP 200，A 沿用现有 `EXPLAIN` 调度。`AgentRequest.context["state"]["constraints"]` 提供下表参数。新增题型才设置 `problem_kind`，T2、T3、T4 沿用各自已有的识别逻辑。

| 题型与状态 | 工具路由和实际参数示例 | EIEM 消费的业务产物 |
| --- | --- | --- |
| T4 小数大小比较，`goal="qa"` | `compare_decimal({"left":"0.35","right":"0.4"})` | `comparison` 的 `artifact` 为 `{"kind":"decimal_compare","left":"0.35","right":"0.4","op":"lt"}`。`op` 对应 `comparison` 的 `-1/0/1`，分别为 `lt/eq/gt`。好榜样的 `correction` 使用 `target_id`、纠正后的 `predicate` 和 `explanation`。 |
| 小数等值，`goal="qa"`、`problem_kind="decimal_equivalent"` | `equivalent_decimal({"left":"0.4","right":"0.40"})` | `comparison` 的 `artifact` 为 `{"kind":"decimal_equivalent","left":"0.4","right":"0.40","expected":true,"rule":"trailing_zeros"}`。`expected` 和 `rule` 取自同次工具的 `equivalent`、`rule`。 |
| 已知长宽，`goal="solve"`、`problem_kind="rectangle_metrics"` | `rectangle_metrics({"length":5,"width":3})` | `calculation` 的 `artifact` 为 `{"length":5,"width":3,"perimeter":16,"area":15}`。好榜样对同一计算复算，提交 `review`。 |
| T3 已知长和周长，`goal="solve"`，题设含 `length`、`perimeter` | `rectangle_from_perimeter({"length":6,"perimeter":20})` | `calculation` 的 `artifact` 为 `{"length":6,"width":4,"perimeter":20,"area":24}`。改题后取新版条件，周长 24 对应宽 6、面积 36，再独立提交 `review`。 |
| T2 同周长反例 | 捣蛋鬼分别调用 `rectangle_metrics` 核算两组边长，再调用 `verify_same_perimeter_counterexample({"first_length":5,"first_width":3,"second_length":6,"second_width":2,"target_perimeter":16})`。好榜样独立调用反例工具核验同卡。 | 捣蛋鬼提交一个绑定三次回执的 `challenge`（`ChallengeCard`），好榜样提交绑定第四次回执的同卡 `review`。两条度量回执属于挑战卡的证据。 |

两个新增输入及其实际约束结构如下。`problem_text` 保留原始题面。

```json
{"text":"为什么 0.4 等于 0.40？"}
```

```json
{"problem_kind":"decimal_equivalent","left":"0.4","right":"0.40","problem_text":"为什么 0.4 等于 0.40？"}
```

```json
{"text":"长 5、宽 3，求周长和面积。"}
```

```json
{"problem_kind":"rectangle_metrics","length":5,"width":3,"problem_text":"长 5、宽 3，求周长和面积。"}
```

- 小数按原字符串和原顺序传给工具，保留末尾零。`rule` 为 `trailing_zeros`、`numeric_equivalence` 或 `not_equivalent`。例如 `1.20` 与 `1.25` 经核验可以产生 `expected=false` 的有效答案。等值题用 `answer` 和 `delivered` 终止。
- 长宽为正整数。题面指定单位时，`constraints.unit` 使用 `毫米`、`厘米`、`分米` 或 `米`。工具只收两个边长，单位随 `Capture.unit` 保存，`calculation` 只含四个整数。周长和面积各依赖两个边长、对应公式和本次工具回执。好榜样使用相同参数和单位另发一次调用，提交 `artifact_type="review"`、`artifact={"target_id":"<计算 claim ID>","verdict":"confirmed"}`、`references=["<计算 claim ID>"]`。长方形题用 `calculation`、`checked` 和 `delivered` 终止。
- `AgentResult` 沿用调度请求的 `request_id`、`version` 和角色。`tool_result_ids` 引用该请求实际取得的回执 ID。好榜样复算使用新的请求和调用 ID。原结论、题设、回执和复核均可经 `/sessions/{session_id}/evidence` 查询。

### C 的执行器及交付接线

**执行器。** 在机灵鬼的 `tool_plan` 和业务产物分支中，先读 `constraints.problem_kind`，再进入现有 `solve`、`qa` 分支。以下是新增分支可使用的取参与产物映射示例，放在现有严格请求校验和真实回执登记流程中。失败回执沿用 `needs_evidence`，讲解可随 `report` 发布。

```python
# state = clever.current_state(request)
constraints = state.constraints
kind = constraints.get("problem_kind")
if kind in {"decimal_equivalent", "rectangle_metrics"}:
    is_equivalence = kind == "decimal_equivalent"
    fields = ("left", "right") if is_equivalence else ("length", "width")
    name = "equivalent_decimal" if is_equivalence else "rectangle_metrics"
    args = {key: constraints[key] for key in fields}
    event, receipt = self._tool(request, name, args, unit=constraints.get("unit"))
    if receipt.error is None and event.payload["is_error"] is False:
        result.tool_result_ids = [receipt.tool_result_id]
        if is_equivalence:
            result.artifact_type = "comparison"
            result.artifact = {"kind": kind, **args, "expected": receipt.result["equivalent"],
                               "rule": receipt.result["rule"]}
        else:
            result.artifact_type = "calculation"
            result.artifact = {key: receipt.result[key] for key in ("length", "width", "perimeter", "area")}
```

当前 [机灵鬼](backend/agents/clever/trusted.py) 已接入这两种题型，见[生产路径回归](tests/integration/test_clever_production.py)。脚本模型只提供教学文字，数学结果来自真实 stdio。

**交付。** [现有应用服务](backend/api/service.py) 的 `/step` 已为 T2 实现先保存消息、再登记交付。C 可沿用该事务边界，按题型选择对应接口。

| 流程 | 生成待发布消息 | 确认已保存的消息 |
| --- | --- | --- |
| 小数等值 | `backend.knowledge.decimal_task.prepare_equivalence_publication(state, context)` | `backend.knowledge.state.plan_published_equivalence(snapshot, context, message_id)` |
| 普通比较和小数纠偏 | `backend.knowledge.decimal_task.prepare_comparison_publication(state, context)` | `backend.knowledge.state.plan_published_comparison(snapshot, context, message_id)` |
| 已知长宽与 T3 | `backend.knowledge.rectangle_task.prepare_calculation_publication(state, context)` | `backend.knowledge.state.plan_published_calculation(snapshot, context, message_id)` |

1. 在 `/step` 已有的会话锁和保存事务内，读取同一 `run_id`、`task_id`、当前版本的快照和账本。调用相应的 `prepare`，返回 `None` 时继续现有调度。比较消息为 `comparison_result`，等值消息为 `equivalence_result`，长方形消息为 `calculation_result`。
2. 仅当消息 ID 尚未保存时追加到 `snapshot.messages`，调用 `sessions.save(snapshot)`。保存成功后重新读取配对的快照和账本，向相应的 `plan_published_*` 传入刚保存的 `message_id`。保存失败、已升版或证明失效时，交付不能成立。
3. 仅对 `accepted` 执行 `sessions.stage(plan)`，将 `plan.next_state` 和 `evaluate(plan.next_state)` 连同账本保存。保存冲突时重新加载配对快照，用同一消息 ID 恢复。T3 在首次有效计算后、旧版发布前改题，再发布新版结果。

[入口集成测试](tests/integration/test_math_entry_points.py) 覆盖换数、单位、独立复核、非法题面和错误产物拦截。复现命令为 `python -m unittest tests.integration.test_math_entry_points -v`。

### B-12 小数比较和纠偏

C 在 [应用服务](backend/api/service.py) 的 `_publish_counterexample` 中保留等值分支，紧接着为 `state.goal == "qa"` 选择上表的比较接口。准备函数还会检查当前题目确实是比较任务。确认函数只接受从可信存储重新加载的快照。它本身没有数据库访问权限，调用方必须保证读回，不能传刚追加消息的内存副本。

普通比较发布当前 `answer`。有被拒绝的观点时，每个观点都必须有已核验的纠正，全部指向同一个正确答案。消息包含 `task_id`、`version`、`message_id`、`target_id`、`correction_ids`、`evidence_ids` 和可读正文。重提观点会撤销旧交付的适用性，历史消息保留。用 `GET /sessions/{id}/evidence?evidence_id={交付证据ID}` 追溯答案、纠正和工具调用。交付证据的 `source.id` 对应消息 ID，纠正的 `content.corrects` 可用作另一次查询的 `claim_id`，被拒绝的观点不进入有效证明。

A 的 [runner](experiments/runner.py) 在首份符合条件的比较产物归约后触发 [Engine](backend/orchestration/engine.py) 的检查点，干预先于该轮终止判断。建议在 `eligible` 中再限定当前结果对应的 `decimal_compare` 与 `goal_key=answer`。直接跑 Engine 不会执行 API 发布。正式运行需在检查点处理完且步骤保存后、记录最终快照前调用同一发布事务。若实验仍等待干预，应阻止发布并记录原因。普通群聊无需等待实验事件。

[联调测试](tests/integration/test_comparison_publication.py) 使用实际 Engine、会话保存、证据查询和本地 stdio，测试代码负责安装检查点和调用上述发布接口。执行 `python -m unittest tests.integration.test_comparison_publication tests.agents.test_correction_teaching -v`。另见[好榜样教学接线](B_ROLE_MODEL_HANDOFF.md#b-12-可信教学)。

## EIEM 接入与事务边界

1. 调度生成的 `AgentRequest` 含 `request_id`、`run_id`、`task_id`、`session_id`、`version`、角色、动作、目标及 `context.state`、`context.decision`。在登记工具或产物前，将完整请求登记到同一 `(run_id, task_id)` 的 `EvidenceContext.requests`。
2. 工具事件为 `DialogueEvent(type="TOOL_RESULT", source="runtime")`，payload 含 `capture`、`is_error`、`receipt`。`ToolResult` 含 `tool_result_id`、`request_id`、`tool_name`、`arguments`、结构化 `result`、`error`、`source_event_id`。`Capture(scope, version, event_id, request_id, call_id, mode, unit)` 由可信执行端在事件 payload 之外传入。`scope=(run_id, task_id)`，`event_id` 对应 `source_event_id`，`call_id` 绑定一次实际调用，独立于回执和事件 ID。`mcp_stdio`、`direct_python`、`mock` 含义各自独立，只有成功且适用的可信 MCP 回执用于正式核验。
3. `plan_update(state, event, context, capture=...)` 返回 `UpdatePlan`，包含 `next_state`、新 `context`、`base_revision`、处理结论及诊断。A 可通过 `EvidenceStateUpdater(load, stage, capture)` 使用 `update_state(state, event)`。当前 `IntegratedRuntime` 按请求暂存工具事件，由 Engine 取出并登记。工具先到可先登记，产物先到会等待对应回执。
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

后面三种可返回空产物，通过 `disposition` 区分证据不足、数学反驳和仅报告。实际运行异常走 `AGENT_ERROR`。`plan_fixture_delivery` 只用于离线测试。生产 T2 已由应用服务先保存消息，再按任务版本和同卡证据登记交付，由 A 判断完成。其他题型的生产接线见上节。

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
| `Engine.step → Runtime.execute_agent` | 已支持同步请求、角色路由、`AgentResult` 业务产物和单独的教学报告。 |
| 请求登记与双向投递 | B 支持两种到达顺序。当前应用按请求提交工具事件和结果，回执通过配对账本和证据 API 查询。 |
| 快照及账本 | 当前应用的 `EvidenceSessionStore` 配对保存和读取。部署端仍需验证会话授权及持久化。 |
| 好榜样无产物 | `needs_evidence`、`refuted`、`report_only` 使用明确的结果状态。待联调不同等待及恢复场景。 |
| 机灵鬼产物 | 四类解题路由已接入。教学文字仍需 C 复用可信步骤校验。 |
| 等待及恢复 | 无候选时可能进入 `PAUSED`，接受适用外部回执后可恢复。A 确认等待中的自动推进及恢复条件。 |
| 用户交付 | T2、T3、等值与已知长宽已接线。普通比较与纠偏待 C 接入。 |
