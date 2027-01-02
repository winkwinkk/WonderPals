# B 分支联调交接 · 好榜样 Agent

给成员 A、C。下方首次联调记录保留当时的验证口径，最新接线见本节与 [B 总交接](B_HANDOFF.md)。另见 [A 分支联调交接](A_HANDOFF.md)、[公共契约](backend/shared/)、[Math MCP 使用说明](backend/math_mcp/README.md)和 [EIEM 开发手册](docs/B_EIEM_Developer_Handbook.md)。

## B-12 可信教学

[好榜样](backend/agents/role_model/verify.py) 的 `prepare_teaching(request, trusted)` 适用于 `VERIFY`、`CORRECT` 和限本角色原有过期计算的 `REVISE`。它验证请求、任务、版本、调用身份、参数、单位和工具契约。核验对照原命题，纠正要求回执反驳原命题，修订只用新版条件。历史题面保留在账本，修订教学提示只包含当前条件与可信步骤。纠正和修订的替代命题从回执生成。

**C 接线建议**　在 [IntegratedRuntime](backend/runtime/integrated.py) 取得一次工具回执并建立 `TrustedReceipt` 后调用以下入口。保留现有的角色结果投影和计费逻辑。

```python
from backend.agents.role_model.verify import run_teaching

diagnostics = []
outcome = run_teaching(request, trusted, run_model, diagnostics)
```

`run_model(system, user, agent_id="role_model")` 返回带 `final_response` 的映射，正文只含 `explanation` 和可选的 `self_check`。最多两次生成共用原回执，运行层不要再叠加重试。将 `diagnostics` 一并写入脱敏日志，异常路径也需保存。按 `attempt`、`stage`、`source` 区分首次成功、重试、模板回退和拒绝。工具失败产生 `needs_evidence`，身份冲突、伪造结果或调用异常拒绝发布。格式或语义两次失败时，`template_fallback` 的来源为 `verified_steps`。

**当前限制**　现有执行器对 `VERIFY` 使用 `prepare_verify` 和自身的有限重试。另两个动作仍发送完整报告请求，旧 `parse_report` 先严格核对结构与引用，再重建可信字段。无法确认的讲解和问题直接换为模板，未经核实的诊断和协作文本不透传。该路径没有模型回调，只在 Python 的 `backend.agents.role_model.agent` INFO 日志记录处理结果。切换至上面的入口后才能在这两个动作上使用教学重试与统一运行日志。

A、C 可在完成来源检查后复用 [lesson_for(receipt, unit)](backend/agents/role_model/teaching.py) 的 `steps`、`question` 和 `accepts_teaching(explanation, self_check, verdict)`。这里的 `receipt` 为已核对身份的 `ToolResult`。此门槛只放行完整有序的步骤及受控问句，不能用它证明回执来源。学生界面展示讲解、问题和交付正文，保留结构化命题、调用编号及比较编码供审计。B 的保护不会自动覆盖其他角色的消息。

[教学回归](tests/agents/test_correction_teaching.py) 使用模拟回执与脚本回复。[比较交付集成测试](tests/integration/test_comparison_publication.py) 使用脚本模型、真实 Python SDK stdio、本地会话和测试发布接线。B-12 未运行真实模型或 DSH 原生 MCP。

## 角色及模块

好榜样是面向小学四年级的核验学伴。它根据当前题设和结构化目标生成独立复算计划，校验报告与回执是否一致，给出适龄解释，并在现有契约支持时生成 EIEM 产物。学生原文确实包含错误步骤时，才引用原句进行诊断。工具执行、会话和消息投递由 C 负责。证据状态及子目标由 EIEM 更新。调度、步数和终止由 A 负责。

