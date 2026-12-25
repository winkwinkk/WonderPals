# 开发说明

## 分支

从最新的 origin/main 创建个人分支。已有分支直接同步 main。以下以 B 为例。

```powershell
git fetch origin
git switch -c b --no-track origin/main
```

已有个人分支时切回该分支，提交本地修改后运行 `git fetch origin` 和 `git merge origin/main`。测试通过后推送个人分支，首次推送 B 使用 `git push -u origin b`。通过 Pull Request 合入 main，附测试命令和关键输入输出。

## 文件分工

各列依次对应 backend/shared、backend/api、fixtures 和 experiments 下的文件。

| 成员 | 契约 | API 文件 | 模拟数据 | 实验 |
| --- | --- | --- | --- | --- |
| A | decisions.py | control_routes.py | decisions/ | runner.py、cases/T2.json、metrics/scheduler.py |
| B | state.py | evidence_routes.py | state/ | cases/T3.json、metrics/evidence.py |
| C | runtime.py | session_routes.py、agent_routes.py | runtime/ | cases/T4.json、metrics/cost.py |

- A 汇总 common.py、services.py 和公共契约测试的修改。涉及其他模块的字段或调用方式先与使用方确认，再同步修改样例和测试。
- C 负责应用入口与路由注册，汇总 requirements.txt 和环境变量名。新增依赖在 PR 中说明用途。
- 模块测试放入 tests 下同名子目录。角色测试按 tests/agents/test_角色ID.py 分文件，集成测试按案例分文件。
- 本地密钥放入 .env。提交前检查 `git diff --cached`，确保没有密钥、真实学生信息或原始日志。

## D1 接口草案

| 负责人 | backend/shared 下的文件 | 本轮需要确认 |
| --- | --- | --- |
| A | common.py、decisions.py | 三个角色 ID、动作、五种控制状态、版本从 1 开始 |
| B | state.py | issues 仅列未解决事项，确认 kind 枚举、复核证据关联、子目标名称和无进展计数 |
| C | runtime.py | 确认会话读写与并发接口、同步或异步执行、工具事件回传方式、用量单位 |
| 三人 | services.py | 暂用同步协议，预算键名与上限、轮询游标持久化及会话 ID 映射待定 |

A 调用 B.update_state → evaluate → 仅 CONTINUE 时 schedule → 校验版本、停止和预算 → C.execute_agent → 记录事件并更新状态 → 再判断。每个 step 最多执行一个角色。旧版本结果只记日志。NO_CANDIDATE 不调用模型，按是否缺学生输入等待或暂停。

## T2 联调

fixtures/decisions/t2.mock.json 是独立分支示例集合，数组顺序不代表真实运行轨迹。U1 为提问，card1 为挑战卡，I2 为待办，E1、E2 为两组数学依据，review1 为跨角色复核依据。B、C 可沿用这些 ID 补状态与执行样例。

动态策略预期由捣蛋鬼挑战，再由好榜样引用原卡核验。仅有正确反例仍需继续。固定轮询从机灵鬼开始。两策略共用终止条件、模型、工具及预算。

模拟样例只用于联调，不能计入正式评测。
