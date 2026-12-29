# C：独立成本统计口径

入口为 experiments/metrics/cost.py。模块只读运行日志，不修改会话、A 的策略/预算、
B 的证据或现有公共契约，不发起模型或工具请求。无新增依赖。

## 使用

```powershell
.\.venv\Scripts\python.exe -X utf8 -m experiments.metrics.cost runs/web/events.jsonl --run-id 实际运行编号
```

必填 --run-id，防止将共享日志中不同会话的费用混算。可选 --task-id 和 --version。
默认包含该运行所有任务版本的已观察执行，包括失败、停止后迟到和改题后失效的执行；
它们可能已产生费用，不能因为不再参与证明就从成本里移除。
--version 仅用于分版本分析，不代表整次运行总成本。
默认不统计 mock，--include-mock 可显式打开；输出标记 include_mock=true。
CLI 返回 JSON 到 stdout；失败退出码为 2，不输出原始提供商错误或日志内容。

程序调用：

```python
from experiments.metrics.cost import read_jsonl, summarize_cost

summary = summarize_cost(read_jsonl("runs/web/events.jsonl"), run_id="实际运行编号")
# 后续可按约定把选定字段传给实验汇总；本批不自动写 usage_summary。
```

也接受 DialogueEvent 对象或字典构成的可迭代事件流。

## 纳入记录和去重

| 现有来源 | 实际数据 | 处理 |
| --- | --- | --- |
| dsh | DshExecutor 的请求结果审计，payload 含 result、usage、runtime_events | 统计一次角色执行；请求次数使用 usage.model_requests |
| runtime.dsh | IntegratedRuntime 的角色级汇总，payload 含 result_id、usage、error | 统计角色执行；可包含规划与最终产物的多次模型请求 |
| mock | MockExecutor 的审计 | 默认排除，显式打开时与真实来源区分 |
| clever/mischief/role_model 等 | Engine 对同一结果的归约、业务和调度记录 | 不再次统计模型成本 |

只接受 AGENT_RESULT/AGENT_REPORT/AGENT_ERROR 类型的上述运行层审计。
不从发言文本、轮数、决策次数或工具调用次数推算模型请求数。

同一 run 内以 task_id + version + request_id + result_id 标识角色执行。
重复事件、跨文件重复读取或变更 event_id 的同产物重放只计一次。
同一 request_id 产生不同 result_id 时计为两次执行，不能隐藏重新执行的费用。
同 event_id 换执行/用量，或同执行出现矛盾用量/失败状态/来源时抛 CostDataError，
不采用最后一条覆盖，也不自动取较大或较小值。logged_at 不参与计费判断。

关联 request_id 来自 result.request_id、request.request_id 和 related_ids[0]，
存在多个值时必须一致。任务版本必须为正整数；保留请求对象时检查运行、任务、版本一致。

这些 source 是生产日志的声明标签，不能作为“模型真的调用过”的独立证明。
使用模型替身测试 IntegratedRuntime 也会产生 runtime.dsh 日志，因此本模块不能判断
simulated=false，正式实测标记仍由实验执行方核对。输入应为可信本地运行日志。

## 输出字段

| 字段 | 含义 |
| --- | --- |
| role_calls | 去重后的已观察角色执行数；不是整份日志完整性的保证 |
| role_failures | 已观察的角色执行失败数；正常 refuted/needs_evidence/report_only 不算失败 |
| model_requests | 各执行记录的真实观测请求数之和；任何执行缺该字段则为 null |
| input_tokens/output_tokens | 相应字段全部已知时才能返回完整总和，否则 null |
| total_tokens | 每次执行输入+输出之和；任一次缺任一项则整体 null |
| latency_seconds | 所有执行都提供 usage.latency_seconds 时的耗时总和，单位秒 |
| retry_attempts | 从 runtime_events 中 assistant/attempt 数量求和；缺观测时 null |
| known_subtotals | 仅已知样本的小计，不能当成完整总成本 |
| unknown_executions | 每个统计字段缺样本的执行数量 |
| duplicate_audits | 被去重的重复审计条数 |
| excluded_mock_audits | 当前筛选范围内排除的 mock 审计条数，未去重 |
| source_counts | 纳入的去重执行按来源计数 |
| monetary_cost | 当前固定 null；没有定价或缓存计费规则，不估算金额 |

目前 IntegratedRuntime 不输出角色耗时和详细尝试流，所以这些执行的完整耗时和重试数
保持 null。DshExecutor 的 latency_seconds 是整次角色执行耗时，包含启动、读取结果及
校验等开销，不是纯模型延迟。多个并行执行的耗时相加也不等于墙钟总时长。

assistant/attempt 是 SDK 对未提交尝试的事件；它既不能当成一次角色失败，也不能证明
所有底层 HTTP 重试均已采集。role_failures 也不能解释为模型请求失败数：模型请求可以
成功收费，但讲解卡 JSON 校验失败。没有单独的逐请求错误观测时不报告模型失败率。

已知输入和已知输出分别求小计；known_subtotals.total_tokens 只加输入输出均已知的同次
执行，不能把不同执行的两半拼成一个“已知总 Token”。空筛选结果的完整成本为 null，
role_calls 为 0、已知小计为 0；这不能证明没有发生模型调用。
MockExecutor 明确报告 model_requests=0 时保留该零值，但不把其 null Token 自动改为 0。

只接受非负整数计数/Token、非负有限数耗时。拒绝负数、布尔值、数字字符串、非有限数、
零请求却有正 Token，以及汇总请求数与已提供尝试流的数量矛盾。
JSONL 支持 UTF-8 BOM 和空行；截断行、数组行和非法 JSON 会报错，不静默跳过少算费用。

## 当前边界

本批可以独立提交：统计模块、测试和本说明。没有接入 SessionSnapshot.usage_summary，
也没有实现额度控制或价格表。不能检查完全缺失的日志、SDK 未暴露的底层请求或进程
崩溃前未保存的消耗。其完整性仍依赖生产采集；缺失样本不得报告为零。

验证使用构造事件、现有 MockExecutor，以及真实 IntegratedRuntime+A/B+本地 MCP
产生的日志；最后一项的模型仍为明确测试替身，不计作真实模型实测。

```powershell
.\.venv\Scripts\python.exe -m unittest tests.runtime.test_cost -v
```