| 位置 | 职责 |
| --- | --- |
| [role_model/agent.py](backend/agents/role_model/agent.py) | 提示词、动作和目标校验、工具计划、独立回执校验及产物投影。 |
| [role_model/schemas.py](backend/agents/role_model/schemas.py) | `VerificationReport`、数学命题、核验发现和错误步骤的角色内部模型。 |
| [role_model/__init__.py](backend/agents/role_model/__init__.py) | 包入口。从 `role_model.agent` 导入运行所需函数。 |
| [role_model/README.md](backend/agents/role_model/README.md) | 独立运行、换题实验、诊断和教学质量评审记录。 |
| [state.py](backend/knowledge/state.py)、[evidence.py](backend/knowledge/evidence.py)、[math_claims.py](backend/knowledge/math_claims.py) | EIEM 事件入口、可信回执模型及确定性的命题匹配。 |
| [角色单测](tests/agents/test_role_model.py)、[角色与 EIEM 集成测试](tests/knowledge/test_role_model_integration.py) | 严格解析、动作边界、证据身份和 T2、T3、T4 回放。 |
| [独立验证脚本](experiments/role_model_validation.py)、[未见题](experiments/cases/role_model_unseen.json)、[脱敏结果](experiments/role_model_validation_results/sdk_reference.json) | 用官方 MCP SDK 直连真实 stdio Server，结合人工参考报告验证产物。 |

## 请求、动作及角色入口

| `AgentRequest` 字段 | 类型及当前要求 |
| --- | --- |
| `request_id` | `str`。本次执行的身份，登记到同任务的证据上下文后才能接收工具事件和产物。 |
| `run_id`、`task_id`、`session_id` | `str`。分别标识运行、任务、会话。证据上下文以 `(run_id, task_id)` 隔离，会话归属由运行层校验。 |
| `version` | 正整数。匹配 `context.state.version`，并与调度决策、工具捕获、工具事件及产物一致。 |
| `agent_id` | 公共契约允许 `mischief`、`clever`、`role_model`，此适配器要求 `role_model`。 |
| `action` | 公共契约允许 `CHALLENGE`、`EXPLAIN`、`HINT`、`VERIFY`、`CORRECT`、`REVISE`。此角色只接后三项。 |
| `target_id` | 公共类型为 `str \| None`，字段必须提供。角色要求非空，并能指向状态中的结构化 `Claim` 或 `Evidence`。 |
| `context` | `dict[str, JsonValue]`。必需 `state`，按完整 `DialogueState` 严格校验，任务及版本匹配，任务未停止。`decision` 可选，提供时必须是完整 `ScheduleDecision`，其角色、动作、目标和版本匹配请求。 |

目标的 `content.kind` 用于解析数学命题，`content.goal_key` 用于判断是否有对应的 EIEM 业务产物。目标引用链上各 ID 必须存在，并与目标记录同版。下面是完整的 T2 好榜样请求 JSON。示例 ID 用于展示字段关系。真实回放以 reducer 生成的卡片、来源和依据 ID 为准。

```json
{
  "request_id": "t2-review-request",
  "run_id": "t2-run",
  "task_id": "t2-task",
  "session_id": "t2-session",
  "agent_id": "role_model",
  "action": "VERIFY",
  "target_id": "t2-card",
  "version": 1,
  "context": {
    "state": {
      "task_id": "t2-task", "version": 1, "goal": "counterexample",
      "constraints": {"perimeter": 16, "require_review": true},
      "claims": [{
        "id": "t2-card", "version": 1, "source_type": "mischief", "source_id": "t2-card-result",
        "content": {
          "kind": "same_perimeter_counterexample", "goal_key": "valid_pair",
          "first": {"length": 5, "width": 3}, "second": {"length": 6, "width": 2},
          "target_perimeter": 16, "expected": true
        },
        "dependency_ids": [], "evidence_ids": ["t2-original-evidence"],
        "status": "VERIFIED", "reason": "挑战卡已有匹配的原始回执"
      }],
      "evidence": [{
        "id": "t2-original-evidence", "version": 1, "source_type": "tool", "source_id": "t2-original-event",
        "content": {"request_id": "t2-challenge-request", "call_id": "t2-original-call"},
        "dependency_ids": [], "evidence_ids": [], "status": "VERIFIED", "reason": "原始调用"
      }],
      "issues": [{"id": "t2-peer-review", "kind": "PEER_REVIEW", "target_id": "t2-card", "trigger_ids": ["t2-card"], "blocking": true}],
      "completed_subgoals": ["valid_pair"],
      "progress": {"steps": 1, "stagnant_steps": 0, "stopped": false, "requested_agent": null},
      "budget": {"max_steps": 6}
    },
    "decision": {
      "agent_id": "role_model", "action": "VERIFY", "version": 1,
      "target_id": "t2-card", "trigger_ids": ["t2-card"], "reason": "独立复核当前卡"
    }
  }
}
```

