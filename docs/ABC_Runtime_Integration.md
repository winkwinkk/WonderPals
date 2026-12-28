# A/B/C 三个接口的接线说明

## 本轮交付

新增机灵鬼与捣蛋鬼结构化入口、C 会话与 B 证据账本的原子适配器，以及正常无业务产物的角色报告路径。保留旧 DshExecutor 文本入口及旧 AgentResult 的默认行为。真实模型调用仍由现有 DshAdapter 执行，验证使用显式模型替身和真实本地 MCP，不消耗模型费用。

## 组装方式

```python
from backend.runtime.dsh_adapter import DshAdapter, DshSettings
from backend.runtime.evidence_session import EvidenceSessionStore, EvidenceSessionAdapter
from backend.runtime.integrated import IntegratedRuntime
from backend.runtime.logger import JsonlLogger
from backend.runtime.math_mcp import MathMcpClient
from backend.knowledge.state import EvidenceStateUpdater
from backend.orchestration.engine import Engine

# initial_snapshot 为新 run 的空证据快照，按现有契约提供任务、预算和控制状态。
# 若迁移已有任务，create 必须同时传入其匹配的 evidence_context。
store = EvidenceSessionStore()
session_id = store.create(initial_snapshot)
sessions = EvidenceSessionAdapter(store)

# 在应用 lifespan 中持有，不要在每次 Web 请求结束时关闭工具连接。
with MathMcpClient() as tools:
    runtime = IntegratedRuntime(
        DshAdapter(DshSettings.from_env()),
        JsonlLogger("runs/integrated/events.jsonl"),
        tools,
    )
    updater = EvidenceStateUpdater(sessions.load_context, sessions.stage, tools.capture)
    engine = Engine(updater, runtime, sessions)
    # 挂载 build_router(engine, resolve_run_id)，保持应用在此生命周期内运行。
```

DSH 的安装和模型配置继续按 backend/runtime/DSH.md。IntegratedRuntime 已内置 mischief、clever、role_model 三个角色路由；仍支持通过显式 delegates 替换角色执行器，不自动使用 mock。委托执行器如产生工具事件，需实现 take_tool_events(request_id)，返回当前请求的 TOOL_RESULT 列表，并使用传给 EvidenceStateUpdater 的同一可信捕获服务。纯文本 EXPLAIN/HINT 继续使用原 DshExecutor。此处实现的是“可信 Python 运行层调用 MCP、把回执交给 DSH 文本模型”，不是模型在 DSH 内自主发起工具调用。

## 1. 机灵鬼讲解卡与 B 数学产物

backend/agents/clever/structured.py 复用原讲解卡字段，新增显式 business 和 tool_result_ids。当前只接受受控 T3/T4 的 EXPLAIN，以及机灵鬼自己过期计算的 REVISE。

- T3 business.kind=rectangle_from_perimeter，提供 length、width、perimeter、area；投递 B 的 calculation 时去掉 kind。
- T4 business.kind=decimal_compare，保留 left/right 的原始小数字符串和 op，投递 comparison。
- 必须引用本次请求的成功工具回执；不从 final_answer 或讲解文本中提取、猜测数字。
- 题设必须对应当前任务版本；数学结果由 B 判定，运行层不把模型意见直接标为 VERIFIED。
- business=null 时只记录教学报告，不能生成完成证据。原讲解文字保留在 SessionSnapshot.messages，数学产物由 B 单独管理。

运行层先执行真实工具，再把实际回执加入模型输入。Engine 每步只登记一次 AgentRequest，按顺序消费本次工具事件，再提交角色结果。日志中的 runtime.dsh 是审计阶段；只有 Engine 发出的带 decision 的记录参与调度统计。

## 2. C 快照与 B 账本同时保存

EvidenceSessionStore 复用 C 的 SessionStore 锁、版本检查和 step_guard。read_pair 一次返回快照、账本和会话 revision；save_pair 在同一锁中检查会话 revision、证据 revision、运行/任务/题设版本和公开证据是否与账本判定一致，全部成功后才更新两份数据。

EvidenceSessionAdapter 为每线程、每 run 暂存事务。stage 只暂存；后续事件可以读到同事务内的新账本。Engine 预留执行步数时同时登记完整请求并保存，模型结果随后归约。角色结果与 checkpoint 干预在同一保存中提交。

- 保存冲突不覆盖新状态，丢弃本地暂存，必须重新读取完整快照与账本。
- checkpoint 抛异常时，尚未提交的工具和角色证据都不落入会话；已预留的步数及请求保留。
- step_guard 跨整个执行过程生效，两个 Engine 也不能同时执行同一会话；用户停止或改题仍可提交。
- 停止或改题之后到达的旧工具/角色结果只记日志，不进入当前数学状态。
- evidence-backed store 禁止用普通 save 单独覆盖快照，避免只保存一半。

该实现仍为单进程内存存储，重启后丢失。数据库持久化、多 worker 共享和崩溃恢复仍未实现。

## 3. 正常无产物的结果

