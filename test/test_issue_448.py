#!/usr/bin/env python3
"""C 2.4 сохраняет переносимое решение, если retro.facts повторно ссылается на него."""

import hashlib
import json
import unittest
import zipfile

import test_issue_447

tools = test_issue_447.tools


class Issue448Test(unittest.TestCase):
    def setUp(self):
        self.base = test_issue_447.Issue447Test("test_retro_requirements_keep_previous_finding")
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        ref = self.base.state["evidence"]["format"]["open"]
        path = self.base.fixture.root / ref["path"]
        obs = json.loads(path.read_text(encoding="utf8"))
        obs["actual"] = "candidate owner@example.com"
        path.write_text(json.dumps(obs), encoding="utf8")
        ref["sha256"] = tools["digest"](path)
        self.base.state["review"]["claims"]["format"]["openEvidence"] = json.dumps(
            {"inputs": obs.get("inputs"), "actual": obs["actual"]})
        self.base.fixture.state = self.base.state
        self.base.fixture.bind_decision()

    def seal(self, include_decision=True, foreign=False):
        applied, receipt, report, meta = self.base.complete_second()
        requirements = json.loads(self.base.cli(str(self.base.root / "state.json"), "--retro-requirements"))
        receipt["incidents"] = [dict(kind=item["kind"], detail=item["detail"], causeId="RC-447")
                                for item in requirements["incidents"]]
        if include_decision:
            sha = "0" * 64 if foreign else applied["decision"]["sha256"]
            receipt["facts"].append(dict(path=applied["decision"]["path"], sha256=sha))
            report.write_text(report.read_text(encoding="utf8") + "\n" + applied["decision"]["path"] + "\n",
                              encoding="utf8")
            receipt["reportSha256"] = tools["digest"](report)
        test_issue_447.write_json(meta, receipt)
        return applied, receipt

    def test_export_with_decision_fact_keeps_portable_hashes(self):
        applied, _ = self.seal()
        self.base.cli(str(self.base.root / "state.json"), "--check-recorded")
        archive = self.base.root / "decision.zip"
        tools["export_archive"](applied, self.base.root, archive)
        with zipfile.ZipFile(archive) as packed:
            state = json.loads(packed.read("state.json"))
            retro = json.loads(packed.read("retro.json"))
            owner = packed.read(applied["decision"]["path"])
        self.assertEqual(state["decision"]["sha256"], hashlib.sha256(owner).hexdigest())
        fact = next(item for item in retro["facts"] if item["path"] == applied["decision"]["path"])
        self.assertEqual(fact["sha256"], state["decision"]["sha256"])
        self.assertNotEqual(applied["decision"]["sha256"], state["decision"]["sha256"])
        tools["restore_archive"](archive, self.base.root / "restored-decision")

    def test_foreign_decision_sha_is_rejected(self):
        applied, _ = self.seal(foreign=True)
        with self.assertRaises(ValueError):
            tools["export_archive"](applied, self.base.root, self.base.root / "foreign.zip")

    def test_restored_archive_matches_packed_hashes(self):
        applied, _ = self.seal()
        archive = self.base.root / "decision.zip"
        tools["export_archive"](applied, self.base.root, archive)
        restored = self.base.root / "standalone"
        packed = tools["restore_archive"](archive, restored)
        retro = tools["load"](restored / "retro.json")
        for ref in retro["facts"]:
            self.assertEqual(ref["sha256"], tools["digest"](restored / ref["path"]))
        self.assertEqual(packed["decision"]["sha256"], tools["digest"](restored / packed["decision"]["path"]))

    def test_export_without_duplicate_decision_fact_still_works(self):
        applied, _ = self.seal(include_decision=False)
        self.base.cli(str(self.base.root / "state.json"), "--check-recorded")
        archive = self.base.root / "plain.zip"
        tools["export_archive"](applied, self.base.root, archive)
        tools["restore_archive"](archive, self.base.root / "plain-restored")


if __name__ == "__main__":
    unittest.main()
