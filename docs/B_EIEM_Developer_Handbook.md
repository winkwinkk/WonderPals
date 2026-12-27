# WonderPals EIEM 开发与联调手册

适用范围为成员 B 的 B-07.2 至 B-07.5。本手册汇总已实现的设计、接口和联调流程。性能数据及结果解读见[最终性能报告](B_EIEM_Performance_Optimization.md)。

## 1. 已交付能力

- B-07.2 实现事件归约、可信工具回执登记、五种结构化数学命题匹配、单支持论证与反证、无环证据图、全量拓扑重判及公开状态投影。T2 覆盖反例候选、工具核验、独立复核和测试交付。
- B-07.3 实现 T3 题设版本管理、依赖的 BFS 搜索、局部拓扑重判、旧版隔离和同输入差分测试。保留全量模式作为语义基准。
- B-07.4 实现 AND-OR 多论证、有效支持及反证计数、证明切换、独立复核重判，以及 T4 小数错误观点的纠偏和测试交付。
- B-07.5 建立可复现的性能基准，加入显式变更集和安全局部复制，以全量重判为对照进行四组增量消融。两个优化可分别启用，默认仍走原有增量维护。
- 数学 MCP Server 独立提供五个工具。知识模块可依据可信来源登记工具事件，并复用数学纯函数检查回执。DSH 捕获适配、生产事务和交付信号仍待接入。

## 2. 代码入口与记录身份

| 文件 | 职责 |
|---|---|
| [state.py](../backend/knowledge/state.py) | `plan_update` 生成更新计划，`EvidenceStateUpdater` 对接 A 的调用签名 |
| [evidence.py](../backend/knowledge/evidence.py) | 条件修订、回执、AND-OR 论证、正反向索引、全量和增量判定、计数及内部账本 |
| [math_claims.py](../backend/knowledge/math_claims.py) | 数学命题解析、回执数学一致性与命题匹配 |
| [counterexamples.py](../backend/knowledge/counterexamples.py) | T2 题面识别、挑战卡和跨角色复核 |
| [rectangle_task.py](../backend/knowledge/rectangle_task.py) | T3 受控题面的条件修订、计算和复核 |
| [decimal_task.py](../backend/knowledge/decimal_task.py) | T4 题面与错句识别、回执核验、正确结论和纠正产物登记 |

`EvidenceContext` 以 `(run_id, task_id)` 隔离，保存事件、请求、回执、图、当前判定和历史账本。`version` 表示题设版本，`revision` 表示内部账本的更新顺序，两者用途不同。事件用 `event_id` 去重，Agent 请求用 `request_id` 关联，Agent 产物用 `result_id` 定位。工具回执用 `tool_result_id` 关联产物，实际工具调用由外部可信的 `Capture.call_id` 标识。公开证据图使用单独的确定性节点 ID，工具节点的 `source_id` 追溯原始事件。条件沿 `supersedes` 回溯，未变化条件的新投影保留原始修订及来源。

## 3. 调用方式及可信边界

从公共 `DialogueState` 与同任务、同版本的 `EvidenceContext` 开始。运行层应在调用前登记真实 `AgentRequest`。对每个 `DialogueEvent` 调用 `plan_update(state, event, context, capture=...)`。返回的 `UpdatePlan` 包含公开状态、更新后的账本、处理结果、诊断与图访问统计。接 A 时用 `EvidenceStateUpdater(load, stage, capture)`。运行层需要以 `base_revision` 检查并发更新，并将公开快照和账本原子保存。仓库中的回放只在测试内保存计划。

