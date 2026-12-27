# A 分支联调交接

当前为离线实现。先读 [公共契约](backend/shared/) 和 [控制 API、批跑接入说明](experiments/README.md)。下列字符串是 A 测试用的约定，待三人联调确认。现有数据见 [模拟快照](experiments/offline_cases.py) 与 [模拟执行器](tests/integration/test_engine.py)。

## 第一次联调先跑 T2

1. C 创建会话与独立 run_id，提供 Sessions.load/save/session_id、Runtime.execute_agent/log_event。首版每进程共享一个 Engine。C 在初始快照设置 budget.max_steps，维护 messages 和 usage_summary。当前仅步数参与预算检查。
2. 用户提交「周长为16的长方形面积一定相同吗？请举例并复核」。B 读取 USER_INPUT.payload.text，返回 goal=counterexample、constraints.require_review=true 和 CHALLENGE 待办。请在状态中保留题面和限制，当前角色请求的 context 只含 state、decision。点名从 payload.requested_agent 写入 progress.requested_agent。
3. C 根据 agent_id=mischief 调用 [build_prompts 和 parse_card](backend/agents/mischief/agent.py)。提供本次请求的两条 rectangle_metrics 回执、一条 verify_same_perimeter_counterexample 回执及允许引用的当前产物 ID。A 校验引用，B 判定数学有效性。C 将挑战卡字符串协作请求映射到 AgentResult 的结构化请求。引擎不会自动调用 parse_card。
4. B 记录卡 K、工具依据和已交付解释，完成 valid_pair 与 delivered。产生 PEER_REVIEW 待办，target_id=K，blocking=true。此时必须 CONTINUE。实际复核由好榜样进行，peer_review.dependency_ids 包含 K，evidence_ids 指向独立工具回执，source_id 能定位原始事件。复核通过后再清除待办。
5. A 核对 CHALLENGE → VERIFY → COMPLETED，检查引用、日志和停止后的零追加调用。换题再做一次捣蛋鬼独立实测。之后再接 T3、T4。

## B 的输入输出约定

|字段|当前读取方式|
|---|---|
|goal 与 completed_subgoals|qa 对应 answer、delivered；counterexample 对应 valid_pair、delivered，要求复核时加 peer_review；solve 对应 calculation、checked、delivered；hint 对应 safe_hint；quiz 对应 student_attempt、checked、feedback|
|claims / evidence|ID 跨两类唯一。content.goal_key 对应子目标。有效链所有记录均为本版 VERIFIED。source_type 使用 mischief、clever、role_model、student、tool、delivery。工具 source_id 区分独立复算|
|issues.kind|CHALLENGE、CHECK、PEER_REVIEW、CONFLICT、ERROR、STALE、HELP、EXPLAIN。拒绝错误观点后用 ERROR 指向 REJECTED 记录。修订用 STALE 指向保留原作者的旧记录|
|等待与暂停|SELF_TRY、NEED_INPUT、AWAIT_ANSWER、UNRESOLVABLE。收到学生新输入后及时更新等待项|
|progress|A 负责 steps、空步及执行错误计数。B 对正常产物更新 stagnant_steps，有进展清零。改题由 B 升版，保留适用依据并重新确认版本，旧结果只记日志|

## 联调前需要决定

- E1 已按卡检查跨角色复核。B 需让 delivered 与 peer_review 的 dependency_ids 都直接引用同一张 valid_pair 卡。多张卡分别记录复核和交付，混合多卡的单条依据不能证明其中任一卡已完成。回归测试见 tests/orchestration/test_offline.py 的 CardConsistency。
- T3/T4 暂无专门的初算动作。建议 B 首轮发 EXPLAIN 待办，C 让机灵鬼生成 calculation 或 comparison，随后 B 给出核验待办。人工干预必须先于终止判断。现有模拟批跑只验证时序。
- S2 目前仅离线 schedule(..., coverage=True) 可选。联调比较前由 A 打通 Engine 和实验配置，正式六次只保留选定动态策略与固定轮询。
- 当前同版本同目标重复失败靠连续三次停滞暂停。待 C 提供会话尝试历史后，A 补无新依据时的重复调度过滤。需约定真实用量限制、工具事件回传和 B 的逐例评价函数。

## 复核及提交建议

在 WonderPals 根目录使用 Python 3.12。运行 `.venv/Scripts/python.exe -m unittest discover -s tests -v` 和 `.venv/Scripts/python.exe -m pip check`。补测上述跨卡问题后再合并。模拟 CSV 仅供复核，正式日志放在被忽略的 runs/。提交前检查 git status -sb 和 git diff --cached --check，避免纳入 .env、.venv、真实日志。

建议分两次提交。第一批为捣蛋鬼、编排与决策、离线实验和对应测试。第二批为 API、依赖、正式实验框架、案例、交接文档与 test_control.py。requirements.txt 由 C 汇总，合并前核对版本。
