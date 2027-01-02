# C：DSH 原生 MCP 主路径

默认真实 FastAPI 应用现使用 DshMcpClient。链路为：A 的请求 → C 的运行计划 →
DshAdapter.run_math → DSH SDK → DSH MCP 插件发现 B 工具 → 模型发起工具调用 →
B 的原 Server → SDK tool/call、tool/result → C 回执登记 → B 证据更新 → A 控制判断。
不修改 B 数学实现或 A 决策，也不从模型的最终回复中提取或猜测工具调用。

## 配置与执行

沿用 backend/runtime/DSH.md 的 SDK 和本地 Provider 配置。无需新密钥或新增依赖。
启动 `python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8000`。
创建会话后提交「为什么 0.4 等于 0.40？」并调用 step，即可走默认原生路径。
HINT 仍为文本教学；独立受控 EXPLAIN 与群聊使用相同原生工具边界。

每次工具阶段生成不含密钥的 MCP 插件补丁，使用 @deepseek-ai/dsh-mcp-client，
serverName=math，stdio command 为当前 Python，参数 -B -m backend.math_mcp.server。
工具命名 mcp__math__工具名，覆盖 B 的五个数学工具。Server 工作目录是项目根目录，
DSH 自身工作目录为隔离目录，防止 CLI 误读项目 .env 中的启动变量。
启动预算 15 秒，工具预算 10 秒，重连关闭；整个 worker 沿用父进程超时与子树清理。

运行层先按既有角色计划要求 DSH 调用指定工具一次，再用可信数学结果生成教学解释。
这是模型真实发起工具调用的受控流程，不是自由选工具的规划器，也未将两阶段合成一次请求。
一次简单机灵鬼执行通常包含工具阶段两次模型请求及教学阶段一次请求，全部计入审计。
默认不自动重试工具调用；格式重试只重试教学文字。

## 可信事件

DshMcpClient 只接受同一 worker 返回的一个 tool/call 与一个 tool/result，检查命名空间、
参数、配对 callId、事件先后和 isError。身份使用 DSH session_id + 实际 SDK callId，
绑定当前 run/task/request/version/unit；复用原调用会被拒绝。登记后的事件被修改时
capture 返回 None。B 的 Capture.mode 仍为 mcp_stdio，原公共契约不变。

SDK 暴露的工具返回是 tool/result.message.content 文本块，本实现解析其中由 B Server
返回的 JSON，不声称采集到了 SDK 未暴露的原始 JSON-RPC structuredContent。
原 SDK 调用与结果事件保存在 tools.audit，transport=dsh_mcp_stdio；实际工具事件经
现有 take_tool_events 交给 Engine。模型/工具事件只选取必要字段，不复制推理流。
无真实调用、错参数、多次调用、错 ID、重放或不支持的结果均失败，不降级成 Python 直算。
isError 生成失败回执，不生成成功数学证据。超时或 worker 崩溃时可能缺少最终事件及用量，
不得把这类缺失报告为零或成功。

显式 tools_factory=MathMcpClient 保留 Python MCP 兼容模式；显式注入模型替身的离线
测试默认沿用该模式。此类结果不能作为 DSH 原生 MCP 验收。默认真实服务无静默降级。

## 实际验证

已安装 SDK 0.3.0rc2，真实 Provider 为 ChatECNU，模型 ecnu-plus。
1. 原生探针发现并调用 compare_decimal(0.35,0.4)，SDK 回执 comparison=-1。
2. 默认应用提交小数等值题，DSH 调 equivalent_decimal(0.4,0.40)，回执
   equivalent=true、rule=trailing_zeros；B 正式接受证据和交付，最终 COMPLETED。
   共三次模型请求，输入 Token 3556、输出 Token 167，实际工具调用一次。

本机证据：C:\云计算\woderpals\runs\dsh-native-probe\report.json；
C:\云计算\woderpals\runs\native-live\report.json 和 events.jsonl。
SDK 工具事件、交付消息及 B evidence 查询结果均在第二份报告中。
尚未将全部五工具、三角色和两策略均宣称为真实模型验收；当前真实覆盖如上。

测试入口：`python -B -m unittest tests.runtime.test_dsh_mcp -v`。
覆盖 SDK 配对、参数/命名空间/次序、额外调用、工具错误、重放、来源伪造拒绝、
用量事件取出一次、非工具推理字段过滤及原生插件配置。

实现参照 [官方 MCP 插件说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)，
实际字段和事件以本机 SDK 探针结果为准。

最终版本另实测 0.08 与 0.080：默认应用同样完成可信交付，SDK 配对工具事件已写入
JSONL；三次模型请求，输入 Token 2184、输出 Token 151。报告位于同级 native-live-02/。
教学解释区分百分之八与千分之八十，逐项检查正确。

最终全仓验证：python -B -m unittest discover -s tests -t . -q，303 项全部通过。
新增 6 项原生路径测试含显式 SDK 替身，不混同上述真实 ChatECNU 验证。
