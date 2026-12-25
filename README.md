# WonderPals · 奇趣学伴

面向小学数学的多智能体学习系统。捣蛋鬼寻找反例，机灵鬼解释思路，好榜样核验依据。三个角色共用一套业务接口，支持独立任务与群聊协作的开发。

**D1 工程骨架** · 当前能运行公共契约测试和固定轮询选人逻辑。动态调度、模型、数学工具和 Web 应用仍待实现。

## 在 Windows 上运行测试

在仓库根目录使用 PowerShell 和 Python 3.12。测试无需模型密钥。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 开发入口

| 分支 | 角色 | 核心目录 |
| --- | --- | --- |
| a | [捣蛋鬼](backend/agents/mischief/) | [调度、终止与编排](backend/orchestration/) |
| b | [好榜样](backend/agents/role_model/) | [状态与证据](backend/knowledge/)、[数学工具](backend/math_mcp/) |
| c | [机灵鬼](backend/agents/clever/) | [执行与会话](backend/runtime/)、[前端](frontend/) |

先阅读[协作说明](CONTRIBUTING.md)和 [D1 接口草案](docs/D1.md)。三人以 [T2 模拟决策](fixtures/decisions/t2.mock.json)对齐数据，模拟样例不得用于正式评测。
