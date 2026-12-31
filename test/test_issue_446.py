#!/usr/bin/env python3
"""C 2.4 проверяет повышение бюджета на живой истории и в автономном ZIP."""

import hashlib
import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path

import test_series_retro

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
TEMPLATE = ROOT / "templates/initial-v2.json"
tools = test_series_retro.tools


def write_json(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode())
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Issue446Test(unittest.TestCase):
    def setUp(self):
        fixture = test_series_retro.SeriesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.project = fixture.root / "budget-project"
        self.project.mkdir()
        (self.project / "guide.md").write_text("Описание", encoding="utf8")
        (self.project / "rules.md").write_text("Правила", encoding="utf8")
        self.series = self.project / ".sdlc"
        self.first = self.series / "first"
        self.first.mkdir(parents=True)
        self.root = self.series / "second"
        self.root.mkdir()
        revision = tools["revision_of"](tools["snapshot_files"](self.project))
        self.state = json.loads(json.dumps(fixture.state).replace('"new"', '"' + revision + '"'))
        refs = []
        tools["collect_refs"](self.state, refs)
        for ref in refs:
            path = fixture.root / ref["path"]
            text = path.read_text(encoding="utf-8").replace('"new"', '"' + revision + '"')
            path.write_text(text, encoding="utf-8")
            ref["sha256"] = tools["digest"](path)
        fixture.state = self.state
        fixture.root = fixture.root
        fixture.bind_decision()
        self.state["decision"]["revision"] = revision
        first = tools["load"](TEMPLATE)
        first["attempts"] = [dict(inputs="данные", hypothesis=str(i), revision=str(i)) for i in range(3)]
        first["budget"]["limit"] = 3
        sha = write_json(self.first / "state.json", first)
        self.state["previousRuns"] = [dict(slug="first", sha256=sha)]
        self.state["budget"]["limit"] = 5
        self.original = self.series / "original.txt"
        self.original.write_bytes(self.state["contract"]["sourceTextRef"]["text"].encode())

    def cli(self, *args, cwd=None, error=None):
        result = subprocess.run(
            [sys.executable, "-B", str(TOOL), *args],
            cwd=cwd or self.root, capture_output=True, encoding="utf8")
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(error, result.stderr)
        return result.stdout

    def draft(self):
        state = tools["load"](TEMPLATE)
        state["contract"]["independence"]["externalValidation"] = "local-analog"
        state["previousRuns"] = list(self.state["previousRuns"])
        state["budget"]["limit"] = self.state["budget"]["limit"]
        return state

    def approve(self):
        write_json(self.root / "next.json", self.draft())
        subject = json.loads(self.cli("next.json", "--original-source", str(self.original), "--budget-subject"))
        decision = dict(subject=subject, approved=True, operator="tester", reason="Исчерпан лимит")
        write_json(self.root / "approval.json", decision)
        return decision

    def complete_second(self):
        for file in self.fixture.root.iterdir():
            if file.is_file():
                (self.root / file.name).write_bytes(file.read_bytes())
        self.approve()
        stages = ((), ("evidencePlan",), ("controls",), ("baseline",),
                  ("candidate", "attempts", "exposureChecks"),
                  ("evidence", "gates"), ("review", "reviewCounts"), (), ("decision",), ("application",))
        entry, current = self.root / "next.json", self.root / "state.json"
        state = self.draft()
        for step, fields in zip(tools["STEPS"], stages, strict=True):
            state["step"] = step
            for key in fields:
                state[key] = deepcopy(self.state[key])
            if step == "controls":
                self.fixture.accept_plan(state, self.root)
            if step == "verified":
                state["contract"]["claims"][0]["status"] = "PROVEN"
            if step == "approved":
                subject = tools["decision_subject"](state)
                state["decision"].update(subject=subject, reason=tools["decision_reason"](subject),
                                         revision=state["candidate"]["revision"])
                write_json(self.root / state["decision"]["path"], {
                    key: state["decision"][key] for key in ("subject", "reason", "revision", "approved")})
                state["decision"]["sha256"] = tools["digest"](self.root / state["decision"]["path"])
            write_json(entry, state)
            args = ["--previous", str(current)] if current.exists() else [
                "--original-source", str(self.original), "--budget-approval", "approval.json"]
            self.cli(str(entry), "--advance", *args)
            state = tools["load"](current)
        applied = tools["load"](current)
        receipt = dict(revision=applied["candidate"]["revision"], stateSha256=tools["digest"](current),
                       methodologist="reader", contextId="fresh", mode="full", acceptanceDisputed=False,
                       series=tools["series_summary"](applied, self.root), causes=[],
                       facts=[applied["gates"]["scope"]])
        report, meta = self.root / "retro-a3.md", self.root / "retro.json"
        report.write_text(
            f"Редакция: {applied['candidate']['revision']}\n"
            + "".join("## " + title + "\nПовышение бюджета серии scope\n" for title in tools["RETRO_HEADINGS"]),
            encoding="utf8")
        receipt["reportSha256"] = tools["digest"](report)
        write_json(meta, receipt)
        return applied

    def test_live_history_accepts_approved_budget_increase(self):
        self.complete_second()
        current = self.root / "state.json"
        self.cli(str(current), "--check-recorded")
        self.cli(str(current), "--check-completed")

    def test_archive_restore_keeps_budget_check(self):
        self.complete_second()
        archive = self.root / "series.zip"
        tools["export_archive"](tools["load"](self.root / "state.json"), self.root, archive)
        tools["verify_archive"](archive)
        restored = self.root / "restored"
        packed = tools["restore_archive"](archive, restored)
        tools["validate"](packed, restored, archive=restored / "series", historical=True)

    def test_tampered_history_or_digest_is_rejected(self):
        self.complete_second()
        history = next((self.first).glob("history/*.json"), None)
        if history is None:
            snapshot = self.first / "state.json"
            original = snapshot.read_bytes()
            snapshot.write_bytes(original + b" ")
            self.cli(str(self.root / "state.json"), "--check-recorded", error="Изменена предыдущая запись")
            snapshot.write_bytes(original)
        archive = self.root / "tamper.zip"
        state = tools["load"](self.root / "state.json")
        tools["export_archive"](state, self.root, archive)
        restored = self.root / "tampered"
        tools["restore_archive"](archive, restored)
        packed_first = restored / "series" / "first" / "state.json"
        data = json.loads(packed_first.read_text(encoding="utf8"))
        data["historySha256"] = "0" * 64
        write_json(packed_first, data)
        packed = tools["load"](restored / "state.json")
        packed["previousRuns"][0]["sha256"] = tools["digest"](packed_first)
        write_json(restored / "state.json", packed)
        write_json(restored / "packed-state.json", packed)
        with self.assertRaisesRegex(ValueError, "бюджет|Решение|дайджест|digest|истори"):
            tools["validate"](packed, restored, archive=restored / "series", historical=True)

    def test_tampered_limit_order_or_target_is_rejected(self):
        decision = self.approve()
        for key, value in (("fromLimit", 2), ("toLimit", 6), ("targetSlug", "third"),
                           ("previousRuns", [])):
            with self.subTest(key=key):
                record = dict(decision, subject={**decision["subject"], key: value})
                write_json(self.root / "approval.json", record)
                write_json(self.root / "next.json", self.draft())
                self.cli("next.json", "--original-source", str(self.original),
                         "--budget-approval", "approval.json", "--advance",
                         error="Решение не подтверждает")

    def test_series_without_increase_keeps_previous_result(self):
        first = tools["load"](self.first / "state.json")
        first["attempts"] = first["attempts"][:1]
        sha = write_json(self.first / "state.json", first)
        self.state["previousRuns"] = [dict(slug="first", sha256=sha)]
        self.state["budget"]["limit"] = 3
        summary = tools["series_summary"](self.state, self.root)
        self.assertEqual(summary["solutionAttempts"], 1 + len(self.state["attempts"]))
        self.assertNotIn("increase", self.state["budget"])


if __name__ == "__main__":
    unittest.main()
