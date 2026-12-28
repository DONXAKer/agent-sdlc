#!/usr/bin/env python3
"""C v2 согласует вложенные ссылки на очищенные свидетельства при восстановлении архива."""

import json
import runpy
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = runpy.run_path(str(TOOL))
import test_proof_v2


class Issue435Test(unittest.TestCase):
    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.root = fixture.root
        self.s = fixture.s
        source = self.root / "obs-source.json"
        source.write_text(json.dumps({"jar": "/Users/demo/lib/app.jar", "ok": True}), encoding="utf8")
        self.source = source
        self.src_ref = {"path": source.name, "sha256": tools["digest"](source)}
        for channel in ("open", "hidden"):
            obs_path = self.root / self.s["evidence"]["format"][channel]["path"]
            obs = json.loads(obs_path.read_text(encoding="utf8"))
            obs["actual"] = {"source": dict(self.src_ref), "value": obs["actual"]}
            fixture.store(self.s["evidence"]["format"][channel], obs)
            self.s["review"]["claims"]["format"][channel + "Evidence"] = {
                "inputs": obs["inputs"],
                "actual": obs["actual"],
                "source": dict(self.src_ref),
            }
        tools["validate"](self.s, self.root)

    def test_restore_aligns_nested_hashes_and_keeps_original_history(self):
        before_state = json.dumps(self.s, sort_keys=True)
        before_source = self.source.read_bytes()
        before_obs = (self.root / "hidden").read_bytes()
        archive = self.root / "nested.zip"
        tools["export_archive"](self.s, self.root, archive)
        tools["verify_archive"](archive)
        self.assertEqual(before_state, json.dumps(self.s, sort_keys=True))
        self.assertEqual(before_source, self.source.read_bytes())
        self.assertEqual(before_obs, (self.root / "hidden").read_bytes())
        with zipfile.ZipFile(archive) as packed:
            packed_state = json.loads(packed.read("packed-state.json"))
            packed_obs = json.loads(packed.read("hidden"))
            packed_source = packed.read("obs-source.json")
        self.assertNotIn(b"/Users/demo", packed_source)
        archive_hash = tools["sha"](packed_source)
        self.assertEqual(packed_obs["actual"]["source"]["sha256"], archive_hash)
        self.assertEqual(packed_state["review"]["claims"]["format"]["hiddenEvidence"]["source"]["sha256"],
                         archive_hash)
        self.assertEqual(packed_state["review"]["claims"]["format"]["hiddenEvidence"]["actual"]["source"]["sha256"],
                         archive_hash)
        restored = self.root / "restored"
        packed_loaded = tools["restore_archive"](archive, restored)
        self.assertEqual(packed_loaded["step"], "applied")
        tools["validate"](packed_loaded, restored, historical=True)

    def test_string_review_evidence_keeps_nested_hashes_aligned(self):
        finding = self.s["review"]["claims"]["format"]
        finding["openEvidence"] = json.dumps(finding["openEvidence"], ensure_ascii=False)
        finding["hiddenEvidence"] = json.dumps(finding["hiddenEvidence"], ensure_ascii=False)
        tools["validate"](self.s, self.root)
        archive = self.root / "string.zip"
        tools["export_archive"](self.s, self.root, archive)
        restored = tools["restore_archive"](archive, self.root / "string-restored")
        tools["validate"](restored, self.root / "string-restored", historical=True)

    def test_tampered_nested_hash_or_observation_is_rejected(self):
        archive = self.root / "nested.zip"
        tools["export_archive"](self.s, self.root, archive)
        restored = self.root / "tamper"
        tools["restore_archive"](archive, restored)
        observation = restored / "hidden"
        payload = json.loads(observation.read_text(encoding="utf8"))
        payload["actual"]["source"]["sha256"] = "0" * 64
        observation.write_text(json.dumps(payload), encoding="utf8")
        packed = tools["load"](restored / "packed-state.json")
        with self.assertRaises(ValueError):
            tools["validate"](packed, restored, historical=True)

        observation.write_bytes(zipfile.ZipFile(archive).read("hidden"))
        payload = json.loads(observation.read_text(encoding="utf8"))
        payload["actual"]["value"] = "подмена"
        observation.write_text(json.dumps(payload), encoding="utf8")
        packed = tools["load"](restored / "packed-state.json")
        packed["evidence"]["format"]["hidden"]["sha256"] = tools["digest"](observation)
        with self.assertRaisesRegex(ValueError, "не разобрало наблюдение"):
            tools["validate"](packed, restored, historical=True)

        bad = dict(self.src_ref, sha256="f" * 64)
        obs_path = self.root / "hidden"
        original = json.loads(obs_path.read_text(encoding="utf8"))
        original["actual"]["source"] = bad
        obs_path.write_text(json.dumps(original), encoding="utf8")
        self.s["evidence"]["format"]["hidden"]["sha256"] = tools["digest"](obs_path)
        with self.assertRaisesRegex(ValueError, "Изменено свидетельство"):
            tools["export_archive"](self.s, self.root, self.root / "bad.zip")


if __name__ == "__main__":
    unittest.main()
