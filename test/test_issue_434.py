#!/usr/bin/env python3
"""C v2 проверяет кодировку текстовых свидетельств до упаковки ретроспективы."""

import json
import runpy
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = runpy.run_path(str(TOOL))
import test_proof_v2


class Issue434Test(unittest.TestCase):
    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.s = fixture.s
        (self.root / "retro-a3.md").write_text(
            "Редакция: new\n## Фон\n## Текущее состояние\n## Цель\n## Анализ\n## Контрмеры\n## Проверка\n",
            encoding="utf8")

    def attach_fact(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        ref = self.s["evidence"]["format"]["open"]
        original = (self.root / ref["path"]).read_bytes()
        ref["path"] = name
        ref["sha256"] = tools["digest"](path)
        return path, original

    def test_utf8_export_keeps_text_and_redacts_secrets(self):
        path, _ = self.attach_fact("journal-utf8.txt", "журнал UTF-8\napi_key=SECRET\n".encode("utf8"))
        before = path.read_bytes()
        archive = self.root / "utf8.zip"
        tools["export_archive"](self.s, self.root, archive)
        self.assertEqual(before, path.read_bytes())
        with zipfile.ZipFile(archive) as packed:
            blob = packed.read("journal-utf8.txt")
        self.assertIn("журнал UTF-8".encode("utf8"), blob)
        self.assertNotIn(b"SECRET", blob)
        tools["check_retro"](self.s, self.root)

    def test_utf16le_bom_exports_as_utf8_without_changing_original(self):
        text = "журнал PowerShell\napi_key=SECRET\n"
        path, _ = self.attach_fact("journal-utf16.txt", b"\xff\xfe" + text.encode("utf-16le"))
        before = path.read_bytes()
        archive = self.root / "utf16.zip"
        tools["export_archive"](self.s, self.root, archive)
        self.assertEqual(before, path.read_bytes())
        self.assertTrue(before.startswith(b"\xff\xfe"))
        with zipfile.ZipFile(archive) as packed:
            blob = packed.read("journal-utf16.txt")
        self.assertEqual(blob, "журнал PowerShell\n[secret]\n".encode("utf8"))
        self.assertNotIn(b"SECRET", blob)
        tools["check_retro"](self.s, self.root)

    def test_binary_evidence_is_rejected_with_filename_before_archive(self):
        path, _ = self.attach_fact("journal-bin.dat", b"\x00\x01\xffbinary")
        archive = self.root / "binary.zip"
        with self.assertRaisesRegex(ValueError, "journal-bin.dat"):
            tools["check_retro"](self.s, self.root)
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            tools["export_archive"](self.s, self.root, archive)
        self.assertFalse(archive.exists())
        self.assertEqual(path.read_bytes(), b"\x00\x01\xffbinary")


if __name__ == "__main__":
    unittest.main()
