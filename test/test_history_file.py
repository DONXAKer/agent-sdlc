import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
SKILL_TOOL_CLAUDE = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/skill-history.py"
tools = runpy.run_path(str(PROOF))

ZIP_STATE_NAME = re.compile(r"(state|(?:state-)?[a-f0-9]{64})\.json")


class HistoryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.cycle = self.base / "demo-cycle"
        self.cycle.mkdir()

    def run_cli(self, args, cwd=None, expect=0):
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        return result

    def advance(self, state, expect=0):
        entry = self.cycle / "next.json"
        current = self.cycle / "state.json"
        entry.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
        cmd = [sys.executable, str(PROOF), str(entry), "--advance"]
        if current.exists():
            cmd += ["--previous", str(current)]
        return self.run_cli(cmd, cwd=self.cycle, expect=expect)

    def test_advance_can_retry_after_history_lock(self):
        state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        lock = self.cycle / ".history-lock"
        lock.touch()
        result = self.advance(state, expect=1)
        self.assertIn("Файл истории занят", result.stderr)
        self.assertFalse((self.cycle / "state.json").exists())
        self.assertFalse((self.cycle / "history.json").exists())
        lock.unlink()
        self.advance(state)
        self.assertTrue((self.cycle / "state.json").is_file())
        self.assertTrue((self.cycle / "history.json").is_file())

    def test_failed_state_replace_restores_history(self):
        state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        self.advance(state)
        current = self.cycle / "state.json"
        history = self.cycle / "history.json"
        before_state, before_history = current.read_bytes(), history.read_bytes()
        next_state = dict(state, step="evidencePlan", evidencePlan={"format": {"procedure": "Сверить текст"}})
        replace = os.replace

        def fail_state_replace(source, target):
            if target == current:
                raise OSError("Не удалось заменить состояние")
            return replace(source, target)

        with patch.object(os, "replace", side_effect=fail_state_replace), self.assertRaises(OSError):
            tools["append_state_history"](self.cycle, next_state, advance=True)
        self.assertEqual(current.read_bytes(), before_state)
        self.assertEqual(history.read_bytes(), before_history)
        self.assertFalse(list(self.cycle.glob(".proof-*.tmp")))
        self.advance(next_state)

    def test_state_history_chain_and_cli(self):
        s = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        self.advance(s)
        history_path = self.cycle / "history.json"
        doc = tools["verify_history"](tools["load"](history_path), slug="demo-cycle")
        self.assertEqual(len(doc["entries"]), 1)
        self.assertEqual(doc["entries"][0]["kind"], "state")
        self.assertIsNone(doc["entries"][0]["previousSha256"])

        s2 = json.loads(json.dumps(s))
        s2["step"] = "evidencePlan"
        s2["evidencePlan"] = {"format": {"procedure": "Сверить текст"}}
        self.advance(s2)
        doc = tools["load_history"](history_path, slug="demo-cycle", require_exists=True)
        self.assertEqual(len(doc["entries"]), 2)
        self.assertEqual(doc["entries"][1]["previousSha256"], doc["entries"][0]["sha256"])
        self.assertEqual(doc["entries"][1]["sha256"], tools["entry_hash"](doc["entries"][1]))

        self.run_cli([sys.executable, str(PROOF), str(self.cycle / "state.json"), "--check-history"], cwd=self.cycle)
        doc["entries"][0]["state"]["contract"]["task"] = "Подменённая задача"
        history_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf8")
        self.run_cli([sys.executable, str(PROOF), str(self.cycle / "state.json"), "--check-history"], cwd=self.cycle, expect=1)
        with self.assertRaises(ValueError):
            tools["append_state_history"](self.cycle, s2)

    def applied_state(self):
        s = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        s["contract"]["claims"][0]["status"] = "PROVEN"

        def ref(name, passed=True, revision="new"):
            p = self.cycle / name
            p.write_text(name, encoding="utf8")
            return dict(path=name, sha256=tools["digest"](p), passed=passed, revision=revision)

        s.update(step="applied", evidencePlan={"format": dict(procedure="Сверить текст")},
                 controls={"format": dict(good=ref("good"), bad=ref("bad", False))},
                 baseline=dict(revision="old", results={"format": ref("base", False, "old")}),
                 candidate=dict(paths=["guide.md"], revision="new"),
                 attempts=[dict(inputs="original", hypothesis="Уточнение", revision="new")],
                 evidence={"format": dict(open=ref("open"), hidden=ref("hidden"))},
                 gates={k: ref(k) for k in ("project", "scope", "secrets", "regression", "antiBypass")},
                 review=dict(revision="new", reviewer="other", claims={"format": dict(approved=True, reason="Сверено через document")}),
                 decision=dict(**ref("owner"), approved=True, reason="Согласовано"),
                 application=dict(**ref("applied"), base="old"))
        claim = s["contract"]["claims"][0]
        for kind in ("good", "bad", "candidate"):
            pair = {}
            for channel in ("open", "hidden"):
                observation = dict(interface=claim["observationInterface"], action=claim["action"],
                                   expected=claim["expected"], scenario=channel, revision="new",
                                   inputs={"line": 1 if channel == "open" else 2}, actual=kind, passed=kind != "bad")
                if kind == "candidate":
                    self.store(s["evidence"]["format"][channel], observation)
                    s["review"]["claims"]["format"][channel + "Evidence"] = json.dumps(
                        {k: observation[k] for k in ("inputs", "actual")})
                pair[channel] = observation
            if kind == "bad":
                self.store(s["baseline"]["results"]["format"],
                           dict(open=False, openObservation=dict(pair["open"], revision="old")))
            if kind != "candidate":
                self.store(s["controls"]["format"][kind], pair)
        return s

    def store(self, ref, value):
        path = self.cycle / ref["path"]
        path.write_text(json.dumps(value), encoding="utf8")
        ref["sha256"] = tools["digest"](path)

    def test_export_zip_states_are_self_validating(self):
        early = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        state = self.applied_state()
        ref = state["evidence"]["format"]["open"]
        path = self.cycle / ref["path"]
        crlf = path.read_bytes() + b"\r\n"
        path.write_bytes(crlf)
        ref["sha256"] = tools["digest"](path)
        tools["validate"](state, self.cycle)
        tools["append_state_history"](self.cycle, early)
        tools["append_state_history"](self.cycle, state)
        (self.cycle / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
        before_disk = (self.cycle / "state.json").read_bytes()

        target = self.base / "pkg.zip"
        self.run_cli([sys.executable, str(PROOF), str(self.cycle / "state.json"), "--export", str(target)], cwd=self.cycle)
        self.assertEqual((self.cycle / "state.json").read_bytes(), before_disk)

        unzip_dir = self.base / "unzipped"
        unzip_dir.mkdir()
        with zipfile.ZipFile(target) as archive:
            names = archive.namelist()
            self.assertEqual(archive.read(ref["sha256"] + ".json"), crlf)
            archive.extractall(unzip_dir)
        for name in names:
            self.assertNotIn("/", name)
            self.assertTrue(name == "history.json" or ZIP_STATE_NAME.fullmatch(name), name)
        self.assertIn("state.json", names)
        self.assertIn("history.json", names)
        snapshots = [n for n in names if n.startswith("state-")]
        self.assertGreaterEqual(len(snapshots), 1)

        for ref in tools["evidence_refs"](state):
            self.assertNotIn(ref["path"], names)
            self.assertIn(ref["sha256"] + ".json", names)

        exported = tools["load"](unzip_dir / "state.json")
        self.assertEqual(tools["validate"](exported, unzip_dir), tools["STEPS"].index("applied"))
        for snap in snapshots:
            snap_state = tools["load"](unzip_dir / snap)
            tools["validate"](snap_state, unzip_dir)

        doc = tools["verify_history"](tools["load"](unzip_dir / "history.json"), slug="demo-cycle")
        open_obs = json.loads(doc["evidence"][state["evidence"]["format"]["open"]["sha256"]])
        self.assertTrue(open_obs["passed"])
        self.assertEqual(open_obs["actual"], "candidate")

    def test_skill_history_append_check_and_export(self):
        (self.cycle / "intent.md").write_text("# Цель\nРезультат разведки\n", encoding="utf8")
        (self.cycle / "notes.md").write_text("Дополнение\n", encoding="utf8")
        def run_skill(*args, expect=0):
            return self.run_cli([sys.executable, str(SKILL_TOOL_CLAUDE), *args], cwd=self.cycle, expect=expect)

        run_skill("append", str(self.cycle), "--skill", "sdlc-intent", "--status", "completed",
                  "--summary", "Цель согласована", "--files", "intent.md,notes.md")
        run_skill("append", str(self.cycle), "--skill", "sdlc-ask", "--status", "needs_decision",
                  "--summary", "Нужен выбор срока хранения", "--files", "notes.md")
        run_skill("check", str(self.cycle))

        doc = tools["load_history"](self.cycle / "history.json", slug="demo-cycle")
        self.assertEqual([e["kind"] for e in doc["entries"]], ["skill", "skill"])
        first = doc["entries"][0]
        self.assertEqual([f["path"] for f in first["files"]], ["intent.md", "notes.md"])
        self.assertEqual(first["files"][0]["text"], "# Цель\nРезультат разведки\n")
        self.assertEqual(doc["entries"][1]["previousSha256"], first["sha256"])

        out = self.base / "skills.zip"
        run_skill("export", str(self.cycle), "--out", str(out))
        with zipfile.ZipFile(out) as archive:
            self.assertIn("history.json", archive.namelist())
            self.assertNotIn("state.json", archive.namelist())
            hist = json.loads(archive.read("history.json").decode("utf8"))
            tools["verify_history"](hist, slug="demo-cycle")

        run_skill("append", str(self.cycle), "--skill", "sdlc-plan", "--summary", "Обход пути",
                  "--files", "../outside.md", expect=1)
        run_skill("append", str(self.cycle), "--skill", "sdlc-plan", "--summary", "Нет файла",
                  "--files", "missing.md", expect=1)

        tampered = json.loads((self.cycle / "history.json").read_text(encoding="utf8"))
        tampered["entries"][1]["files"][0]["text"] = "Подмена"
        (self.cycle / "history.json").write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf8")
        run_skill("check", str(self.cycle), expect=1)

    def test_mixed_state_and_skill_entries_in_one_history(self):
        state = self.applied_state()
        (self.cycle / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
        tools["append_state_history"](self.cycle, state)
        (self.cycle / "handoff.md").write_text("# Сдача\nПринято\n", encoding="utf8")
        self.run_cli([sys.executable, str(SKILL_TOOL_CLAUDE), "append", str(self.cycle),
                      "--skill", "sdlc-handoff", "--summary", "Передано", "--files", "handoff.md"])
        self.run_cli([sys.executable, str(PROOF), str(self.cycle / "state.json"),
                      "--check-history"], cwd=self.cycle)
        out = self.base / "mixed.zip"
        self.run_cli([sys.executable, str(SKILL_TOOL_CLAUDE), "export", str(self.cycle), "--out", str(out)])
        with zipfile.ZipFile(out) as archive:
            names = archive.namelist()
            self.assertIn("state.json", names)
            self.assertIn("history.json", names)
            hist = json.loads(archive.read("history.json").decode("utf8"))
        self.assertEqual([e["kind"] for e in hist["entries"]], ["state", "skill"])

    def test_all_kits_ship_tool_and_instructions(self):
        canonical = SKILL_TOOL_CLAUDE.read_text(encoding="utf8")
        for kit in ("claude-code", "codex", "cursor", "kimi-code", "opencode", "qwen-code"):
            base = ROOT / "implementations" / kit / "skills"
            shipped = (base / "sdlc-verify/tools/skill-history.py").read_text(encoding="utf8")
            self.assertEqual(shipped, canonical)
            run_text = (base / "sdlc-run/SKILL.md").read_text(encoding="utf8")
            self.assertIn("history.json", run_text)
            self.assertIn("--export", run_text)
            self.assertIn("--check-history", run_text)
            for skill in ("intent", "explore", "ask", "plan", "chunk", "verify", "handoff", "context", "seed", "retro"):
                text = (base / f"sdlc-{skill}/SKILL.md").read_text(encoding="utf8")
                self.assertIn("skill-history.py", text, f"{kit}/{skill}")
                self.assertIn("history.json", text, f"{kit}/{skill}")
        contract = (ROOT / "implementation-contract.md").read_text(encoding="utf8")
        self.assertIn("agent-sdlc/history/v1", contract)


if __name__ == "__main__":
    unittest.main()
