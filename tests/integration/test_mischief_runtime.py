"""T2 from user input through real MCP and built-in mischief/role_model routing."""
import json
from unittest import TestCase

from backend.knowledge.state import plan_fixture_delivery
from backend.orchestration.termination import evaluate
from backend.runtime.integrated import IntegratedRuntime
from tests.integration.test_runtime_bridge import ScriptedModel, harness, incoming


class MischiefModel(ScriptedModel):
    def __init__(self, *, pairs=((5, 3), (6, 2)), malformed=False, unknown_reference=False, wrong_area=False):
        super().__init__()
        self.pairs, self.malformed = pairs, malformed
        self.unknown_reference, self.wrong_area = unknown_reference, wrong_area

    def run(self, system, user, *, agent_id):
        if agent_id != "mischief":
            return super().run(system, user, agent_id=agent_id)
        self.calls.append(agent_id)
        data = json.loads(user)
        if "runtime_receipts" not in data:
            output = {"candidates": [{"length": a, "width": b} for a, b in self.pairs],
                      "reason": "尝试两组不同组合；尚未经过工具核验。"}
            if self.malformed:
                output["candidates"] = output["candidates"][:1]
        else:
            first, second, verified = data["runtime_receipts"]
            rows = [{**r["result"], "tool_result_id": r["tool_result_id"]} for r in (first, second)]
            if self.wrong_area:
                rows[0]["area"] += 1
            refs = [r["tool_result_id"] for r in (first, second, verified)]
            if self.unknown_reference:
                refs.append("invented-receipt")
            output = {"proposition": "同周长的长方形面积一定相同", "constraints": {
                "perimeter": data["context"]["state"]["constraints"]["perimeter"]}, "candidates": rows,
                "references": refs, "conclusion": "两组周长相同，面积不同，请同伴核验。",
                "pending_checks": ["独立核验同一张挑战卡"], "collaboration_request": "请好榜样复核这张卡。"}
        return {"final_response": json.dumps(output, ensure_ascii=False), "session_id": "scripted-model",
                "events": [{"type": "assistant/message", "usage": {"inputTokens": 5, "outputTokens": 3}}]}