AgentResult 增加默认 disposition=ready 和可选 report，旧调用方无需提供新字段。

| disposition | 引擎事件 | 行为 |
|---|---|---|
| ready | AGENT_RESULT | 业务产物交给 B，教学报告另存消息 |
| refuted | AGENT_REPORT | 不伪造负向 review；由真实工具证据推动 B 产生纠错待办 |
| needs_evidence | AGENT_REPORT | 记录证据不足，不计作执行失败 |
| report_only | AGENT_REPORT | 记录教学意见，不冒充业务产物或已交付答案 |

B 将正常报告保存在独立 reports 中，不参与数学证明重建。正常报告必须无业务产物、无 proposed_claims、无 error，且与已登记请求关联；格式或引用错误仍是 AGENT_ERROR。

每次角色执行占用一个步数，但正常报告不增加失败/停滞计数。如果真实工具回执带来不同的合法动作，按最新 B 状态继续；若仍只有同一个动作或没有新候选，暂停等待新证据或交付，避免重复空转。收到新事件后重新评估。

例如 T4 的 VERIFY 回执证明原观点错误，角色返回 refuted；B 产生 ERROR，下一步为 CORRECT。T3 核验者返回 needs_evidence 且仍需核验同一计算时暂停，不错误累计三次失败。工具失败且无法获得证据时可以直接返回 needs_evidence，不自动重试。

## HTTP 行为与验证边界

控制接口把 StepInProgress 和 SessionConflict 转换为 409，输入被 B 拒绝时返回通用 422，不向学生暴露原始内部异常。原 SessionSnapshot 和既有 POST 路径保持兼容。

运行 tests/integration/test_runtime_bridge.py 可检查：T2 同卡独立核验、T3 checkpoint 改题重算、T4 VERIFY→refuted→CORRECT、正常报告暂停/继续、真实工具错误、原子提交与冲突回滚、跨引擎互斥、停止后的迟到结果、批跑统计与 HTTP 错误。

尚未验证真实模型回答质量；未引入正式交付事件。测试里的完成验证明确使用测试交付，不能当作生产用户已看到答案。

## 本轮验证结果

新增十二项接口集成测试，合并后全量 189 项测试通过，pip check 无依赖冲突。原有 177 项测试保留通过；本轮没有使用密钥或发送真实模型请求。原始测试输出保存在被忽略的 runs/bridge-final-tests.txt。


## 捣蛋鬼与工具事件转交

内置 mischief / CHALLENGE 现在支持从受控 T2 题面起步，不需要预先注入挑战卡。计划和结果都必须对应当前任务、版本、目标与 CHALLENGE 待办。

1. 第一次 DSH 请求只提出两组正整数边长，使用 CandidatePlan；也可明确返回空候选和限制说明。运行层不固定写死两组边长。
2. 分别实际调用 rectangle_metrics，再调用 verify_same_perimeter_counterexample，所有事件绑定到同一次角色请求。
3. 只有真实工具确认反例成立，才发第二次 DSH 请求，提供本次真实回执生成挑战卡。沿用原 build_prompts/parse_card，额外核对当前周长及候选边长与实际调用参数一致。
4. challenge 交给 B 判定。协作请求字符串映射为 PEER_REVIEW 结构化建议；独立复核仍由 B 的待办和 A 调度触发。

找不到候选、等面积或周长不符时返回 report_only，不能据此断言猜想成立。工具失败返回 needs_evidence，跳过最终挑战卡模型请求；伪造引用或格式错误返回执行错误；数值虽格式正确但数学错误时仍由 B 拒绝。

两次捣蛋鬼模型请求合计为一次角色执行，审计用量累计两次调用已有的 SDK 用量事件，不能只记录最后一次。最终答案正式交付仍未实现，本轮完成测试使用显式测试交付。

通过 delegates 替换执行器时，运行层在 finally 中收取它的本次工具事件，连同中途失败前的部分回执一起转交。事件按 request_id 隔离、深拷贝后入队、取出后清空；Engine 统一投递一次，B 再通过独立 Capture 验证来源。委托执行器不应自行向 Engine 重复提交同一业务结果或同一工具事件。

测试：`python -m unittest tests.integration.test_mischief_runtime -v`。新增七项测试覆盖空会话 T2、换数、独立复核、未找到反例、真实工具错误、伪造引用、错误数学、委托部分失败及队列隔离。验证使用真实本地 MCP、真实 B 与角色解析器、明确的模型替身，不代表真实模型输出验收。

捣蛋鬼执行器补齐后，全量 196 项测试通过，pip check 无冲突。最新全量输出保存在被忽略的 runs/mischief-full-tests.txt；前述 189 项为三接口接线完成时的历史结果。

## 上传前同步基线

已合入 main 的 7b0f496。B 新增证据查询、指标和离线三方测试；无候选事件保留 B 的 NoCandidateObservation 审计，A 的正常报告与停止处理继续生效。B 离线 T2 运行层的重复请求登记已移除，执行前由 Engine 统一登记。合并后全量 226 项通过，pip check 无依赖冲突。