1. 先检查运行范围、任务和版本，再判断事件重复、同 ID 不同内容或已停止任务。旧版本不会更新当前状态。
2. `USER_INPUT` 识别受控 T2/T3/T4 题面，登记题设。T4 还接受学生的小数断言，实验注入需标明 `source=experiment` 与 `payload.injected=true`。T3 的 `USER_CONSTRAINT_CHANGED` 接受“周长改为24，长仍为6。”等明确格式；同值事件不升版。条件数值明确但无法形成合法长方形时，可以登记题设，合法计算仍需通过工具检查。
3. `AGENT_RESULT` 只能登记已知请求的角色产物。产物的 `tool_result_ids` 是引用，回执未到时可缓冲。重复或保留的角色产物 ID 不接受。工具先到时可以登记回执，随后再匹配产物。
4. `TOOL_RESULT` 的 envelope 包含 `capture`、`is_error`、`receipt`。执行层另行传递 `Capture`，校验任务、版本、事件、请求和调用身份；来源标签本身无法建立可信性。失败回执已到达但不建立证明，数学观点保持待核验。`AGENT_ERROR` 登记诊断。
5. `mcp_stdio` 需要可信运行层提供实际传输和调用身份；`mock` 仅在测试上下文显式允许；`direct_python` 用于诊断或对照。纯函数复算只检查回执内容。`plan_fixture_delivery` 只在测试上下文可用。

公共事件外壳及工具回执字段以 [DialogueEvent 与 ToolResult](../backend/shared/runtime.py) 为准。`AGENT_RESULT` 的角色、版本、目标及请求必须匹配登记的请求。`USER_CONSTRAINT_CHANGED` 按改题前的版本提交，发生变化后再升版。`TOOL_RESULT` 的 `receipt.source_event_id` 必须与事件 ID 一致，`is_error` 或 `receipt.error` 表示失败时不建立数学证据。A 核对任务是否完成时，证明链上的节点必须属于当前版本且均已核验。

可运行的事件样例见 [T2 JSON 夹具](../fixtures/state/t2.eiem.mock.json)、[T3 回放测试](../tests/knowledge/test_eiem_t3.py)与 [T4 回放测试](../tests/knowledge/test_eiem_t4.py)。

### 五个工具的匹配规则

| 数学命题及工具 | 确定性匹配 |
|---|---|
| `decimal_compare` / `compare_decimal` | 左右参数严格同序，`lt/eq/gt` 对应 `-1/0/1` |
| `decimal_equivalent` / `equivalent_decimal` | 核对 `equivalent`；命题指定规则时核对等值类型，区分小数末尾添去零和普通数值等值 |
| `rectangle_metrics` | 核对长宽、周长、面积和适用单位 |
| `rectangle_from_perimeter` | 核对输入长和周长、回显结果、计算宽度和面积及适用单位 |
| `same_perimeter_counterexample` / `verify_same_perimeter_counterexample` | 保持两组参数的顺序，核对目标周长、两组实际度量及反例判定 |

适用且成功的回执支持或反驳命题。工具不匹配、参数不同、单位不同、回执缺失或运行失败时，均不足以反驳命题。

## 4. 图判定与增量维护

### 4.1 AND-OR 论证与计数

`Justification` 保存论证 ID、结论 ID、极性、必要依赖、证据、适用条件和数学规则标识。独立复核还登记 `independent_of`，并将被复核产物列为必要依赖。登记时检查引用存在、至少有一项必要前提、无环及 ID 一致性。账本按任务隔离，已撤销的论证可从 `archived_justifications` 追溯。

同一条论证的必要依赖、证据和适用条件必须全部有效，构成 AND 关系。同一结论可登记多条支持和多条反驳论证，任一充分支持即可建立内部的支持关系，构成 OR 关系。结论同时收到有效支持和反证时，公开状态为冲突。

维护器从 `by_conclusion` 枚举结论的论证，从 `by_premise` 查找某项前提影响的下游。在 `Judgment.arguments` 中，每个结论保存 `LiveArguments`。同一极性内，按所选前提链上的实际工具调用身份与必要基础来源的组合归并重复依据。同一回执经过不同节点包装时仍只计一次。若两个论证共享回执但需要不同的基础题设，两者分别计数。每组保留一个确定的论证代表，原始论证仍在图中。

