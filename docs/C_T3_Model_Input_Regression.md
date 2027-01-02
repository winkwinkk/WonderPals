# C：T3 模型输入修复与真实回归

基线 c/0c88f60，叠加本地 C 修复，未提交推送。
此前真实 T3 的结构化状态、MCP 计算及正式证据均正确，但好榜样按旧周长 20
解释新版结果，故此前完整验收为失败，不因 evidence 5/5 而忽略教学错误。

## 修复范围

C 的 IntegratedRuntime 在调用教学模型之前统一调用 project_current_conditions。
仅对 solve 任务的模型输入投影，保留其他题型原行为。

- current_task 提供请求版本、目标和当前结构化条件。
- historical_material.stored_problem_text 保留原始题面，并标明只用于追溯。
- 模型输入中的顶层 constraints、嵌套 context.state.constraints 移除 problem_text，
  保留其余当前条件；旧 problem/question 展示字段改为当前条件描述。
- 系统指令明确以当前条件讲解，历史题面或待核验观点不能覆盖当前条件；
  旧题下正确的答案在改题后失效，不应被说成原来算错。

投影从序列化输入创建独立副本，不改 AgentRequest、B 状态、历史证据、
原始题面、proposition、工具参数及数学回执。A/B 的提示和核验业务代码不变。
机灵鬼 EXPLAIN/REVISE 和好榜样 VERIFY 都经过该 C 边界，避免只修其中一个入口。

## 真实回归

使用 ChatECNU/ecnu-plus、DSH 原生 MCP、生产 FastAPI API 和动态策略：

1. 长6、周长20：EXPLAIN 得宽4、面积24。
2. 首份计算后、独立复核前，经 messages 正式改题为周长24、长仍6。
3. 版本升为2，旧计算失效；保留长与公式；REVISE 得宽6、面积36。
4. 好榜样收到 current_task.version=2、perimeter=24；原题面只在历史字段。
   实际讲解按「24÷2−6=6，6×6=36」确认正确，没有再按周长20质疑新版结果。
5. 当前版本独立复核、可信交付、COMPLETED；完成后重复 step 不新增调用，快照不变。

B 正式证据指标 5/5；失效、长保留、公式保留、重算与复核指标均 complete。
实际 3 次角色执行、3 次原生 MCP 工具调用、9 次模型请求，输入 Token 11019、
输出 Token 502，总计11521。未估算费用；缺角色耗时仍为 null。

原始模型输入/回答、逐阶段快照、SDK 工具事件、证据与成本报告：
`C:\云计算\woderpals\runs\t3-native-e38970737d\report.json`，同目录 events.jsonl。
上次失败报告 `t3-native-68149a1101/report.json` 保留，未覆盖。

## 测试和边界

tests/runtime/test_model_input.py 检查历史与新版条件分离、请求/原始状态不变、
事实字段不变、非 solve 输入不变，以及真实 A/B/MCP 配合显式模型替身的改题链路。
新增及相关运行桥接测试18项通过，和上述真实模型回归分别记录。

这是 C 的输入歧义修复，不是任意教学文字的数学证明；B 的长方形教学一致性校验
未修改，仍可作为后续加固事项。本次只验证一个动态策略 T3，不宣称固定轮询或 T4 通过。

最终全仓验证：python -B -m unittest discover -s tests -t . -q，306 项全部通过（151.770 秒）。
