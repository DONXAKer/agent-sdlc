#!/usr/bin/env python3
"""C 2.4 согласует вложенные пути свидетельств с членами ZIP."""

import json
import runpy
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = runpy.run_path(str(TOOL))
import test_proof_v2


class Issue442Test(unittest.TestCase):
    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.root = fixture.root
        self.s = fixture.s
        nested = self.root / "junit" / "initial-test"
        nested.mkdir(parents=True)
        xml = nested / "test.xml"
        xml.write_text("<testsuite tests='1'/>", encoding="utf8")
        self.xml = xml
        self.posix = "junit/initial-test/test.xml"
        self.windows = "junit\\initial-test\\test.xml"
        ref = {"path": self.windows, "sha256": tools["digest"](xml)}
        for channel in ("open", "hidden"):
            obs_path = self.root / self.s["evidence"]["format"][channel]["path"]
            obs = json.loads(obs_path.read_text(encoding="utf8"))
            obs["actual"] = {"source": dict(ref), "value": obs["actual"]}
            fixture.store(self.s["evidence"]["format"][channel], obs)
            self.s["review"]["claims"]["format"][channel + "Evidence"] = {
                "inputs": obs["inputs"],
                "actual": obs["actual"],
            }
        tools["validate"](self.s, self.root)

    def test_windows_nested_reference_exports_and_restores(self):
        archive = self.root / "windows.zip"
        tools["export_archive"](self.s, self.root, archive)
        tools["verify_archive"](archive)
        with zipfile.ZipFile(archive) as packed:
            names = packed.namelist()
            self.assertIn(self.posix, names)
            self.assertNotIn(self.windows, names)
            packed_obs = json.loads(packed.read("hidden"))
        self.assertEqual(packed_obs["actual"]["source"]["path"], self.posix)
        self.assertEqual(packed_obs["actual"]["source"]["sha256"], tools["digest"](self.xml))
        restored = tools["restore_archive"](archive, self.root / "restored")
        tools["validate"](restored, self.root / "restored", historical=True)

    def test_conflicting_separators_are_rejected_before_pack(self):
        legacy = self.root / self.windows
        legacy.write_text("<testsuite tests='2'/>", encoding="utf8")
        obs_path = self.root / self.s["evidence"]["format"]["open"]["path"]
        obs = json.loads(obs_path.read_text(encoding="utf8"))
        obs["actual"]["conflict"] = {"path": self.posix, "sha256": tools["digest"](self.xml)}
        obs["actual"]["legacy"] = {"path": self.windows, "sha256": tools["digest"](legacy)}
        self.fixture.store(self.s["evidence"]["format"]["open"], obs)
        with self.assertRaisesRegex(ValueError, "Конфликт путей архива"):
            tools["export_archive"](self.s, self.root, self.root / "conflict.zip")

    def test_changed_xml_or_escape_is_rejected(self):
        self.xml.write_text("<broken/>", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Изменено свидетельство"):
            tools["export_archive"](self.s, self.root, self.root / "changed.zip")
        self.xml.write_text("<testsuite tests='1'/>", encoding="utf8")
        obs_path = self.root / self.s["evidence"]["format"]["hidden"]["path"]
        obs = json.loads(obs_path.read_text(encoding="utf8"))
        obs["actual"]["source"]["path"] = "../secret.xml"
        self.fixture.store(self.s["evidence"]["format"]["hidden"], obs)
        with self.assertRaisesRegex(ValueError, "Недопустимый путь архива"):
            tools["export_archive"](self.s, self.root, self.root / "escape.zip")

    def test_posix_archive_still_verifies(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        archive = fixture.root / "posix.zip"
        tools["export_archive"](fixture.s, fixture.root, archive)
        before = archive.read_bytes()
        tools["verify_archive"](archive)
        tools["restore_archive"](archive, fixture.root / "posix-restored")
        self.assertEqual(before, archive.read_bytes())


if __name__ == "__main__":
    unittest.main()
