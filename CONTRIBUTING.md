# 三人协作约定（建议）

## 分支

公共骨架合入 main 后，从最新的 origin/main 创建个人分支。以 B 为例，C 将 b 换成 c。

```powershell
git fetch origin
git switch -c b --no-track origin/main
```

已有个人分支时切回该分支，提交本地修改后运行 `git fetch origin` 和 `git merge origin/main`。测试通过后推送个人分支，首次推送 B 使用 `git push -u origin b`。通过 Pull Request 合入 main，附测试命令和关键输入输出。

## 文件分工

角色、核心模块见 [README](README.md)。以下路径分别位于 backend/shared、backend/api、fixtures 和 experiments 下。

| 成员 | 契约 | API 文件 | 模拟数据 | 实验 |
| --- | --- | --- | --- | --- |
| A | decisions.py | control_routes.py | decisions/ | runner.py、cases/T2.json、metrics/scheduler.py |
| B | state.py | evidence_routes.py | state/ | cases/T3.json、metrics/evidence.py |
| C | runtime.py | session_routes.py、agent_routes.py | runtime/ | cases/T4.json、metrics/cost.py |

- A 汇总 common.py、services.py 和公共契约测试的修改。涉及其他模块的字段或调用方式先与使用方确认，再同步修改样例和测试。
- C 负责应用入口与路由注册，汇总 requirements.txt 和环境变量名。新增依赖在 PR 中说明用途。
- 模块测试放入 tests 下同名子目录。角色测试按 tests/agents/test_角色ID.py 分文件，集成测试按案例分文件。
- 本地密钥放入 .env。提交前检查 `git diff --cached`，确保没有密钥、真实学生信息或原始日志。
