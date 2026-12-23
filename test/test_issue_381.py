"""ops-summary отделяет длительность работы этапа от времени --advance."""

import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))


class Issue381Test(unittest.TestCase):
    def test_work_and_wall_durations_are_additive(self):
        events = [
            {"stage": "controls", "kind": "attempt", "durationSec": 0.065,
             "workDurationSec": 44.5, "started": "2026-12-23T10:00:00+00:00",
             "finished": "2026-12-23T10:00:45+00:00"},
            {"stage": "controls", "kind": "attempt", "durationSec": 0.05,
             "workDurationSec": 30.0, "started": "2026-12-23T10:01:00+00:00",
             "finished": "2026-12-23T10:01:30+00:00"},
        ]
        summary = tools["summarize_operations"](events)
        self.assertEqual(summary["stages"]["controls"], 0.115)
        self.assertEqual(summary["workStagesSec"]["controls"], 74.5)
        self.assertEqual(summary["stageWallSec"]["controls"], 75.0)

    def test_legacy_journal_without_new_fields_still_summarizes(self):
        summary = tools["summarize_operations"](
            [{"stage": "controls", "kind": "attempt", "durationSec": 0.06}])
        self.assertEqual(summary["stages"]["controls"], 0.06)
        self.assertEqual(summary["workStagesSec"], {})
        self.assertEqual(summary["stageWallSec"], {})


if __name__ == "__main__":
    unittest.main()
