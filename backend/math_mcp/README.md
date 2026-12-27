# WonderPals Math MCP Server

为 WonderPals 角色提供可复用的精确数学工具。当前服务只注册 `compare_decimal`，计算由 `decimal_math.py` 中的纯函数完成。B 维护数学工具和服务端，C 负责 DSH 侧的 MCP 客户端、调用事件采集和接入验证。

## 环境与启动

已在 Windows 上验证 Python 3.13.2、Pydantic 2.14.4 和官方 Python MCP SDK **`mcp==1.30.0`**。在仓库根目录，使用项目 `.venv` 安装依赖并启动服务。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt 'mcp==1.30.0'
.\.venv\Scripts\python.exe -m backend.math_mcp.server
```

公共 `requirements.txt` 中的 MCP SDK 依赖由 C 后续汇总。服务以 stdio 运行，启动后等待客户端发送 MCP 消息。stdout 用于协议消息，日志走 stderr。启动服务无需模型密钥。

## `compare_decimal` 工具

`left` 和 `right` 都是必填 JSON 字符串。格式为 ASCII `[0-9]+(?:\.[0-9]+)?`，允许整数、前导零和末尾零。符号、指数、空白、非 ASCII 数字、`NaN` 和 `Infinity` 均不合法。`tools/list` 公布参数的字符串类型及必填字段，具体定点格式由计算函数完整校验。

成功时 `isError` 为 `false`，读取 `structuredContent.comparison`。`-1` 表示左侧较小，`0` 表示等值，`1` 表示左侧较大。失败时 `isError` 为 `true`，错误细节在 `content` 的文本中。

| `tools/call` 的 `arguments` | 返回结果 |
|---|---|
| `{"left":"0.35","right":"0.4"}` | `structuredContent` 为 `{"comparison":-1}` |
| `{"left":"0.4","right":"0.40"}` | `structuredContent` 为 `{"comparison":0}` |
| `{"left":"0.4","right":"0.35"}` | `structuredContent` 为 `{"comparison":1}` |
| `{"left":"1e2","right":"0.4"}` | `isError: true`，`left` 格式非法 |
| `{"left":0.35,"right":"0.4"}` | `isError: true`，`left` 必须是字符串 |
| `{"left":"0.35"}` | `isError: true`，缺少 `right` |

## 集成测试

```powershell
.\.venv\Scripts\python.exe -m unittest tests.math_mcp.test_server -v
```

测试用官方 SDK 客户端启动真实 Python 子进程，验证初始化、工具发现、Schema、结构化结果、错误后的继续调用和关闭后的正常退出。

## 给成员 C 的进程参数

| 参数 | 值 |
|---|---|
| 传输方式 | `stdio` |
| 可执行文件 | `<仓库绝对路径>\.venv\Scripts\python.exe` |
| 参数列表 | `["-m", "backend.math_mcp.server"]` |
| 工作目录 | `<仓库绝对路径>` |
| 工具名称 | `compare_decimal` |

建议先发现工具，再调用 `{"left":"0.35","right":"0.4"}`，核对实际返回的 `structuredContent.comparison` 为 `-1`，并记录工具调用 ID、参数和原始响应。上表是进程启动参数。当前已完成 Python SDK 客户端直连的 stdio 验证，DSH 侧的接入由 C 实测。
