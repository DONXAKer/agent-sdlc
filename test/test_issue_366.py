import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
sys.path.insert(0, str(ROOT / "test"))
from test_proof_v2 import ProofTest
tools = __import__("runpy").run_path(str(TOOL))

LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)


def slug(text):
    text = re.sub(r"[`*_]", "", text).strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.U)
    return re.sub(r"\s+", "-", text)


def anchors(path):
    found = set()
    for match in HEADING.finditer(path.read_text(encoding="utf8")):
        found.add(slug(match.group(2)))
        found.add(match.group(2).strip())
    return found


class Issue366Test(ProofTest):
    def test_three_citation_forms(self):
        finding = self.s["review"]["claims"]["format"]
        observed = json.loads((self.root / self.s["evidence"]["format"]["open"]["path"]).read_text())
        finding["openEvidence"] = json.dumps(observed["actual"])
        tools["validate"](self.s, self.root)
        finding["openEvidence"] = json.dumps(observed)
        tools["validate"](self.s, self.root)
        finding["openEvidence"] = json.dumps({"actual": observed["actual"]})
        tools["validate"](self.s, self.root)
        finding["openEvidence"] = json.dumps({"actual": "подмена"})
        with self.assertRaisesRegex(ValueError, "Ревью не разобрало"):
            tools["validate"](self.s, self.root)

    def test_contract_persistence_examples(self):
        contract = self.s["contract"]
        contract["task"] = "Уточнить описание формата. Сохранить чтение старых файлов."
        contract.update(verificationProfile="independent-v1", coverage={"format": ["Уточнить описание формата"]},
                        uncovered=["Сохранить чтение старых файлов."], protectedChecks=["rules.md"])
        for kind in ("regression", "compatibility"):
            command = "check-" + kind
            contract[kind] = [dict(name=kind, command=command)]
            path = self.root / (kind + ".json")
            path.write_text(json.dumps([dict(kind=kind, command=command, passed=True, output="OK")]))
            self.s["gates"][kind] = dict(path=path.name, sha256=tools["digest"](path), passed=True, revision="new")
        contract["persistence"] = dict(model="guide.md", codec="codec.md", roundTrip="check-compatibility")
        contract["files"] = ["codec.md"]
        with self.assertRaisesRegex(ValueError, "разрешённой правки"):
            tools["validate"](self.s, self.root)
        contract["allowed"].append("codec.md")
        tools["validate"](self.s, self.root)
        text = (ROOT / "implementation-contract.md").read_text(encoding="utf8")
        self.assertIn("`codec` тоже обязан входить в `allowed`", text)
        self.assertIn("Цитата принимается, если равна `actual`", text)

    def test_report_prints_unknown_usage(self):
        self.s["usage"] = None
        text = tools["report"](self.s)
        self.assertIn("## usage", text)
        self.assertIn("null", text)

    def test_transition_record_has_schema_and_time(self):
        entry = self.root / "next.json"
        current = self.root / "state.json"
        start = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        entry.write_text(json.dumps(start), encoding="utf8")
        subprocess.run([sys.executable, str(TOOL), str(entry), "--advance"], check=True)
        data = json.loads(current.read_text(encoding="utf8"))
        data.update(step="evidencePlan", evidencePlan=self.s["evidencePlan"])
        data["evidencePlan"]["format"]["postcondition"] = {"id": "format"}
        entry.write_text(json.dumps(data), encoding="utf8")
        subprocess.run([sys.executable, str(TOOL), str(entry), "--previous", str(current), "--advance"], check=True)
        records = list((self.root / "history").glob("transition-*.json"))
        self.assertEqual(len(records), 1)
        record = json.loads(records[0].read_text(encoding="utf8"))
        schema = json.loads((ROOT / "implementations/runner-contract/schemas/transition-v2.schema.json").read_text())
        for key in schema["required"]:
            self.assertIn(key, record)
        self.assertEqual(record["schema_version"], "agent-sdlc/transition/v2")
        self.assertRegex(record["recordedAt"], r"^\d{4}-\d{2}-\d{2}T")

    def test_reference_links_and_anchors_exist(self):
        files = list((ROOT / "implementations/claude-code/skills").glob("*/references/*.md"))
        files.append(ROOT / "templates/retro-a3.template.md")
        missing = []
        for source in files:
            text = source.read_text(encoding="utf8")
            bases = [source.parent, ROOT]
            for raw in LINK.findall(text):
                if raw.startswith(("http://", "https://", "mailto:")):
                    continue
                path, _, anchor = raw.partition("#")
                if not path:
                    target = source
                else:
                    target = next((base / path for base in bases if (base / path).exists()), None)
                if target is None:
                    missing.append(f"{source.relative_to(ROOT)} -> {raw}")
                    continue
                if anchor and slug(anchor) not in anchors(target) and anchor not in anchors(target):
                    missing.append(f"{source.relative_to(ROOT)} -> #{anchor} missing in {target}")
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
