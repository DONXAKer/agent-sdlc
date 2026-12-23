import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = __import__("runpy").run_path(str(TOOL))


class Issue371Test(unittest.TestCase):
    def test_summary_from_events_with_retry_and_pause(self):
        events = [
            {"stage": "candidate", "kind": "start", "durationSec": 4},
            {"stage": "candidate", "kind": "retry", "durationSec": 3},
            {"stage": "review", "kind": "pause", "durationSec": 10},
            {"stage": "review", "kind": "end", "durationSec": 2},
        ]
        summary = tools["summarize_operations"](events, {"tokens": 12}, cycles=2)
        self.assertEqual(summary["retries"], 1)
        self.assertEqual(summary["pauses"], 1)
        self.assertEqual(summary["stages"]["candidate"], 7)
        self.assertEqual(summary["stages"]["review"], 12)
        self.assertIn("tokens", summary["usage"])

    def test_missing_usage_is_unmeasured(self):
        summary = tools["summarize_operations"](
            [{"stage": "applied", "kind": "end", "durationSec": 1}], None)
        self.assertEqual(summary["usage"], "не измерено")
        template = (ROOT / "templates/retro-a3.template.md").read_text(encoding="utf8")
        self.assertIn("не измерено", template)
        self.assertIn("## Сводка", template)

    def test_productivity_not_from_mtime_or_single_cycle(self):
        with self.assertRaisesRegex(ValueError, "mtime"):
            tools["summarize_operations"](
                [{"stage": "applied", "kind": "end", "mtime": 1, "durationSec": 1}], None)
        summary = tools["summarize_operations"](
            [{"stage": "applied", "kind": "end", "durationSec": 1}], {"tokens": 1}, cycles=1)
        self.assertEqual(summary["productivity"], "не измерено")


if __name__ == "__main__":
    unittest.main()
