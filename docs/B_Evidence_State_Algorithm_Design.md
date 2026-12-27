# WonderPals B-07｜事件驱动的增量证据状态维护

**EIEM（Event-driven Incremental Evidence Maintenance）· 设计评审稿**

适用基线 `b@98fe8e3`。本稿只定义算法、接口和验收方式。文中的事件序列是推演，实验指标是计划。现有 70 项测试的通过记录属于同步基线，不能用于证明 EIEM 已实现或有效。

## 1. 目标与设计结论

EIEM 在一次会话内，把题设、角色观点和可信数学回执转化为可追溯的当前状态。条件变更时，先定位会受影响的论证，再按新条件重新判定。历史记录保留，A 只消费现有 `DialogueState` 中可解析的证明链、子目标和待办。

首版采用有限题型、正向依赖、无环图和每个结论一条支持论证。模型提出候选，确定性工具及 B 的匹配规则给出核验依据。随后增加多论证重判。设计不要求新增公共字段，也不接管 A 的调度和终止、C 的执行与会话持久化。

## 2. 相关工作与阅读依据

除特意标出的推导外，以下复杂度只归属于对应论文列明的模型。论文流程均为摘要式改写，后文 EIEM 伪代码是本项目新设计。页码写作“PDF 页”时从文件第一页按 1 计数。

| 文献 | 实际阅读版本及定位 |
|---|---|
| [1] Doyle | 本地 `AIM-521.ps` 的 45 个扫描页已解码和 OCR。方法依据同年的 MIT AI Memo 521，定位按该版章节与扫描页。期刊 DOI 核对书目信息，详细论述不把技术报告页号当作期刊页号。扫描公式以术语、段落和过程交叉核对。 |
| [2] Bridgeland 与 Huhns | 本地 `AAAI90-011.pdf`，6 页，印刷页 72–77。|
| [3] Han 与 Zhang | 本地 `2507.01701v1.pdf`，15 页，arXiv v1。|
| [4] Huang 等 | 本地 `2503.07282v1.pdf`，13 页，arXiv v1。|
| [5] Acar、Blelloch 与 Harper | 本地 `popl02.pdf`，13 页，CMU 作者存档版。|
| [6] Hu、Motik 与 Horrocks | 本地 `16785-76651-1-PB.pdf`，9 页，印刷页 1871–1879。|
| [7] Gupta、Mumick 与 Subrahmanian | 本地未提供，读取作者公开存档的 SIGMOD 1993 扩展摘要全文，10 个 PDF 页。|

### 2.1 Doyle，单体真值维护 [1]

- **问题与结构。** 令问题求解器能记录相信一个命题的原因，在新依据出现后修订当前信念并解释推理。节点携带支持状态 `IN/OUT` 和论证集合，另记当前采用的论证、支持节点与后继关系。SL 论证包含必须为 IN 和必须为 OUT 的前提清单。CP 还表示从某个结论的证明中解除指定假设。只选出一个实际支持论证，并不等于只记录一个候选论证。见 §2，PDF 页 9–14。
- **原方法流程。** `增加依据 → 登记反向影响关系 → 收集受波及节点并暂标未定 → 先用已有良基支持重新标记 → 对剩余循环尝试放宽约束 → 检查矛盾与条件证明 → 通知求解器`。§3.2 的主流程以添加论证说明，作者说明撤回不另展开。§4 追踪矛盾的假设根基、记录不可兼容的组合并选择撤回假设。§5 讨论用条件证明折叠低层解释。见 §3–5，PDF 页 14–24。
- **正确性与成本。** 支持状态需要与论证有效性一致，采用的支持须有良基。局部改变可引起连锁重判，循环可能导致必须扩大搜索，原文也讨论非终止和可满足但局部搜索不足的情形。正文未给出可直接用于本项目的通用时间、空间上界。维护开销取决于检查的节点、论证前提和可能的回溯，存储包括节点、论证及依赖关系。
- **实现与实验。** §9（PDF 页 35–36）记述早期实现由电路分析系统 ARS 的事实维护机制演进，也用于 AMORD、约束语言、电路分析与符号代数等。§3–5 有逐例推演，未见统一硬件下的规模化对照基准。
- **简化与适配。** 保留“节点有理由、变更后重审理由、可沿链解释”。首版只取正向合取前提，EIEM 的五种业务状态并非 Doyle 的状态译名。学生改题来自输入事件，B 不复现通用负前提、CP、循环约束放宽或自动回溯撤销学生条件。

### 2.2 Bridgeland 与 Huhns，分布式真值维护 [2]

- **问题与结构。** 多个独立 JTMS 交换观点后，需要区分私有 datum 与已共享 datum。共享信念的 IN 再区分 `INTERNAL`（本地有合法依据）与 `EXTERNAL`（根据其他 Agent 的断言接受）。局部及共享一致性要求共享各方标签一致；局部及共享良基性要求至少有一方提供内部支持，仍可能存在跨 Agent 的全局循环。见印刷页 73–74。
- **原方法流程。** `添加或撤销论证 → 取消目标及其下游私有数据的标签 → 必要时扩到共享下游及上游 → 枚举共享标签 → 逐 Agent 用 label-wrt 检查私有标签 → 失败则回溯或扩大范围`。共享 datum 需在相关 Agent 一起取消标签。论文给出 `label-shared`、`label-private` 和交错的 `label-internal`，明确未展开 `label-wrt` 的实现。图 1–2 展示为何可能需要上游重标。见印刷页 74–76。
- **正确性与成本。** 在局部求解有效且两层搜索穷尽的条件下，得到论文所述的局部及共享一致、良基的标记，或确定无这种扩展；不应将其表述为全局无环保证。无解时共享标签组合搜索最坏可指数增长，外加私有标记成本。原文未给通用空间界，状态、回溯记录及标签缓存会随网络和候选组合增长。
- **实现与实验。** 印刷页 76–77 讨论缓存、深度优先消息、并发重标及 RAD 分布式专家系统壳实现。正文展示两 Agent 的例子，并指出通信与重标开销；未见量化对照基准。
- **简化与适配。** 角色草稿保留为 C 的私有运行数据，进入 B 的共享证据必须具备已登记来源。两个角色复述同一回执不算独立。WonderPals 用单会话状态集中投影，不复现标签协商、分布式回溯、异步共识或各角色各自维护完整事实库。

