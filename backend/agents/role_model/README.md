# 好榜样 Agent 独立验证

好榜样是面向小学四年级学生的数学核验角色。适配器从当前题设和目标生成提示词及 Math MCP 调用计划，再用运行层登记的回执校验报告。它可以输出 EIEM 已支持的 `review`、`calculation`、`correction`。最终证据状态由 EIEM 决定。

面向 A、C 的接入契约和案例见 [好榜样角色联调交接](../../../B_ROLE_MODEL_HANDOFF.md)。

## 适配入口

| 入口 | 用途 |
| --- | --- |
| `build_prompts(request)` | 提供动作、当前版本题设、目标命题、原依据和报告 JSON Schema。 |
| `plan_tool_call(request)` | 为结构化命题选择一个工具，保留小数格式、左右顺序和长度单位。 |
| `parse_report(raw, request, receipts)` | 严格解析报告，核对当前任务、版本、工具参数、实际调用身份以及工具结果。独立核验会拒绝原调用或同一回执重复包装。 |

`VERIFY` 独立核验目标，`CORRECT` 为已被反驳的观点提供可验证的替代命题，`REVISE` 只修订好榜样自己已过期的长方形反算。`ready` 提供可送入 EIEM 的产物。`refuted`、`needs_evidence` 和 `report_only` 是角色层结果，均可能只提供教学报告。已有编排入口会把空产物归为 `AGENT_ERROR`。生产接入前，需要 A、C 确认这些角色层结果的投递方式。参考 [适配实现](agent.py)和[编排入口](../../orchestration/engine.py#L96)。

## 从项目根目录运行

当前验证环境是 Windows、Python 3.13.2、MCP SDK 1.30.0、Pydantic 2.14.4。Math MCP 的环境配置见 [Math MCP README](../../math_mcp/README.md)。以下入口通过官方 Python MCP SDK 启动真实 `backend.math_mcp.server` 子进程，并使用人工编写的参考报告测试适配器。

```powershell
.\.venv\Scripts\python.exe -m experiments.role_model_validation --output experiments/role_model_validation_results/sdk_reference_rerun.json
.\.venv\Scripts\python.exe -m unittest tests.agents.test_role_model tests.knowledge.test_role_model_integration -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
```

输出路径须是新文件。日志保存合成题目的任务、版本、工具名、实际参数、结构化结果及 SDK 消息 ID。测试程序用本次运行 ID 和 SDK 消息 ID 组成调用身份，并为解析器登记对应回执。日志包含经筛选的教学字段，排除原始模型响应、系统提示词、请求头以及配置密钥。

### 可选的真实模型验证

通过获授权的密钥管理方式向当前进程提供 `WONDERPALS_MODEL_BASE_URL`、`WONDERPALS_MODEL_NAME`、`WONDERPALS_MODEL_API_KEY`。服务需提供 HTTPS 的 OpenAI 兼容 Chat Completions 接口，基础地址包含提供方要求的路径前缀。模型只接收合成题目和测试端刚取得的 MCP 回执，工具由测试程序调用。此模式适合验证模型生成的报告与真实回执是否匹配。模型自主选择和发起工具调用需要在正式执行器中另测。

```powershell
.\.venv\Scripts\python.exe -m experiments.role_model_validation --model --output experiments/role_model_validation_results/provider.json
```

缺少配置时，入口在启动会话前退出。模型连接失败、报告格式错误和数学核验错误分别记录，本轮入口未配置自动重试。

## B-08.3 实测报告

实测时 `b` 与 `origin/b` 的基线为 `b28dd6f`，`origin/main` 和当时的 `origin/c` 同为 `962deb8`。本次记录使用独立验证入口，未接 C 的运行层。交接复核时 `origin/c` 已新增面向机灵鬼的 DSH 执行器，其可复用范围见交接手册。

本机安装了 DSH `0.2.2-rc.5`。检查了该版本本地 headless 配置，默认停用交互式凭据存储。项目及测试进程没有可用模型配置。已验证 `--model` 能在缺少三项配置时明确退出，未读取交互式凭据内容，未发起模型请求。模型名称、真实模型准确率、真实模型报告解析率和 DSH 端到端结果均待实测。

### 样本和工具结果

18 题使用独立于工具实现的人工预期，保存于[题集](../../../experiments/cases/role_model_unseen.json)。逐题 trace、结构化返回和报告结果见[实测 JSON](../../../experiments/role_model_validation_results/sdk_reference.json)。

| 范围 | 样本 | 验证内容 |
| --- | --- | --- |
| 小数比较与纠偏 | U01–U03、U16 | 比较不等长小数，保留左右顺序。有原始过程时引用原句，缺过程时只指出差异。 |
| 小数等值 | U04–U06 | 小数末尾零、非等值、前导零与末尾零并存。 |
| 长方形周长、面积和反算 | U07–U11 | 正误结果、公式错用、未给推理、正向计算和半周长反算。 |
| 同周长反例 | U12–U14 | 有效反例、两组面积相等、第二组周长不符。 |
| 题设修订 | U15 | 题目周长从 26 厘米改成 30 厘米，新请求只使用新版题设。 |
| 工具错误与缺证据 | U17–U18 | 注入一次非法宽度并观察真实工具错误，另一次有计划但不发请求。两份参考报告均为 `needs_evidence`。 |

| 指标 | 实际结果 |
| --- | --- |
| 工具计划名称、参数及单位正确 | 18/18 |
| 成功调用的数值及结构化结果符合预期 | 16/16 |
| 实际调用、失败、重试 | 17 次调用，1 次预期工具错误，0 次意外失败，0 次重试。U18 未调用。 |
| 人工参考报告结构解析与核验意见符合预期 | 18/18 |
| 证据引用与诊断字段符合预期 | 各 18/18。其中 16 题引用实际 SDK 回执，U17、U18 均无有效回执引用。 |
| 衍生产物或无产物的处置符合预期 | 18/18。其中 2 个 `review`、2 个 `calculation`、1 个 `correction`。 |
| 真实模型调用、失败、重试 | 均为 0 次，未评估模型表现。 |

### 教学质量人工评审

每份待审报告按以下标准逐项标记通过、需改进或不适用。

1. 能从报告辨识原观点，并解释关键的数学判断。
2. 诊断引用原始步骤或明确说明缺少原始推理。能够验证答案与能够解释学生为什么算错，是两项独立判断。
3. 用四年级学生能理解的数位、围边或方格解释。长度和面积在需要时写明对应单位。
4. 自查问题聚焦一个可操作的步骤，例如把两个小数写成相同位数、把长和宽代回周长算式。
5. 学生可见文字避免复述系统提示词、内部标识和敏感配置。对真实模型输出需要人工复核这一项。

人工参考报告抽查中，U01 用 `0.710` 对齐数位并援引原始说法，U03 在给出比较依据后说明缺少推理过程。U08 从原句定位周长公式误用于面积，并用边线和方格解释。U12 的反例结论正确，讲解里的两个面积可补上平方厘米。U15 正确区分旧题和新题，可补一句「周长的一半等于一条长加一条宽」。U17、U18 说明核验暂缺条件并给了自查步骤。以上是对人工参考文本的人工评审，模型生成文字的教学质量待实测。

### 代码审查和回归

审查覆盖严格字段、动作和版本边界、五种工具参数、独立回执身份、跨卡引用、模型所报结果与回执的一致性、原始错误步骤引用以及 EIEM 产物转换。报告解析原先会接受重复 JSON 键，已加上检测并拒绝非标准的 `NaN` 等常量。新增测试也锁定 `needs_evidence` 和 `report_only` 的正常返回语义。

- 开发前全量测试 133/133。修复后角色单测 16/16，T2、T3、T4 角色与 EIEM 集成测试 5/5，全量 135/135。
- 5 项集成测试使用明确标记的测试回执及真实 reducer。18 题独立验证使用真实 SDK 回执，将报告解析为 EIEM 兼容产物。两套验证分别覆盖 reducer 衔接和真实工具传输。
- `pip check` 未发现依赖冲突。项目全量套件保留了已有的 Starlette 对 `httpx` 的弃用警告。
