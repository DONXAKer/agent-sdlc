#!/usr/bin/env python3
"""C v2 разрешает deferred-to-candidate до появления поведения."""

import copy
import json
import runpy
import tempfile
import unittest
import unittest.mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
proof_cycle = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))


def deferred_control():
    return {
        "status": "deferred-to-candidate",
        "reviewerReason": "В baseline нет наблюдаемого описания нового формата.",
        "acceptanceAssertions": ["После candidate описание читается через штатный интерфейс."],
    }


class DeferredControlsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        self.state["contract"]["contractVersion"] = "2.4"
        self.state["step"] = "controls"
        self.state["evidencePlan"] = {
            "format": {"procedure": "Прочитать описание формата и сверить с правилами."}
        }
        self.state["controls"] = {"format": deferred_control()}

    def test_source_bytes_and_history(self):
        import subprocess
        import sys
        ref = self.state["contract"]["sourceTextRef"]
        source = self.root / "original.txt"
        source.write_bytes(ref["text"].encode("utf8"))
        proof_cycle["check_original"](self.state["contract"], self.root, source)
        source.write_text("????", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            proof_cycle["check_original"](self.state["contract"], self.root, source)
        self.state["contract"]["contractVersion"] = "2.2"
        file = self.root / "state.json"
        file.write_text(json.dumps(self.state), encoding="utf8")
        cmd = [sys.executable, "-X", "utf8", "-B", str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"), str(file)]
        journal = self.root / "ops-journal.jsonl"
        journal.write_text(json.dumps({"stage":"controls","kind":"attempt","category":"preparation"}), encoding="utf8")
        output = subprocess.check_output(cmd + ["--ops-summary", str(journal)], encoding="utf8")
        self.assertEqual(json.loads(output)["attemptsByKind"]["preparation"], 1)
        receipt = subprocess.check_output(cmd + ["--series-summary"], encoding="utf8")
        self.assertEqual(json.loads(receipt), proof_cycle["series_summary"](self.state, self.root))
        self.assertNotEqual(0, subprocess.run(cmd, capture_output=True).returncode)

    def test_preparation_reports_all_missing_inputs(self):
        import sys
        folder = ROOT / "implementations/claude-code/skills/sdlc-verify/tools"
        with unittest.mock.patch.object(sys, "path", [str(folder), *sys.path]):
            check = runpy.run_path(str(folder / "chunk_preconditions.py"))["preparation_files"]
            with self.assertRaises(ValueError) as caught:
                check(self.root, 3, "locator.md", True)
            for name in ("locator.md", "chunk-3-journal.md", "chunk-2-attempt-*-evidence.json"):
                self.assertIn(name, str(caught.exception))

    def test_replay_preserves_already_saved_plan(self):
        old = copy.deepcopy(self.state)
        old["step"] = "contract"
        old.pop("controls")
        old.pop("evidencePlan")
        self.state.pop("controls")
        self.state["step"] = "evidencePlan"
        with self.assertRaisesRegex(ValueError, "format"):
            proof_cycle["transition"](old, self.state, self.root)
        proof_cycle["transition"](old, self.state, self.root, replay=True)

    def test_plan_requires_trace_before_controls(self):
        self.state.pop("controls")
        self.state["step"] = "evidencePlan"
        plan = self.state["evidencePlan"]["format"]
        for point in (None, {"id": " "}, {"file": "a", "lines": [True]}):
            plan["postcondition"] = point
            with self.assertRaisesRegex(ValueError, "format"):
                proof_cycle["validate"](self.state, self.root)
        for point in ({"id": "format"}, {"file": "a", "lines": [1]}):
            plan["postcondition"] = point
            self.assertEqual(proof_cycle["validate"](self.state, self.root), 1)

    def test_deferred_control_is_accepted_before_candidate(self):
        self.assertEqual(proof_cycle["validate"](self.state, self.root), 2)
        report = proof_cycle["report"](self.state)
        self.assertIn("deferred-to-candidate", report)
        self.assertIn("В baseline нет наблюдаемого описания нового формата.", report)

    def test_old_deferred_remains_readable_only_in_history(self):
        assertions = self.state["controls"]["format"]["acceptanceAssertions"]
        assertions.append(assertions[0])
        with self.assertRaisesRegex(ValueError, "Нет будущих assertions"):
            proof_cycle["validate"](self.state, self.root)
        for version in ("2.2", "2.3"):
            self.state["contract"]["contractVersion"] = version
            self.assertEqual(proof_cycle["validate"](self.state, self.root, historical=True), 2)
            with self.assertRaisesRegex(ValueError, "только для контракта C 2.4"):
                proof_cycle["validate"](self.state, self.root)

    def test_legacy_contract_rejects_deferred_control(self):
        self.assertEqual("2.4", proof_cycle["CURRENT_CONTRACT"])
        for version in (None, "2.1", "2.2", "2.3"):
            contract = {"contractVersion": version} if version else {}
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "только для контракта C 2.4"):
                proof_cycle["validate_deferred_control"](deferred_control(), "format", contract, 2)

    def test_deferred_requires_reason_and_assertions(self):
        self.state["controls"]["format"]["reviewerReason"] = "  "
        with self.assertRaisesRegex(ValueError, "Нет причины рецензента"):
            proof_cycle["validate"](self.state, self.root)

    def test_deferred_is_rejected_at_checks(self):
        self.state["step"] = "checks"
        with self.assertRaisesRegex(ValueError, "не разрешает checks"):
            proof_cycle["validate"](self.state, self.root)

    def test_blocked_env_cannot_be_reclassified_as_deferred(self):
        self.state["step"] = "baseline"
        observation = {
            "interface": "document",
            "action": "Прочитать описание формата",
            "expected": "Описание совпадает с правилами",
            "scenario": "open",
            "revision": "old",
            "inputs": {"line": 1},
            "actual": {"suiteFailedAtStartup": True, "assertionsRun": 0},
            "passed": False,
            "executedChecks": 0,
            "outcome": "BLOCKED_ENV",
        }
        path = self.root / "base.json"
        path.write_text(json.dumps({"open": False, "openObservation": observation}), encoding="utf8")
        self.state["baseline"] = {
            "revision": "old",
            "results": {
                "format": {
                    "path": "base.json",
                    "sha256": proof_cycle["digest"](path),
                    "passed": False,
                    "revision": "old",
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "BLOCKED_ENV нельзя переклассифицировать"):
            proof_cycle["validate"](self.state, self.root)

    def test_candidate_to_checks_requires_real_controls_and_saved_deferred(self):
        old = copy.deepcopy(self.state)
        old["step"] = "candidate"
        old["baseline"] = {"revision": "old", "results": {}}
        old["candidate"] = {"revision": "new", "paths": ["guide.md"]}
        old["attempts"] = [{"inputs": "a", "hypothesis": "h", "revision": "new"}]
        new = copy.deepcopy(old)
        new["step"] = "checks"
        new["controls"] = {"format": {"good": {"path": "g"}, "bad": {"path": "b"}}}
        new["controls"]["format"]["deferred"] = deferred_control()
        with unittest.mock.patch.dict(proof_cycle["transition"].__globals__,
                                      {"validate": lambda current, root, *, historical=False: 4 if current is old else 5}):
            proof_cycle["transition"](old, new, self.root)
        broken = copy.deepcopy(new)
        broken["controls"]["format"] = {}
        with unittest.mock.patch.dict(proof_cycle["transition"].__globals__,
                                      {"validate": lambda current, root, *, historical=False: 4 if current is old else 5}):
            with self.assertRaisesRegex(ValueError, "Изменена причина"):
                proof_cycle["transition"](old, broken, self.root)

    def test_mixed_claims_keep_ready_controls(self):
        old = copy.deepcopy(self.state)
        old["step"] = "candidate"
        old["baseline"] = {"revision": "old", "results": {}}
        old["candidate"] = {"revision": "new", "paths": ["guide.md"]}
        old["attempts"] = [{"inputs": "a", "hypothesis": "h", "revision": "new"}]
        ready = {"good": {"path": "g", "revision": "new"}, "bad": {"path": "b", "revision": "old"}}
        old["contract"]["claims"].append({
            "id": "rules",
            "observationInterface": "document",
            "action": "Прочитать правила",
            "expected": "Правила совпадают",
            "status": "UNVERIFIED",
        })
        old["controls"]["rules"] = ready
        new = copy.deepcopy(old)
        new["step"] = "checks"
        new["controls"] = {
            "format": {"good": {"path": "g2"}, "bad": {"path": "b2"}},
            "rules": {"good": ready["good"], "bad": {"path": "fresh", "revision": "new"}},
        }
        new["controls"]["format"]["deferred"] = deferred_control()
        with unittest.mock.patch.dict(proof_cycle["transition"].__globals__,
                                      {"validate": lambda current, root, *, historical=False: 4 if current is old else 5}):
            proof_cycle["transition"](old, new, self.root)
        changed = copy.deepcopy(new)
        changed["controls"]["rules"] = {"good": {"path": "other"}, "bad": {"path": "other-bad"}}
        with unittest.mock.patch.dict(proof_cycle["transition"].__globals__,
                                      {"validate": lambda current, root, *, historical=False: 4 if current is old else 5}):
            with self.assertRaisesRegex(ValueError, "Изменён ранее проверенный контроль"):
                proof_cycle["transition"](old, changed, self.root)

    def test_proven_baseline_cannot_be_deferred(self):
        self.state["step"] = "baseline"
        observation = {
            "interface": "document",
            "action": "Прочитать описание формата",
            "expected": "Описание совпадает с правилами",
            "scenario": "open",
            "revision": "old",
            "inputs": {"line": 1},
            "actual": {"text": "ok"},
            "passed": True,
            "executedChecks": 1,
        }
        hidden = dict(observation, scenario="hidden", inputs={"line": 2})
        path = self.root / "base.json"
        path.write_text(json.dumps({
            "open": True, "hidden": True,
            "openObservation": observation, "hiddenObservation": hidden,
        }), encoding="utf8")
        self.state["baseline"] = {
            "revision": "old",
            "results": {
                "format": {
                    "path": "base.json",
                    "sha256": proof_cycle["digest"](path),
                    "passed": True,
                    "revision": "old",
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "Deferred нельзя выдавать при подтверждённой базе"):
            proof_cycle["validate"](self.state, self.root)

    def test_nested_zero_run_cannot_be_deferred(self):
        self.state["step"] = "baseline"
        observation = {
            "interface": "document",
            "action": "Прочитать описание формата",
            "expected": "Описание совпадает с правилами",
            "scenario": "open",
            "revision": "old",
            "inputs": {"line": 1},
            "actual": {"suiteFailedAtStartup": False, "assertionsRun": 0},
            "passed": False,
            "executedChecks": 2,
            "outcome": "REFUTED",
        }
        path = self.root / "base.json"
        path.write_text(json.dumps({"open": False, "openObservation": observation}), encoding="utf8")
        self.state["baseline"] = {
            "revision": "old",
            "results": {
                "format": {
                    "path": "base.json",
                    "sha256": proof_cycle["digest"](path),
                    "passed": False,
                    "revision": "old",
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "Нулевой прогон нельзя переклассифицировать"):
            proof_cycle["validate"](self.state, self.root)

    def test_retry_candidate_can_refresh_controls(self):
        old = copy.deepcopy(self.state)
        old["step"] = "checks"
        old["baseline"] = {"revision": "old", "results": {}}
        old["candidate"] = {"revision": "new", "paths": ["guide.md"]}
        old["attempts"] = [{"inputs": "a", "hypothesis": "h", "revision": "new"}]
        old["controls"] = {"format": {"good": {"path": "g", "revision": "new"},
                                      "bad": {"path": "b", "revision": "new"}}}
        old["controls"]["format"]["deferred"] = deferred_control()
        new = copy.deepcopy(old)
        new["step"] = "candidate"
        new["candidate"] = {"revision": "newer", "paths": ["guide.md"]}
        new["attempts"] = old["attempts"] + [{"inputs": "b", "hypothesis": "h2", "revision": "newer"}]
        new["controls"] = {"format": deferred_control()}
        with unittest.mock.patch.dict(proof_cycle["transition"].__globals__,
                                      {"validate": lambda current, root, *, historical=False, replay=False: 5 if current is old else 4}):
            proof_cycle["transition"](old, new, self.root)
        broken = copy.deepcopy(new)
        broken["controls"]["format"] = {}
        with unittest.mock.patch.dict(proof_cycle["transition"].__globals__,
                                      {"validate": lambda current, root, *, historical=False, replay=False: 5 if current is old else 4}):
            with self.assertRaisesRegex(ValueError, "Повтор candidate должен вернуть"):
                proof_cycle["transition"](old, broken, self.root)


if __name__ == "__main__":
    unittest.main()
