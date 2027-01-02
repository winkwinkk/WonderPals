# C：真实 ChatECNU EXPLAIN 回归

本次使用最新本地项目代码、现有 DshAdapter → Python worker → 官方 DSH SDK →
ChatECNU（ecnu-plus）链路，未使用模型替身，也未改成直接请求模型 HTTP API。
学校服务密钥来自本地 .env，不写入报告或提交文件。

## 首次真实调用发现的问题

三组用例共返回五次真实模型回答。文本 EXPLAIN 两次输出均因字符串内部双引号未转义
而被拒绝，不能当成通过；其解释还错误地把十分之一细分为百分之一说成对半分。
接口小数等值用例第一次也出现同类 JSON 问题，格式重试后通过；长方形用例通过。
失败回答保留在本地 runs/chat-ecnu-real-regression-01/report.json，未丢弃失败样本。

## 本轮 C 修复

- 统一文本和可信数学入口的教学 JSON 输出指令，只填写 explanation 和可选 self_check；
  移除文本 Prompt 中旧讲解卡字段的矛盾要求。
- EXPLAIN 可说明答案；HINT 才要求保留学生作答。修正此前把不泄题要求同时施加到
  EXPLAIN 的指令。self_check 是给学生的问题，不是模型自我核对的陈述。
- 明确字符串内引用词语用中文「」，提供合法 JSON 示例，格式重试明确要求修正引号。
  解析仍严格拒绝非法 JSON；没有使用替换引号等猜测式修补。
- 限制讲解简短，只呈现核对正确的最终教学步骤；明确一个十分之一是十个百分之一，
  细分应十等分而非对半分。可信入口要求说明与本次 MCP facts 一致。
- 增加 C 测试覆盖新旧输出指令冲突、EXPLAIN/HINT 区别、未转义引号拒绝和合法引号保留。

## 修复后真实结果

| 入口与问题 | JSON/产物 | 数学讲解逐项核对 |
| --- | --- | --- |
| DshExecutor 文本 EXPLAIN：为什么 0.4 等于 0.40，用十分之一和百分之一解释 | 首次通过 | 每个十分之一再分十份，4×10=40 个百分之一，解释正确 |
| POST /agents/clever/run：为什么 0.4 等于 0.40 | 首次通过，comparison 与真实 equivalent_decimal 回执一致 | 4 个十分之一等于 40 个百分之一，末尾添零大小不变，正确 |
| POST /agents/clever/run：长 5、宽 3，求周长和面积 | 首次通过，calculation 与真实 rectangle_metrics 回执一致 | 周长 2×(5+3)=16，面积 5×3=15，正确，未凭空补单位 |

三组样本共三次模型请求，无格式重试；输入 Token 合计 4427，输出 Token 合计 405，
来自本次 SDK assistant 事件，未推算金额。两个接口用例分别真实调用一次本地 MCP。
长方形模型仍返回完整 Markdown JSON 围栏，解析器正常接受，不影响产物。

原始最终回答、会话标识、JSON 检查及逐项数学复核存于本机
`C:\云计算\woderpals\runs\chat-ecnu-real-regression-02\report.json`，运行日志为同目录 events.jsonl。
本地手动脚本为 `C:\云计算\woderpals\runs\chat_ecnu_explain_regression.py`。
这些运行产物位于 Git 忽略的 runs 内。脚本中的 ObservedRealAdapter 调用真实
DshAdapter.run，仅采集最终回答以供审核，不替换或伪造模型响应。

## 验收边界

结论仅覆盖以上三份实际回答，不代表任意题面都能保证数学正确或永不产生非法 JSON。
文本入口无工具证据；数学接口的业务字段由可信工具组装，模型教学文字仍需质量评估。
本次只调用机灵鬼 EXPLAIN，未声称完成 HINT、好榜样 VERIFY 或群聊完整模型回归。
未修改 A、B 业务代码、公共契约、前端或本地密钥配置；未提交、推送。

## 自动测试复核

新增的 C 回归测试与相关执行器/生产测试共 26 项通过。
随后执行 `python -B -m unittest discover -s tests -t . -q`，
全仓 297 项全部通过（148.930 秒）。全仓测试仍使用各测试显式注入的模型替身，
与上面三组真实 ChatECNU 调用分别记录，不混淆验证口径。