| 动作 | 目标与支持范围 |
| --- | --- |
| `VERIFY` | 当前版且未被拒绝或失效的结构化命题。T2 已核验的有效卡、T3 已核验的反算结果可生成 `review`。如独立回执反驳目标，返回 `refuted`。其余只有报告的肯定核验返回 `report_only`。 |
| `CORRECT` | 当前版 `REJECTED` 目标。报告必须说明原观点为何不成立，并附同一次成功复算支持的替代命题。T3 反算生成 `calculation`，T4 小数大小纠偏生成 `correction`。其他命题即使通过报告校验，也要看是否有现成产物契约。 |
| `REVISE` | 好榜样自己先前的 `rectangle_from_perimeter` 计算，`goal=solve`、`goal_key=calculation`，且有针对该目标的 `STALE`。旧版目标可用于追溯，同版目标须为 `INVALIDATED`。报告保留原命题，替代命题和回执使用当前条件。T3 正式回放中旧计算由机灵鬼提交，所以 A 将修订交还给机灵鬼，再由好榜样核验。 |

实际入口签名如下。

```python
def build_prompts(request: AgentRequest) -> tuple[str, str]: ...
def plan_tool_call(request: AgentRequest) -> ToolCall: ...
def parse_report(raw: str, request: AgentRequest, receipts: Iterable[TrustedReceipt],
                 *, allow_mock: bool = False) -> RoleResult: ...
```

`build_prompts` 返回 `(system, user)`。系统提示词含动作约束及报告 JSON Schema，用户提示为含题设、命题、依据及工具计划的 JSON 字符串。`plan_tool_call` 返回 `ToolCall(name, arguments, unit)`，需要 C 执行计划。`parse_report` 接收模型产出的 JSON 字符串及运行层回执。请求不适用、格式无效、证据身份或数学内容矛盾时会抛出 `ValueError` 类的校验异常。默认只接受 `mcp_stdio`，单测可显式开启 `allow_mock=True`。

```python
from backend.agents.role_model.agent import build_prompts, parse_report, plan_tool_call
from backend.shared.runtime import AgentRequest

request = AgentRequest.model_validate_json(request_json, strict=True)
system, user = build_prompts(request)
plan = plan_tool_call(request)
# C 按 plan 发真实 MCP 请求并登记回执，将本次结构化结果交给模型。
# raw_report 和 trusted_receipts 均由运行层提供。
outcome = parse_report(raw_report, request, trusted_receipts)
```

## Math MCP 与可信回执

| 命题 `kind` | 工具与参数 | 结果和使用条件 |
| --- | --- | --- |
| `decimal_compare` | `compare_decimal(left, right)` | `comparison` 为 `-1`、`0`、`1`，对应 `lt`、`eq`、`gt`。`qa` 要从当前题设核对两个数。 |
| `decimal_equivalent` | `equivalent_decimal(left, right)` | `equivalent` 和 `rule`。命题提供 `rule` 时检查 `trailing_zeros`、`numeric_equivalence` 或 `not_equivalent` 是否一致。 |
| `rectangle_metrics` | `rectangle_metrics(length, width)` | 返回长、宽、周长、面积，核对四项及适用单位。 |
| `rectangle_from_perimeter` | `rectangle_from_perimeter(length, perimeter)` | 返回同样四项。`solve` 使用当前长和周长，周长必须为偶数且大于两倍长。 |
| `same_perimeter_counterexample` | `verify_same_perimeter_counterexample(first_length, first_width, second_length, second_width, target_perimeter)` | 返回两组度量、目标周长、周长约束、面积是否不同、`is_counterexample` 和 `reason`。保持两组顺序。`counterexample` 的 `target_perimeter` 对应题设 `perimeter`。 |

小数是匹配 `[0-9]+(?:\.[0-9]+)?` 的 ASCII 字符串，保持左、右顺序和原有零位。长方形参数是真正的正整数。单位保存在计划和 `Capture.unit` 中，工具参数中没有 `unit` 字段。除 `REVISE` 以当前题设替换旧值外，题设中的相关字段必须与命题一致。

