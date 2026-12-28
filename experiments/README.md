# A5 / A6 联调

在 WonderPals 根目录安装 requirements.txt 后运行 `python -m unittest discover -s tests -v`。tests/integration/test_control.py 使用内存会话测试控制接口和批跑顺序，模拟产物不代表数学题实测。

## C 的 FastAPI 应用

```python
from backend.api.control_routes import build_router
app.include_router(build_router(engine, resolve_run_id))
```

传入 Web 专用的共享 Engine 和会话 ID 到 run_id 的查询函数。找不到时抛 KeyError。访问控制由应用提供。三个 POST 都返回 SessionSnapshot。/sessions/{id}/messages 接收以下 JSON，仅 text 必填。改题时传 change_constraints=true。建议同时提交当前版本，过期返回 409。B 在 update_state 中解析点名并负责升版。

```json
{"text":"帮我检查这两组边长","requested_agent":"role_model","version":1,"change_constraints":false}
```

/sessions/{id}/step 和 /sessions/{id}/stop 无需请求体。仅当 control_decision.status 为 CONTINUE 时才继续请求 step。

## 批跑

```python
from experiments.runner import Config, run_suite
reports = run_suite(factory, review, Config(model=model_id, tools=tool_names, max_steps=12),
                    eligible=eligible, simulated=True)
```

- factory(run_id, config) 为每次运行创建全新 Engine 与独立会话。C 按 config 配置模型、工具名元组、温度与 max_steps，初始 steps=0。配置仅填公开参数。框架检查会话独立及步数预算，实际模型与工具授权由 C 核对。
- B/C 输出的 AgentResult.artifact_type 暂约定 T3 为 calculation，T4 为 comparison。eligible(case_id, state, event) 在类型匹配后检查产物完整性，只有确认适合干预才返回 True。T4 的人为观点使用 source=experiment 和 injected=true，不能当成学生新任务。
- review(report) 独立核对 cases/ 对应判据。返回可序列化字典，包含布尔值 passed、文字 reason，并附最终结论、证据比例、纠偏判定及工具日志引用。仅在完成且必要干预已触发时调用。失败与未触发记录也保留最终快照和事件（如有）。
- C 在 usage_summary 提供累计 input_tokens、output_tokens、model_requests（含重试）。缺项保留 null。calls 仅统计角色调用，repeated_after_stall 为连续无进展期间同版本同目标同角色同动作的重复尝试，不能直接认定每次重试都无用。
- 默认跑 T2–T4 × 两策略。个人只测 T2 可传 cases=("T2",)。输出在 runs/mock/批次号/，逐例 JSON 和 summary.csv。接入真实模型、工具、状态及独立评审后才设 simulated=False，结果在 runs/formal/。使用合成题目，勿传入密钥或真实学生数据。模拟与正式标记由调用者负责。

## S1 / S2 动态策略配置

默认 `dynamic_strategy="S1"`，沿用动作优先级。选择 S2 时，在尊重学生点名后，优先选择同一角色、动作、目标组合能覆盖更多不同待办类型的候选，再按原动作优先级排序。重复的同类待办不增加覆盖数。候选合法性和终止规则保持一致。

直接运行引擎：`Engine(updater, runtime, sessions, dynamic_strategy="S2")`。

批跑时使用：

```python
config = Config(model=model_id, tools=tool_names, max_steps=12,
                dynamic_strategy="S2")
reports = run_suite(factory, review, config, eligible=eligible, simulated=True)
```

批跑按配置覆盖 factory 返回的引擎策略，仍运行 T2–T4 × 两策略共六次：选定的动态策略与固定轮询。固定轮询始终为 S0，不启用覆盖排序。逐例 JSON 和 summary.csv 的 `strategy` 字段记录实际策略；JSON 的 `config.dynamic_strategy` 记录整批选定的动态策略。原有 policy 字段和文件命名保持不变。

配置只接受 S1 或 S2，非法值立即报错。S2 的实际效果需要后续正式对照实验判断，当前测试验证配置传递、候选选择和报告记录。

## 真实 B 模块的模拟批跑

运行 `.venv/Scripts/python.exe -m experiments.eiem_batch`，分别执行 S1/S0 与 S2/S0 两批六次实验，输出到 runs/eiem_batch/mock/批次号/。每次独立创建会话与 EvidenceContext，使用真实 B 归约、证据校验和增量维护；角色脚本、mock 工具传输及测试交付均不代表 C 的生产实现。费用与模型请求数不估算，保留 null。

框架按执行记录定位调度信息，可记录工具回执先于角色结果的多事件步骤。模拟批跑实现、逐例检查见 experiments/eiem_batch.py，结果解读见 [本轮实验报告](EIEM_Batch_Report.md)。S1/S2 在这三个确定性案例中结果相同。

## 真实 MCP stdio 批跑

安装可选依赖 `.venv/Scripts/python.exe -m pip install -r requirements-mcp.txt` 后运行 `.venv/Scripts/python.exe -m experiments.eiem_mcp_batch`。该入口保留脚本角色与测试交付，但覆盖工具回执生成：丢弃传入的夹具计算结果，实际请求本地 MCP 服务，使用 structuredContent 和 isError 构造 B 回执。独立 Capture 来自 MathMcpClient 的实际调用登记表，未从事件标签推导。

输出在 runs/eiem_mcp/mock/，每批包含六例 JSON、summary.csv 及 mcp-audit.json 原始调用记录。simulated=true 表示仍未接入真实模型和生产交付，不表示工具传输为 mock。真实传输标记为 mcp_stdio。接口与边界详见 [真实 MCP 接入报告](MCP_Integration_Report.md)。

## 学生状态提示

新增只读 GET /sessions/{id}/feedback，返回 code、message、next_action、can_step，不改变现有三个 POST 或 SessionSnapshot。C 可在页面上展示提示并决定是否继续自动请求 step；详细状态及边界见 [提示设计](../docs/Student_Feedback.md)。