`live_support_count` 和 `live_refutation_count` 分别取有效支持集合和有效反证集合的大小。全量重判可以从图恢复两组集合。重复事件和同一工具调用的重复包装不会增加计数。可信题设、规则等基础节点可以直接有效，其状态由节点的来源与版本确定。

| 适用性与有效论证 | 公开状态 |
|---|---|
| 已超出当前版本、依据来源被撤销，或节点本身失效 | `INVALIDATED` |
| 有支持，无反证 | `VERIFIED` |
| 无支持，有反证 | `REJECTED` |
| 同时有支持和反证 | `CONFLICT` |
| 命题仍适用，两类有效论证均为空 | `PENDING` |

仅对已核验的结论公开一条确定的肯定证明，`dependency_ids` 和 `evidence_ids` 给出该论证的必要引用。反驳和冲突依据可以从内部图及 `Judgment.arguments` 追溯。若首选论证失效而备用论证仍有效，结论保持 `VERIFIED`，公开证明切换到备用论证。独立复核随之重判，复核证据须提供当前被复核证明没有使用的实际工具调用。T2 的复核和交付继续绑定同一张挑战卡。

### 4.2 全量、增量与版本变更

1. 全量模式在整个图上按拓扑顺序重判。增量模式用新旧图差分找出变化节点、撤销来源、增删论证的结论及版本切换影响的节点。
2. 沿新旧两份反向索引做 BFS，覆盖新增和删除的依赖边。可达节点进入候选重判区。失效、冲突或恢复由共享判定器在下一步决定。
3. 区内按拓扑顺序检查前提。仍适用的区外判定可直接复用。即使结论状态保持不变，支持集合、调用来源或公开证明也可能变化，下游仍需重判。缺少完整旧判定时回退全量并记录原因。
4. 版本变更保留旧状态、受影响 ID 和原回执。新版重新投影仍适用的长度和公式，依赖旧条件的计算退出当前有效链。旧产物保留供 `STALE` 路由和审计。已核验的更正可以解除原计算的 `ERROR`，原计算仍保留 `REJECTED` 及反驳依据。

### 4.3 访问统计与复杂度

`MaintenanceStats.search` 和 `rejudged` 分别记录搜索与重判的节点、论证和边访问量。`count_changes` 统计本次判定中取值变化的计数项，一个结论的两个极性分别计数。证明替换后计数可能保持不变，因此也应检查公开引用和来源。

设全图有 `V` 个节点、`J` 条论证和 `E` 条前提边。全量拓扑重判的结构性成本为 `O(V + J + E)`，另计来源集合的合并和去重。局部 BFS 随受影响节点和反向边量增长。局部拓扑重判还要读取区域内论证的区外前提。图索引需要 `O(V + J + E)` 空间，有效论证代表、所选证明的来源集合和历史快照另占空间。完整事件更新还包含账本复制、图差分扫描、回执匹配、版本投影和待办重建。

当前仅维护已登记的论证，并以所选前提链归并来源。B-07.5 已验证显式变更集和局部复制。数学有效性与版本投影的分离、组合证明树枚举和 DSH 端到端性能评估仍待开展。

### 4.4 B-07.5 优化开关与回退

开关属于任务级 `EvidenceContext`，在初始化内部账本时配置。默认仍使用带完整差异扫描的增量维护。联调建议先用相同事件比较全量与增量输出，再按需启用优化。

| 配置 | 用途 |
|---|---|
| `maintenance_mode="full"` | 全量拓扑重判，适合核对真值和证据链 |
| `use_changeset=True` | 登记事务内的节点、正反论证和撤销证据变化，为同版本 BFS 提供种子 |
| `local_copy=True` | 共享冻结的论证和来源集合，隔离全部可变字段。确定将重新发布公开投影时，跳过旧公开列表的重复复制 |
| `verify_changeset=True` | 调试时同时运行原扫描，种子不一致时使用扫描结果并记录诊断。性能测量关闭此校验 |

