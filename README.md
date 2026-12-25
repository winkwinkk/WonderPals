# WonderPals · 奇趣学伴

面向小学数学的多智能体学习系统。目前已实现公共接口校验和固定轮询选人，群聊和 Web 页面仍在开发。

## 分工

- A（a）捣蛋鬼，负责调度、终止、编排和实验框架。
- B（b）好榜样，负责状态、证据、纠偏和数学工具。
- C（c）机灵鬼，负责模型执行、会话和 Web 页面。

## 在 Windows 上运行测试

在仓库根目录使用 PowerShell 和 Python 3.12。测试无需模型密钥。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
