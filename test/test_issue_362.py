import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = __import__("runpy").run_path(str(TOOL))


def write_tree(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")


class Issue362Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / "base"
        self.work = Path(self.tmp.name) / "work"
        self.cycle = Path(self.tmp.name) / "cycle"
        self.base.mkdir()
        self.work.mkdir()
        self.cycle.mkdir()
        write_tree(self.base, {"a.txt": "base\n", "rules.md": "rules\n"})
        write_tree(self.work, {"a.txt": "cand\n", "rules.md": "rules\n"})
        self.state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        self.state["contract"].update(allowed=["a.txt"], protected=["rules.md"], protectedChecks=["rules.md"])
        self.state["step"] = "candidate"
        self.state["attempts"] = [dict(inputs="in", hypothesis="правка", revision="pending")]
        self.state["candidate"] = dict(paths=["a.txt"], revision=tools["revision_of"](tools["snapshot_files"](self.work)))
        self.state["attempts"][0]["revision"] = self.state["candidate"]["revision"]
        (self.cycle / "notes.md").write_text("n\n", encoding="utf8")

    def run_check(self):
        path = self.cycle / "state.json"
        path.write_text(json.dumps(self.state), encoding="utf8")
        return subprocess.run(
            [sys.executable, str(TOOL), str(path), "--check-tree", "--base", str(self.base), "--work", str(self.work)],
            capture_output=True, text=True, encoding="utf8")

    def test_positive_control_passes(self):
        self.state["evidencePlan"] = {"format": {"procedure": "read"}}
        self.state["controls"] = {}
        # check-tree validates current step; candidate requires earlier fields.
        # Use contract step so validate does not require controls.
        self.state["step"] = "contract"
        self.state["candidate"]["revision"] = tools["revision_of"](tools["snapshot_files"](self.work))
        proc = self.run_check()
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_changed_protected_file_fails(self):
        self.state["step"] = "contract"
        (self.work / "rules.md").write_text("changed\n", encoding="utf8")
        self.state["candidate"]["revision"] = tools["revision_of"](tools["snapshot_files"](self.work))
        proc = self.run_check()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("защищённый", proc.stderr)

    def test_untracked_rogue_file_fails(self):
        self.state["step"] = "contract"
        (self.work / "rogue.txt").write_text("nope\n", encoding="utf8")
        self.state["candidate"]["revision"] = tools["revision_of"](tools["snapshot_files"](self.work))
        proc = self.run_check()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("allowed", proc.stderr)


if __name__ == "__main__":
    unittest.main()
