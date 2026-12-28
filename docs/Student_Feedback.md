# 面向学生的状态提示

GET /sessions/{id}/feedback 读取当前状态，返回 code、message、next_action、can_step。复用控制路由的会话解析；访问权限仍由 C 的应用提供。接口不调用角色或工具，不修改状态，不回传原始异常和内部调试内容。

| code | 页面说明 | 下一步建议 |
|---|---|---|
| READY | 可以继续下一步讨论 | step |
| INVALID_RECTANGLE | 检查长、周长或整数边长要求 | edit_problem |
| WAIT_USER | 请补充题目或写下尝试 | edit_problem |
| WAIT_RESULT | 暂无可执行步骤，等待结果或交付 | wait |
| STEP_LIMIT | 达到本轮步数上限 | review |
| PAUSED | 暂停，先查看题目和已有结果 | review |
| STOPPED | 已停止，可以新建讨论 | none |
| COMPLETED | 必要检查已完成 | none |

例如长为 6、周长为 21 时：

```json
{
  "code": "INVALID_RECTANGLE",
  "message": "目前按整数边长计算，周长需要是偶数，请检查周长。",
  "next_action": "edit_problem",
  "can_step": false
}
```

只对 B 已解析为 solve 且提供整数 length/perimeter 的题目检查条件。奇数周长的提示限定于当前整数边长工具的适用范围，不声称一般长方形不能有奇数周长。

C 页面在提交消息或执行一步之后读取 feedback，仅在 control_decision.status=CONTINUE 且 can_step=true 时自动继续。提示接口是展示层建议，不改变 Engine 或 B 的控制契约；直接调用 step 仍按原规则执行，并在连续三次执行失败后暂停。修正条件须走原 messages 接口并设置 change_constraints=true，页面不直接修改 state。

MCP 原始 isError 与错误文本仅用于诊断和原始报告，不直接作为学生提示。WAIT_RESULT 不保证后台正在执行计算，也可能是在等待交付；C 需根据真实运行层进一步展示。