1. 在可信执行边界分配实际调用身份。SDK 的 JSON-RPC ID 需加上运行或连接范围，避免同一 ID 在不同连接重复。正式接入时，`call_id` 对应一次真实调用，`source_event_id` 标记一次工具事件，`tool_result_id` 用于报告引用，三者用途各异。
2. 使用捕获到的 `isError` 及 `structuredContent` 构造 `ToolResult` 和 `TOOL_RESULT`。事件 `source="runtime"`，`payload` 只含 `capture`、`is_error`、`receipt`。`Capture` 要经可信适配器独立传入，不从模型输出或事件标签还原。
3. 在请求已登记的当前 `EvidenceContext` 下，用 `plan_update(..., capture=capture)`，或由 `EvidenceStateUpdater(load, stage, capture)` 桥接。EIEM 校验事件和工具数学契约后，成功回执登记到 `receipts[tool_result_id]`。生产解析调用使用该请求的可信登记结果。失败和 `direct_python` 不建立数学证据。

```python
from backend.knowledge.evidence import Capture, TrustedReceipt, record_id

# tool_event 和 receipt 分别是受信运行层的 DialogueEvent、ToolResult。
# actual_call_id 来自真实传输记录，plan 来自本次 plan_tool_call。
scope = (request.run_id, request.task_id)
capture = Capture(scope=scope, version=request.version, event_id=tool_event.event_id,
                  request_id=request.request_id, call_id=actual_call_id,
                  mode="mcp_stdio", unit=plan.unit)
evidence_id = record_id(scope, "receipt", request.version, capture.call_id)
# 展示 EIEM 登记后的对象形状。运行时应取 EIEM 对已接受成功事件登记的记录。
trusted = TrustedReceipt(capture=capture, receipt=receipt, evidence_id=evidence_id)
```

适配器核对 `Capture` 的运行、任务、请求、版本、事件及确定性证据 ID，核对工具名、完整参数、单位以及结构化结果是否与报告一致。同批输入发现重复回执 ID、事件 ID 或实际调用 ID 时拒绝；已经出现在目标依据或其他请求证据中的原调用也不能复用。T2 的复核依据需指向同一张卡，并有独立调用。`session_id` 的关联、实际调用身份分配和旧结果隔离仍由运行层负责。仅换回执 ID 或用 Python 直算，都无法证明发生了独立 MCP 调用。

## 报告、产物及异常分流

`VerificationReport` 包含 `version`、`action`、`target_id`、`proposition`、`verdict` 和 `explanation`。可选项是 `findings`、`references`、`tool_result_ids`、`error_step`、`error_reason`、`corrected_proposition`、`self_check`、`collaboration_request`。`findings` 的元素包含 `tool_result_id` 和结构化 `result`。决断性报告必须引用一条本次回执和对应发现。`error_step` 要提供 `source_id` 和可在目标 `content.text` 找到的 `quote`，诊断原因需与原文对应。没有原文过程时仍可提示数学差异。解析拒绝多余字段、重复 JSON 键和 `NaN` 等非标准常量。

`RoleResult` 含 `report`、可空的 `artifact` 和 `disposition`。`artifact` 为 `ArtifactProjection(artifact_type, artifact, references, tool_result_ids)`。下面的转换已经在集成测试中使用。完整教学报告由 C 单独保留，学生消息与协作请求的正式投递待确认。

```python
from uuid import uuid4
from backend.shared.runtime import AgentResult

if outcome.disposition == "ready":
    product = outcome.artifact
    assert product is not None
    result = AgentResult(
        result_id=uuid4().hex, request_id=request.request_id, agent_id=request.agent_id,
        version=request.version, artifact_type=product.artifact_type, artifact=product.artifact,
        proposed_claims=[], references=list(product.references), collaboration_request=None,
        tool_result_ids=list(product.tool_result_ids), error=None,
    )
```

`AgentResult` 按现有 `AGENT_RESULT` 契约交给编排层，事件 `source="role_model"`，运行、任务、版本沿用本次请求。测试直接把该事件送入 reducer。同步 Engine 路径由 A 生成事件，运行层需与 A 约定一次投递，避免同时提交业务结果和返回同一结果。教学字段保留在角色报告中。T4 的 `correction.explanation` 依现有业务定义随产物传入。

