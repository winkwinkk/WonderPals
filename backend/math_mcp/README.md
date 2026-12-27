# WonderPals Math MCP Server

为 WonderPals 角色提供可复用的精确数学工具。当前服务注册 V3.0 的五个基础工具，计算由 `decimal_math.py` 和 `rectangle.py` 中的纯函数完成。B 维护数学工具和服务端，C 负责 DSH 侧的 MCP 客户端、调用事件采集和接入验证。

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

## `equivalent_decimal` 工具

判断两个小数字符串表示的数值是否相同。`left` 和 `right` 为必填 JSON 字符串，格式与 `compare_decimal` 相同。交换参数不会改变结果或规则。成功时 `isError` 为 `false`，`structuredContent` 的 Schema 如下。

```json
{
  "type": "object",
  "required": ["equivalent", "rule"],
  "properties": {
    "equivalent": {"type": "boolean"},
    "rule": {"type": "string", "enum": ["trailing_zeros", "numeric_equivalence", "not_equivalent"]}
  }
}
```

| `rule` | 含义 |
|---|---|
| `trailing_zeros` | 数值相等，整数部分的文本完全相同，表示上的差异仅来自小数末尾添零或去零。包括 `2` 与 `2.000`。 |
| `numeric_equivalence` | 数值相等，适用一般等值判断。包括完全相同的表示，以及整数部分前导零有差异的表示。 |
| `not_equivalent` | 数值不同，`equivalent` 为 `false`。 |

| `tools/call` 的 `arguments` | 返回结果 |
|---|---|
| `{"left":"0.4","right":"0.40"}` | `{"equivalent":true,"rule":"trailing_zeros"}` |
| `{"left":"02.3","right":"2.30"}` | `{"equivalent":true,"rule":"numeric_equivalence"}` |
| `{"left":"0.35","right":"0.4"}` | `{"equivalent":false,"rule":"not_equivalent"}` |
| `{"left":"1e2","right":"0.4"}` | `isError: true`，`left` 格式非法。 |
| `{"left":"0.4","right":null}` | `isError: true`，`right` 必须是字符串。 |

工具错误的细节在 `content` 中，失败响应没有 `structuredContent`。

## 长方形工具

三个长方形工具的参数都是必填的 JSON 正整数，例如 `3`。`true`、`3.0`、`"3"`、`null`、零和负数会返回工具错误。所有边长及周长使用同一长度单位，面积使用对应的平方单位。两个边长允许以任意顺序传入。

| 工具 | 参数 | 成功结果 |
|---|---|---|
| `rectangle_metrics` | `length`, `width` | 四个整数字段 `length`、`width`、`perimeter`、`area`。周长为 `2 * (length + width)`，面积为 `length * width`。 |
| `rectangle_from_perimeter` | `length`, `perimeter` | 与 `rectangle_metrics` 相同。周长必须为偶数并大于 `2 * length`，宽为 `perimeter // 2 - length`。 |
| `verify_same_perimeter_counterexample` | `first_length`, `first_width`, `second_length`, `second_width`, `target_perimeter` | `first` 和 `second` 各自包含四个长方形整数字段，同时返回目标周长、约束判断、面积差异、反例结论和原因。 |

反例工具的 `target_perimeter` 是给定的核验条件。若目标为正奇数，整数边长的长方形无法满足它，工具正常返回周长不匹配。`matches_target_perimeter` 仅在两组实际周长都等于目标时为 `true`，`areas_differ` 独立表示面积是否不同。`is_counterexample` 在两个条件都成立时才为 `true`。

| `reason` | 核验依据 |
|---|---|
| `perimeter_mismatch` | 至少一组实际周长不等于目标。可通过 `first.perimeter` 和 `second.perimeter` 定位。 |
| `equal_area` | 两组都满足目标周长，但实际面积相等。 |
| `different_areas` | 两组都满足目标周长，且实际面积不同，反例成立。 |

典型请求及结果节选如下。成功响应中的对象位于 `structuredContent`。合法输入不构成反例时，`isError` 仍为 `false`。

| 工具与 `arguments` | 实测结果 |
|---|---|
| `rectangle_metrics` · `{"length":3,"width":5}` | `{"length":3,"width":5,"perimeter":16,"area":15}` |
| `rectangle_from_perimeter` · `{"length":6,"perimeter":20}` | `{"length":6,"width":4,"perimeter":20,"area":24}` |
| `rectangle_from_perimeter` · `{"length":6,"perimeter":24}` | `{"length":6,"width":6,"perimeter":24,"area":36}` |
| `rectangle_from_perimeter` · `{"length":6,"perimeter":21}` | `isError: true`，周长必须为偶数。 |
| `verify_same_perimeter_counterexample` · `{"first_length":5,"first_width":3,"second_length":6,"second_width":2,"target_perimeter":16}` | 两组周长均为 `16`，面积为 `15` 和 `12`，`is_counterexample: true`，`reason: "different_areas"`。 |
| `verify_same_perimeter_counterexample` · `{"first_length":5,"first_width":3,"second_length":3,"second_width":5,"target_perimeter":16}` | 两组周长均为 `16`，面积均为 `15`，`is_counterexample: false`，`reason: "equal_area"`。 |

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
| 工具名称 | `compare_decimal`、`equivalent_decimal`、`rectangle_metrics`、`rectangle_from_perimeter`、`verify_same_perimeter_counterexample` |

建议先发现工具，再用 `compare_decimal` 比较 `"0.35"` 与 `"0.4"`，核对 `structuredContent.comparison` 为 `-1`。也可用 `equivalent_decimal` 比较 `"0.4"` 与 `"0.40"`，核对 `equivalent` 为 `true` 且 `rule` 为 `trailing_zeros`。联调时记录工具调用 ID、参数和原始响应。当前已完成 Python SDK 客户端直连的 stdio 验证，DSH 侧的接入由 C 实测。
