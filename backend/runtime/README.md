# 运行模块

当前三方接线入口为 IntegratedRuntime + EvidenceSessionStore/EvidenceSessionAdapter，见文末和 [接线说明](../../docs/ABC_Runtime_Integration.md)。以下保留 C 初始基础模块的独立用法。

本目录只实现运行基础设施；不改公共契约，不产生调度、终止或证据判断。
无新增依赖。mock 不连接 DSH，不调用 MCP，不计作正式实测。

## 接入方式

```python
from backend.runtime.executor import MockExecutor
from backend.runtime.logger import JsonlLogger
from backend.runtime.session import SessionStore, EngineSessionAdapter

logger = JsonlLogger("runs/development/events.jsonl")
runtime = MockExecutor(logger)
store = SessionStore()
# initial_snapshot 由调用方按现有 SessionSnapshot 契约提供，含 A/B 的数据。
session_id = store.create(initial_snapshot, policy="dynamic")
sessions = EngineSessionAdapter(store)
# A 当前 Engine 支持：Engine(updater=updater, runtime=runtime, sessions=sessions)
result = runtime.execute_agent(request)
```

`MockExecutor` 满足现有 `Runtime` 的 `execute_agent/log_event` 方法。
默认输出通用联调产物，支持三个角色；如需模拟业务产物或失败，向构造器传入
`scripted_result=AgentResult(...)`。返回的请求/角色/版本取自本次请求；产物带
`mock: true`，不会声称调用过工具。模拟失败通过脚本的 `error` 字段设置。
每次产生独立 result_id，入参和脚本均不被修改。

模型请求次数为 0，因为没有模型调用；Token 保持 null。日志事件 source 为 mock，
payload 含 request、result、session_id 和模拟用量。不要将这些记录混入正式成本。
A 可能还会记录处理后的角色事件；这与执行器原始事件是不同阶段，统计时不能重复计数。

## 会话与并发

- `create(snapshot, policy, session_id=None)` 返回 session_id；run_id 唯一映射到一个会话。
- `read(session_id)` 返回深拷贝快照及 revision。
- `save(session_id, snapshot, expected_revision=...)` 比较 revision 后保存，返回新 revision。
- 同版本的停止/更新也会递增 revision，所以旧请求无法覆盖它。
- task version 只能前进，state/control/schedule 版本必须一致。
- 本批实现要求新 run/task 创建新会话；同一 task 的条件变化通过版本递增保存。
- `metadata` 返回策略及轮询游标；`advance_turn` 由 A 在需要时调用，带 revision 检查。
- `step_guard(session_id)` 为非阻塞执行锁，重复进入抛出 `StepInProgress`，退出及异常均释放。
  调用方应将整个 step 放在 guard 内；用户事件更新仍可通过 read/save 进行。
- 原始旧结果应先记日志，再尝试保存；冲突抛 `SessionConflict`，调用方重新读取快照，
  不可用新 revision 强行重试写入旧结果。

`EngineSessionAdapter` 适配 A 当前的 `load(run_id)/save(snapshot)/session_id(run_id)`。
load/save 必须在同一线程执行。A 当前 Engine 自带 busy 防护；后续若接入其他入口，
统一复用 store 的 step_guard。store 和 adapter 均不自动调用调度或修改证据。

## 日志边界

每次追加一行 UTF-8 JSON，包含完整 DialogueEvent 和 UTC logged_at；IO 错误向上传播。
对嵌套凭证键、Bearer 和常见 sk- 密钥形式做尽力脱敏，不修改原始事件。
任意自由文本中的未知凭证形式不能保证识别，因此调用方仍须避免传入密钥及学生隐私。
同一文件使用同一个 JsonlLogger 实例；锁仅支持单进程多线程，不支持多个进程共写。
会话为纯内存存储，进程重启后丢失；不支持多 worker 共享。

## 测试

在仓库根目录运行，无需模型密钥：

```powershell
python -m unittest discover -s tests/runtime -v
```

全仓测试还需要根目录 requirements.txt 的 FastAPI、httpx 和 MCP SDK。
建议始终显式使用项目虚拟环境，避免安装和运行落在不同的 Python 中：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

上述命令无需激活脚本或模型密钥。MCP 测试启动本地 stdio 数学服务，
验证 Server/Client 往返；不代表已经完成 DSH 到 MCP 的集成验收。

覆盖角色请求关联、mock 失败、会话隔离、深拷贝、停止/版本冲突、并发 step、
异常释放锁、Engine 适配、日志脱敏、并发日志和 IO 异常。

## 与 A/B 集成的新入口

机灵鬼结构化产物、好榜样报告和 B 账本事务通过 `IntegratedRuntime`、`EvidenceSessionStore`、`EvidenceSessionAdapter` 接入 Engine。原有纯文本 DshExecutor 不变。详见 [A/B/C 接线说明](../../docs/ABC_Runtime_Integration.md)，其中区分正常无产物报告、真正执行失败，以及真实 MCP 与模型自主工具调用的边界。