变更日志缺失、版本边界不匹配或调试校验发现差异时使用全图扫描。前次判定不完整时使用全量重判。通过 `MaintenanceStats.seed_source` 核对实际种子来源，通过 `fallback` 查看显式的回退诊断。条件修订继续保留改题前的公开状态和审计快照。复制优化不会放宽任务、版本、回执来源和独立交付的判断条件。联调时如需退回原增量行为，在任务配置中关闭两个优化开关。回退不要求删除历史证据。

## 5. 典型回放与排查顺序

| 场景 | 事件顺序和公开结果 |
|---|---|
| T2 同周长反例 | 目标周长 16 → 挑战卡 (5,3) 与 (6,2) → 度量回执和反例回执确认面积 15 与 12 → `PEER_REVIEW` → 好榜样对同卡使用独立回执 → 测试交付信号 |
| T3 改周长 | 长 6、周长 20 → 宽 4、面积 24 → 周长改为 24 → `STALE` 指向旧产物 → A 路由 `REVISE` → 新回执支持宽 6、面积 36 → `CHECK` 复核 → 测试交付信号 |
| T3 错算恢复 | 合法回执反驳错误计算 → `ERROR` → A 路由 `CORRECT` → 新产物与匹配回执核验后解除原 `ERROR` → `CHECK` |
| T4 小数纠偏 | 比较 `0.35` 与 `0.4` → 拒绝“`0.35 > 0.4`” → `ERROR` → A 调度 `CORRECT` → 校验纠正回执 → 测试交付 |

### T4 逐事件联调

T4 使用 [正式实验案例](../experiments/cases/T4.json) 中的题面和错句，沿用 A 的 `goal=qa`、`answer` 和 `delivered`。主回放先核验初答，再注入错句。

| 事件 | 状态及证明 | A 的实际决定 |
|---|---|---|
| 学生提出比较 `0.35` 和 `0.4` | 按原顺序登记两个小数操作数 | 机灵鬼 `EXPLAIN` |
| 初次 `compare_decimal` 回执与 `comparison` 产物到达 | 同序回执返回 `comparison=-1`，初答 `0.35 < 0.4` 经核验。完成 `answer` | `CONTINUE` |
| 注入“35>4，所以0.35>0.4。” | 同任务、同版本的初次回执足以反驳错句，错句为 `REJECTED`，保留原文、事件和反驳论证 | `ERROR`，好榜样 `CORRECT` |
| 好榜样提交纠正产物，独立回执尚未到达 | 产物缓冲，`ERROR` 仍阻塞 | `CONTINUE`，调度仍可见 `CORRECT` |
| 独立纠正回执到达 | 正确数学命题由操作数和匹配回执支持。纠正产物依赖正确命题及自身回执，错句仅作为纠正目标和审计记录 | `ERROR` 解除，仍为 `CONTINUE` |
| 测试交付信号到达 | `delivered` 的证据链链接已核验的纠正产物 | `COMPLETED` |

若错句先于可用回执到达，它会保持 `PENDING`，B 生成 `CHECK`，A 调度 `VERIFY`。受信回执必须匹配当前任务、版本、请求及原顺序的操作数。迟到或跨任务回执、顺序颠倒的参数、伪造结果、直接 Python 输出和同一调用的重复包装均不能使错误观点通过核验。纠正产物引用正确的小数关系和自己的回执，才会解除 `ERROR`。终止仍要求独立的交付证明。同一版本出现新的错误观点时，先前的交付记录只覆盖原纠正。

遇到 `buffered` 先查 `pending_by_receipt` 中是否缺回执，再核对请求、调用身份、版本和工具参数。遇到 `invalid` 查看 `UpdatePlan.diagnostics`，先区分来源校验和数学契约检查。A 的 `schedule` 返回 `NO_CANDIDATE` 时，检查是否在等待回执或交付；`evaluate` 的 `CONTINUE` 本身不能决定等待或步数策略。