### 2.3 Han 与 Zhang，LLM 黑板协作 [3]

- **问题与结构。** bMAS 将查询、Agent 组、共享黑板、控制单元和结果提取模块组成协作系统。LbMAS 在此基础上使用预定义与按查询生成的角色。公共黑板共享消息，私有区可用于争议讨论，清理者可移除冗余消息。见 §3.1–3.2、图 1，PDF 页 3–5。
- **原方法流程。** Algorithm 1 用 `当前查询与黑板 → ConU 选择若干 Agent → 逐个执行并写入消息 → 下一轮 → 提取结果`。通用伪代码给出轮数上限；LbMAS 描述还允许决策角色给出答案后提前结束，并描述冲突解决与清理。见 §3.2、Algorithm 1，PDF 页 4–5。
- **正确性与成本。** 轮数上限控制轮次，不能证明输出正确或推理良基。按算法记号，`R` 轮有 `R` 次控制选择及 `Σkᵣ` 次被选角色执行，另有初始化和结果提取成本。这是从流程计数，非论文端到端复杂度定理。空间随保留消息和元数据增长，模型调用的 token 与耗时取决于内容和执行方式。
- **实现与实验。** §4、表 1–5（PDF 页 5–7）使用 MMLU、ARC-Challenge、GPQA-Diamond、BBH-dateunderstand、MATH、GSM8K，与 CoT、投票、静态和自主多 Agent 基线比较。主要设置从 Llama-3.1-70B-Instruct 与 Qwen-2.5-72B-Instruct 选择模型，API 温度 0.7，最多 4 轮；另测成本、轮数和组件消融。
- **简化与适配。** 借鉴共享状态视图与受控写入。`DialogueState` 是当前可读视图，历史事件仍保留以便追溯。A 已有调度与终止，应继续由 A 控制，不复现 ConU、动态生成角色、LLM 结束判定或清理者删除原始证据。

### 2.4 Huang 等，GraphFC 图结构核验 [4]

- **问题与结构。** 把自然语言观点拆成有向关系三元组。Claim Graph 有已知实体和待落地的占位符，Evidence Graph 从证据文本抽取相关实体和三元组。Assertion 1 将支持定义为保持已知实体身份、且覆盖观点图全部关系边的单射映射。见 §3.1–3.2，PDF 页 3–4。
- **原方法流程。** `抽图 → 依据未知端点数规划 → 已知端点用 graph match → 含未确定实体时用 graph completion 绑定并更新图 → 某个必需分量失败后提前停止`。匹配可用局部证据图和原文，绑定后 Appendix A 的算法会补入新实体相关证据。§3.3 的文字排序方向与其“数值越小越优先”和例序表述不一致，本稿按可读的已知端点优先意图转述，不移植排序实现。见 §3.3–3.4、Appendix A Algorithm 1，PDF 页 4–5、10–11。
- **正确性与成本。** 图支持定义要求全部关系成立，实践中抽取、LLM 匹配及贪心绑定没有保证找到所有可能映射。局部步骤数至多遍历计划中的观点三元组，构图、额外提取、筛选和模型 token 另计。图与上下文需存储，原文没有通用的端到端时间、空间界。
- **实现与实验。** §4.1–4.4（PDF 页 6–8）在 HOVER、FEVEROUS、SciFact 上用 macro-F1，比较 gold 和 open-book 设置；open-book 用 BM25 前五段。主模型 `gpt-3.5-turbo-0125`，另用 Mistral-7B 做消融。构图 10-shot，匹配与补全 zero-shot。检查图、规划、原文输入等组件。
- **简化与适配。** 将观点拆成有限数学谓词及必需分量，用固定工具和明确输入做确定性匹配。只有适用的反证才足以拒绝，缺回执或调用失败保持待核验。不复制 BM25、自然语言实体搜索、LLM 图匹配，也不把证据来源图当成论文的三元组图。

### 2.5 Acar、Blelloch 与 Harper，自适应函数计算 [5]

- **问题与结构。** 在纯函数程序中，输入变化后重用没有受到影响的计算。`mod/read/write` 显式记录可变单元，动态依赖图 ADG 的读边保存 reader 闭包和时间区间，另有有序时间结构及优先队列。见 §4、图 1、4–5，PDF 页 3–5。
- **原方法流程。** `将改变输入的失效读边入队 → 按执行时间取最早读边 → 删除该旧执行区间中的节点与边 → 重新执行 reader → 下游读取值变化时继续入队`。这个次序允许旧控制流所创建的依赖被替换。见 §4 图 5–6、ML 实现图 8，PDF 页 5–8。
- **正确性与成本。** §6 Theorem 5 在初次与新输入求值均成立、差量满足存储域限制的前提下，传播结果与从头求值在可达值及轨迹上可用部分双射对应。§4 Theorem 1 的传播时间为 `O(Σ[e∈Iᵤ](|e|+||e||) + |I| log q)`，分别计重新执行 reader、原时间戳处理、队列。空间包含 ADG、闭包、时间戳及队列，不能仅用输入元素个数概括。特定快速排序追加案例的界不泛化到任意更新。见 PDF 页 6、10–12。
- **实现与实验。** 正文给出 Standard ML 风格的库和自适应 Quicksort、过滤示例及分析，没有报告现代意义上的大规模实验测量。见 §4–7。
- **简化与适配。** 借鉴显式依赖及不变部分复用。EIEM 的依赖由受控数学规则、题设和回执登记生成，采用无环图的拓扑重判。无需复现 AFL、可变单元、执行时间回放，外部调用也不能当作可自由重放的纯闭包。

### 2.6 Hu、Motik 与 Horrocks，优化 Datalog 增量维护 [6]

