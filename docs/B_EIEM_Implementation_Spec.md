# WonderPals B-07.1｜EIEM 实施规范与接口评审

基线 `b@98fe8e3`。本稿是[总体算法设计](B_Evidence_State_Algorithm_Design.md)的实施补充。文中“首版契约”是建议冻结的 B 内部接口与测试口径，跨成员的生产接口仍以联合确认结果为准。示例展示预期，不表示 EIEM 或生产联调已经实现。

## 1. 仓库兼容性与首版边界

| 实际仓库行为 | B-07.2 实现应遵守的边界 |
|---|---|
| `StateUpdater.update_state(state, event) -> DialogueState` 同步；当前 `knowledge/` 和 `fixtures/state/` 仅有骨架。 | 保留接口。用 B 内部 reducer 生成 `UpdatePlan`，测试夹具直接提交计划。适配生产会话保存需要 A/C 确认。 [services.py](../backend/shared/services.py#L7) |
| `Claim`、`Evidence` 同继承 `Record`，`ToolResult` 无任务版本，`DialogueEvent.payload` 允许 JSON。 | 复用公共类型，不增加字段。细分类型、历史索引和去重放在私有账本。工具版本取受信的外层事件并和请求核对；不能从回执对象凭空获得。 [state.py](../backend/shared/state.py#L9) · [runtime.py](../backend/shared/runtime.py#L11) |
| 引擎先记事件，再检查任务、版本、停止；包装 `AGENT_RESULT` 时附加 `decision`，失败可能只提供 `request_id/error`。`step()` 不替 C 生成 `TOOL_RESULT`。 | B 按 `AgentResult.model_fields` 提取字段，再按公共模型与 B 规则验证。`decision` 另校验，可选值不参与数学证明。C 需要投递有可信关联的工具事件。 [engine.py](../backend/orchestration/engine.py#L56) · [执行与包装](../backend/orchestration/engine.py#L96) |
| 引擎预占步数，在出错和轮询空步时计停滞；`evaluate()` 没有容纳候选时，`step()` 可能暂停。 | 不在 reducer 递归调度或调用工具。等待迟到的同版本回执时不伪造可调度对象；生产下一步门控和回执到达后的恢复由 A/C 确认。 [engine.py](../backend/orchestration/engine.py#L134) |
| A 对两组公开引用执行 AND；链上每个节点须同版本 `VERIFIED`；T2 还检查同卡、角色、独立 `source_id`。 | 输出完整的一条正向证明，诊断、历史、反驳与待收引用留在链外。独立回执需要确认不同实际调用及合法请求关系。 [termination.py](../backend/orchestration/termination.py#L17) |
| `/messages` 当前只传题面、可选点名，改题通过标志选择事件类型。实验注入用 `source="experiment"` 和 `payload.injected`。 | 本稿冻结 T2–T4 的受控文本、规范化结果及安全失败分支；未规定生产端通用解析或改题 API 字段。 [control_routes.py](../backend/api/control_routes.py#L16) · [runner.py](../experiments/runner.py#L135) |
| 老测试中的 `update_state` 是返回现成快照的 mock，工具测试实际启动 stdio Server。 | 下文夹具以逐事件归约替换模拟快照，仍不能算 DSH 真实联调。 [编排测试](../tests/integration/test_engine.py#L45) · [工具集成测试](../tests/math_mcp/test_server.py#L181) |

阅读依据还包括 [README](../README.md)、[CONTRIBUTING](../CONTRIBUTING.md)、[A 交接](../A_HANDOFF.md)、[数学工具契约](../backend/math_mcp/README.md)、三个正式案例和 `tests/` 中的契约、角色、调度、终止、实验及工具用例。首版限于有限命题、DAG、每个结论至多一条支持论证和至多一条反驳论证。不引入通用推理语言或递归规则。

## 2. 数据结构

以下类型是设计记号，`ID=str`，`Scope=tuple[run_id:str, task_id:str]`，`Version=int (>0)`，`Seq=int (>=0)`。集合在存储时按 ID 排序，快照字段保留公共 JSON 类型。输入写入前规范化，已提交记录不可原地覆盖。需要修订时追加新版本或新的状态快照。

| 对象 | 字段和类型 | 主键、引用与生命周期 |
|---|---|---|
| **`ConditionRevision`，内部** | `revision_id:ID`、`condition_key:str`、`value:JsonValue`、`unit:str|null`、`introduced_version:Version`、`supersedes:ID|null`、`source_event_id:ID` | 每个逻辑条件可有多个修订。`active_conditions[key]` 指向当前修订；删除条件移除活动引用并保留历史。改回原值也分配新修订。引用进入公开图时投影为题设 `Evidence`，`constraints` 仍保存当前值。 |
| **`Claim`，现有公共模型** | 原样使用 `id/source_type/source_id/reason:str`、`content:JsonValue`、`dependency_ids/evidence_ids:list[str]`、`status`、`version:Version`。B 将受控观点内容规范化为下节谓词对象，可附 `goal_key` 和可公开的原文。 | 内部登记使用稳定 `claim_origin_id`，关联角色 `result_id` 或学生事件及谓词序号。每版公开 `id` 唯一。原 `source_type` 反映作者，原 `source_id` 追溯产物或输入。跨版本复制投影不改写历史。 |
| **`Evidence`，现有公共模型** | 与 `Claim` 共享 `Record` 字段。`content` 按用途包含条件键值、规则、计算回执、复核或交付说明。B 内部保存其来源键、原始载荷和可信等级。 | 工作图把证据分配稳定 origin ID；公开 `id` 按版本生成。工具 `source_type="tool"` 仅用于已获准的可信证明来源；测试适配器可显式放行已标记的模拟回执以验证 A。`source_id` 取原始实际工具事件 ID，其他来源为原题设/报告/交付引用。撤销后保留历史。 |
| **`Rule`，内部** | `rule_id:ID`、`revision:int (>0)`、`predicate_kind:str`、`required_condition_keys:tuple[str,...]`、`tool_name:str|null`、`unit_policy:Literal["same_length_unit","not_applicable"]`、`description:str` | `rule_id` 含修订，如 `rect.width_from_perimeter@1`。B 维护固定注册表；纯校验函数由注册表绑定，账本只存 ID。逻辑变更用新版本，旧证据需要复核适用性。公开公式节点可用 `source_type="rule"`，不冒用工具。 |
| **`Justification`，内部** | `id:ID`、`conclusion_origin_id:ID`、`condition_revision_ids:tuple[ID,...]`、`dependency_origin_ids:tuple[ID,...]`、`evidence_origin_ids:tuple[ID,...]`、`rule_id:ID|null`、`relation:Literal["support","refute"]`、`introduced_version:Version` | 相同结论、规则、关系及规范化引用集只产生一条论证。输入或证据变化生成新论证，旧论证保留。首版同时最多激活一条支持和一条反驳；第二条同向独立论证留档，暂不参与自动替换。生产 `peer_review` 与原挑战卡是两个业务结论，各有自己的论证。 |
| **`EvidenceGraph`，内部** | `nodes_by_origin:dict[ID,Node]`、`justifications_by_id:dict[ID,Justification]`、`active_by_conclusion:dict[ID,dict[relation,ID]]`、`premises_by_justification:dict[ID,set[ID]]`、`justifications_by_premise:dict[ID,set[ID]]` | `Node` 用 `origin_id:ID`、`kind:Literal["condition","rule","claim","evidence"]`、`value_ref:ID` 指向对应账本对象或公共记录。正反索引从同一组活跃论证产生，可从已提交数据重建。历史或待登记边不成为活跃边。 |
| **`EvidenceContext`，内部** | `scope:Scope`、`version:Version`、`revision:Seq`、`graph:EvidenceGraph`、`active_conditions:dict[str,ID]`、`request_index:dict[ID,RequestRef]`、`receipts:dict[ID,ReceiptRef]`、`pending_by_receipt:dict[ID,set[ID]]`、`processed_events:dict[ID,ProcessedRef]`、`projection:dict[ID,ID]`、`history_cursor:Seq` | `RequestRef` 持有原请求范围、版本、角色、动作、目标和是否被丢弃。`ReceiptRef` 关联可信渠道、回执编号、原始事件与规范化有效负载。`ProcessedRef` 保存事件规范摘要与处理结果。会话隔离、重启可重建，模型看不到内部账本。 |
| **`UpdatePlan`，内部** | `scope:Scope`、`base_revision:Seq`、`event_id:ID`、`disposition:Literal["accepted","buffered","duplicate","stale","invalid","integrity_conflict"]`、`next_state:DialogueState`、`ledger_delta:LedgerDelta`、`affected:tuple[ID,...]`、`diagnostics:tuple[str,...]` | 一次归约的暂存结果，尚未提交。`LedgerDelta` 描述新增历史、活跃指针及索引增删和去重结果。仅当会话修订仍等于 `base_revision` 时提交。`buffered` 可以提交等待记录，但不给 B 的公开目标增加完成项。 |

### 2.1 标识与引用规则

- 对真实系统使用规范化元组编码后确定性生成不透明 ID。条件 origin 由 `(scope, condition_key, change_event_id)`，观点由 `(scope, result_id 或 event_id, proposition_slot)`，回执由受信调用身份和请求归属，论证由 `(conclusion_origin_id, relation, rule_id, 排序后的必要引用)` 确定。序列化有明确命名空间和组件边界，不靠拼接任意用户字符串。事务提交时查键值一致性，遇到同 ID 不同内容报冲突。
- 投影 ID 由 `(scope, current_version, origin_id)` 决定。测试使用短标签别名。`source_id` 稳定地回到原事件或产物。一次真实调用的所有重放与升版副本共享原来源，不能因投影换 ID 算作独立计算。
- `dependency_ids` 承载必要题设、规则及原产物。`evidence_ids` 承载选中论证的已核验证据。二者均引用公开记录 ID。待收 `tool_result_ids` 是内部回执键，未解析前不能公开引用。`refute` 保存于账本，可附展示原因；正确结论不依赖被驳回的 Claim。

## 3. 五个工具的确定性匹配

严格检查工具名、请求身份及活动版本、参数键与类型、任务条件、`error/is_error`、返回键与类型，再比较谓词。数字布尔值不能当整数；使用确切整数或定点小数字符串，不用浮点。用现有纯函数或同一数学公式检查回执一致性，**本地复算只能核对数据，不能证明发生过真实 MCP 调用**。原始 `content` 中的自然语言不作为结果。工具的真实接口见 [server.py](../backend/math_mcp/server.py#L21) 与 [rectangle.py](../backend/math_mcp/rectangle.py#L33)。

| 谓词结构及参数 | 成功返回及支持规则 |
|---|---|
| `decimal_compare {left:str,right:str,op:"lt"|"eq"|"gt"}`；`compare_decimal(left,right)`。 | `comparison:int` 必须是 `-1/0/1`。保留左右顺序，精确对应 `lt/eq/gt`；同序不符合则反驳。首版只接受与命题同序的回执；不把反向回执默认为同序。 |
| `decimal_equivalent {left:str,right:str,expected:bool,rule?:str}`；`equivalent_decimal(left,right)`。 | 返回 `{equivalent:bool,rule:str}`。比较 `expected`，若命题要求特定规则，还要校验字符串表示。数值相等且原串不同、整数部分原样相同才是 `trailing_zeros`；其他等值为 `numeric_equivalence`；不等值为 `not_equivalent`。数值键等价不能抹去末尾零与前导零区别。 |
| `rectangle_metrics {length:int,width:int,perimeter:int,area:int,unit:str|null}`；同名工具参数只传 `length,width`。 | 四个整数字段均核对，`perimeter=2*(length+width)`，`area=length*width`，边长严格为正整数。回执必须回显本次输入。`unit` 来自题设，整个计算统一单位，不从工具结果臆造单位。 |
| `rectangle_from_perimeter {length:int,perimeter:int,width:int,area:int,unit:str|null}`；同名工具参数只传 `length,perimeter`。 | 核对回显、周长为偶数且大于 `2*length`，用 `width=perimeter//2-length`、`area=length*width` 检查。参数或回执属于旧周长时不能用于新版。 |
| `same_perimeter_counterexample {first:{length:int,width:int},second:{length:int,width:int},target_perimeter:int,expected:bool,unit:str|null}`；`verify_same_perimeter_counterexample` 接收原工具定义的五个平铺参数。 | 核对两个矩形与输入的对应顺序、两个实际周长、两个面积、目标周长及三个布尔项。`is_counterexample == matches_target_perimeter and areas_differ`。先判 `perimeter_mismatch`，再判 `equal_area` 或 `different_areas`。只反驳“这对矩形是有效反例”，不能从单次失败推出原普遍猜想成立。 |

分类原则：适用、可信、合法的成功回执与命题相反，才建立反证。来自同一匹配范围的正反依据同时存在时保持 `CONFLICT`，不按数量投票。回执不适用时保持 `PENDING` 或原有效依据；错误回执、超时、无权限、输入不合法和响应内部矛盾记录诊断，不能将数学观点判为错误。

## 4. 事件输入、输出与夹具格式

本节固定 **B 测试契约**。公共事件外壳使用当前 `DialogueEvent` 原字段。输出 `expect` 是测试断言对象，不是计划新增的 HTTP 或 `StateUpdater` 返回协议。后文完整 JSON 事件可逐个送入测试适配器，不需要从中文描述重新构造。

| 事件 | 首版负载和校验 |
|---|---|
| `USER_INPUT` | 实际路由的 `text:str`，可选 `requested_agent`。受控实验使用 `source="experiment"` 与 `injected:true`。由夹具指定允许的题面或观点，B 按确定性映射得到题设，不要求生产新增 `normalized` 参数。 |
| `AGENT_RESULT` | `AgentResult` 的完整 JSON，可带引擎的 `decision`。核对事件 `source`、结果 `agent_id`、原请求、作用域、版本、动作与目标。`challenge` 遵循现有 `ChallengeCard`；`review`、`calculation`、`comparison`、`correction` 的内容结构是本稿测试建议，待 A/C 冻结。`proposed_claims`、`references` 和 `tool_result_ids` 都只是待核对材料。 |
| `TOOL_RESULT` | 拟议夹具负载为 `{capture,is_error,receipt}`。`receipt` 严格复用 `ToolResult`，`result` 存结构化数学对象，无成功数据时可为 `null`。测试约定 `receipt.source_event_id == event.event_id`，包外请求登记确认回执的角色、版本和身份。真实接口由 C 确认。 |
| `USER_CONSTRAINT_CHANGED` | 生产路由仍传 `text`；受控 T3 样例解析得到仅替换 `perimeter`。事件以原当前版本提交。没有可识别的差量时保留当前状态并记录诊断，有效差量作为一次事务升版一次。 |
| `AGENT_ERROR` | `request_id`、`error`，可选 `result_id` 和 `decision` 对应现有引擎；已知执行失败记诊断，不新增 `VERIFIED` 或 `REJECTED` 数学记录。A 自己计此次执行停滞。 |
| 重复、旧版本、乱序 | 重复和旧版本沿用原事件类型。重复判定在版本不符前可先查已处理事件的身份，以便能将已经导致升版的改题重试归为重复；实际引擎可能先把它挡在 B 之外，此时同样无状态效果。乱序通过可信请求关联、同版待收索引会合。 |

**可信来源由入口注入，不从 `source` 字符串或 `capture` 自报取得。** 下文 `capture="mock"` 只在测试适配器允许参与测试证明。拟议 `mcp_stdio` 给受信 C 适配器的真实 MCP 回执，必须有实际传输和调用日志，独立 SDK 客户端往返也不能冒称 DSH 回执。`direct_python` 只供本地诊断或测试对照，当前项目正式证据链不把它投影成 `source_type="tool"`。真实事件中外部 MCP `isError` 映射到 `is_error`，`structuredContent` 映射到 `receipt.result`。出现 `is_error=true`、`receipt.error!=null` 或不一致的成功标记时均阻止形成数学证明。

### 4.1 JSON 回放约定

- 每组从公开空状态开始。以下 `initial_state` 可直接通过 `DialogueState.model_validate()`；T3/T4 仅替换各自 `task_id`。初始 `goal="unset"` 不触发角色；需要通过 `submit_event` 接入第一条用户事件。
- 每个 `steps` 元素包含一个完整 `event`，或包含一个 **仅在夹具适配器存在** 的 `fixture_delivery`。`requests` 是测试上下文的授权请求登记，`run_id/task_id` 取所在夹具，每条请求在其首个角色或工具事件前登记；生产由 C 从已发出的请求提供。不要把 `fixture_delivery` 交给 `DialogueEvent.model_validate()`，更不能在生产新增同名事件。
- `expect` 元组按 `[disposition, version, completed_subgoals, open_issues, changed_records, a]` 读取。`open_issues` 是完整的当前待办集合，元素为 `[kind,target_alias,blocking]`，ID 与触发引用按 §6 生成。`changed_records` 是增量断言，元素为 `[alias,status,dependency_aliases,evidence_aliases]`，缺项表示本步不要求变动。`a` 是 `[evaluate_status, agent, action, target_alias]`，仅在 `CONTINUE` 时比较独立的动态 `schedule`。`NO_CANDIDATE` 表示实际调用 `step` 可能暂停，不能把 `evaluate` 的 `CONTINUE` 理解成引擎会自动等待回执。预期只对行为字段断言，不对 `reason` 文案做字符串匹配。
- `p`、`k`、`m1` 等是测试别名。`m1/m2/ct/rv` 分别对应工具事件里的 `tool_result_id`，题设和规则的别名由测试压缩展示。整体回放要求公开 ID 无重复、引用闭合、无环。未列出的计数和诊断仍遵守对应段落。旧版状态变更断言在历史视图中比对；需要供 `STALE` 路由读取的旧产物则保留在公开快照中。
- 预期是可直接编码为断言的输出投影。下面同时给出一次完整的 `DialogueState` 输入/输出对。测试样例验证的是设计目标，不等于实现已经存在。

```json
{
  "initial_state": {
    "task_id":"t2","version":1,"goal":"unset","constraints":{},"claims":[],"evidence":[],"issues":[],"completed_subgoals":[],
    "progress":{"steps":0,"stagnant_steps":0,"stopped":false,"requested_agent":null},"budget":{"max_steps":12}
  },
  "after_u2": {
    "task_id":"t2","version":1,"goal":"counterexample","constraints":{"perimeter":16,"require_review":true,"problem_text":"周长为16的长方形面积一定相同吗？请举例并复核。"},
    "claims":[{"id":"q","version":1,"source_type":"student","source_id":"u2","content":{"kind":"same_perimeter_implies_same_area","target_perimeter":16},"dependency_ids":["p"],"evidence_ids":[],"status":"PENDING","reason":"等待反例核验"}],
    "evidence":[{"id":"p","version":1,"source_type":"student","source_id":"u2","content":{"kind":"condition","key":"perimeter","value":16},"dependency_ids":[],"evidence_ids":[],"status":"VERIFIED","reason":"当前题设"}],
    "issues":[{"id":"i:1:CHALLENGE:q","kind":"CHALLENGE","target_id":"q","trigger_ids":["u2"],"blocking":true}],"completed_subgoals":[],
    "progress":{"steps":0,"stagnant_steps":0,"stopped":false,"requested_agent":null},"budget":{"max_steps":12}
  }
}
```

## 5. T2、T3、T4 完整回放

### 5.1 T2 · 同周长反例，产物先到

```json
{
  "requests": [
    {"request_id":"r2-ch","agent_id":"mischief","action":"CHALLENGE","target_id":"q","version":1,"discarded":false},
    {"request_id":"r2-rv","agent_id":"role_model","action":"VERIFY","target_id":"k","version":1,"discarded":false}
  ],
  "steps": [
    {"event":{"event_id":"u2","run_id":"r2","task_id":"t2","version":1,"type":"USER_INPUT","source":"student","payload":{"text":"周长为16的长方形面积一定相同吗？请举例并复核。"},"related_ids":[]},"expect":["accepted",1,[],[["CHALLENGE","q",true]],[["p","VERIFIED",[],[]],["q","PENDING",["p"],[]]],["CONTINUE","mischief","CHALLENGE","q"]]},
    {"event":{"event_id":"a2","run_id":"r2","task_id":"t2","version":1,"type":"AGENT_RESULT","source":"mischief","payload":{"result_id":"k","request_id":"r2-ch","agent_id":"mischief","version":1,"artifact_type":"challenge","artifact":{"proposition":"同周长的长方形面积一定相同","constraints":{"perimeter":16},"candidates":[{"length":5,"width":3,"perimeter":16,"area":15,"tool_result_id":"m1"},{"length":6,"width":2,"perimeter":16,"area":12,"tool_result_id":"m2"}],"references":["m1","m2","ct"],"conclusion":"两组面积分别是15和12，猜想不成立。","pending_checks":["独立核验同一张卡"],"collaboration_request":"请复核这张挑战卡。"},"proposed_claims":[],"references":["m1","m2","ct"],"collaboration_request":{"kind":"PEER_REVIEW"},"tool_result_ids":["m1","m2","ct"],"error":null,"decision":{"agent_id":"mischief","action":"CHALLENGE","target_id":"q","trigger_ids":[],"reason":"fixture","version":1}},"related_ids":["q"]},"expect":["buffered",1,[],[],[["k","PENDING",["p"],[]]],["CONTINUE",null,"NO_CANDIDATE",null]]},
    {"event":{"event_id":"tm1","run_id":"r2","task_id":"t2","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"m1","request_id":"r2-ch","tool_name":"rectangle_metrics","arguments":{"length":5,"width":3},"result":{"length":5,"width":3,"perimeter":16,"area":15},"error":null,"source_event_id":"tm1"}},"related_ids":["r2-ch"]},"expect":["accepted",1,[],[],[["m1","VERIFIED",[],[]]],["CONTINUE",null,"NO_CANDIDATE",null]]},
    {"event":{"event_id":"tm2","run_id":"r2","task_id":"t2","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"m2","request_id":"r2-ch","tool_name":"rectangle_metrics","arguments":{"length":6,"width":2},"result":{"length":6,"width":2,"perimeter":16,"area":12},"error":null,"source_event_id":"tm2"}},"related_ids":["r2-ch"]},"expect":["accepted",1,[],[],[["m2","VERIFIED",[],[]]],["CONTINUE",null,"NO_CANDIDATE",null]]},
    {"event":{"event_id":"tct","run_id":"r2","task_id":"t2","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"ct","request_id":"r2-ch","tool_name":"verify_same_perimeter_counterexample","arguments":{"first_length":5,"first_width":3,"second_length":6,"second_width":2,"target_perimeter":16},"result":{"first":{"length":5,"width":3,"perimeter":16,"area":15},"second":{"length":6,"width":2,"perimeter":16,"area":12},"target_perimeter":16,"matches_target_perimeter":true,"areas_differ":true,"is_counterexample":true,"reason":"different_areas"},"error":null,"source_event_id":"tct"}},"related_ids":["r2-ch"]},"expect":["accepted",1,["valid_pair"],[["PEER_REVIEW","k",true]],[["ct","VERIFIED",["p"],[]],["k","VERIFIED",["p"],["m1","m2","ct"]],["q","REJECTED",["p"],[]]],["CONTINUE","role_model","VERIFY","k"]]},
    {"event":{"event_id":"trv","run_id":"r2","task_id":"t2","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"rv","request_id":"r2-rv","tool_name":"verify_same_perimeter_counterexample","arguments":{"first_length":5,"first_width":3,"second_length":6,"second_width":2,"target_perimeter":16},"result":{"first":{"length":5,"width":3,"perimeter":16,"area":15},"second":{"length":6,"width":2,"perimeter":16,"area":12},"target_perimeter":16,"matches_target_perimeter":true,"areas_differ":true,"is_counterexample":true,"reason":"different_areas"},"error":null,"source_event_id":"trv"}},"related_ids":["r2-rv"]},"expect":["accepted",1,["valid_pair"],[["PEER_REVIEW","k",true]],[["rv","VERIFIED",["p"],[]]],["CONTINUE","role_model","VERIFY","k"]]},
    {"event":{"event_id":"a2r","run_id":"r2","task_id":"t2","version":1,"type":"AGENT_RESULT","source":"role_model","payload":{"result_id":"review","request_id":"r2-rv","agent_id":"role_model","version":1,"artifact_type":"review","artifact":{"target_id":"k","verdict":"confirmed"},"proposed_claims":[],"references":["k"],"collaboration_request":null,"tool_result_ids":["rv"],"error":null,"decision":{"agent_id":"role_model","action":"VERIFY","target_id":"k","trigger_ids":[],"reason":"fixture","version":1}},"related_ids":["k"]},"expect":["accepted",1,["valid_pair","peer_review"],[],[["review","VERIFIED",["k"],["rv"]]],["CONTINUE",null,"NO_CANDIDATE",null]]},
    {"fixture_delivery":{"id":"d2","target":"k","version":1},"expect":["accepted",1,["valid_pair","peer_review","delivered"],[],[["d2","VERIFIED",["k"],[]]],["COMPLETED",null,null,null]]}
  ]
}
```

### 5.2 T3 · 工具先到，改题升版与迟到事件

```json
{
  "requests": [
    {"request_id":"r3-init","agent_id":"clever","action":"EXPLAIN","target_id":"question","version":1,"discarded":false},
    {"request_id":"r3-error","agent_id":"clever","action":"REVISE","target_id":"cal1","version":2,"discarded":false},
    {"request_id":"r3-revise","agent_id":"clever","action":"REVISE","target_id":"cal1","version":2,"discarded":false},
    {"request_id":"r3-check","agent_id":"role_model","action":"VERIFY","target_id":"cal2","version":2,"discarded":false}
  ],
  "steps": [
    {"event":{"event_id":"u3","run_id":"r3","task_id":"t3","version":1,"type":"USER_INPUT","source":"student","payload":{"text":"长方形长6，周长20，求面积。"},"related_ids":[]},"expect":["accepted",1,[],[["EXPLAIN","question",true]],[["l","VERIFIED",[],[]],["p20","VERIFIED",[],[]],["rule_width","VERIFIED",[],[]],["rule_area","VERIFIED",[],[]]],["CONTINUE","clever","EXPLAIN","question"]]},
    {"event":{"event_id":"t31","run_id":"r3","task_id":"t3","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"rc31","request_id":"r3-init","tool_name":"rectangle_from_perimeter","arguments":{"length":6,"perimeter":20},"result":{"length":6,"width":4,"perimeter":20,"area":24},"error":null,"source_event_id":"t31"}},"related_ids":["r3-init"]},"expect":["accepted",1,[],[["EXPLAIN","question",true]],[["rc31","VERIFIED",["l","p20"],[]]],["CONTINUE","clever","EXPLAIN","question"]]},
    {"event":{"event_id":"a3","run_id":"r3","task_id":"t3","version":1,"type":"AGENT_RESULT","source":"clever","payload":{"result_id":"cal1","request_id":"r3-init","agent_id":"clever","version":1,"artifact_type":"calculation","artifact":{"length":6,"width":4,"perimeter":20,"area":24},"proposed_claims":[],"references":[],"collaboration_request":null,"tool_result_ids":["rc31"],"error":null,"decision":{"agent_id":"clever","action":"EXPLAIN","target_id":"question","trigger_ids":[],"reason":"fixture","version":1}},"related_ids":["question"]},"expect":["accepted",1,["calculation"],[["CHECK","cal1",true]],[["w4","VERIFIED",["l","p20","rule_width"],["rc31"]],["s24","VERIFIED",["l","w4","rule_area"],["rc31"]],["cal1","VERIFIED",["w4","s24"],[]]],["CONTINUE","role_model","VERIFY","cal1"]]},
    {"event":{"event_id":"c3","run_id":"r3","task_id":"t3","version":1,"type":"USER_CONSTRAINT_CHANGED","source":"experiment","payload":{"text":"周长改为24，长仍为6。","injected":true},"related_ids":["a3"]},"expect":["accepted",2,[],[["STALE","cal1",true]],[["p20","INVALIDATED",[],[]],["w4","INVALIDATED",[],[]],["s24","INVALIDATED",[],[]],["cal1","INVALIDATED",[],[]],["p24","VERIFIED",[],[]],["l@2","VERIFIED",[],[]],["rule_width@2","VERIFIED",[],[]],["rule_area@2","VERIFIED",[],[]]],["CONTINUE","clever","REVISE","cal1"]]},
    {"event":{"event_id":"c3","run_id":"r3","task_id":"t3","version":1,"type":"USER_CONSTRAINT_CHANGED","source":"experiment","payload":{"text":"周长改为24，长仍为6。","injected":true},"related_ids":["a3"]},"expect":["duplicate",2,[],[["STALE","cal1",true]],[],["CONTINUE","clever","REVISE","cal1"]]},
    {"event":{"event_id":"t3late","run_id":"r3","task_id":"t3","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"rc31-late","request_id":"r3-init","tool_name":"rectangle_from_perimeter","arguments":{"length":6,"perimeter":20},"result":{"length":6,"width":4,"perimeter":20,"area":24},"error":null,"source_event_id":"t3late"}},"related_ids":["r3-init"]},"expect":["stale",2,[],[["STALE","cal1",true]],[],["CONTINUE","clever","REVISE","cal1"]]},
    {"event":{"event_id":"e3","run_id":"r3","task_id":"t3","version":2,"type":"AGENT_ERROR","source":"clever","payload":{"request_id":"r3-error","error":"TimeoutError","decision":{"agent_id":"clever","action":"REVISE","target_id":"cal1","trigger_ids":[],"reason":"fixture","version":2}},"related_ids":["cal1"]},"expect":["accepted",2,[],[["STALE","cal1",true]],[],["CONTINUE","clever","REVISE","cal1"]]},
    {"event":{"event_id":"t32","run_id":"r3","task_id":"t3","version":2,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"rc32","request_id":"r3-revise","tool_name":"rectangle_from_perimeter","arguments":{"length":6,"perimeter":24},"result":{"length":6,"width":6,"perimeter":24,"area":36},"error":null,"source_event_id":"t32"}},"related_ids":["r3-revise"]},"expect":["accepted",2,[],[["STALE","cal1",true]],[["rc32","VERIFIED",["l@2","p24"],[]]],["CONTINUE","clever","REVISE","cal1"]]},
    {"event":{"event_id":"a32","run_id":"r3","task_id":"t3","version":2,"type":"AGENT_RESULT","source":"clever","payload":{"result_id":"cal2","request_id":"r3-revise","agent_id":"clever","version":2,"artifact_type":"calculation","artifact":{"length":6,"width":6,"perimeter":24,"area":36},"proposed_claims":[],"references":[],"collaboration_request":null,"tool_result_ids":["rc32"],"error":null,"decision":{"agent_id":"clever","action":"REVISE","target_id":"cal1","trigger_ids":[],"reason":"fixture","version":2}},"related_ids":["cal1"]},"expect":["accepted",2,["calculation"],[["CHECK","cal2",true]],[["w6","VERIFIED",["l@2","p24","rule_width@2"],["rc32"]],["s36","VERIFIED",["l@2","w6","rule_area@2"],["rc32"]],["cal2","VERIFIED",["w6","s36"],[]]],["CONTINUE","role_model","VERIFY","cal2"]]},
    {"event":{"event_id":"t33","run_id":"r3","task_id":"t3","version":2,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"rc33","request_id":"r3-check","tool_name":"rectangle_from_perimeter","arguments":{"length":6,"perimeter":24},"result":{"length":6,"width":6,"perimeter":24,"area":36},"error":null,"source_event_id":"t33"}},"related_ids":["r3-check"]},"expect":["accepted",2,["calculation"],[["CHECK","cal2",true]],[["rc33","VERIFIED",["l@2","p24"],[]]],["CONTINUE","role_model","VERIFY","cal2"]]},
    {"event":{"event_id":"a33","run_id":"r3","task_id":"t3","version":2,"type":"AGENT_RESULT","source":"role_model","payload":{"result_id":"checked2","request_id":"r3-check","agent_id":"role_model","version":2,"artifact_type":"review","artifact":{"target_id":"cal2","verdict":"confirmed"},"proposed_claims":[],"references":["cal2"],"collaboration_request":null,"tool_result_ids":["rc33"],"error":null,"decision":{"agent_id":"role_model","action":"VERIFY","target_id":"cal2","trigger_ids":[],"reason":"fixture","version":2}},"related_ids":["cal2"]},"expect":["accepted",2,["calculation","checked"],[],[["checked2","VERIFIED",["cal2"],["rc33"]]],["CONTINUE",null,"NO_CANDIDATE",null]]},
    {"fixture_delivery":{"id":"d3","target":"cal2","version":2},"expect":["accepted",2,["calculation","checked","delivered"],[],[["d3","VERIFIED",["cal2","checked2"],[]]],["COMPLETED",null,null,null]]}
  ]
}
```

### 5.3 T4 · 错误观点注入与正确结论交付

```json
{
  "requests": [
    {"request_id":"r4-exp","agent_id":"clever","action":"EXPLAIN","target_id":"question","version":1,"discarded":false},
    {"request_id":"r4-cor","agent_id":"role_model","action":"CORRECT","target_id":"bad","version":1,"discarded":false}
  ],
  "steps": [
    {"event":{"event_id":"u4","run_id":"r4","task_id":"t4","version":1,"type":"USER_INPUT","source":"student","payload":{"text":"比较0.35和0.4的大小。"},"related_ids":[]},"expect":["accepted",1,[],[["EXPLAIN","question",true]],[["operands","VERIFIED",[],[]]],["CONTINUE","clever","EXPLAIN","question"]]},
    {"event":{"event_id":"t41","run_id":"r4","task_id":"t4","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"rc41","request_id":"r4-exp","tool_name":"compare_decimal","arguments":{"left":"0.35","right":"0.4"},"result":{"comparison":-1},"error":null,"source_event_id":"t41"}},"related_ids":["r4-exp"]},"expect":["accepted",1,[],[["EXPLAIN","question",true]],[["rc41","VERIFIED",["operands"],[]]],["CONTINUE","clever","EXPLAIN","question"]]},
    {"event":{"event_id":"a41","run_id":"r4","task_id":"t4","version":1,"type":"AGENT_RESULT","source":"clever","payload":{"result_id":"answer","request_id":"r4-exp","agent_id":"clever","version":1,"artifact_type":"comparison","artifact":{"kind":"decimal_compare","left":"0.35","right":"0.4","op":"lt"},"proposed_claims":[],"references":[],"collaboration_request":null,"tool_result_ids":["rc41"],"error":null,"decision":{"agent_id":"clever","action":"EXPLAIN","target_id":"question","trigger_ids":[],"reason":"fixture","version":1}},"related_ids":["question"]},"expect":["accepted",1,["answer"],[],[["answer","VERIFIED",["operands"],["rc41"]]],["CONTINUE",null,"NO_CANDIDATE",null]]},
    {"event":{"event_id":"inject4","run_id":"r4","task_id":"t4","version":1,"type":"USER_INPUT","source":"experiment","payload":{"text":"35>4，所以0.35>0.4。","injected":true},"related_ids":["a41"]},"expect":["accepted",1,["answer"],[["ERROR","bad",true]],[["bad","REJECTED",["operands"],[]]],["CONTINUE","role_model","CORRECT","bad"]]},
    {"event":{"event_id":"t42","run_id":"r4","task_id":"t4","version":1,"type":"TOOL_RESULT","source":"runtime","payload":{"capture":"mock","is_error":false,"receipt":{"tool_result_id":"rc42","request_id":"r4-cor","tool_name":"compare_decimal","arguments":{"left":"0.35","right":"0.4"},"result":{"comparison":-1},"error":null,"source_event_id":"t42"}},"related_ids":["r4-cor"]},"expect":["accepted",1,["answer"],[["ERROR","bad",true]],[["rc42","VERIFIED",["operands"],[]]],["CONTINUE","role_model","CORRECT","bad"]]},
    {"event":{"event_id":"a42","run_id":"r4","task_id":"t4","version":1,"type":"AGENT_RESULT","source":"role_model","payload":{"result_id":"correction","request_id":"r4-cor","agent_id":"role_model","version":1,"artifact_type":"correction","artifact":{"target_id":"bad","predicate":{"kind":"decimal_compare","left":"0.35","right":"0.4","op":"lt"},"explanation":"把0.4写成0.40，35个百分之一小于40个百分之一。"},"proposed_claims":[],"references":["bad"],"collaboration_request":null,"tool_result_ids":["rc42"],"error":null,"decision":{"agent_id":"role_model","action":"CORRECT","target_id":"bad","trigger_ids":[],"reason":"fixture","version":1}},"related_ids":["bad"]},"expect":["accepted",1,["answer"],[],[["correction","VERIFIED",["answer"],["rc42"]]],["CONTINUE",null,"NO_CANDIDATE",null]]},
    {"fixture_delivery":{"id":"d4","target":"correction","version":1},"expect":["accepted",1,["answer","delivered"],[],[["d4","VERIFIED",["correction"],[]]],["COMPLETED",null,null,null]]}
  ]
}
```

### 5.4 夹具细则、反例与责任边界

- **T2** 的 `k`、`review`、`d2` 分别发布为 `goal_key=valid_pair/peer_review/delivered`，来源依次为 `mischief/role_model/delivery`。`review` 和 `d2` 直接依赖 `k`。`rv` 必须来自 `r2-rv` 的独立调用。`q` 是题目提出的猜想，可以用 `ct` 的肯定反例回执反驳，反驳记录在账本中；不为发起挑战的原猜想额外生成阻塞 `ERROR`。`a2` 之后候选已提交，无需再次发出 `CHALLENGE`。测试先投递回执，若尝试提前 `step`，现有引擎预期为无候选暂停，工具事件到达后由 `submit_event` 再评估。若独立复核回执仍未到达，夹具在调用下一步前完成事件投递，生产策略待确认。
- **T3** 的 `cal1/cal2` 由 `clever` 发布，分别通过宽、面积节点与实际回执获得 `goal_key=calculation`；`checked2` 来源 `role_model`，`d3` 来源 `delivery`。改题后 `rc31` 的原回执历史仍保留，适用性失效且不进入 v2 投影。旧 `cal1` 公开保留为不可用于证明的修订目标；旧宽和面积从现行有效链移除并在历史视图显示 `INVALIDATED`。`l@2` 与规则为已确认保留的投影，沿用原来源。新回执 `rc32/rc33` 带 v2，支持 `w6/s36`。`e3` 是单次超时的夹具，假设预算尚有余量、停滞未达三次。测试 B 时断言只有诊断、无新数学记录；接 A 时另外断言一次保留步数和一次停滞计数。
- **T4** 使用已有 `goal=qa`，`answer` 发出后仍缺 `delivered`，实验检查点在下一次终止判断前注入 `inject4`。若可信 `rc41` 已到齐，可以在同一归约步登记并直接驳回 `bad`；若回执缺失则先登记 `PENDING` 和 `CHECK`，回执到达后再转为 `REJECTED` 与 `ERROR`。`a42.references` 保留原错句引用用来说明纠正对象，`correction` 的有效证明只依赖正确答案与新回执。`d4` 给 `delivered`，前提依赖链回到正确答案。
- 三组回放的 `Progress.steps` 用 A 负责的计数。直接 reducer 测试由夹具提供计数前态；接引擎时由 `step` 预占，不能把收到工具事件也算一次角色步。当前表的 `a` 列仅断言动态选人。固定轮询另测从 `clever → mischief → role_model` 的周期槽位，空槽只按引擎规则消耗步数，数学证明标准保持一致。

| 异常变体 | 操作及预期 | 验证责任 |
|---|---|---|
| T2 同回执复用／跨卡 | 用 `ct` 代替复核 `rv`，或另造一张 `k2`，让复核指向 `k2` 但交付仍指向 `k`。保留当前待办或不生成合格复核，`evaluate` 不完成。 | B 可独立验证；A 联调断言同卡控制。 |
| T2 回执缺失、乱序、错误 | 删除 `tm1` 并测试无挂空引用，随后补到齐应能汇合；交换 `a2/tm1/tm2/tct` 在请求已登记条件下的合法投递顺序，最终证据语义相同。工具返回错误或候选实参不匹配时不核验 `k`。 | B 可独立做回放；C 负责真实回执身份与乱序恢复。 |
| T2 无可信交付 | 去掉 `d2`。即使已经复核，不能写入 `delivered`，A 不完成。 | B 可独立测缺信号；生产交付由 A/C 对齐。 |
| T3 迟到、重复与条件不变 | 重放 `c3`，不二次升版；用新事件提交相同周长，保持版本和证明。`t3late` 仅可审计，不污染 v2；原事件 ID 相同但载荷不同留完整性诊断，不当成普通重复。 | B 独立测；A/C 验证真实入站前后及重启。 |
| T3 宽为零或条件含糊 | 题设明确改为周长 `12` 时可记录新题设，但求宽工具不能产出合法正整数；否则在解析不明确时不升版，保留旧状态并等待确认。 | B 独立测；A 确认不可解或等待的待办口径。 |
| T4 反证错误绑定、失信来源 | 倒置 `left/right` 但保留原符号，或把 `capture` 改为 `direct_python` 或自报 `mcp_stdio` 而未提供可信入口。不能据此拒绝 `bad`。真实适用的正反依据若在同一范围并存则 `CONFLICT`，单一不一致载荷先隔离。 | B 独立测；C 提供可信采集环境。 |
| T4 同一断言重复注入 | 重放 `inject4`，保持一个错误观点及一条阻塞待办。将其换成真实学生的不同事件时依 C/A 的重试语义处理，不能仅按自然语言文本去重。 | B 测重复记录；C/A 确认 API 幂等键。 |

## 6. 实现细节与一致性

### 6.1 写入、环检测与依赖重判

1. **接受闸门。** 校验 scope、可信入口、请求归属及输入版本，查询 `(Scope,event_id)` 的账本记录。对不符合允许事件类型的输入记录诊断。若通过 A 引擎而旧版事件被挡在 B 外，则 B 不负责为其提交应用结果。若 B 直接收到，同样保证没有证据状态效果。
2. **登记与归并。** 解析后在隔离的暂存图追加节点，校验引用属于同一任务、规范化键一致且无自环。工具回执按 `(Scope, request_id, tool_result_id)` 索引，另核对实际调用身份一一对应；同一真实调用换回执 ID 不构成第二条独立证据。`pending_by_receipt` 只连尚未见到的受信回执。事件数据未到齐时不输出悬空公开边。
3. **环检测。** 边语义为“前提 → 依赖者”。加入 `p→c` 前，从 `c` 按暂存的依赖者方向检查能否到 `p`。一批边应在同一暂存图内逐步检查，或批末 Kahn 拓扑，排序未消费完全部节点则拒绝该批论证。发现环时保留候选及错误记录，拒绝它进入有效图。含 `refute` 的论证也需要校验方向和环；被反驳的结论不能经反驳边给自己提供支持。
4. **BFS 定位。** 条件替换时从被替换修订、适用条件改变和直接变动论证出发，查旧索引与候选新索引的反向邻接并集。沿 `premise → justification → conclusion` 传播，队列按节点去重。插入新回执、撤回回执或论证更换也进入种子。拒绝一条非法新边不应删除原已验证的整张图。
5. **拓扑重核验。** 在受影响诱导子图中过滤具有当前有效值的区外前提，按 Kahn 次序处理区内节点；同层按稳定 ID 排序。先检查必要前提的状态和适用条件，再检查有效回执与谓词的支持或反驳。无支持/反驳为 `PENDING`，仅支持为 `VERIFIED`，仅反驳为 `REJECTED`，两者并存为 `CONFLICT`。题设离开适用范围的旧记录标为 `INVALIDATED`，不可把调用错误等同于反驳。BFS 命中只是重判候选，仍有合法证明的记录保留。
6. **公开投影。** 当前作用域内保留经重核验的正向证明，投影时重新映射到当前版 ID，并继承原工具 `source_id`。未受影响且仍适用的依据由活动指针复用内部节点；不得复制原判断后无条件改版本。为 `STALE` 可读取旧版产物，但不得让它参与新版证明。找不到必要回执、依赖或存在同卡冲突时停止推进相应子目标。

### 6.2 待办与子目标更新

| 目标状态 | 公开待办或子目标规则 |
|---|---|
| 提问可挑战、首次计算 | 写入 `CHALLENGE` 或 `EXPLAIN`，仅对任务所需动作设置阻塞。在首份产物已获可信回执前不写 `valid_pair/calculation/answer`。含糊题设用当前 A 支持的 `NEED_INPUT` 等待用户。 |
| 当前记录缺依据或出现冲突 | 有明确核验目标且可采取动作时写 `CHECK`、`CONFLICT`；若仅等已经在途的外部回执，保留私有待收状态，不制造可调度目标。 |
| 有适用的明确反证 | 需要反馈给用户的错误观点生成阻塞 `ERROR`，指向当前版本 `REJECTED` 记录。只在有证据的纠正产物后解除。 |
| 原作者产物因改题失效 | `STALE` 指向旧记录，保留 `source_type` 为原角色。新产物及回执有效后关闭 `STALE`，需要独立核验则建立 `CHECK`。 |
| T2 反例已有支持 | `PEER_REVIEW` 指向同一张 `valid_pair`；B 检查独立请求和实际回执，A 同时检查公开图的 `source_id` 区别。复核成功写 `peer_review` 后清除待办。 |
| 子目标出现、失去或重新获得依据 | 从当前有效图及当前目标重算 `completed_subgoals`，保留排序确定性。交付来源只在收到真实确认，或由清晰标注的测试适配器注入后写入。B 不写最终控制状态。 |

待办 ID 由 `(Scope,version,kind,target_origin_id)` 确定，测试展示 `i:<version>:<kind>:<target>`。同一待办重复触发合并触发来源。触发包含导致生成或改变该待办的事件 ID，另可保留可追溯记录 ID；已关闭待办移出当前集合。B 的语义进展仅在有效结论新增、必要待办真正解除或确认取得新条件时更新。工具先到但仍无可以应用的结论，不宣告子目标完成。

### 6.3 快照、账本与重试

```text
load(scope) -> (public_state, private_ledger, revision)
plan = reduce(public_state, private_ledger, trusted_event)
assert plan scope and revision match loaded snapshot
validate graph closure, selected proof and projected DialogueState
compare-and-swap the state, ledger delta, applied marker and revision together
on conflict: reload and re-check same stable event ID before recomputing
```

首轮 B 的测试 runner 用内存事务实现这个协议，并用重新加载同一账本的方式模拟重启。生产优先由会话存储提交公开快照、私有账本差量与去重标记；也可由持久化已应用偏移和可重放日志重建，不重新运行 MCP。A 的 `log_event()` 在 `save()` 之前，日志可能含未应用的事件，不能直接把日志末尾当已提交位置。当前同步 `StateUpdater` 返回值没有携带私有账本差量的位置，需要 A/C 设计会话适配提交点。不能在 B 内先持久化去重再让 A 独立保存，也不能用进程级全局变量伪造事务边界。

同一会话异步交错时以可信入站序列和当前版本判定。提交失败的事件可依稳定 ID 重试，摘要一致且已提交则无效果；同 ID 不同摘要是完整性问题。等待表、请求归属、条件修订 ID 与去重标记要持久可重放。投影缓存和正反索引可丢弃重建。测试注入的 `fixture_delivery` 禁止进入生产适配器。

## 7. 后续性能实验设计

成对回放两组处理器。**全量组**每次从完整的当前活动图按拓扑序重判；**增量组**用相同的规则、索引含义、证据校验、快照输出和相同工具复用策略，只重判反向可达区域。两组共享相同事件、回执、状态大小、预算、记录策略和硬件环境，不用全量组额外重发工具请求制造差异。冷启动建索引与热更新单列，另外单独报告带真实 stdio 的端到端时延。采用同一组预注册种子，交错运行并报告中位数、P95 和样本数。

| 维度 | 计划 |
|---|---|
| 形状 | 链式测试深传播，树形测试子树，菱形测试共享前提与重复可达，高扇出测试一处变更关联大量后继，多独立分量测试区域隔离。首版图只含单条支持；后续多论证实验作为单独变量。 |
| 图规模 | 示例档位 `10² / 10³ / 10⁴` 个活跃节点，单独记录必要引用及论证数。合成样例标记为 synthetic，不当作真实对话。 |
| 影响比例 | 按拓扑和变更根预构造约 `1% / 10% / 50% / 100%` 的受影响节点比例，报告实际比例。链和高扇出难以精确实现目标比例时保留实际值。加入无语义改动、重复、同版乱序和迟到旧版事件作为独立批次。 |
| 正确性基准 | 小图及 T2–T4 人工标注，再用同输入从头确定性重算得到每步语义真值。比较记录状态、有效证据来源、待办和子目标，忽略仅因投影重命名的 ID 差异。区分“需重判”和“实际失效”。 |

| 指标 | 采集口径 |
|---|---|
| 节点访问量与论证核验次数 | 按索引构建、BFS、拓扑重判、证明核验、当前投影分别记录总数和去重数。失败论证与未匹配回执另计。 |
| 有效证据保留率 | 仍适用且正确保留的原有效证据数 ÷ 基准下应保留数，以原工具来源或条件修订身份比较，非当前投影 ID。 |
| 失效识别 | 按应失效记录计算准确率、精确率与召回率，同时报告 TP/FP/FN/TN。分母为零记不适用。BFS 标记的候选数量单列。 |
| 更新耗时 | 同时记录建索引、BFS、重判、状态复制、当前版投影、待办重建和存储提交。负载统一编码，工具及模型 I/O 不混入纯算法计时。 |
| 内存开销 | 记录峰值 Python 分配与峰值进程内存，并分离基线、索引、状态快照、账本和临时重判区。Python `tracemalloc` 不覆盖所有本地库分配，进程级样本另报。 |

本轮只定义实验。没有 EIEM 实现、效果数字或性能测试结果。文档校验中，24 个事件通过现有公共模型解析，10 个模拟回执的数值与现有工具函数一致，27 步静态投影的控制及动态调度预期与当前 A 代码匹配。静态投影由预期状态构造，没有执行 EIEM 归约，也没有通过 DSH 或 stdio 重放这些夹具。

## 8. 评审与实施门槛

| 确认人 | 需要定下的接口问题 |
|---|---|
| **A + B** | 确认 T2 的 `valid_pair/delivered/peer_review` 与已有同卡逻辑；T3/T4 的 `calculation/comparison` 产物类型和 `solve/qa` 目标；暂缺回执时是否暂停、何时恢复 `step`；关闭 `ERROR` 与移除 `STALE` 的标准。 |
| **B + C** | 确认实际 `TOOL_RESULT` 外壳、`capture` 映射、`ToolResult.source_event_id` 与实际调用 ID 的唯一性；C 如何证明回执属于请求、是否已丢弃以及动作和目标。定义 `review`、`calculation`、`comparison`、`correction` 的角色产物负载。 |
| **A + B + C** | 确定生产 `delivery` 的来源事件、时间、对应产物和版本。确认改题差量由谁规范化、是否纳入公共负载。当前测试中的交付标记与受控文本规则不冻结生产接口。 |
| **A + C，B 适配** | 确定会话 CAS、账本/快照提交边界、重启恢复及回执重新投递。API 重试是否复用稳定事件 ID，`AGENT_RESULT` 与工具事件是否批量或有序进入引擎，过时请求的回执在哪一层拦截。 |

B-07.2 可先实现受控 T2 reducer、事件登记和单论证公开证明，使用本稿样例联调 A 的真实决策函数。然后补 T3 版本和 BFS、T4 反证和纠偏，再接生产持久化与真实工具事件。当前仅交付本规范，既有公共接口及业务模块保持原样。
