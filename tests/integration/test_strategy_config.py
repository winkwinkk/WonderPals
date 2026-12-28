"""Strategy selection through the engine and persisted paired-run reports."""
import csv
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from backend.orchestration.termination import evaluate
from experiments.offline_cases import cases
from experiments.runner import Config, run_suite
from tests.integration.test_control import fixture


def competition():
    return next(s for name, s, *_ in cases() if name == "competition-Z")


class StrategyConfiguration(TestCase):
    def test_engine_selects_coverage_target_and_preserves_default(self):
        for strategy, expected in (("S1", "K"), ("S2", "Z")):
            with self.subTest(strategy=strategy):
                base = fixture()
                state = competition()
                base.store.value.state = state
                base.store.value.control_decision = evaluate(state)
                engine = replace(base.engine, dynamic_strategy=strategy)
                result = engine.step("r")
                request = base.runtime.execute_agent.call_args.args[0]
                self.assertEqual(request.target_id, expected)
                self.assertEqual(result.last_schedule.target_id, expected)
                self.assertEqual(result.state.progress.steps, 1)
        self.assertEqual(fixture().engine.dynamic_strategy, "S1")

    def test_round_robin_ignores_dynamic_strategy(self):
        decisions = []
        for strategy in ("S1", "S2"):
            base = fixture()
            state = competition()
            state.progress.steps = 2  # role_model's slot
            base.store.value.state = state
            base.store.value.control_decision = evaluate(state)
            engine = replace(base.engine, policy="round_robin", dynamic_strategy=strategy)
            decisions.append(engine.step("r").last_schedule)
        self.assertEqual(decisions[0], decisions[1])
        self.assertEqual(decisions[0].target_id, "K")

    def test_invalid_strategy_rejected(self):
        with self.assertRaises(ValueError):
            Config("mock", (), dynamic_strategy="S3")
        with self.assertRaises(ValueError):
            replace(fixture().engine, dynamic_strategy="S3")

    def test_batch_overrides_factory_and_records_effective_strategy(self):
        def factory(run, config):
            base = fixture()
            base.store.value.run_id = run
            base.store.session_id = lambda _: "session-" + run
            original = base.update

            def update(state, event):
                return competition() if event.type == "USER_INPUT" else original(state, event)

            base.updater.update_state.side_effect = update
            # Deliberately opposite: the batch configuration must prevail.
            base.engine.dynamic_strategy = "S1" if config.dynamic_strategy == "S2" else "S2"
            return base.engine

        for strategy, target in (("S1", "K"), ("S2", "Z")):
            with self.subTest(strategy=strategy), TemporaryDirectory() as folder:
                reports = run_suite(factory, lambda _: dict(passed=True, reason="fixture"),
                    Config("mock", (), 9, dynamic_strategy=strategy), folder, cases=("T2",))
                self.assertEqual(len(reports), 2)
                dynamic, baseline = reports
                self.assertEqual(dynamic["trace"][0]["decision"]["target_id"], target)
                self.assertEqual(dynamic["strategy"], strategy)
                self.assertEqual(baseline["strategy"], "S0")
                self.assertEqual(baseline["trace"][-1]["decision"]["target_id"], "K")
                for report in reports:
                    stored = json.loads(Path(report["log_path"]).read_text(encoding="utf-8"))
                    self.assertEqual(stored["strategy"], report["strategy"])
                    self.assertEqual(stored["config"]["dynamic_strategy"], strategy)
                with next(Path(folder).rglob("summary.csv")).open(encoding="utf-8-sig", newline="") as stream:
                    self.assertEqual([row["strategy"] for row in csv.DictReader(stream)], [strategy, "S0"])
