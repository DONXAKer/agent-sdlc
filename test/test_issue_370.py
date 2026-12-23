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
