# C：机灵鬼生产链路修复

基于本地 b 分支 3de5804；修改 C 的角色、执行器、应用组装及测试和文档。
随后按用户要求兼容两份 B 旧交付测试，仅调整测试初始化环境。
不修改 A 的编排/终止、B 的题面/核验/账本/交付函数、公共契约或前端。

## 题型和产物

| 当前题设 | MCP 工具 | AgentResult.artifact |
| --- | --- | --- |
| qa，problem_kind=decimal_equivalent | equivalent_decimal(left,right) | comparison：kind、原始小数字符串、expected、rule |
| solve，problem_kind=rectangle_metrics | rectangle_metrics(length,width) | calculation：length、width、perimeter、area |
| solve，无 problem_kind（T3） | rectangle_from_perimeter(length,perimeter) | calculation：length、width、perimeter、area |
| qa，无 problem_kind（T4） | compare_decimal(left,right) | comparison：decimal_compare、left、right、op |

未知的 problem_kind 不回退为另一题型。单位传入 MCP capture，沿用 B 的单位处理。
数学字段、references、tool_result_ids 来自本次真实 MCP 回执，不要求模型生成。
回执核对 run/task/version/request、来源事件、call、目标、工具名、参数及单位；
缺 capture、工具失败、跨请求或旧条件的回执不能生成可信业务产物。

## 模型 JSON

新提示要求模型只输出 `{ "explanation": "简短教学解释", "self_check": "可选启发问题" }`。
后端组装既有讲解卡；HINT 必须留有 self_check，final_answer 为 null。
独立 HINT 不调用数学工具；受控题目独立 EXPLAIN 与群聊共用可信数学组装。
独立 EXPLAIN 不自动启动同伴，不把独立执行等同于群聊可信交付。

解析支持裸 JSON 对象或单个完整 Markdown JSON 围栏，限制总长度，拒绝重复键、
NaN/Infinity、多对象、数组、前后解释文字及额外字段。不从混杂文本中截取对象。
JSON/教学字段格式错误最多额外请求一次模型；工具只执行一次，两次模型用量均记录。
模型执行异常、超时、回执错误、数学篡改或引用错误不自动重试。
保留旧完整讲解卡格式兼容；旧格式的业务字段须与本次可信回执完全一致。

教学解释仍是模型文字，后端没有证明其每个句子的数学正确性或自动保证 HINT 不泄题，
这些属于真实模型教学质量验收。

## 生产可信交付

ApplicationService.step 在推进前后检查 B 的 prepare_*_publication。
T2 沿用原逻辑；小数等值接 prepare_equivalence_publication/plan_published_equivalence；
T3 和已知长宽接 prepare_calculation_publication/plan_published_calculation。
长方形需具备当前版本计算及独立复核，才能产生交付消息。

顺序为保存最终消息、重读已提交会话与 context、调用 B 的交付计划、提交交付证据、
由 A.evaluate 计算终止状态。消息保存失败不产生交付证据；证据保存失败后再次 step
复用已保存消息且不重跑模型/工具。完成后重复 step 不重复调用或追加交付。
改题沿用 A/B 的版本失效及 REVISE/VERIFY，旧交付不能满足新版完成条件。

## 验证

```powershell
python -B -m unittest tests.integration.test_clever_production tests.integration.test_application -q
python -B -m unittest tests.agents.test_clever tests.runtime.test_dsh tests.integration.test_runtime_bridge -q
python -B -m unittest discover -s tests -t . -q
```

新增 test_clever_production 使用真实 FastAPI、未修改的 A/B 服务和真实本地 MCP，
显式注入模型替身；覆盖题型路由、当前版本交付、改题失效、单位、独立 EXPLAIN/HINT、
JSON 重试上限和用量、回执拒绝、错误数学旧卡拒绝、消息/证据保存冲突及幂等恢复。
不发送付费模型请求，不声称完成真实 DSH 模型回归，也不声称模型自主调用 MCP。

本地验证记录：全仓首次运行 292 项，8 处旧交付断言失败，其余通过；补充保存恢复和
改题测试后，相关 50 项通过；最终再增加独立 HINT 格式重试测试，新测试文件 11 项通过。
因此首批相关验证覆盖 51 个不同测试方法。首次全仓失败点如下两份旧测试所述。

B 的旧 tests/integration/test_math_entry_points.py 和 test_t3_published_calculation.py
将生产 step 的中间状态视为“尚未交付”，再手动触发测试交付；自动生产交付接通后，
后续按用户“不修改 A、B 业务代码”的要求，在这两份测试 setUp 中通过
enterContext(patch.object(service, "_publish_counterexample", return_value=None))
仅在当前测试实例中隔离 C 自动交付，保留手动交付的中间状态、保存冲突、旧版本拒绝
和幂等校验。测试结束自动恢复；生产代码和默认行为均不变。原断言不删除、不放宽。
test_clever_production 不使用这个隔离，仍验证真实生产 step 自动交付。

兼容调整后：上述两份旧测试与 C 生产测试合计 18 项通过；全仓重新运行
`python -B -m unittest discover -s tests -t . -q`，295 项全部通过（133.886 秒）。
未改 A/B 业务代码、未删除或跳过失败用例、未提交或推送。
