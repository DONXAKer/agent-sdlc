import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))


class OperationsTest(unittest.TestCase):
    def test_all_distributions(self):
        events = [
            dict(stage="pre-series-smoke", kind="attempt", started="2026-01-01T00:00:00Z"),
            dict(stage="checks", kind="attempt", workDurationSec=80,
                 started="2026-01-01T00:01:00Z", finished="2026-01-01T00:02:20Z"),
            dict(stage="checks", kind="attempt", workDurationSec=5,
                 started="2026-01-01T00:02:10Z", finished="2026-01-01T00:02:15Z"),
            dict(stage="retro", kind="end", finished="2026-01-01T00:03:00Z")]
        for path in (ROOT / "implementations").glob("*/skills/sdlc-verify/tools/proof_cycle.py"):
            with self.subTest(path=path):
                fn = runpy.run_path(str(path))["summarize_operations"]
                result = fn(events)
                self.assertEqual(180, result["elapsedSec"])
                self.assertEqual(80, result["stageWallSec"]["checks"])
                self.assertEqual(["checks"], result["workDurationWarnings"])
                self.assertEqual(1, result["preSeriesAttempts"])
                other = [*events[:2], dict(events[2], started="2026-01-01T00:02:30Z",
                                          finished="2026-01-01T00:02:35Z"), events[-1]]
                self.assertEqual(85, fn(other)["stageWallSec"]["checks"])
                self.assertEqual([], fn(other)["workDurationWarnings"])

    def test_positive_review_with_finding(self):
        claims = {"limit": dict(approved=True, confirmedFinding="ошибка округления, trace.json")}
        events = tools["review_incidents"]({"review": {"claims": claims}})
        self.assertEqual("limit — ошибка округления, trace.json", events[0]["detail"])

    def test_approved_parking_finding_needs_its_own_fact(self):
        state = dict(review=dict(claims={"parking": dict(
            approved=True, confirmedFinding="5 HTTP 500 из 6 parking.json")}))
        check = tools["check_finding_facts"]
        with self.assertRaises(ValueError):
            check(state, [{"path": "other.json"}])
        check(state, [{"path": "parking.json"}])

    def test_effect_and_numbers(self):
        claim = dict(id="limit", entryPoint="read", expectedMeasured={"open":{"n":2}, "hidden":{"n":1}})
        actual = dict(entryPoint="read", effect={"delta":0}, measured={"n":1})
        verify = tools["verify_observation"]
        verify(claim, "hidden", dict(actual=actual))
        with self.assertRaises(ValueError):
            verify(claim, "open", dict(actual=actual))
        with self.assertRaises(ValueError):
            verify(claim, "hidden", dict(actual=dict(actual, effect={})))


if __name__ == "__main__":
    unittest.main()
