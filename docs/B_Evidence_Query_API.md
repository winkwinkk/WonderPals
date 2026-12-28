# B-09 证据查询与会话接入

`GET /sessions/{id}/evidence` 从已提交的会话快照与 EIEM 账本读取证据。请求不执行模型、MCP 或数学工具，也不会重判、更新状态或读取原始运行日志。

## 查询与响应

| 参数 | 用法 |
| --- | --- |
| `id` | 路径参数，C 的会话 ID。必填。|
| `version` | 可选正整数。指定版本时只查该版本。 |
| `include_history` | 可选布尔值，默认 `false`。省略 `version` 时，设为 `true` 会查询当前及仍保留的历史版本。 |
| `claim_id` / `evidence_id` | 可选，至多选一个。以相应类型的记录为根追溯；同时保留其必要前提。 |
| `status` | 可选，取 `PENDING`、`VERIFIED`、`REJECTED`、`CONFLICT` 或 `INVALIDATED`。按查询版本当时的状态过滤根节点，前提仍随链返回。 |

`available_versions` 是当前任务可读的版本。每个 `versions[]` 返回 `root_ids`、去重后的 `records` 和追溯完整性诊断。`records[].status` 是所查版本的数学判定，`current_status` 是当前账本对同一节点的状态。改题后，在旧版本看到 `status=VERIFIED`、`current_status=INVALIDATED` 是正常的。`affected_by_revision=true` 说明旧节点受条件变更影响。旧长度或公式的原投影也可能失效，此时 `affected_by_revision=false`，新版可有重新投影的节点。历史按版保存改题前的最后一次状态。

每个记录列出状态、原因、来源 ID、事件 ID 及可定位的 Agent 与请求。`dependency_ids`、`evidence_ids` 来自 EIEM 的公开证明。`proofs` 列出当版有效的支持和反驳代表，包括未选中的备用支持。冲突可有两种极性，`selected` 均为 `false`。早期历史如果未保存有效论证账本，两类计数为 `null`，仍可追溯公开快照的依赖。历史节点的正确性来自当时的判定。查询时不会用当前条件重新判断。

工具证据的 `tool` 给出名称、参数、数学结构化返回、工具回执 ID、调用 ID、来源事件、请求、角色和版本。`mode=mcp_stdio` 表示可信执行边界记录的 MCP stdio 调用，`mock` 表示模拟。仅当未指定记录或状态过滤，列表会附上 `tool_observations`。其中 `direct_python` 的 `direct_only` 和各模式的 `failed` 用于诊断，均没有证明边。失败记录省略结果和原始错误。报告只返回确定性的数学字段，题目原始文本、模型自由文本、会话消息、用量、提供商错误文本、原始事件和密钥配置均不在响应中。

| HTTP | 含义 |
| --- | --- |
| `200` | 返回选定版本及证据。缺失引用收集到 `missing_ids`，损坏的循环通过 `cycle_detected` 标记。记录列表没有匹配项时可以为空。 |
| `404` | 未授权或不存在的会话由读取器以 `KeyError` 隐藏。请求的证据、命题或版本无匹配项时也返回 `404`。 |
| `409` | 会话、任务、版本、读取提交或来源不一致，或快照尚未和 EIEM 账本配对。 |
| `422` | 参数无效，例如版本非正整数、非法状态、未知参数或同时指定两种记录 ID。错误响应不会回显参数名和值。 |

## C 如何挂载

```python
from backend.api.evidence_routes import build_router

# existing_app 和 read_evidence 由 C 的应用组装层提供。
existing_app.include_router(build_router(read_evidence))
```

读取接口为 `read_evidence(session_id: str) -> EvidenceReadView`。在 C 的授权范围内，从同一次已提交的会话事务读出 `SessionSnapshot` 和 `EvidenceContext`，返回 `EvidenceReadView(session_id, snapshot, context, ledger_revision)`。`ledger_revision` 应取自与该快照一起提交的 EIEM 版本戳，采用 EIEM 更新后的 `context.revision`，与 `SessionStore` 的并发版本号分别维护。不能先后从可变化的内存对象读取两个最新值，或临时拿刚读到的账本版本号补写快照戳。读取过程中应保证这两个对象是隔离快照或稳定的只读视图。查询还会比对快照公开证据与 EIEM 判定的记录，并核对工具和角色请求的会话范围。

