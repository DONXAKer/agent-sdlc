import json
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = __import__("runpy").run_path(str(TOOL))
import test_proof_v2


class Issue370Test(unittest.TestCase):
    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.s = fixture.s
        (self.root / "state.json").write_text(json.dumps(self.s), encoding="utf8")
        (self.root / "retro-a3.md").write_text(
            "Редакция: new\n## Фон\n## Текущее состояние\n## Цель\n## Анализ\n## Контрмеры\n## Проверка\n",
            encoding="utf8")

    def test_restore_in_clean_environment(self):
        archive = self.root / "evidence.zip"
        before = (self.root / "state.json").read_bytes()
        tools["export_archive"](self.s, self.root, archive)
        self.assertEqual((self.root / "state.json").read_bytes(), before)
        with tempfile.TemporaryDirectory() as tmp:
            packed = tools["restore_archive"](archive, tmp)
            self.assertEqual(packed["step"], "applied")
            self.assertTrue((Path(tmp) / "manifest.json").is_file())

    def test_redact_contract_without_changing_original(self):
        self.s["contract"]["task"] = "Read /Users/demo/private/input.txt"
        archive = self.root / "portable.zip"
        tools["export_archive"](self.s, self.root, archive)
        with zipfile.ZipFile(archive) as source:
            for name in source.namelist():
                self.assertNotIn(b"/Users/demo", source.read(name))
        self.assertIn("/Users/demo", self.s["contract"]["task"])

    def test_legacy_restore_writes_normalized_state(self):
        archive = self.root / "current.zip"
        tools["export_archive"](self.s, self.root, archive)
        with zipfile.ZipFile(archive) as source:
            files = {name: source.read(name) for name in source.namelist()}
        manifest = json.loads(files.pop("manifest.json"))
        manifest["schema_version"] = "agent-sdlc/evidence-archive/v1"
        packed = json.loads(files["packed-state.json"])
        packed["contract"]["note"] = "Read /Users/demo/source"
        files["packed-state.json"] = tools["encoded"](packed)
        manifest["files"]["packed-state.json"] = tools["sha"](files["packed-state.json"])
        legacy = self.root / "legacy.zip"
        with zipfile.ZipFile(legacy, "w") as out:
            out.writestr("manifest.json", json.dumps(manifest))
            for name, data in files.items():
                out.writestr(name, data)
        target = self.root / "legacy"
        before = legacy.read_bytes()
        restored = tools["restore_archive"](legacy, target)
        self.assertEqual(restored, tools["load"](target / "state.json"))
        self.assertEqual("Read [local-path]", restored["contract"]["note"])
        self.assertEqual(before, legacy.read_bytes())

    def test_time_boundaries(self):
        events = [dict(stage="preparation", kind="start", started="2026-01-01T10:00:00Z"),
                  dict(stage="retro", kind="end", finished="2026-01-01T10:03:00Z")]
        self.assertEqual(180, tools["summarize_operations"](events)["elapsedSec"])
        self.assertIsNone(tools["summarize_operations"](events[1:])["elapsedSec"])

    def test_changed_file_is_detected(self):
        archive = self.root / "evidence.zip"
        tools["export_archive"](self.s, self.root, archive)
        rewritten = self.root / "tampered.zip"
        with zipfile.ZipFile(archive) as source, zipfile.ZipFile(rewritten, "w") as dest:
            for name in source.namelist():
                dest.writestr(name, b"tampered" if name == "report.md" else source.read(name))
        rewritten.replace(archive)
        with self.assertRaisesRegex(ValueError, "Изменён файл архива"):
            tools["verify_archive"](archive)

    def test_secrets_paths_pii_and_transcripts_are_excluded(self):
        sample = self.root / self.s["evidence"]["format"]["open"]["path"]
        sample.write_text(sample.read_text() + "\napi_key=SECRET\n/Users/home/private\nowner@example.com\n",
                          encoding="utf8")
        self.s["evidence"]["format"]["open"]["sha256"] = tools["digest"](sample)
        archive = self.root / "evidence.zip"
        tools["export_archive"](self.s, self.root, archive)
        with zipfile.ZipFile(archive) as zipped:
            blob = b"".join(zipped.read(name) for name in zipped.namelist()).decode("utf8", "replace")
        self.assertNotIn("SECRET", blob)
        self.assertNotIn("/Users/home/private", blob)
        self.assertNotIn("owner@example.com", blob)
        transcript = self.root / "raw-transcript.txt"
        transcript.write_text("сырой транскрипт", encoding="utf8")
        self.s["evidence"]["format"]["hidden"]["path"] = transcript.name
        self.s["evidence"]["format"]["hidden"]["sha256"] = tools["digest"](transcript)
        with self.assertRaisesRegex(ValueError, "транскрипт"):
            tools["export_archive"](self.s, self.root, self.root / "bad.zip")


if __name__ == "__main__":
    unittest.main()
