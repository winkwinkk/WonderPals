# 机灵鬼：第二批交付

`agent.build_prompts(request)` 返回系统 Prompt 和 JSON 任务数据；
`agent.parse_card(raw, request, source_ids=...)` 严格校验讲解卡和引用范围。
独立任务在 context.question 传题目；群聊沿用 A 的 context.state/context.decision。
EXPLAIN 对应 explain 卡，HINT 对应 hint 卡；其他角色/动作明确拒绝。

卡片包含 topic、steps、example、final_answer、next_question、references、
pending_checks、collaboration_request。提示卡的 final_answer 必须为 null，
next_question 必填；Prompt 另要求所有说明和示例都不泄露原题答案。
结构校验无法证明模型绝不在自然语言步骤中泄露答案，仍需真实样例人工复核。
数学正确性也不能靠 JSON schema 保证，仍交给 B 核验。

当前真实执行器将产物标记为 explanation_card，结论仅列入 proposed_claims；
不写 VERIFIED、不决定讨论结束、不自行调用其他角色。
当前可引用来源为 state 中当前版本的 VERIFIED claims/evidence。
后续需要引用其他业务产物时，由调用方提供明确来源集合，不允许模型虚构编号。

真实启动及本地配置见 ../../runtime/DSH.md。
