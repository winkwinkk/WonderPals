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
