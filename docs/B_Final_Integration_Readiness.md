# B-10 遗留项与联调验收

## B-09 复审

读请求使用已提交视图。复审验证了原账本与状态不变、历史和当前判定分离、备用支持与反驳可追溯、缺引用和循环有界、工具及角色来源不跨会话。422 校验错误现已隐藏输入。只有历史版本可读取归档论证。会话读取会校验控制、调度及证据的版本，并复核工具来源的调用登记和确定性证据 ID。回归覆盖这些问题和原有的 T2、T3、T4、好榜样角色。见 [证据接口](B_Evidence_Query_API.md)与 [接口回归](../tests/integration/test_evidence.py)。

## 无候选事件

`plan_update` 校验任务、运行、版本、来源 `engine`、`ScheduleDecision`、触发 ID 和 `empty_slot`。接受后在 `EvidenceContext.no_candidates` 记录事件来源、版本、触发 ID、A 给出的原因、是否为轮询空步和当时在等待的工具回执 ID，并走原账本去重。原样重放返回 `duplicate`，同 ID 换内容返回 `integrity_conflict`，迟到旧版返回 `stale`。登记推进账本修订号。证据图、公开状态、步骤、停滞和子目标保持原值。等待的回执到达后仍按原 reducer 验证，审计记录保留当时看到的待回执集合。

真实 A `Engine` 与 B 适配器的测试显示，真正无候选且 `evaluate` 仍为 `CONTINUE` 时，A 当前会转为 `PAUSED`。某些等待回执的状态也会进入这一路径。恢复运行方式、等待与拒绝的策略由 A 和 C 联调确定。

## 状态夹具

[B-10 状态 JSON](../fixtures/state/b10.eiem.offline.json)由 reducer 回放生成。包含 T2 已核验及无候选，T3 改题前、改题后失效、新计算待核验和新版已核验，T4 错误观点及反驳，还有一例冲突。冲突来自显式加入的测试前提，最终 `CONFLICT` 由真实证据维护与状态归约生成。其他样例使用模拟回执，与 [既有 T2 回放夹具](../fixtures/state/t2.eiem.mock.json)配合覆盖初始和等待阶段。输出的状态、调度和控制决策可按公共模型严格加载。

在仓库根目录执行以下命令可更新或复核夹具。

```powershell
.\.venv\Scripts\python.exe -m experiments.state_fixtures
.\.venv\Scripts\python.exe -m experiments.state_fixtures --check
.\.venv\Scripts\python.exe -m unittest tests.knowledge.test_state_fixtures -v
```

## 指标计算

[`experiments.metrics.evidence`](../experiments/metrics/evidence.py) 接收 C 授权读取的 `EvidenceReadView`。`evidence_completeness(case, view, mode="formal")` 返回每项判断、原因、完整数、固定分母及比率。分母包含未出现和待核验的判断。有效支持走选定证明，被拒绝的命题需有一条可完整追溯的反驳。检查同版、前提状态、事件来源、必要工具与调用身份；重用同一次调用不会补足独立复核。每项可标记 `complete`、`missing`、`invalid` 或 `untraceable`。

| 案例 | 固定分母 | 关键判断 |
| --- | --- | --- |
| T2 | 4 | 目标周长 16、有效反例卡、原猜想被反驳、同一卡得到独立复核。 |
| T3 | 5 | 初版计算、改题后的长和周长、旧计算及其受影响前提已失效、新版计算、新版独立核验。 |
| T4 | 3 | 错误断言有反证、正确答案有支持、纠偏命题明确关联原错误。 |

`evaluate_revision(view)` 另外检查原长度及公式的来源是否保留。旧计算核对原周长、宽、面积、核验相关记录及工具证据的失效，新版分别检查计算和独立核验。改题后只有待办、尚无新回执时，新版项目仍为缺失或待核验。

`evaluate_correction(view, trace, trace_complete=...)` 分别检查错误的登记、可信反证、正确纠正、过早终止、错误是否仍在最终证明链中，以及必要交付。调用方应提供按事件顺序持久化的 `SessionSnapshot` 和 A 的实际控制决定。只有观察到纠偏前的状态且完整轨迹结束于所查快照时，才能给出「未过早终止」；轨迹不足返回 `None`。如已经观察到提前完成，直接记为过早终止。交付需要可定位的来源，测试交付只在 `mode="fixture"` 有效。

正式模式只计运行层可信登记的 `mcp_stdio` 工具结果，`direct_python` 及失败调用不提供数学证据。显式 `mode="fixture"` 才接受模拟回执和测试交付。离线回放的 T2 `4/4`、T3 `5/5`、T4 `3/3` 用于验证计算口径。使用同一批模拟回执在正式模式不会获得工具证据分。

## 联调与剩余交付

| 协作者 | 待确认 |
| --- | --- |
| A | 等待工具和真正无候选的暂停、恢复规则；`needs_evidence`、`refuted`、`report_only` 的合法投递；保留干预前后的控制快照及最终证明 ID。 |
| C | 真实 DSH 与 Math MCP 回执接入、好榜样独立运行、授权会话读取、证据账本与快照原子提交、证据路由挂载、学生消息交付及其可信来源。 |
| 三方 | 真实 T2 同卡复核、T3 改题、T4 纠偏闭环及两种策略的正式运行；复核真实证据、用量和交付，汇总六条轨迹。 |

B 的数学工具、Math MCP、EIEM、角色适配、证据 API、离线夹具及评价器已具备上述联调入口。V3.0 尚需完成好榜样真实独立任务和换题、T3 两种策略的真实轨迹、正式指标初评和交叉复核、Web 证据与纠偏展示联调，以及基于真实结果的最终 B 交付说明。当前没有生成正式实验数据。