| 情形 | 当前返回或状态 | 联调时如何处理 |
| --- | --- | --- |
| 成功工具结果支持当前产物 | `ready` | 生成 `AgentResult`，由 EIEM 判定证据和子目标。 |
| 成功工具结果反驳 `VERIFY` 目标 | `refuted`，无产物 | 保留真实工具事件，具体题型由 EIEM 判定是否产生数学 `ERROR` 待办。T4 已验证可转入 `CORRECT`。 |
| 暂无匹配回执或工具调用失败 | `needs_evidence`，无产物 | 报告里 findings、tool_result_ids 为空，纠正命题缺省。保留待核验状态。工具失败进入运行日志。 |
| 核验成功但当前题型无业务投影 | `report_only`，无产物 | 可保留教学报告。由 A、C 确认独立投递和后续调度。 |
| 执行器抛异常、超时、报告无效或请求关联错误 | 运行或校验错误 | 记录有界诊断并按现有 `AGENT_ERROR` 路径处理。数学纠偏的 `Issue.kind="ERROR"` 由 EIEM 根据证据产生。 |

当前 `Engine._execute` 把空产物判为 `AGENT_ERROR`，会影响停滞计数。`refuted`、`needs_evidence`、`report_only` 应保留在角色层，待 A、C 确认编排入口。当前没有可用的负向 `review` 或 T4 `VERIFY` 业务产物。不要用假 `confirmed` 或空 `AgentResult` 表示这些正常结局。

## 第一次联调先跑 T2

以下 T2、T3、T4 序列均来自仓库集成用例。示例中的报告和回执值用于对照。集成用例用显式 `mock` 捕获和人工报告，实际执行 `schedule`、角色解析、reducer、`evaluate`。终止阶段使用测试交付信号 `plan_fixture_delivery`。真正交付由运行层接入后重验。

1. 学生输入「周长为16的长方形面积一定相同吗？请举例并复核」。捣蛋鬼给卡 `(5,3)`、`(6,2)`，目标周长 `16`。EIEM 核验卡后产生 `PEER_REVIEW`，A 调度 `role_model / VERIFY / 同卡 ID`。
2. 使用前文完整请求。`build_prompts` 带入原卡和出处，`plan_tool_call` 返回 `verify_same_perimeter_counterexample`，参数为 `{"first_length":5,"first_width":3,"second_length":6,"second_width":2,"target_perimeter":16}`。好榜样独立调用并登记新回执。
3. 使用与下列结构一致的报告。`t2-review-receipt` 对应刚登记的工具回执，`findings[].result` 直接等于它的结构化结果。

```json
{
  "action": "VERIFY", "target_id": "t2-card", "version": 1,
  "proposition": {"kind": "same_perimeter_counterexample", "first": {"length": 5, "width": 3}, "second": {"length": 6, "width": 2}, "target_perimeter": 16, "expected": true},
  "verdict": "correct",
  "findings": [{"tool_result_id": "t2-review-receipt", "result": {
    "first": {"length": 5, "width": 3, "perimeter": 16, "area": 15},
    "second": {"length": 6, "width": 2, "perimeter": 16, "area": 12},
    "target_perimeter": 16, "matches_target_perimeter": true, "areas_differ": true,
    "is_counterexample": true, "reason": "different_areas"
  }}],
  "explanation": "两个长方形围一圈都是16个长度单位，盖满里面分别需要15个和12个单位小方格。",
  "self_check": "用长加宽再乘2，能分别算出两个周长吗？",
  "references": ["t2-card"], "tool_result_ids": ["t2-review-receipt"]
}
```

4. 解析为 `ready`。转换成 `AgentResult` 后 `artifact_type="review"`、`artifact={"target_id":"t2-card","verdict":"confirmed"}`，产物的引用只有同一张卡，工具引用只有新回执。EIEM 生成 `peer_review`，其依赖指向该卡，证据指向独立回执。实测子目标为 `valid_pair`、`peer_review`，待办清空后仍为 `CONTINUE`。同卡测试交付后为 `COMPLETED`。

## T3 改题与纠正

