# 真实 B 模块模拟批跑报告

本次验证真实 Engine、EvidenceStateUpdater、证据图归约、调度和批跑报告。角色输出为确定性脚本，工具回执标记 mock，T3/T4 使用数学纯函数产生模拟结果，T2 使用既有夹具。未调用模型或 MCP stdio；交付由显式测试专用 plan_fixture_delivery 生成。全部输出 simulated=true，不作为正式教学效果或模型成本实验。

## 结果

每批运行 T2/T3/T4 × 动态策略和固定轮询六次，分别选择 S1、S2，共十二次。全部 COMPLETED，逐例检查均为 PASS。

| 批次动态策略 | 案例 | 实际策略 | 步数 | 角色调用 | 空步 | 工具事件 | 结果 |
|---|---|---|---:|---:|---:|---:|---|
| S1 | T2 | S1 | 2 | 2 | 0 | 4 | PASS |
| S1 | T2 | S0 | 3 | 2 | 1 | 4 | PASS |
| S1 | T3 | S1 | 3 | 3 | 0 | 3 | PASS |
| S1 | T3 | S0 | 6 | 3 | 3 | 3 | PASS |
| S1 | T4 | S1 | 2 | 2 | 0 | 2 | PASS |
| S1 | T4 | S0 | 3 | 2 | 1 | 2 | PASS |
| S2 | T2 | S2 | 2 | 2 | 0 | 4 | PASS |
| S2 | T2 | S0 | 3 | 2 | 1 | 4 | PASS |
| S2 | T3 | S2 | 3 | 3 | 0 | 3 | PASS |
| S2 | T3 | S0 | 6 | 3 | 3 | 3 | PASS |
| S2 | T4 | S2 | 2 | 2 | 0 | 2 | PASS |
| S2 | T4 | S0 | 3 | 2 | 1 | 2 | PASS |

两种动态策略合计均为 7 步、7 次角色调用、0 空步；每批固定轮询合计 12 步、7 次角色调用、5 空步。差异来自固定轮询等待合法角色，不能据此推断减少模型调用或 token 成本。S1 与 S2 在这些受控案例中没有产生选择差异，本实验不足以说明 S2 优于 S1。input_tokens、output_tokens、model_requests 和 total_tokens 均保留 null。

## 逐例核验

- T2：5×3 与 6×2 的周长均为 16，面积分别 15、12；独立角色核验同一挑战卡，复核证据与原卡工具证据分离，交付后完成。
- T3：首次 calculation 后注入周长 24；旧计算作废，保留长 6，重新计算宽 6、面积 36，独立复核后交付。最终证明仅包含当前版本有效记录。
- T4：首次 comparison 后注入错误观点，错误断言被拒绝；好榜样纠正为 0.35<0.4，再测试交付。错误断言不进入完成证据链。

评审函数读取原始事件和最终公开状态，检查数学结果、独立复核、版本隔离、干预事件、工具事件数量及测试交付；没有使用模型评分。回归还验证篡改 T2 面积、T3 新版面积或 T4 错误观点状态时评审拒绝通过。

## 批跑修复与验证

一次角色执行先登记工具回执、再登记角色结果。runner 原先取 batch[0].payload.decision，会在工具事件先到时失败；现从 AGENT_RESULT、AGENT_ERROR 或 NO_CANDIDATE 中定位唯一调度记录，同时保留该步全部事件 ID。工具事件不被误计为角色调用。

相关回归 52 项通过，包括批跑 JSON/CSV 持久化一致性、事件归属、S1/S2 配置、T2/T3/T4 引擎与知识模块测试。未执行真实 MCP 测试。

复现命令：

```powershell
.\.venv\Scripts\python.exe -m experiments.eiem_batch
.\.venv\Scripts\python.exe -m unittest tests.integration.test_eiem_batch -v
```

## 本地原始报告

runs/ 由 git 忽略，以下链接仅指向本机此次报告；其他环境需重新运行。

- S1/S0：[summary.csv](../runs/eiem_batch/mock/9963adec9d714f4e8bcea88dc678b3fb/summary.csv)
- S2/S0：[summary.csv](../runs/eiem_batch/mock/1b75b09b8fb34692abf907d29b589f89/summary.csv)