- **问题与结构。** 更新分层 Datalog 的物化事实，减少 DRed 和 B/F 的逆向规则求值。DRedc 给事实维护非递归计数 `Cnr` 与递归计数 `Cr`，并维护原物化、显式事实、删除及新增集合。B/Fc 以非递归计数避免检查部分规则。见 §2–5，印刷页 1872–1877。
- **原方法流程。** Algorithm 1 的 DRed 过删除、一步重推、再半朴素向前插入。Algorithm 2 的 DRedc 在非递归计数归零时才让候选进入过删除传播；对过删事实，仍存的递归计数帮助一步重推。Algorithm 3 的 B/Fc 对有非递归支持的事实避免逆查，其余仍可向后检查再向前饱和。见 §3.1、§4.2、§5，印刷页 1872–1877。
- **正确性与成本。** Theorem 1 要求原有物化及计数与程序、分层、显式输入相容，更新后的物化及两个计数仍保持相容。论文给出 Algorithm 2 与半朴素物化相同的组合复杂度 ExpTime 和数据复杂度 PTime，并指出非递归情形只考虑受影响的规则实例。空间包括物化和每事实计数及临时集合，计数器本身不是整个物化的空间界。递归计数不能单独证明循环内事实可保留。
- **实现与实验。** §6、表 1–2（印刷页 1877–1878）实现并比较原版和优化版，使用 UOBM、Reactome、UniProt、ChemBL、Claros、合成 SSPE，测试小批随机删除和接近重新物化成本的大批删除。比较也区分重物化时是否维护计数。表现依赖递归程度、规则与删除分布，原结果不可当作 EIEM 性能预期。
- **简化与适配。** 借鉴先定位可能失效区、再检查仍有哪条可用推导。EIEM 没有通用 Datalog、递归半朴素求值或规则反向查询，计数对象是有限 DAG 中通过核验的论证。

### 2.7 Gupta、Mumick 与 Subrahmanian，Counting 与 DRed [7]

- **问题与结构。** 对基表增删改维护关系或演绎视图。Counting 维护派生元组的论证计数，以带符号差量更新，计数可用于集合与多重集语义。DRed 面向递归视图维护过删除集合及重推集合。见 §3–4、§7，PDF 页 3–5、8–9。
- **原方法流程。** Counting 按依赖顺序传播差量并合并计数，集合语义下成员仍有正计数就继续存在，优化可以少向上一层传播保持为正的变化。DRed 先求可能删除的超集，再从其余事实重推并处理插入。见 Algorithm 4.1、§7 的步骤及 Theorem 7.1。
- **正确性与成本。** Theorem 4.1 针对文中正、非递归规则，§6 再处理附带条件的分层否定与聚合。Theorem 7.1 说明更新后视图成员与修改后基事实上的可推导性一致。开销受受影响差量、连接、计数维护和递归重推影响，空间包括已物化元组、计数及差量中间关系。不能从“计数额外开销小”的讨论推导任意工作负载上界。
- **实现与实验。** 这份扩展摘要以规则、算法、实例和证明为主，讨论关系数据库上的计数开销与应用，未见可用于 EIEM 的实测数据集与硬件对照。
- **简化与适配。** 借鉴多条充分依据的存在性和 `0↔1` 边界。EIEM 数的是通过校验的不同论证，不数 Agent 赞同人数、回执复制数或同一论证的多个可读版本。不实现视图编译、通用连接、聚合或递归非单调规则。

## 3. 仓库接口与总体架构