1. 学生给出长 `6`、周长 `20`。初次计算宽 `4`、面积 `24`。学生把周长改为 `24` 后升到版本 `2`，旧计算为 `INVALIDATED`，得到 `STALE`。测试中 A 将 `REVISE` 派给旧计算作者机灵鬼。新版计算宽 `6`、面积 `36` 经登记后得到 `CHECK`。
2. 好榜样收到 `VERIFY`，把前文请求中的任务、运行、会话、目标和决策换成本次值。状态 `goal=solve`、版本 `2`，`constraints` 包含 `length=6, perimeter=24`。目标是新版 `VERIFIED` 计算，`content.goal_key="calculation"`、`content.kind="rectangle_from_perimeter"`，命题四项为 `6、24、6、36`。工具计划和独立回执使用 `{"length":6,"perimeter":24}`，结构化结果为 `{"length":6,"perimeter":24,"width":6,"area":36}`。
3. 报告沿用 T2 的字段结构，`action="VERIFY"`、`version=2`、`verdict="correct"`，`proposition` 为目标命题，`findings` 和 `tool_result_ids` 引用新复算。解释可写「周长的一半是12，减去长6，宽是6，面积是36」。解析返回 `ready` 与 `review`，`artifact={"target_id":"新版计算ID","verdict":"confirmed"}`。实测生成 `calculation` 和 `checked` 子目标，待办清空，状态仍为 `CONTINUE`。测试交付后为 `COMPLETED`。
4. 未改题时另有纠正用例。若版本 `1` 候选写宽 `5`、面积 `30`，回执证实应为宽 `4`、面积 `24`，A 针对 `REJECTED` 计算调度 `CORRECT`。报告使用 `action="CORRECT"`、`version=1`、`verdict="incorrect"`。原命题为 `{"kind":"rectangle_from_perimeter","length":6,"perimeter":20,"width":5,"area":30}`，替代命题保留 `kind`、`length`、`perimeter`，改为 `width=4, area=24`。`findings` 引用独立的 `rectangle_from_perimeter(6, 20)` 回执，`result` 为 `{"length":6,"perimeter":20,"width":4,"area":24}`。解析输出 `calculation`，其 `artifact` 恰为回执的四个度量字段。原错误仍为 `REJECTED`，新计算进入 `CHECK`。独立核验和测试交付后为 `COMPLETED`。

## T4 小数观点纠偏

1. 学生比较 `0.35` 和 `0.4`。实验注入「35>4，所以0.35>0.4。」。若尚无匹配回执，错误命题先为 `PENDING`。A 可调度 `VERIFY`，独立调用 `compare_decimal(left="0.35", right="0.4")` 得 `{"comparison":-1}`。此时 `VERIFY` 报告的 `verdict="incorrect"`，解析返回 `refuted` 且 `artifact=None`。集成测试中，登记的工具事件已使 EIEM 将错误命题判为 `REJECTED` 并产生 `ERROR`，A 随后调度 `CORRECT`。若同题已有匹配回执，注入时即可先完成反驳。
2. `CORRECT` 仍使用当前版题设和同一目标，发起另一笔独立调用。请求 `goal=qa`，题设 `left="0.35"`、`right="0.4"`。报告把 `{"kind":"decimal_compare","left":"0.35","right":"0.4","op":"gt"}` 放在 `proposition`，把 `op="lt"` 的命题放在 `corrected_proposition`，`verdict="incorrect"`，`findings` 引用本次 `{"comparison":-1}`。若目标有原文，可用其 `source_id` 配合 `quote="35>4"`，并解释两数要对齐数位。
3. `ready` 转成 `artifact_type="correction"`。若目标 ID 为 `t4-wrong`，其业务产物如下。

```json
{
  "target_id": "t4-wrong",
  "predicate": {"kind": "decimal_compare", "left": "0.35", "right": "0.4", "op": "lt"},
  "explanation": "把0.4写成0.40。35个百分之一比40个百分之一少，所以0.35小于0.4。"
}
```

4. EIEM 保留错误及其反证，建立正确答案和纠偏记录。错误观点 ID 能用于追溯，但不会进入通过核验的结论链。实测纠偏后 `answer` 成立、阻塞解除、A 仍为 `CONTINUE`。测试交付后为 `COMPLETED`。

## 首次联调时的待办记录

### C · 执行、会话和回执

