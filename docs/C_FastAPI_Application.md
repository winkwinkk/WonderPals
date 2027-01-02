# C：本地 FastAPI 应用

入口为 backend/api/app.py，应用工厂 create_app()，默认导出 app。
复用 A 的控制/反馈路由和 B 的证据路由，未改动它们的业务代码及公共契约。
当前为单进程本地开发版本；模型质量、正式交付及成本汇总的验收边界见下文。

## 启动

在项目根目录运行：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r backend/runtime/requirements-dsh.txt
.\.venv\Scripts\python.exe -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8000
```

打开 http://127.0.0.1:8000/docs 交互测试。模型配置按 backend/runtime/DSH.md
在本地 .env 填写。缺模型配置时应用仍可启动、创建和读取会话、接收题目、查看证据；
需要模型的请求返回 503，已有停止会话再次 step 不启动模型。
这不是 mock 模式：默认应用使用真实 DshAdapter 和真实本地 MathMcpClient。
测试通过 create_app(adapter=显式模型替身) 注入，不能算真实模型实测。

## C 的接口

### POST /sessions

```json
{"policy":"dynamic","dynamic_strategy":"S1","max_steps":12}
```

也可提交空对象使用默认值。policy 接受 dynamic/round_robin，dynamic_strategy 接受
S1/S2，max_steps 为 1–100 的整数。每个会话保存独立的策略和 Engine，不相互覆盖。
返回 201：

```text
{session_id, policy, dynamic_strategy, snapshot: SessionSnapshot}
```

创建时不调用模型或自动推进。snapshot 初始 goal=unset，由 A.evaluate 产生控制结论。
题目通过现有 POST /sessions/{session_id}/messages 发送，避免在创建接口重复 A 的逻辑。

### GET /sessions/{session_id}

返回现有 SessionSnapshot，不额外封装。读取为深拷贝，不执行模型或工具。
不存在的会话返回 404。

### POST /agents/{agent_id}/run

只执行指定角色，不调用 schedule/step 或邀请其他角色。每次新建隔离会话和请求。
返回 200：`{session_id, request_id, result: AgentResult, snapshot: SessionSnapshot}`。
调用已执行但角色失败时，仍返回 AgentResult.error，不伪造成功产物；前端必须检查该字段。

机灵鬼：

```json
{"text":"为什么 0.4 等于 0.40？","action":"EXPLAIN"}
```

action 默认 EXPLAIN，也支持 HINT。B 可识别的受控数学题在 EXPLAIN 时接入真实本地
MCP，后端从可信回执组装 comparison/calculation，教学讲解位于 result.report；
HINT 和 B 无法识别的题目沿用 DshExecutor 文本讲解，artifact 为 explanation_card。
不从教学文字提取数学证据，也不会在独立入口自动邀请其他角色。

捣蛋鬼：

```json
{"text":"周长为16的长方形面积一定相同吗？请举例并复核。","action":"CHALLENGE"}
```

运行两次该角色的模型请求及真实本地数学工具，仍算一次独立角色执行。
即使产物建议复核，也不启动好榜样。模型若找不到反例，保留正常报告。

好榜样：

```json
{"text":"比较0.35和0.4的大小","claim":"0.35>0.4","action":"VERIFY"}
```

先由 B 解析题设及原始学生观点，再为该唯一观点登记本次角色请求，执行真实 MCP 复算。
当前独立入口只支持 VERIFY；CORRECT/REVISE 依赖已有会话历史，由群聊编排处理。
不接受客户端提供任意 state、工具回执、版本、来源或证据，避免冒充可信状态。

## 已挂载的 A/B 路由

- POST /sessions/{id}/messages
- POST /sessions/{id}/step
- POST /sessions/{id}/stop
- GET /sessions/{id}/feedback
- GET /sessions/{id}/evidence

群聊示例：先创建会话，然后 messages 提交
`{"text":"长方形长6，周长20，求面积。","version":1}`，再 step。
改题使用 `{"text":"周长改为24，长仍为6。","change_constraints":true,"version":1}`。
version 取当前快照，过期返回 409。

B 当前支持受控题面而不是通用自然语言解析，例如小数题为“比较0.35和0.4的大小”。
不支持的题面返回 422。应用没有扩写 B 的题目解析规则。

## 生命周期和错误

应用 lifespan 持有一个 MCP 客户端及 Server 子进程，关闭时释放；不会每次 HTTP 请求
重启 Server。模型配置延迟读取。会话使用 EvidenceSessionStore/Adapter，证据查询
通过 read_pair 一次读取已提交快照与账本，传递真实 context.revision 给 B。

错误码：422 参数/题面无效，404 会话不存在，409 并发或版本冲突，503 模型配置缺失，
500 未预期内部错误。校验错误不回显原始请求参数，内部错误不返回原始异常。
模型执行失败通过 AgentResult.error 表示，和模型服务未配置的 503 区分。

默认面向单用户本机开发，仅监听 127.0.0.1，不提供登录或跨用户授权。
不要把此服务当成已具备业务鉴权的公网部署。内存会话重启即丢失，启动时保持单 worker。
默认不开放跨域；同源或 Vite proxy 可直接使用。需要跨域时通过
`create_app(cors_origins=("http://localhost:5173",))` 显式指定来源。

生产 step 已接入 B 的反例、小数等值、长方形计算可信交付：先保存 delivery 消息，
再调用对应 plan_published_* 提交交付证据，由 A.evaluate 判断完成；长方形需先完成独立复核。
本应用不会启用 plan_fixture_delivery，也不会因为页面出现消息就自行标记 COMPLETED。
真实模型质量和 DSH 自身的 MCP Client 接线仍需联调。本次四项修复及验证边界见
[C_Clever_Production_Fixes.md](C_Clever_Production_Fixes.md)。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest tests.integration.test_application -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

接口测试使用真实 A/B 服务、真实本地 MCP、明确的模型替身；覆盖三角色独立调用、
会话隔离、每会话策略、控制/证据/反馈接线、改题/停止、冲突、错误脱敏和关闭释放。
