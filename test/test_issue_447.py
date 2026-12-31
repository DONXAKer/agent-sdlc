#!/usr/bin/env python3
"""C 2.4 учитывает confirmedFinding прошлых витков в требованиях ретро серии."""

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
FINDING = "подтверждённый отказ формата prior-defect.json"


def write_json(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode())
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Issue447Test(unittest.TestCase):
    def setUp(self):
        fixture = test_series_retro.SeriesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.project = fixture.root / "finding-project"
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
        fixture.bind_decision()
        self.state["decision"]["revision"] = revision
        self.evidence = self.first / "prior-defect.json"
        self.evidence.write_text('{"defect": true}', encoding="utf8")
        first = tools["load"](TEMPLATE)
        first["review"] = dict(revision="old", reviewer="other", claims={
            "format": dict(approved=False, confirmedFinding=FINDING, reason="Отказ")})
        first["step"] = "review"
        sha = write_json(self.first / "state.json", first)
        self.state["previousRuns"] = [dict(slug="first", sha256=sha)]
        self.original = self.series / "original.txt"
        self.original.write_bytes(self.state["contract"]["sourceTextRef"]["text"].encode())

    def cli(self, *args, error=None):
        result = subprocess.run(
            [sys.executable, "-B", str(TOOL), *args],
            cwd=self.root, capture_output=True, encoding="utf8")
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
        return state

    def complete_second(self, finding=None, mention=True, include_fact=True):
        for file in self.fixture.root.iterdir():
            if file.is_file():
                (self.root / file.name).write_bytes(file.read_bytes())
        copied = self.root / "prior-defect.json"
        copied.write_bytes(self.evidence.read_bytes())
        if finding:
            self.state["review"]["claims"]["format"]["confirmedFinding"] = finding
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
            args = ["--previous", str(current)] if current.exists() else []
            self.cli(str(entry), "--advance", *args)
            state = tools["load"](current)
        applied = tools["load"](current)
        facts = [applied["gates"]["scope"]]
        if include_fact:
            facts.append(dict(path="prior-defect.json", sha256=tools["digest"](copied)))
        analysis = FINDING if mention else "без разбора прежней находки"
        receipt = dict(revision=applied["candidate"]["revision"], stateSha256=tools["digest"](current),
                       methodologist="reader", contextId="fresh", mode="full", acceptanceDisputed=False,
                       series=tools["series_summary"](applied, self.root), causes=[dict(id="RC-447", description="Прошлая находка")],
                       facts=facts, incidents=[])
        report, meta = self.root / "retro-a3.md", self.root / "retro.json"
        report.write_text(
            f"Редакция: {applied['candidate']['revision']}\n"
            + "".join("## " + title + "\n" + analysis + " scope prior-defect.json first/1 RC-447\n"
                      for title in tools["RETRO_HEADINGS"]),
            encoding="utf8")
        receipt["reportSha256"] = tools["digest"](report)
        write_json(meta, receipt)
        return applied, receipt, report, meta

    def test_retro_requirements_keep_previous_finding(self):
        applied, receipt, report, meta = self.complete_second()
        requirements = json.loads(self.cli(str(self.root / "state.json"), "--retro-requirements"))
        details = [item["detail"] for item in requirements["incidents"]]
        self.assertTrue(any(FINDING in detail and "first" in detail for detail in details))
        self.assertEqual(requirements["findings"][0]["detail"], FINDING)
        self.assertEqual(requirements["findings"][0]["slug"], "first")
        receipt["incidents"] = [dict(kind=item["kind"], detail=item["detail"], causeId="RC-447")
                                for item in requirements["incidents"]]
        write_json(meta, receipt)
        tools["completion"](applied, self.root, historical=True)

    def test_missing_finding_analysis_is_rejected(self):
        applied, receipt, report, meta = self.complete_second(mention=False)
        requirements = json.loads(self.cli(str(self.root / "state.json"), "--retro-requirements"))
        receipt["incidents"] = [dict(kind=item["kind"], detail=item["detail"], causeId="RC-447")
                                for item in requirements["incidents"]]
        write_json(meta, receipt)
        with self.assertRaisesRegex(ValueError, "Пропущена находка серии"):
            tools["completion"](applied, self.root, historical=True)

    def test_same_finding_is_not_duplicated(self):
        applied, _, _, _ = self.complete_second(finding=FINDING)
        findings = tools["series_findings"](applied, self.root)
        self.assertEqual([item["detail"] for item in findings], [FINDING])
        incidents = tools["process_incidents"](applied, self.root)
        matching = [item for item in incidents if FINDING in item["detail"]]
        self.assertEqual(len(matching), 1)

    def test_archive_restore_keeps_finding_check(self):
        applied, receipt, report, meta = self.complete_second()
        requirements = json.loads(self.cli(str(self.root / "state.json"), "--retro-requirements"))
        receipt["incidents"] = [dict(kind=item["kind"], detail=item["detail"], causeId="RC-447")
                                for item in requirements["incidents"]]
        write_json(meta, receipt)
        archive = self.root / "series.zip"
        tools["export_archive"](applied, self.root, archive)
        restored = self.root / "restored"
        packed = tools["restore_archive"](archive, restored)
        findings = tools["series_findings"](packed, restored, restored / "series")
        self.assertEqual(findings[0]["detail"], FINDING)
        text = (restored / "retro-a3.md").read_text(encoding="utf8")
        facts = tools["load"](restored / "retro.json")["facts"]
        tools["check_series_findings"](packed, restored, facts, text, restored / "series")

    def test_negative_review_without_finding_creates_nothing(self):
        first = tools["load"](self.first / "state.json")
        first["review"]["claims"]["format"]["confirmedFinding"] = ""
        sha = write_json(self.first / "state.json", first)
        self.state["previousRuns"] = [dict(slug="first", sha256=sha)]
        applied, _, _, _ = self.complete_second()
        self.assertEqual(tools["series_findings"](applied, self.root), [])


if __name__ == "__main__":
    unittest.main()