## 6. 本地验收

在仓库根目录用 PowerShell 和现有虚拟环境执行。

```powershell
.\.venv\Scripts\python.exe -m unittest tests.knowledge.test_optimization tests.knowledge.test_and_or tests.knowledge.test_incremental tests.knowledge.test_eiem_t2 tests.knowledge.test_eiem_t3 tests.knowledge.test_eiem_t4 -v
.\.venv\Scripts\python.exe -m unittest discover -s tests/knowledge -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
```

B-07.4 开发前基线为 97/97。验收时，知识模块 35/35、项目全量 105/105 通过，依赖无冲突。[多论证测试](../tests/knowledge/test_and_or.py)覆盖证据去重、部分撤销、备用恢复、冲突解除、菱形依赖、旧版反证和独立复核重判。[T4 测试](../tests/knowledge/test_eiem_t4.py)逐事件比较全量与增量的公开状态、内部判定及 A 的决策。另进行了 75 次固定种子的无环图差分校验，结果一致。

下表为 T4 主回放的实测，三元组依次为节点、论证和边。记录范围为搜索及重判阶段。

| T4 事件 | 全量重判 | 增量 BFS | 增量重判 | 两模式计数变化 |
|---|---:|---:|---:|---:|
| 注入错句 | 5 / 4 / 7 | 2 / 0 / 0 | 2 / 2 / 4 | 2 |
| 独立纠正回执到达 | 7 / 7 / 12 | 3 / 2 / 3 | 3 / 4 / 7 | 3 |

T2、T3、T4 使用真实 reducer 和 A 的实际调度及终止函数，回执及交付信号均使用明确标记的测试输入。真实 stdio 往返由 [Math MCP 测试](../tests/math_mcp/test_server.py)单独验证。

### B-07.5 性能复现

[最终性能报告](B_EIEM_Performance_Optimization.md)汇总了优化前后的结果。基线数据位于 [evidence_baseline](../experiments/evidence_baseline/)，优化测量位于 [evidence_optimization](../experiments/evidence_optimization/)。重跑时使用空输出目录，避免覆盖已有样本。

```powershell
$env:PYTHONHASHSEED='0'
.\.venv\Scripts\python.exe -m experiments.evidence_benchmark --preset matrix --output experiments/evidence_optimization/reproduction --ablation --replay --seeds 8474 8751 --repeats 3 --warmups 1
Remove-Item Env:PYTHONHASHSEED
```

86 个图配置中，相对同批原增量，单独启用 ChangeSet、单独优化复制、两者组合的加速比中位数分别为 1.004、2.515、2.639 倍。组合组新增 Python 分配峰值的配对中位水平约为原组的 55.4%。同复制条件下的高扇出补测显示，局部影响时增量较快，整图影响时全量较快。现有样本不足以确定自适应阈值。数据比较见[原始计时](../experiments/evidence_optimization/ablation/latency.csv)和[聚合对照](../experiments/evidence_optimization/ablation/comparison.csv)。

B-07.5 最终知识模块 44/44、全量 114/114，`pip check` 无冲突。新增验证包括 112 次固定随机种子的无环图差分更新、公开状态与嵌套账本隔离、错误回退及五组 T2/T3/T4 回放。教学回放使用模拟回执和测试交付，真实 stdio 回归单独执行。

## 7. 接下来需要确认的契约

- 与 A 确认回执等待时的步数及暂停规则、数学条件无法形成长方形时的待办口径。
- 与 C 确认可信 MCP 事件捕获、实际调用 ID 和请求登记、失败回执结构、版本化快照和账本的原子保存，以及生产交付信号。
- 当前题面和产物解析限于受控 T2、T3、T4。T4 的真实好榜样 Agent、DSH 端到端联调、证据查询接口和规模化性能评估仍待完成。
