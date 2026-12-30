#!/usr/bin/env python3
"""C 2.4 проверяет appliedRevision квитанции до записи applied."""

import json
import unittest
from copy import deepcopy
from pathlib import Path

import test_series_retro

ROOT = Path(__file__).resolve().parents[1]
tools = test_series_retro.tools
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")


class Issue445Test(unittest.TestCase):
    def setUp(self):
        fixture = test_series_retro.SeriesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.state = fixture.state
        self.store = fixture.store

    def receipt(self, payload):
        self.store(self.state["application"], payload)

    def test_matching_fields_pass_validation_and_retro(self):
        self.receipt({"revision": "new", "appliedRevision": "new"})
        tools["validate"](self.state, self.root)
        tools["process_incidents"](self.state, self.root)

    def test_missing_applied_revision_is_rejected_before_applied(self):
        approved = deepcopy(self.state)
        approved["step"] = "approved"
        approved.pop("application")
        tools["validate"](approved, self.root)
        self.receipt({"revision": "new"})
        with self.assertRaisesRegex(ValueError, "нет поля appliedRevision"):
            tools["validate"](self.state, self.root)
        self.assertEqual(approved["step"], "approved")

    def test_foreign_applied_revision_is_rejected_and_history_stays(self):
        approved = deepcopy(self.state)
        approved["step"] = "approved"
        approved.pop("application")
        history = list((self.root / "history").glob("*")) if (self.root / "history").exists() else []
        before = {path.name: path.read_bytes() for path in history}
        self.receipt({"revision": "new", "appliedRevision": "other"})
        with self.assertRaisesRegex(ValueError, "Конфликт SHA: appliedRevision"):
            tools["validate"](self.state, self.root)
        after = {path.name: path.read_bytes() for path in history}
        self.assertEqual(before, after)
        self.assertEqual(approved["step"], "approved")

    def test_incomplete_archive_keeps_facts_and_documents_recovery(self):
        self.receipt({"revision": "new"})
        with self.assertRaisesRegex(ValueError, "нет поля appliedRevision"):
            tools["validate"](self.state, self.root, historical=True)
        self.assertIn("не исправляй задним числом", CONTRACT)
        self.assertIn("запусти новый виток", CONTRACT)
        saved = json.loads((self.root / self.state["application"]["path"]).read_text(encoding="utf8"))
        self.assertEqual(saved, {"revision": "new"})


if __name__ == "__main__":
    unittest.main()
