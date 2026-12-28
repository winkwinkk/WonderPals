"""Saved batch results must retain tools, interventions and real B proof chains."""
import csv
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from experiments.eiem_batch import factory, review, eligible, TOOLS
from experiments.runner import Config, run_suite


class EvidenceBatch(TestCase):
    def test_paired_batches_and_reviewer_rejects_corrupted_math(self):
        for strategy in ("S1", "S2"):
            with self.subTest(strategy=strategy), TemporaryDirectory() as folder:
                reports = run_suite(factory, review,
                    Config("fixture-no-model", TOOLS, dynamic_strategy=strategy),
                    folder, simulated=True, eligible=eligible)
                self.assertEqual(len(reports), 6)
                self.assertEqual(len({r["session_id"] for r in reports}), 6)
                for report in reports:
                    self.assertEqual(report["verdict"], "PASS", report["reason"])
                    saved = json.loads(Path(report["log_path"]).read_text(encoding="utf-8"))
                    self.assertEqual(saved, json.loads(json.dumps(report)))
                    self.assertTrue(all(report["assessment"]["checks"].values()))
                    self.assertIsNone(report["metrics"]["total_tokens"])
                    events = {e["event_id"]: e for e in report["events"]}
                    counted_tools = []
                    for row in report["trace"]:
                        batch = [events[key] for key in row["event_ids"]]
                        execution = [e for e in batch if e["type"] in ("AGENT_RESULT", "AGENT_ERROR", "NO_CANDIDATE")]
                        self.assertEqual(len(execution), 1)
                        self.assertEqual(row["decision"], execution[0]["payload"]["decision"])
                        counted_tools.extend(e for e in batch if e["type"] == "TOOL_RESULT")
                        if row["decision"]["agent_id"]:
                            self.assertEqual(batch[0]["type"], "TOOL_RESULT")
                    self.assertEqual(len(counted_tools), report["assessment"]["tool_events"])
                    self.assertEqual(report["metrics"]["calls"], sum(e["type"] == "AGENT_RESULT" for e in events.values()))
                    case = report["case_id"]
                    expected = {"T2": (2, 3), "T3": (3, 6), "T4": (2, 3)}[case]
                    self.assertEqual(report["metrics"]["steps"], expected[report["policy"] == "round_robin"])
                    broken = deepcopy(report)
                    if case == "T2":
                        result = next(e for e in broken["events"] if e["type"] == "AGENT_RESULT")
                        result["payload"]["artifact"]["candidates"][0]["area"] = 99
                    elif case == "T3":
                        for node in broken["final"]["state"]["claims"]:
                            if node["version"] == 2 and node["content"].get("goal_key") == "calculation":
                                node["content"]["area"] = 24
                    else:
                        for node in broken["final"]["state"]["claims"]:
                            if node["source_id"] == broken["intervention"]:
                                node["status"] = "VERIFIED"
                    self.assertFalse(review(broken)["passed"])
                with next(Path(folder).rglob("summary.csv")).open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), 6)
                self.assertTrue(all(row["verdict"] == "PASS" for row in rows))