class MischiefRuntimeTests(TestCase):
    def test_t2_from_empty_state_challenge_and_independent_review_with_changed_numbers(self):
        for perimeter, pairs, strategy in ((16, ((5, 3), (6, 2)), "S1"), (20, ((6, 4), (5, 5)), "S2")):
            with self.subTest(perimeter=perimeter, strategy=strategy), harness(MischiefModel(pairs=pairs), fixtures=True) as (engine, store, sessions, runtime, model, tools):
                engine.dynamic_strategy = strategy
                engine.submit_event("run1", incoming(f"周长为{perimeter}的长方形面积一定相同吗？请举例并复核。"))
                self.assertEqual(store.read_pair("session1")[1].results, {})
                challenged = engine.step("run1")
                self.assertEqual(challenged.last_schedule.action, "CHALLENGE")
                self.assertEqual(challenged.state.completed_subgoals, ["valid_pair"])
                self.assertEqual([i.kind for i in challenged.state.issues], ["PEER_REVIEW"])
                _, ctx, _ = store.read_pair("session1")
                challenge = next(iter(ctx.results.values()))
                card_id = ctx.aliases[challenge.result_id]
                self.assertEqual(challenge.agent_id, "mischief")
                self.assertEqual(challenge.collaboration_request["kind"], "PEER_REVIEW")
                self.assertEqual(len(challenge.tool_result_ids), 3)
                self.assertTrue(all(r.capture.mode == "mcp_stdio" for r in ctx.receipts.values()))
                reviewed = engine.step("run1")
                self.assertEqual(reviewed.last_schedule.target_id, card_id)
                self.assertEqual(reviewed.last_schedule.agent_id, "role_model")
                self.assertEqual(reviewed.state.completed_subgoals, ["valid_pair", "peer_review"])
                self.assertEqual(reviewed.state.progress.steps, 2)
                self.assertEqual(reviewed.control_decision.status, "CONTINUE")  # No production delivery yet.
                self.assertEqual(model.calls, ["mischief", "mischief", "role_model"])
                self.assertEqual(len(tools.audit), 4)
                self.assertEqual(len({a["call_id"] for a in tools.audit}), 4)
                _, ctx, _ = store.read_pair("session1")
                self.assertEqual(len(ctx.results), 2)
                self.assertEqual(len(ctx.receipts), 4)
                self.assertEqual(len(ctx.requests), 2)
                original = {ctx.receipts[key].capture.call_id for key in challenge.tool_result_ids}
                review = next(r for r in ctx.results.values() if r.agent_id == "role_model")
                self.assertTrue(original.isdisjoint(ctx.receipts[key].capture.call_id for key in review.tool_result_ids))
                # Two model requests belong to one mischief execution; don't lose the planning usage.
                log = [json.loads(line) for line in runtime.logger.path.read_text(encoding="utf-8").splitlines()]
                usage = next(e["payload"]["usage"] for e in log if e["source"] == "runtime.dsh")
                self.assertEqual(usage, {"model_requests": 2, "input_tokens": 10, "output_tokens": 6})
                self.assertEqual(sum(e["type"] == "TOOL_RESULT" for e in log), 4)
                self.assertEqual(sum("decision" in e["payload"] for e in log), 2)
                current = sessions.load("run1")
                plan = plan_fixture_delivery(current.state, sessions.load_context(ctx.scope), "fixture-delivery", card_id)
                sessions.stage(plan)
                current.state, current.control_decision = plan.next_state, evaluate(plan.next_state)
                sessions.save(current)
                self.assertEqual(current.control_decision.status, "COMPLETED")
                self.assertEqual(engine.step("run1"), current)
                self.assertEqual(len(tools.audit), 4)

    def test_no_plan_or_non_counterexample_stays_unresolved_without_fabricated_card(self):
        for pairs, expected_calls in (((), 0), (((5, 3), (3, 5)), 3), (((5, 3), (6, 3)), 3)):
            with self.subTest(pairs=pairs), harness(MischiefModel(pairs=pairs)) as (engine, store, sessions, runtime, model, tools):
                engine.submit_event("run1", incoming("周长为16的长方形面积一定相同吗？请举例并复核。"))
                result = engine.step("run1")
                self.assertEqual(result.control_decision.status, "PAUSED")
                self.assertEqual(result.state.completed_subgoals, [])
                self.assertEqual(result.state.progress.stagnant_steps, 0)
                self.assertEqual(result.messages[-1]["disposition"], "report_only")
                self.assertEqual(model.calls, ["mischief"])
                self.assertEqual(len(tools.audit), expected_calls)
                _, ctx, _ = store.read_pair("session1")
                self.assertEqual(ctx.results, {})
                self.assertEqual(len(ctx.reports), 1)
                engine.step("run1")
                self.assertEqual(model.calls, ["mischief"])

    def test_invalid_model_output_is_not_verified(self):
        for options, tool_count, error_count in (({"malformed": True}, 0, 1),
                ({"unknown_reference": True}, 3, 1), ({"wrong_area": True}, 3, 0)):
            with self.subTest(options=options), harness(MischiefModel(**options)) as (engine, store, sessions, runtime, model, tools):
                engine.submit_event("run1", incoming("周长为16的长方形面积一定相同吗？请举例并复核。"))
                result = engine.step("run1")
                self.assertNotIn("valid_pair", result.state.completed_subgoals)
                self.assertEqual(result.state.progress.stagnant_steps, error_count)
                self.assertEqual(len(tools.audit), tool_count)
                _, ctx, _ = store.read_pair("session1")
                if options.get("wrong_area"):
                    self.assertEqual([i.kind for i in result.state.issues], ["ERROR"])
                else:
                    self.assertEqual(ctx.results, {})

    def test_actual_tool_errors_stop_without_calling_final_card_model(self):
        for failed_tool, expected_calls in (("rectangle_metrics", 1), ("verify_same_perimeter_counterexample", 3)):
            with self.subTest(failed_tool=failed_tool), harness(MischiefModel()) as (engine, store, sessions, runtime, model, tools):
                class FailingTools:
                    def call(self, req, name, arguments, **kwargs):
                        arguments = dict(arguments)
                        if name == failed_tool:
                            arguments["width" if name == "rectangle_metrics" else "first_width"] = 0
                        return tools.call(req, name, arguments, **kwargs)
                runtime.tools = FailingTools()
                engine.submit_event("run1", incoming("周长为16的长方形面积一定相同吗？请举例并复核。"))
                result = engine.step("run1")
                self.assertEqual(result.control_decision.status, "PAUSED")
                self.assertEqual(result.messages[-1]["disposition"], "needs_evidence")
                self.assertEqual(result.state.completed_subgoals, [])
                self.assertEqual(model.calls, ["mischief"])
                self.assertEqual(len(tools.audit), expected_calls)
                self.assertTrue(tools.audit[-1]["raw_response"]["isError"])
                self.assertEqual(store.read_pair("session1")[1].results, {})


