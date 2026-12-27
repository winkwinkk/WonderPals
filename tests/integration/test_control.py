from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.api.control_routes import build_router
from experiments.runner import Config, run_suite
from experiments.metrics.scheduler import summarize
from . import test_engine


def fixture():
    base = test_engine.Integration()
    base.setUp()
    return base


class Routes(TestCase):
    def setUp(self):
        self.base = fixture()
        app = FastAPI()
        app.include_router(build_router(self.base.engine, lambda sid: "r"))
        self.client = TestClient(app)
        self.url = "/sessions/session-1/"

    def test_flow(self):
        res = self.client.post(
            self.url + "messages",
            json={"text": "请举例", "requested_agent": "mischief"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            self.base.runtime.log_event.call_args.args[0].payload["requested_agent"],
            "mischief",
        )
        self.assertEqual(
            self.client.post(self.url + "step").json()["last_schedule"]["action"],
            "CHALLENGE",
        )
        self.assertEqual(
            self.client.post(self.url + "stop").json()["control_decision"]["status"],
            "STOPPED",
        )
        self.client.post(self.url + "step")
        self.base.runtime.execute_agent.assert_called_once()

    def test_validation(self):
        self.assertEqual(self.client.post("/sessions/unknown/step").status_code, 404)
        for data in [
            {"text": " "},
            {"text": "a", "source": "tool"},
            {"text": "a", "requested_agent": "unknown"},
        ]:
            self.assertEqual(
                self.client.post(self.url + "messages", json=data).status_code, 422
            )
        data = {"text": "改题", "change_constraints": True, "version": 1}
        self.assertEqual(
            self.client.post(self.url + "messages", json=data).json()["state"][
                "version"
            ],
            2,
        )
        self.assertEqual(
            self.client.post(self.url + "messages", json=data).status_code, 409
        )


class Batch(TestCase):
    def factory(self, run, config):
        b = fixture()
        b.store.value.run_id = run
        b.store.session_id = lambda r: "session-" + r

        def update(s, e):
            if e.source == "experiment":
                self.assertTrue(s.completed_subgoals)
                s.issues = []
                s.completed_subgoals = []
                if e.type == "USER_CONSTRAINT_CHANGED":
                    s.version += 1
                return s
            if e.type == "USER_INPUT":
                self.trigger = (
                    "calculation" if "周长20" in e.payload["text"] else "comparison"
                )
            return b.update(s, e)

        def execute(req):
            result = b.execute(req)
            if req.action == "VERIFY":
                result.artifact_type = self.trigger
            return result

        b.runtime.execute_agent.side_effect = execute
        b.updater.update_state.side_effect = update
        return b.engine

    def batch(self, eligible):
        with TemporaryDirectory() as folder:
            reports = run_suite(
                self.factory,
                lambda report: dict(passed=True, reason="MOCK"),
                Config("mock", (), 9),
                folder,
                eligible=eligible,
            )
            self.assertEqual(len(list(Path(folder).rglob("*.json"))), 6)
            self.assertEqual(len(list(Path(folder).rglob("summary.csv"))), 1)
            return reports

    def test_interventions(self):
        reports = self.batch(lambda cid, s, e: True)
        self.assertEqual(len({r["run_id"] for r in reports}), 6)
        for r in reports:
            self.assertIn("metrics", r)
            self.assertIsNone(r["metrics"]["total_tokens"])
            self.assertEqual(r["metrics"]["calls"], 2)
            self.assertEqual(
                r["metrics"]["empty_slots"], int(r["policy"] == "round_robin")
            )
            if r["case_id"] == "T2":
                self.assertEqual(r["verdict"], "PASS")
                continue
            injected = [e for e in r["events"] if e["source"] == "experiment"]
            self.assertEqual(len(injected), 1)
            self.assertEqual(injected[0]["event_id"], r["intervention"])
            self.assertEqual(r["verdict"], "FAIL")
            self.assertEqual(r["trace"][-2]["control"]["status"], "CONTINUE")
            self.assertEqual(r["trace"][-1]["control"]["status"], "PAUSED")

    def test_untriggered(self):
        for r in self.batch(lambda *args: False)[2:]:
            self.assertEqual(r["reason"], "未触发干预")
            self.assertEqual(r["verdict"], "FAIL")

    def test_costs(self):
        row = dict(
            decision=dict(version=1, agent_id="clever", action="HINT", target_id="x"),
            empty=False,
            stalled=True,
        )
        totals = summarize(
            [row, row], dict(input_tokens=22, output_tokens=8, model_requests=4)
        )
        self.assertEqual(
            (
                totals["calls"],
                totals["model_requests"],
                totals["total_tokens"],
                totals["repeated_after_stall"],
            ),
            (2, 4, 30, 1),
        )