`caa81ba` 上的 `backend/runtime` 尚无生产会话读取。已检查 C 分支 `c24f3c4` 的 `SessionStore.read(session_id)`，它返回会话快照及会话版本，尚未一起返回 EIEM 账本或账本提交戳。后续复用该会话查找与访问控制，在同一事务读取 B 的账本。会话不存在或不可见时抛 `KeyError`；会话可见但证据账本尚未同步时抛 `EvidenceUnavailable`。FastAPI 应用、鉴权、会话持久化和正式 DSH 回执仍由 C 接入。接口验证使用测试提供者。

## 追溯与代价

1. 校验已提交视图，按版本建立记录索引。当前版读 `Judgment`。历史版读 `RevisionAudit.snapshot` 和改题时保存的有效论证集合。
2. 由选定根节点迭代遍历公开依赖，以及有效支持和反驳的所有前提。每个 ID 只展开一次，保留原论证关系。菱形共享前提只展示一份。前提未在该版本出现时记为缺失，不跨版本拼接。
3. 在已访问子图上用拓扑过程检查循环。返回前仅投影允许的数学数据及来源标识，不在读取时修复账本。

设 `V` 是当前账本公开记录数，`R` 是全部可信回执数，`H` 是保留版本数。初始一致性与回执索引花费 `O(V + R)`，版本排序花费 `O(H log H)`。每个所查版本扫描 `Vᵢ` 条快照记录，遍历访问到的 `Kᵢ` 个节点、`Jᵢ` 条有效论证和 `Eᵢ` 条前提边，关联来源使用字典。遍历和循环检查为 `O(Kᵢ + Jᵢ + Eᵢ)`；确定性输出另计根、记录、论证 ID 和缺失 ID 的排序，以及 JSON 投影和序列化。空间主要是索引、已访问节点、前提边和输出。未过滤的查询还会读取诊断工具观察。改题时另外保存一份旧版有效论证引用，便于按当时结论查询。

## 遗留项核对

| 项目 | 当前仓库情况 | 后续工作 |
| --- | --- | --- |
| `NO_CANDIDATE` | B-10 已按 A 的事件登记诊断，保留轮询空步与待回执信息。 | 联调时确认等待回执后如何恢复自动运行。 |
| `fixtures/state/` | 已有 T2 事件回放 JSON，B-10 新增 8 个可复现状态快照。 | 正式联调另保存真实运行轨迹。 |
| 证据完整率 | B-10 已冻结关键判断和分母，离线验证来源及依赖完整性。 | 接入真实运行记录和批跑，交叉复核指标。 |
| 纠偏评价 | B-10 已实现 T4 纠偏和 T3 改题评价。 | 接入生产交付与逐事件控制记录。 |

详见 [B-10 验收与联调说明](B_Final_Integration_Readiness.md)。

## 复现

```powershell
.\.venv\Scripts\python.exe -m unittest tests.integration.test_evidence -v
.\.venv\Scripts\python.exe -m unittest discover -s tests/knowledge -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -m pip check
```

下方是由 T4 reducer 先登记小数错误观点，再使用测试回执反驳后，通过 FastAPI 测试客户端取得的完整 `200` 响应。请求使用 `claim_id` 指向该次回放的错误命题。此例保留数学反证及来源，`mock` 标明回执性质。