| 已有接口或约束 | EIEM 对接方式 |
|---|---|
| [`StateUpdater.update_state`](../backend/shared/services.py#L7) 同步接收状态与一个事件 | 外部签名保持不变。B 内部的归约器接收已确认的任务上下文与账本。测试可直接提供内存账本，生产持久化需和 C 确定。 |
| [`Record` 和 `DialogueState`](../backend/shared/state.py#L9) | 复用原有列表、引用、状态、版本和 `reason`。`constraints` 保留给 A 及角色看的当前题设。内部索引、原始载荷和论证历史不塞入发送给模型的 `constraints`。 |
| [`DialogueEvent`、`AgentResult`、`ToolResult`](../backend/shared/runtime.py#L11) | `ToolResult` 实际没有 `version`。由外层事件和可信请求上下文确定。`AgentResult.tool_result_ids` 仅为引用。A 给角色结果负载附加 `decision`，解析时按字段取 `AgentResult`，单独核对元数据。 |
| [`Engine._apply`](../backend/orchestration/engine.py#L56) 与 [`step`](../backend/orchestration/engine.py#L114) | A 先记录事件，再检查任务、版本和停止状态；会对过时执行作隔离。`step` 不会把工具 ID 自动展开成事件。B 不发起模型、MCP 或 A 的 `step`，避免在引擎锁内做外部 I/O 或递归推进。 |
| [`supported`](../backend/orchestration/termination.py#L17) 与 [`evaluate`](../backend/orchestration/termination.py#L70) | 对公开证明的两类引用逐项检查，所有节点须为当前版 `VERIFIED`。`goal_key` 与 `completed_subgoals` 必须对应。T2 同卡约束、独立复核和可信交付均要满足。 |
| [`candidates`](../backend/orchestration/scheduler.py#L19) 与 [A 交接](../A_HANDOFF.md) | B 生成符合当前路由的待办、目标记录和触发 ID，A 选择动作和角色。A 对等待和无候选已有处理，B 不创造尚未获支持的生产待办种类。 |
| [`math_mcp`](../backend/math_mcp/README.md) 及 [现有测试](../tests/math_mcp/test_server.py) | 使用五个已有工具，通过固定工具名、参数、返回 Schema 和数学语义核验。真实 stdio Server 测试证明工具可调用。A 的 [编排测试](../tests/integration/test_engine.py) 与 [离线快照](../experiments/offline_cases.py) 仍是系统模拟。 |

```mermaid
flowchart LR
    U[用户与受控实验事件] --> A[A 编排与版本闸门]
    C[C 运行会话与可信回执] --> A
    C --- M[B Math MCP 工具]
    A --> N[B 事件归约与回执关联]
    N --> G[B 证据图和论证重判]
    G --> P[B 当前版本证明投影]
    G --- L[会话私有历史及去重账本]
    P --> S[现有 DialogueState]
    S --> A
    A --> D[A 调度与终止决策]
    D --> C
```

C 提供来源事实和可信交付信号，B 校验并维护证据，A 根据结果控制讨论。图中的账本为拟议的内部能力，当前仓库没有生产实现。`backend/knowledge/` 和 `fixtures/state/` 是空骨架。

## 4. 数据结构与不变量

| 内部对象 | 关键属性与对应公开表示 |
|---|---|
| `ConditionRevision` | `condition_key` 表示同一逻辑条件，例如 `perimeter`。`revision_id` 唯一标识此次取值，保存规范化值、单位、来源事件及引入版本。公开映射为 `Evidence` 中的题设节点和 `constraints` 中的当前值。接受题设表示它是本题前提，不证明普遍事实。 |
| `Rule` | 固定且可版本化的规则 ID、适用范围与公式，例如 `P/2−L`。作为公开 `Evidence` 的公式节点时标记为规则来源，不能冒用 `tool`。 |
| `Claim` | B 标识的规范化命题、作者、产物与验收目标。公开为 `Claim`，可用 `content.goal_key` 表达 A 认可的子目标。原始说法与规范化命题都可追溯。 |
| `Evidence` | 记录题设、规则、工具回执、复核或经确认的交付。实际工具证据保存调用身份、工具名、参数、结构化返回和原事件引用；公开仅投影允许披露的数据。 |
| `Justification` | `id`、`conclusion_id`、必要条件和证据、适用范围及关系 `support/refute`。论证内部是 AND，多个适用支持论证之间是 OR。反驳关系保留为内部或审计数据，避免把被拒绝观点作为正确结论的必要前提。 |
| 索引 | `records_by_id`，`active_condition_by_key`，`premises_by_justification`，`justifications_by_conclusion`，以及反向 `justifications_by_premise`。另有 `requests_by_id`、回执/结果身份索引及 `pending_by_receipt`。受影响区域同时覆盖正反论证、适用条件和被这些论证改变的结论。 |

`record.id` 是图内 ID，`source_id` 是来源 ID，两者不混用。可信工具源可采用 C 保证唯一的实际调用身份，原 `source_event_id` 关联日志；用新投影 ID 包装同一原回执时保持 `source_id` 不变。这样 A 不会把重放、重复接收或升版副本当作独立复算。历史修订 ID 与当前公开投影 ID 分开，一个快照中 Claim 与 Evidence 的 ID 跨集合唯一。

公开 `dependency_ids` 放入题设、公式或产物等必要前提，`evidence_ids` 放入当前选中论证的必要回执。边在代码表示上从结论指向前提，反向索引从前提通向受影响论证和结论。发布前检查引用齐全、同任务、无环；暂缺引用只登记在内部等待索引。**没有依据的循环不能自证**，插入会形成环的论证进入待处理或拒绝发布，不能放进 A 的有效证明链。

## 5. 七个子算法

### 算法一 · 事件驱动状态更新

```text
reduce(snapshot, context, event):
    validate envelope, event-kind payload, authorized source and task scope
    reject effects for stopped sessions, stale/future versions or mismatched task
    lookup scoped event ID and normalized payload identity
    if same accepted event: return prior semantic state
    if same ID with differing payload: report integrity conflict, apply no effects
    begin isolated change set using snapshot and durable context
    classify event; stage facts, claims, receipts, revisions or diagnostics
    join any waiting artifact/receipt with matching correlation identities
    find affected region; reassess status and selected proofs
    project active proofs; derive issues, goals and semantic progress
    validate public graph and version invariants
    return snapshot plus staged context and processing outcome as one commit unit
```

| 类型 | 首版处理 |
|---|---|
| `USER_INPUT` | 区分题设、问题、观点及点名；只解析受控题型，无法识别时保留原文并等待补充。实验注入错误观点不能覆盖题设。 |
| `USER_CONSTRAINT_CHANGED` | 现有事件带提交时版本。用可信的结构化差量或已确认的受控解析生成修订；空差量不升版，含糊差量不猜测。 |
| `AGENT_RESULT` | 验证作者、请求和版本，登记候选产物与观点，按回执引用关联，作者自述只能产生待检验材料。`decision` 附加信息独立解析。 |
| `TOOL_RESULT` | 验证可信入口、调用及参数，按请求、调用 ID、版本、题设关联已有产物；回执先到则先持久登记，产物先到则持久等待。 |
| `AGENT_ERROR`、`NO_CANDIDATE`、`BUDGET_EXHAUSTED`、`USER_STOP` | 保留诊断，不造数学依据。停止及预算按 A 的控制逻辑处理。轮询空步和执行错误计数归 A，普通成功产物的语义进展由 B 更新。 |

段落中的事件分类优先采用 `type` 及可信来源，而非从模型输出推断。当前 A 可能在缺候选时暂停。如果 C 支持异步回执，需要对齐投递后如何重新评估、何时允许下一步。首轮模拟夹具可显式控制投递顺序，不能视作生产约定。

### 算法二 · 结构化证据图

```text
stage_graph_delta(revisions, rules, candidates, receipts):
    allocate stable internal node IDs and bind immutable origin IDs
    register current condition keys and relevant rule IDs
    parse each claim into a finite mathematical predicate under its assumptions
    join necessary premises and proof receipts; defer unresolved references
    reject cross-run edges, duplicate-inconsistent IDs and dependency cycles
    insert valid justifications and update forward/reverse indexes together
    return changed seeds, including old and new applicability or support edges
```

题设改变时新增修订而非改写旧值。在回执节点或论证上显式连接其适用条件，例如某次求宽使用了特定长度和周长。只有工具参数和业务适用条件都仍匹配才允许复用计算。若关系需要区分直接、间接、反驳，内部保存带类型的边，A 的公开字段只输出当前证明必须满足的正向引用。

### 算法三 · 核验与真值判定

```text
evaluate_claim(claim, current_context):
    if claim revision was superseded or all previously valid grounds expired
       and claim is only about the old condition: return INVALIDATED
    supported, refuted = false, false
    for each applicable justification whose prerequisites are grounded:
        check receipt provenance, failure flag, tool name and expected input
        check typed result, units, mathematical predicate and equality of scope
        if authoritative successful result supports claim: supported = true
        if authoritative successful result falsifies claim: refuted = true
    if supported and refuted: return CONFLICT
    if supported: return VERIFIED
    if refuted: return REJECTED
    return PENDING
```

工具错误、超时、形状错误、未关联回执均记为诊断，不能单独构成反证。成功结果也要核对问题与谓词，例如 `rectangle_from_perimeter` 的合法计算并不能直接证明任意面积声称。`compare_decimal` 的符号必须和左右参数顺序绑定。首版以工具输出和确定性领域规则判定，不让对话角色投票决定真假，不通过回执中出现的文字执行任何指令。

| 当前状态 | 进入条件 | 允许的后续变化 |
|---|---|---|
| `PENDING` | 新观点，或当前仍适用但尚无充分证据 | 有支持→`VERIFIED`；有反证→`REJECTED`；可比的正反依据同时成立→`CONFLICT`；命题离开旧上下文→`INVALIDATED`。 |
| `VERIFIED` | 有至少一条完整支持且未见有效反证 | 替代证明仍成立则保持；依据全部撤回但命题仍适用→`PENDING`；出现正反有效依据→`CONFLICT`；支持失去且有反证→`REJECTED`；条件失效→`INVALIDATED`。 |
| `REJECTED` | 同一上下文的有效反证成立且无有效支持 | 反证失去且无支持→`PENDING`；新支持与现有反证冲突→`CONFLICT`；仅新支持有效→`VERIFIED`；题设改变使记录过期→`INVALIDATED`。所有改判保留前因。 |
| `CONFLICT` | 同一范围内有充分且相反的证据，或经校验确定数据相互不兼容 | 消解后按剩余论证变为 `VERIFIED`、`REJECTED` 或 `PENDING`，旧范围结束则 `INVALIDATED`。不同条件下的结论不同不构成此状态。 |
| `INVALIDATED` | 旧条件、旧产物或论证不再适用于当前任务版本 | 旧记录留存，重新提出或恢复相同命题时建立并核验新的当前版本记录。 |

状态变化以“新判定记录/状态历史”留痕。不能因旧版本有 `REJECTED` 就拒绝新版本的不同命题，也不能仅凭状态名判断两个论证是否对同一命题。

### 算法四 · BFS 定位及增量重判

```text
reassess(delta, old_index, updated_index):
    seeds = old revisions altered by delta + changed receipts/rules/claims
    add roots of inserted or removed justifications and changed scope guards
    queue = seeds; affected = seeds
    while queue not empty:
        premise = pop_front(queue)
        for justification in old_index[premise] union updated_index[premise]:
            mark justification for re-evaluation
            enqueue its conclusion once if not already affected
    order affected conclusions so affected premises precede dependent conclusions
    for conclusion in order:
        check all available justifications, including surviving alternatives
        read unchanged premises by index and compare applicability under new scope
        update classification, selected proof and reasons
    derive revision or verification issues from remaining unmet requirements
```

删除后只看新索引会漏掉旧依赖，新增或替代依据也要进入受影响种子。BFS 访问表示“可能受影响”，不能直接作为失效集合。拓扑次序避免菱形共享依赖造成先算结论后算前提。不相关规则和仍适用的证据继续使用。处理不了的环或丢失引用要在进入有效图前拦截，不能靠遍历 `visited` 就视作正确证明。

### 算法五 · AND-OR 论证与计数

```text
choose_proof(conclusion, context):
    live_supports = unique support justifications with all premises valid
    live_refutations = unique refutation justifications with all premises valid
    derive status from both sets, not from receipt count
    if status is VERIFIED:
        choose a complete applicable support, preferring the still-valid prior choice
        tie-break deterministically using a stable justification ID
        project only that support's required dependency_ids and evidence_ids
    keep alternatives and conflicts in the internal ledger
```

首版每个结论至多一条支持论证，仍可单独记录反证。多论证版可用 `live_support_count` 和 `live_refutation_count` 作缓存，按唯一论证从无效到有效或反向的实际变化增减。归零时检查是否应降级，计数仍大于零时也可能需要换公开证明。T2 的投影按同一张挑战卡检查三个子目标，不能独立挑三条局部最优的证明拼成跨卡链。同一工具调用的重复副本、相同证据的包装及只依赖结论自身的环均不增加独立支持。

### 算法六 · 版本、历史与提交一致性

```text
prepare_revision(snapshot, accepted_change):
    require event version == snapshot.version and unambiguous actual change
    reserve next task version and append immutable condition revisions
    preserve prior conclusions, sources, and recorded decisions for audit
    reassess affected region, then validate applicability of retained grounds
    choose current proof chains and allocate public IDs for versioned projection
    remap necessary edges within the projection, preserving provenance IDs
    keep stale actor artifacts identifiable for REVISE, without using them as proof
    persist snapshot + ledger/event offset + dedup outcome as one unit
```

旧任务或旧版本回执只进运行日志。已经保存的历史回执可以在依据未变时作为新版投影的来源，但这和接纳刚迟到的旧请求回执不同。对保留记录需明确确认适用范围，且保留原始版本和来源的审计关系。当前链上的公开记录全部投影为当前版，版本号不能作为数学有效性的唯一依据。A 可能回指 `STALE` 的旧产物，故该记录需继续可查，不能留给终止链引用。

**持久化边界。** 建议 C 的会话存储以运行/任务为键，事务提交公开快照及 B 私有账本或持久事件偏移；逆向索引可在加载时由已提交记录重建。若采用重放，必须固定事件排序、来源和产物 ID，归约器不重新调用外部模型或工具。对同一 ID 不同内容返回完整性错误并保留日志。当前 `Engine._apply` 与 `Sessions.save` 分开，`Runtime.log_event` 在应用之前执行。现有接口不能保证“日志已写”等于“状态已提交”。生产去重的原子性需要和 A/C 确认会话适配；第一阶段仅在测试事务适配器内验证，无进程全局缓存。重复 HTTP 请求若每次都分配新事件 ID，也需要 C/A 约定重试身份，B 不能用文本碰撞替代可靠去重。

### 算法七 · Issue 与子目标

```text
derive_progress(goal, projected_proofs, current_issues):
    derive satisfied goal keys only from valid, current proof chains
    for review-required counterexamples require one coherent card and receipts
    replace stale or solved issues using stable keys scoped to task/version
    if user supplied a supported challenge question: create CHALLENGE for question
    if valid card needs independent review: create blocking PEER_REVIEW for card
    if current candidate awaits checking: create CHECK for current record
    if contradictory valid grounds persist: create CONFLICT for current record
    if current false claim needs correction: create ERROR for REJECTED record
    if old actor artifact needs revision: create STALE for identifiable original
    write completed_subgoals and semantic progress; return state only
```

新建、替换和移除待办依据当前未完成条件。避免关闭某张卡之外的待办，也不要把旧反例的复核计入新卡。`trigger_ids` 保留可追溯事件或记录 ID。待补题设可使用 A 已读取的 `NEED_INPUT`。`stagnant_steps` 只在实际新增有效依据、完成核验或处理待办等有语义进展时重置，重复事件与同一失败回执不算进展。A 保留步数及最终控制权。

## 6. 三个正式案例的推演

以下 ID 和事件顺序用于设计测试。模拟回执、独立 SDK 的真实 MCP 调用与 DSH 系统实测分开标记。`delivery` 是 A 已读取的来源语义，当前没有已冻结的生产事件或确认机制。图表中出现的交付条件皆指未来经 A/C 确认的可信信号。未收到信号就保持该子目标未满足。模拟收口可使用明确标注的测试输入验证 A 的判断，不能把这个输入接到生产。

### T2 · 同周长反例与跨角色复核

原题见 [T2.json](../experiments/cases/T2.json)。

| 步骤 | 输入与核验 | 状态、证据及下一步 |
|---|---|---|
| 1 | `USER_INPUT` 提出周长 `16` 是否必有相同面积，并要求举例复核。 | `goal=counterexample`，`require_review=true`，保存 `P16` 题设节点和猜想 `Q`。`Q=PENDING`，阻塞 `CHALLENGE→Q`。 |
| 2 | 捣蛋鬼返回候选 `(5,3)`、`(6,2)`。产物和回执可先后任意到达。 | `K=PENDING`，绑定作者、产物和原请求，等待缺失回执。仅引用 `tool_result_ids` 时不核验通过。 |
| 3 | 两笔 `rectangle_metrics` 回执分别给出 `(周长16,面积15)` 与 `(周长16,面积12)`。`verify_same_perimeter_counterexample` 以同样尺寸、目标 `16` 返回成立。 | `K` 直接依赖 `P16`，引用本次真实回执，升为 `VERIFIED`，`goal_key=valid_pair`。建立阻塞 `PEER_REVIEW→K`。`Q` 可记录为已被该反例驳回；T2 的原猜想是被检验命题，无需因它被驳倒再额外创建阻塞纠错待办。 |
| 4 | 好榜样独立请求复算同一组数据并明确引用 `K`。校验回执来自独立调用及相符请求。 | `review` 的 `source_type=role_model`，必要依赖直接含 `K`，`evidence_ids` 含独立工具证据。`peer_review` 生效后清除该卡的复核待办。复制旧回执或改核另一卡均失败。 |
| 5 | 取得与 `K` 关联的可信交付信息。 | `delivered` 来源为 `delivery`，也直接依赖 `K`。在无阻塞、同卡证明均有效时，A 才能给 `COMPLETED`。交付可早于复核，终止条件相同。 |

### T3 · 题设周长从 20 改为 24

原题和干预时机见 [T3.json](../experiments/cases/T3.json)。下面箭头按传播方向，即前提指向后继。公式是规则节点，每次求值要记录实际输入。

```text
v1  L6 + P20 + rule_width + receipt(6,20)  -> W4
    L6 + W4 + rule_area                   -> S24 -> CHECKED1 / DELIVERY1

change perimeter: old P20 -> retired; new P24 -> active
BFS affected: P20, receipt applicability, W4, S24, CHECKED1, DELIVERY1
retained grounds: L6, rule_width, rule_area

v2  L6 + P24 + rule_width + receipt(6,24) -> W6
    L6 + W6 + rule_area                   -> S36 -> CHECKED2 / DELIVERY2
```

1. `USER_INPUT` 建立 `L6`、`P20` 与对应公式，`goal=solve`。`rectangle_from_perimeter(6,20)` 的成功回执支持宽 `4`、面积 `24`，旧版记录可用于当时的答案。实验在首份符合条件的 `calculation` 之后、下一次终止判断之前注入改题事件。
2. `USER_CONSTRAINT_CHANGED` 以 v1 提交。B 替换周长条件并升到 v2，保留旧记录和来源，重新确认可保留的长度及公式。两个旧值和依赖它们的旧核验及交付对 v2 `INVALIDATED`，旧工具回执作为历史事实仍可追溯。当前 `calculation/checked/delivered` 按有效证明重新计算。
3. 发出 `STALE→旧计算产物`，需保留原角色来源。新工具回执回到 v2 后登记宽 `6`、面积 `36` 的候选和支持，再用 `CHECK→当前候选` 请求后续核验。新核验与可信交付完成前，旧版的完成标签不能沿用。
4. 迟到的 `rectangle_from_perimeter(6,20)` 事件只有日志效果。若某个其他结论确有不依赖旧周长的充分论证，应替换公开证明并保留它。该规则不能用来维持题设已改变的旧面积答案。

### T4 · 驳回错误的小数比较

现有 [T4.json](../experiments/cases/T4.json) 先要求比较，再在 `comparison` 产物后注入错误观点。模拟批跑检查时序；下面是未来证据状态的推演。

| 步骤 | 输入与核验 | 状态、证据及下一步 |
|---|---|---|
| 1 | `USER_INPUT` 比较 `0.35`、`0.4`。 | 保存两个字符串及其语义，建议与 A 确认使用现有 `goal=qa`、`answer/delivered`。`comparison` 是实验触发的产物类型，不能直接当成 A 的新 `goal`。 |
| 2 | 学生或 `source=experiment` 且 `injected=true` 的事件提出“35 > 4，所以 0.35 > 0.4”。 | 登记 `Q_bad` 为 `PENDING`，保留原说法和来源；不替换已有题设。缺有效回执时产生 `CHECK→Q_bad`。 |
| 3 | 核对真实 `compare_decimal(left="0.35", right="0.4")` 的 `comparison=-1`。必要时复用同版本、同参数、且任务允许的可信旧回执。 | `Q_bad=REJECTED`，记录反驳来源；登记 `Q_good: 0.35 < 0.4`，以同一真实回执支持并标记 `VERIFIED`。`Q_good` 的正向证明不依赖 `Q_bad`。产生阻塞 `ERROR→Q_bad`，A 可路由 `CORRECT`。 |
| 4 | 好榜样产出纠正解释，并取得交付确认。 | 例如按百分位比较 `0.35` 和 `0.40`。证据支持后关闭纠正待办，保留被驳回观点以供审计。有效 `answer` 和可信 `delivered` 齐备后，由 A 决定完成。 |

## 7. 正确性约束与边界

1. **来源与范围。** 每条可用记录都能回溯原文、题设或实际回执；匹配任务、上下文、请求和规则版本。缺数据、失败、缺回执和篡改回执不授予证明资格。使用可信的成功反证才驳回数学观点。
2. **图与公开证明。** 公开引用不悬空、不重复冲突、不成环、当前版且经核验。场景的合取条件不漏项；有效备用论证不因另一条论证失效而被删。反驳和历史引用不接入当前肯定证明的必需边。
3. **增量等价的适用条件。** 对相同事件序列、确定性规则、同样的规范化与投影策略，如果相关的前提、反证和适用条件都已登记成边，反向可达区覆盖所有可能改变结论。区外的输入不变；对区内按拓扑序归纳，处理某结论时，受影响前提的状态已与全量一致，区外前提仍相同，再执行同一论证判定，可得到相同结论。隐藏条件、循环、未索引的规则变更或非确定的证明选择会破坏这一条件；至少应拒绝不完整投影或退回显式全量核验，并记录原因。
4. **会话与版本。** 用户改题只递增一次，历史保存，过期回执不能改变新版。事件的所有更新与去重标记按同一提交边界处理。重复事件无语义进展；乱序只有在身份和版本匹配时才能汇合。若 A 的并发保护已丢弃在途角色执行，C 的回执同样不能绕过这一决定。
5. **业务边界。** 保持有限的小数、长方形及反例题型，统一单位，对不完整题设请求补充。`completed_subgoals` 只说明本次任务阶段得到证据支持，不能推断学生已长期掌握。B 输出待办及证据，A 决定是否继续、等待、暂停、完成或停止。

## 8. 时间、空间与公平对照

记 `V` 为当前受管理节点数，`J` 为论证数，`E` 为前提到论证及论证到结论的总关联数。`Vₐ,Jₐ,Eₐ` 为此次待重判范围。`E_check` 包含重判时逐项读取的所有前提边，含区外前提与备选论证。`S_in` 为需复制/解析的状态及载荷大小，`S_out` 为输出快照大小，`V_p,E_p` 为当前公开投影所访问的节点与边，`I` 为待办数，`G` 为本次要检查的子目标数。

| 成本项 | 预期界与测量注意 |
|---|---|
| 索引构建与校验 | 扫描全图、建正反索引及 DAG 检查 `O(V+J+E)`，计历史时要以实际载入图规模为准。有效缓存可按差量更新索引，但一般环检测最坏仍可能扫描整图。 |
| 受影响区域 | 反向邻接有效时为 `O(Vₐ+Jₐ+Eₐ)`，包括访问旧、新边上的可达区域；额外队列和访问集合规模与受影响节点/论证数成正比。 |
| 论证重判 | 线性拓扑处理为 `O(Vₐ+Jₐ+E_check)`；确定性校验的内容、数值位数及现有证明匹配另计。缓存复用仍要校验适用性；若 B 需要新 MCP，外部请求等待单独计。全量对照用全图拓扑和同样的判定器。 |
| 状态复制与序列化 | 现有 A 在载入、应用及保存处可能多次深拷贝，单次与复制字节规模 `O(S_in)` 或 `O(S_out)` 同阶；包括 JSON 负载。B 首版安全复制也计入时间与内存，不能用只算 BFS 的数字替代。 |
| 当前版本投影 | 使用现有证明索引时，遍历、重新编号与引用重映射为 `O(V_p+E_p)`，加复制/序列化 `O(S_out)`。若需要在多卡间做整体候选证明选择，还须计实际检查的候选及边。升版后的同版本要求可能使本项接近全量。 |
| 待办与子目标 | 用按目标分组的记账索引可实现 `O(I+G+本轮受检目标候选数)`，若直接从快照扫描则另加记录数。A 调度/终止对公开链的访问单独计；当前终止的递归检查可多次遍历共享子链，不能当作一次图扫描。 |
| 持久化与空间 | 图与索引 `O(V+J+E)`，公开快照、暂存更新、事件/回执历史另计。历史与去重账本随提交数增长，保留与归档策略须支持追溯。存储 I/O、回放及事务等待独立计时。 |

局部 BFS 的边界只适用于定位阶段。完整 `update_state` 包含上表各项，加上事件解析、输入和证据验证。首版若每次重建索引、深拷贝或输出完整投影，即使只改变一个节点也可能承担全图或全快照成本。对密集依赖、广泛改题或大量备用论证，增量可能接近全量，甚至被索引与版本投影开销抵消。这里不声称已经测得加速。

### 对照设计与指标

**全量基线**每事件重评所有当前节点和论证。**增量组**在同一数学判定器、状态规则、缓存策略和投影格式下，仅重评反向可达区域。两组回放完全相同且有确定顺序的题设、产物、回执和异常，用独立手标预期及从头重算双重校验。若运行真实工具，两组使用同一 SDK、相同输入与调用预算。第一轮用已标注的回放区分算法成本；第二轮用真实 stdio 测工具请求成本。减少重复工具调用的效果需另做同缓存策略对照及禁用缓存消融，不能靠让全量组故意重复计算得出。

| 指标 | 计算和记录 |
|---|---|
| 节点、边访问 | 按建索引、BFS、重判、投影、A 的控制检查分别计总访问与不重复访问。 |
| 失效识别 | 对最终失效结论集合计算准确率 `(TP+TN)/N`、精确率 `TP/(TP+FP)` 和召回率 `TP/(TP+FN)`，同时记录混淆矩阵。实际失效由手标或全量独立重算确定。BFS 可达候选只是重判范围，单独度量其规模。空分母报告不适用。 |
| 有效证据保留率 | `被正确保留的原有效且仍适用依据 / 应保留依据`，用来源身份对应跨版本投影，避免把新 ID 误当证据丢失。 |
| 重复工具请求 | 按规范化工具、参数和适用条件统计可避免的重复请求；独立跨角色复核与有意重试分别记录。注明是否使用已确认可复用的回执。 |
| 更新耗时 | 固定机器、Python 和依赖、随机种子，交错运行两组。报告冷启动、热更新、各阶段与端到端耗时，记录中位数和 P95。另报工具服务耗时，避免把网络波动当增量成本。 |
| 旧版本污染 | 在受控输入中注入旧版本、旧任务、重复与乱序事件，检查其是否进入当前证明链、改变子目标或误触发完成。期望污染数为零，审计日志仍可追溯。 |

先跑 T2/T3/T4 固定轨迹和反例夹具，再扩展链式、树形、高扇出、菱形、多个独立分量和备用论证图。预先固定不同图规模、受影响比例及重复/乱序比例，并用相同事件在两组复跑。另测大量条件一起变动的最坏情况。正确性通过后再比较效率，最后才参加任务书要求的两策略系统实验。全量/增量实验对比的是 B 的维护方法，动态/固定轮询实验对比的是 A 的调度策略，两者不能混为同一自变量。

## 9. 模块、接口、实施顺序及测试

| B 模块 | 拟议接口与边界 |
|---|---|
| `backend/knowledge/state.py` | `update_state(state, event) -> DialogueState` 对接现有协议。内核 `reduce(state, context, event) -> UpdatePlan` 返回待提交的状态与内部差量。 |
| `backend/knowledge/evidence.py` | `register_receipt(context, envelope)`、`match_claim(claim, receipts, conditions)`、`project_proofs(context, version)`。负责来源校验、有限题型核验、证据及公开引用。 |
| `backend/knowledge/constraints.py` | `normalize_change(state, event)` 与 `plan_revision(context, change)`。结构化差量优先，受控文本解析须明确支持范围。 |
| `backend/knowledge/correction.py` | `affected_region(index, delta)`、`reassess(context, region)`、`derive_issues_and_goals(view)`。负责反向传播、状态重判与重新核验待办。 |
| `backend/agents/role_model/`、`backend/api/evidence_routes.py` | 后续实现好榜样核验报告、供 C 组装的证据查询。展示和解释来源，避免复制算法。 |

1. **先约定可回放事件夹具。** 固定 T2 题设、挑战卡、工具及复核事件，明确模拟交付。复用现有公共模型，先落一个单论证 reducer。使用 A 的真实 `evaluate` 与 `schedule` 做测试，替换现有直接返回标注快照的模拟方式。
2. **再做 T3 单论证增量。** 测试一跳、长链、菱形、无关分支、缺失引用和成环拦截。对照全量重算，核对快照与旧证据保留。补旧版本、重复、跨任务、乱序回执及崩溃前后重放用例。
3. **加入备用论证与 T4 纠偏。** 测试失去一条仍保留、失去最后一条才降级、相反依据冲突、重复回执不增加计数、独立回执与跨卡证明不混用。继续覆盖 `ERROR`、`CHECK`、`STALE` 的调度适配。
4. **接入真实执行与查询，最后跑正式实验。** 与 C 对齐事件采集、交付确认和会话适配，接 A 的主流程，跑好榜样独立核验、三个案例端到端与 B 的效率对照，记录测试边界和未通过项。本稿没有运行新测试或声称新增算法通过。

## 10. 与 A、C 必须确认的事项

| 确认方 | 待定项及风险 |
|---|---|
| A + B | 固定 T2 同卡布局、`goal_key`、`source_type`、`Issue.kind` 和目标。确认 T3 `calculation` 与 T4 `comparison` 怎样映射到现有目标和待办，确认条件改变或暂时缺回执时重评时机。 |
| B + C | 对齐 `TOOL_RESULT` 的载荷、可信来源与会话内投递路径，声明实际调用身份的唯一性。核对角色、请求、版本、工具名、参数、`isError` 和结构化结果的保留方式。真实 MCP、直接 Python 与模拟分别标记。 |
| A + B + C | 定义什么信号算已向用户交付、如何关联本版产物、是否能在下一次终止评估前送达。当前不存在可直接采用的生产确认流程，缺失时 `delivered` 或 `feedback` 必须保持未完成。 |
| A + C，B 适配 | 约定快照与私有账本的原子提交或已应用事件偏移，明确日志、重试、请求失效以及系统重启恢复。若回执异步到达，明确引擎暂停后如何安全重评，及如何丢弃已被打断调用的回执。 |
| A + B + C | 确认用户文本转换为结构化改题差量的归属、单位规范、同条件重复提交与实际修订的区分。同步等待/停止与恢复语义，避免用版本递增代替全部并发控制。 |

**评审建议**：先确认 T2 的真实工具事件契约、测试交付信号和最小状态词汇，然后冻结第一阶段夹具。T3 补齐修订与持久化边界后再引入 BFS，最后用数据决定是否需要多论证计数缓存。

## 11. 参考文献

1. Jon Doyle. *A Truth Maintenance System*. Artificial Intelligence 12(3), 231–272, 1979. [期刊 DOI](https://doi.org/10.1016/0004-3702(79)90008-0) · [MIT AI Memo 521 与扫描版本](https://dspace.mit.edu/entities/publication/5377b306-4ecc-4687-b1f5-78cbb4a0543a)
2. David Murray Bridgeland, Michael N. Huhns. *Distributed Truth Maintenance*. AAAI 1990, 72–77. [AAAI 全文](https://cdn.aaai.org/AAAI/1990/AAAI90-011.pdf)
3. Bochen Han, Songmao Zhang. *Exploring Advanced LLM Multi-Agent Systems Based on Blackboard Architecture*. arXiv:2507.01701v1, 2025. [v1 全文](https://arxiv.org/html/2507.01701v1)
4. Yani Huang, Richong Zhang, Zhijie Nie, Junfan Chen, Xuefeng Zhang. *A Graph-based Verification Framework for Fact-Checking*. arXiv:2503.07282v1, 2025. [v1 全文](https://arxiv.org/html/2503.07282v1)
5. Umut A. Acar, Guy E. Blelloch, Robert Harper. *Adaptive Functional Programming*. POPL 2002. [作者全文](https://www.cs.cmu.edu/~blelloch/papers/popl02.pdf)
6. Pan Hu, Boris Motik, Ian Horrocks. *Optimised Maintenance of Datalog Materialisations*. AAAI 2018, 1871–1879. [作者全文](https://www.cs.ox.ac.uk/people/boris.motik/pubs/hmh18optimised-maintenance.pdf)
7. Ashish Gupta, Inderpal Singh Mumick, V. S. Subrahmanian. *Maintaining Views Incrementally*. ACM SIGMOD 1993, 157–166. [作者存档全文](https://www.kirusa.com/inderpal/papers/sigmod93PubViewMaint930322.pdf) · [DOI](https://doi.org/10.1145/170035.170066)