class DelegatedToolsTests(TestCase):
    def test_delegated_events_are_isolated_by_request_and_defensively_copied(self):
        from backend.shared.runtime import AgentResult, DialogueEvent
        from tests.runtime.helpers import request
        class Delegate:
            def __init__(self):
                self.originals = {}
                self.events = {}
            def execute_agent(self, req):
                event = DialogueEvent(event_id="event-" + req.request_id, run_id=req.run_id,
                    task_id=req.task_id, version=req.version, type="TOOL_RESULT", source="runtime",
                    related_ids=[], payload={"receipt": {"request_id": req.request_id, "tool_result_id": req.request_id}})
                self.originals[req.request_id] = event
                self.events[req.request_id] = [event]
                return AgentResult(agent_id=req.agent_id, request_id=req.request_id, version=req.version,
                    result_id="result-" + req.request_id, artifact_type=None, artifact=None,
                    proposed_claims=[], references=[], tool_result_ids=[], collaboration_request=None,
                    error=None, disposition="report_only", report={"explanation": "仅测试队列转交"})
            def take_tool_events(self, request_id):
                return self.events.pop(request_id, [])
        delegate = Delegate()
        runtime = IntegratedRuntime(None, None, None, delegates={"mischief": delegate})
        for key in ("one", "two"):
            runtime.execute_agent(request("mischief", key))
        delegate.originals["one"].payload["receipt"]["tool_result_id"] = "mutated"
        first = runtime.take_tool_events("one")
        self.assertEqual(first[0].payload["receipt"]["tool_result_id"], "one")
        self.assertEqual(runtime.take_tool_events("one"), [])
        self.assertEqual(runtime.take_tool_events("unknown"), [])
        self.assertEqual(runtime.take_tool_events("two")[0].payload["receipt"]["request_id"], "two")
        self.assertEqual(delegate.events, {})

    def test_delegated_mischief_tools_are_forwarded_once_and_review_can_continue(self):
        with harness(MischiefModel()) as (engine, store, sessions, runtime, model, tools):
            delegate = IntegratedRuntime(model, runtime.logger, tools)
            runtime.delegates["mischief"] = delegate
            engine.submit_event("run1", incoming("周长为16的长方形面积一定相同吗？请举例并复核。"))
            result = engine.step("run1")
            self.assertEqual(result.state.completed_subgoals, ["valid_pair"])
            _, ctx, _ = store.read_pair("session1")
            request_id = next(iter(ctx.requests))
            self.assertEqual(len(ctx.receipts), 3)
            self.assertEqual(delegate.take_tool_events(request_id), [])
            self.assertEqual(runtime.take_tool_events(request_id), [])
            self.assertEqual(runtime.take_tool_events("other-request"), [])
            reviewed = engine.step("run1")
            self.assertEqual(reviewed.state.completed_subgoals, ["valid_pair", "peer_review"])
            self.assertEqual(len(tools.audit), 4)

    def test_delegate_failure_keeps_its_partial_real_receipts(self):
        with harness(MischiefModel()) as (engine, store, sessions, runtime, model, tools):
            class PartialFailure:
                def __init__(self):
                    self.events = {}
                def execute_agent(self, req):
                    self.events[req.request_id] = [tools.call(req, "rectangle_metrics", {"length": 5, "width": 3})]
                    raise RuntimeError("private-provider-diagnostic")
                def take_tool_events(self, request_id):
                    return self.events.pop(request_id, [])
            delegate = PartialFailure()
            runtime.delegates["mischief"] = delegate
            engine.submit_event("run1", incoming("周长为16的长方形面积一定相同吗？请举例并复核。"))
            failed = engine.step("run1")
            self.assertEqual(failed.state.completed_subgoals, [])
            self.assertEqual(failed.state.progress.stagnant_steps, 1)
            _, ctx, _ = store.read_pair("session1")
            self.assertEqual(len(ctx.receipts), 1)
            self.assertEqual(ctx.results, {})
            self.assertEqual(delegate.events, {})
            self.assertEqual(runtime.take_tool_events(next(iter(ctx.requests))), [])
            lines = [json.loads(line) for line in runtime.logger.path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(sum(e["type"] == "TOOL_RESULT" for e in lines), 1)
            errors = [e for e in lines if e["type"] == "AGENT_ERROR" and "decision" in e["payload"]]
            self.assertEqual(len(errors), 1)
            self.assertNotIn("private-provider-diagnostic", str(errors))