```json
{
  "session_id": "benchmark",
  "run_id": "benchmark",
  "task_id": "T4",
  "current_version": 1,
  "available_versions": [
    1
  ],
  "versions": [
    {
      "version": 1,
      "superseded_by_event_id": null,
      "root_ids": [
        "decimal-assertion:31b1a7648032499033749ae69505cebf858e7ba7ad3f2dc791305b23f9ef63ad"
      ],
      "records": [
        {
          "id": "decimal-assertion:31b1a7648032499033749ae69505cebf858e7ba7ad3f2dc791305b23f9ef63ad",
          "kind": "claim",
          "version": 1,
          "status": "REJECTED",
          "current_status": "REJECTED",
          "reason": "Refuted by matching evidence",
          "invalidation_reason": null,
          "affected_by_revision": false,
          "content": {
            "left": "0.35",
            "right": "0.4",
            "kind": "decimal_compare",
            "op": "gt",
            "assertion": true
          },
          "source": {
            "type": "experiment",
            "id": "assertion",
            "event_id": "assertion",
            "event_type": "USER_INPUT",
            "agent_id": null,
            "request_id": null
          },
          "dependency_ids": [],
          "evidence_ids": [],
          "live_support_count": 0,
          "live_refutation_count": 1,
          "proofs": [
            {
              "id": "proof:390acef852bdcb82b883fd04b7522bbf3257f6d0a7079cf1809747fe5cd5ab3a",
              "polarity": "refute",
              "selected": false,
              "dependency_ids": [],
              "evidence_ids": [
                "receipt:e370c9659789de57b9a9fc4d636a878bbf84efa0eb246f9d3a5259a8a206113a"
              ],
              "condition_ids": [
                "decimal-operands:092a8d682190b6bc535811eaa575885e3205ba37f4b03477bfd14d4799b05a87"
              ],
              "rule_id": "decimal.compare@1",
              "independent_of": null
            }
          ],
          "tool": null
        },
        {
          "id": "decimal-operands:092a8d682190b6bc535811eaa575885e3205ba37f4b03477bfd14d4799b05a87",
          "kind": "evidence",
          "version": 1,
          "status": "VERIFIED",
          "current_status": "VERIFIED",
          "reason": "Current decimal operands",
          "invalidation_reason": null,
          "affected_by_revision": false,
          "content": {
            "left": "0.35",
            "right": "0.4",
            "kind": "decimal_operands"
          },
          "source": {
            "type": "student",
            "id": "question",
            "event_id": "question",
            "event_type": "USER_INPUT",
            "agent_id": null,
            "request_id": null
          },
          "dependency_ids": [],
          "evidence_ids": [],
          "live_support_count": 0,
          "live_refutation_count": 0,
          "proofs": [],
          "tool": null
        },
        {
          "id": "receipt:e370c9659789de57b9a9fc4d636a878bbf84efa0eb246f9d3a5259a8a206113a",
          "kind": "evidence",
          "version": 1,
          "status": "VERIFIED",
          "current_status": "VERIFIED",
          "reason": "Supported by matching evidence",
          "invalidation_reason": null,
          "affected_by_revision": false,
          "content": {},
          "source": {
            "type": "tool",
            "id": "verify-tool",
            "event_id": "verify-tool",
            "event_type": "TOOL_RESULT",
            "agent_id": "role_model",
            "request_id": "verify"
          },
          "dependency_ids": [
            "decimal-operands:092a8d682190b6bc535811eaa575885e3205ba37f4b03477bfd14d4799b05a87"
          ],
          "evidence_ids": [],
          "live_support_count": 1,
          "live_refutation_count": 0,
          "proofs": [
            {
              "id": "proof:57cfe36db3e3017b361b7bfc555c7f92fa45fd97ff91dce3f253ae28cb17114e",
              "polarity": "support",
              "selected": true,
              "dependency_ids": [],
              "evidence_ids": [],
              "condition_ids": [
                "decimal-operands:092a8d682190b6bc535811eaa575885e3205ba37f4b03477bfd14d4799b05a87"
              ],
              "rule_id": null,
              "independent_of": null
            }
          ],
          "tool": {
            "mode": "mock",
            "outcome": "evidence",
            "tool_name": "compare_decimal",
            "tool_result_id": "verify-tool",
            "request_id": "verify",
            "agent_id": "role_model",
            "event_id": "verify-tool",
            "call_id": "call-verify-tool",
            "version": 1,
            "arguments": {
              "left": "0.35",
              "right": "0.4"
            },
            "result": {
              "comparison": -1
            }
          }
        }
      ],
      "missing_ids": [],
      "cycle_detected": false,
      "tool_observations": []
    }
  ]
}
```