- `origin/c` 的 `c24f3c4` 已有 `SessionStore`、`EngineSessionAdapter`、日志、`MockExecutor` 和面向机灵鬼的 `DshExecutor`、`DshAdapter.run(system, user, *, agent_id)`、worker 及 `run_clever`。可参考其 DSH 会话隔离、超时、日志和用量采集。该版本的 `DshExecutor` 直接调用机灵鬼的提示与解析，现有独立入口属于机灵鬼，DSH profile 仍为文本模式。代码见 [C 运行模块](https://github.com/winkwinkk/WonderPals/tree/c24f3c4056076f59b8e40750da7120068fe35e2e/backend/runtime)。
- 在实际执行器按 `request.agent_id` 路由好榜样，复用 `build_prompts`、`plan_tool_call`、`parse_report`。配置 Math MCP Server 的 stdio 启动，限制可用工具和参数，采集真实调用事件。先走可复现的一次计划和一次独立复算，再验 DSH 是否真实发起工具调用。Python SDK 直连入口可用来定位传输问题。
- 在执行前登记完整请求，保留请求所属会话及题设版本。回执到达后将 `Capture` 与真实事件绑定并送入 EIEM。改题、停止、并行运行和提交冲突时隔离迟到事件。`EvidenceStateUpdater.stage` 只暂存更新计划，需将公开快照和账本按版本检查原子保存。C 的会话基础设施与 EIEM 账本尚待接线。
- 独立运行入口使用同一角色适配和真实回执，明确返回 `RoleResult` 或投递教学报告。与 A 确认正常的无产物结果以及用量归因、工具失败、报告校验错误、交付成功的独立记录。密钥和完整原始响应按项目日志约定管理。

### A · 调度和终止

- `CHECK`、`PEER_REVIEW`、`CONFLICT` 目前可路由到 `VERIFY`，`ERROR` 路由到 `CORRECT`，`STALE` 路由给原作者 `REVISE`。请核对每种目标是否有受支持的结构化命题，尤其是 `CONFLICT`、T4 的验证后纠正，以及 `STALE` 必须保留原作者时的路由。
- 与 C、B 确认 `needs_evidence`、`refuted`、`report_only` 如何投递，如何区分正常等待、需要重试和执行失败，以及是否消耗停滞预算。同一次工具事件可能已推动 EIEM 产生新待办，随后应按最新状态重新调度。
- 确认 T2 的独立复核和交付均对应同一张卡，T3 核验对应当前版结果，T4 纠正和交付都使用有效证明。约定真实面向学生的交付信号，再验证 `COMPLETED`。保留 `plan_fixture_delivery` 作为测试专用边界。

## 首次复现及验收记录

在仓库根目录使用项目虚拟环境。已验证 Python 3.13.2、MCP SDK 1.30.0、Pydantic 2.14.4。依赖安装方式见 [Math MCP README](backend/math_mcp/README.md)。实验文件需使用新输出路径，程序会保留既有数据。

```powershell
.\.venv\Scripts\python.exe -m unittest tests.agents.test_role_model tests.knowledge.test_role_model_integration -v
.\.venv\Scripts\python.exe -m experiments.role_model_validation --output runs/role-model-sdk-reference.json
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
```

| 验收项 | 实际结果 |
| --- | --- |
| 角色单测、EIEM 集成、项目全量 | 16/16、5/5、135/135，`pip check` 无冲突。 |
| 18 道未见题 | 18/18 的工具名、参数及单位符合预先编写的预期，覆盖五个工具及题设变化。 |
| 真实 stdio MCP | 官方 Python SDK 发起 17 次调用，16 次成功并符合预期，1 次注入的输入错误，重试 0 次。另有 1 题主动留空回执。 |
| 报告来源 | 18 份人工参考报告通过解析与产物检查。实际模型请求 0 次。 |
| DSH 端到端 | 尚未完成。T2、T3、T4 的集成回放使用测试回执和测试交付信号。 |

- **已完成**：角色请求校验、五工具策略、可信报告解析、独立复核约束、三类 EIEM 产物、测试回放和真实 SDK stdio 换题验证。
- **未完成**：真实模型报告验收、好榜样 DSH 到 Math MCP 的完整链路、正式独立入口、生产交付信号。
- **待联调**：C 接角色路由和可信回执，A 确认无产物结果及终止规则，三方确认账本事务和交付事件。先跑 T2 同卡和独立回执，再测 T3 迟到旧回执、T4 `VERIFY` 转 `CORRECT`，最后换数及测试工具故障。

## 三方接线进展

A 已补 `IntegratedRuntime`、证据会话事务和 `AGENT_REPORT`。`ready` 投递业务产物；`refuted`、`needs_evidence`、`report_only` 保留正常报告，由最新 B 状态决定继续或暂停，不当作空产物执行错误。详见 [接线说明](docs/ABC_Runtime_Integration.md)。测试使用真实本地 MCP、真实角色解析器与显式模型替身，未声明真实模型端到端验收完成。
