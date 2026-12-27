import json
import runpy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
validate = tools["validate"]


class ProofTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        s = self.s = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        # Прежний пакет C v2 без ссылки на исходные требования должен оставаться читаемым.
        s["contract"].pop("sourceTextRef", None)
        s["contract"].pop("seriesId", None)
        s["contract"]["contractVersion"] = "2.1"
        s["contract"]["claims"][0]["status"] = "PROVEN"

        def ref(name, passed=True, revision="new"):
            p = self.root / name
            p.write_text(name)
            return dict(path=name, sha256=tools["digest"](p), passed=passed, revision=revision)

        s.update(step="applied", evidencePlan={"format":dict(procedure="Сверить текст")},
                 controls={"format":dict(good=ref("good"),bad=ref("bad",False))},
                 baseline=dict(revision="old",results={"format":ref("base",False,"old")}),
                 candidate=dict(paths=["guide.md"], revision="new"),
                 attempts=[dict(inputs="original",hypothesis="Уточнение",revision="new")],
                 evidence={"format":dict(open=ref("open"),hidden=ref("hidden"))},
                 gates={k:ref(k) for k in ("project","scope","secrets","regression","antiBypass")},
                 review=dict(revision="new",reviewer="other",claims={"format":dict(approved=True,reason="Сверено через document")}),
                 decision=dict(**ref("owner"),approved=True,reason="Согласовано",
                               authorization=dict(source=ref("owner-source"))),
                 application=dict(**ref("applied"),base="old"))

        claim = s["contract"]["claims"][0]
        for kind in ("good", "bad", "candidate"):
            pair = {}
            for channel in ("open", "hidden"):
                observation = dict(interface=claim["observationInterface"], action=claim["action"],
                                   expected=claim["expected"], scenario=channel, revision="new",
                                   inputs={"line": 1 if channel == "open" else 2}, actual=kind, passed=kind!="bad",
                                   executedChecks=2, outcome="REFUTED" if kind == "bad" else "PASSED",
                                   failureKind="criterion")
                if kind == "candidate":
                    self.store(s["evidence"]["format"][channel], observation)
                    s["review"]["claims"]["format"][channel+"Evidence"] = json.dumps(
                        {k: observation[k] for k in ("inputs", "actual")})
                pair[channel] = observation
            if kind == "bad":
                self.store(s["baseline"]["results"]["format"],
                           dict(open=False, openObservation=dict(pair["open"],revision="old")))
            if kind != "candidate":
                self.store(s["controls"]["format"][kind], pair)
        self.fill_independent(s)
        s["contract"]["independence"]["externalValidation"] = "passed"

    def store(self, ref, value):
        path = self.root / ref["path"]
        path.write_text(json.dumps(value))
        ref["sha256"] = tools["digest"](path)

    def fill_independent(self, state):
        contract = state["contract"]
        if contract.get("verificationProfile") != "independent-v1":
            return
        contract.setdefault("coverage", {"format": ["Уточнить описание формата"]})
        contract.setdefault("protectedChecks", ["rules.md"])
        for kind in ("regression", "compatibility"):
            if kind not in contract:
                contract[kind] = [dict(name=kind, command="check-" + kind)]
            if state.get("step") in ("checks", "review", "verified", "approved", "applied"):
                command = contract[kind][0]["command"]
                path = self.root / (kind + ".json")
                path.write_text(json.dumps([dict(kind=kind, command=command, passed=True, output="OK")]))
                state.setdefault("gates", {})[kind] = dict(
                    path=path.name, sha256=tools["digest"](path), passed=True, revision=state["candidate"]["revision"])

    def test_dependencies(self):
        dep = dict(id="db", type="postgres", version="16", port=5432)
        self.s["contract"]["dependencies"] = [dep]
        validate(self.s, self.root)
        for bad in (None, [dict(dep, port=None)], [dict(dep, port=65536)],
                    [dict(dep, version=" 16")], [dict(dep, readiness=" ")], [dict(dep, cleanup=None)]):
            self.s["contract"]["dependencies"] = bad
            with self.assertRaises(ValueError):
                validate(self.s, self.root)

    def test_duplicate_scenarios_in_all_versions(self):
        for ref in self.s["controls"]["format"].values():
            pair = json.loads((self.root / ref["path"]).read_text())
            pair["hidden"]["inputs"] = {"line":1, "scenarioId":"different"}
            self.store(ref, pair)
        ref = self.s["evidence"]["format"]["hidden"]
        value = json.loads((self.root / ref["path"]).read_text())
        value["inputs"] = {"line":1, "scenarioId":"different"}
        self.store(ref, value)
        with self.assertRaisesRegex(ValueError, "Повтор открытого сценария"):
            validate(self.s, self.root)

    def test_observation(self):
        ref = self.s["evidence"]["format"]["hidden"]
        original = json.loads((self.root / ref["path"]).read_text())
        for patch in ({"interface":"db"}, {"inputs":{"line":1, "scenarioId":"changed"}}, {"revision":"old"}):
            self.store(ref, dict(original, **patch))
            with self.assertRaises(ValueError):
                validate(self.s, self.root)
        self.store(ref, original)
        del self.s["review"]["claims"]["format"]["openEvidence"]
        with self.assertRaises(ValueError):
            validate(self.s, self.root)

    def test_independent_receipts(self):
        contract = self.s["contract"]
        contract.update(verificationProfile="independent-v1", coverage={"format": ["Уточнить описание формата"]},
                        protectedChecks=["rules.md"])
        for kind in ("regression", "compatibility"):
            command = "check-" + kind
            contract[kind] = [dict(name=kind, command=command)]
            p = self.root / (kind + ".json")
            p.write_text(json.dumps([dict(kind=kind, command=command, passed=True, output="OK")]))
            self.s["gates"][kind] = dict(path=p.name, sha256=tools["digest"](p), passed=True, revision="new")
        validate(self.s, self.root)
        contract["coverage"] = {}
        with self.assertRaises(ValueError):
            validate(self.s, self.root)
        contract["coverage"] = {"format": ["Уточнить описание формата"]}
        self.s["gates"]["regression"] = self.s["gates"]["compatibility"]
        with self.assertRaises(ValueError):
            validate(self.s, self.root)

    def test_coverage_rejects_whole_task_and_requires_uncovered(self):
        contract = self.s["contract"]
        contract["task"] = "Уточнить описание формата. Сохранить чтение старых файлов."
        contract.update(verificationProfile="independent-v1", coverage={"format": [contract["task"]]},
                        protectedChecks=["rules.md"])
        for kind in ("regression", "compatibility"):
            command = "check-" + kind
            contract[kind] = [dict(name=kind, command=command)]
            p = self.root / (kind + ".json")
            p.write_text(json.dumps([dict(kind=kind, command=command, passed=True, output="OK")]))
            self.s["gates"][kind] = dict(path=p.name, sha256=tools["digest"](p), passed=True, revision="new")
        with self.assertRaisesRegex(ValueError, "Цитирование всей задачи"):
            validate(self.s, self.root)
        contract["coverage"] = {"format": ["Уточнить описание формата"]}
        with self.assertRaisesRegex(ValueError, "вне покрытия"):
            validate(self.s, self.root)
        contract["uncovered"] = ["Сохранить чтение старых файлов."]
        validate(self.s, self.root)
        contract["persistence"] = dict(model="guide.md", codec="codec.md", roundTrip="check-compatibility")
        with self.assertRaisesRegex(ValueError, "Сериализатор вне снимка"):
            validate(self.s, self.root)
        contract["files"] = ["codec.md"]
        with self.assertRaisesRegex(ValueError, "разрешённой правки"):
            validate(self.s, self.root)
        contract["allowed"].append("codec.md")
        validate(self.s, self.root)

    def test_steps(self):
        for index, step in enumerate(tools["STEPS"]):
            self.s["step"] = step
            self.assertEqual(validate(self.s,self.root), index)

    def test_reject(self):
        for section,key,value in [("candidate","paths",["rules.md"]),("review","reviewer","author"),
                                  ("review","claims",{}),("decision","approved",False),("application","base","stale"),
                                  ("application","passed",False),("decision","revision","other"),("budget","limit",0),
                                  ("decision","authorization",None)]:
            s = json.loads(json.dumps(self.s))
            s[section][key] = value
            with self.assertRaises(ValueError):
                validate(s,self.root)
        (self.root/"hidden").write_text("different")
        with self.assertRaises(ValueError):
            validate(self.s,self.root)

    def test_compatibility(self):
        for version in ("agent-sdlc/state/v1","unknown"):
            self.s["schema_version"] = version
            with self.assertRaises(ValueError):
                validate(self.s,self.root)

    def test_transition(self):
        old = json.loads(json.dumps(self.s))
        old["step"] = "approved"
        del old["application"]
        tools["transition"](old,self.s,self.root)
        self.s["contract"]["allowed"].append("extra.txt")
        with self.assertRaises(ValueError):
            tools["transition"](old,self.s,self.root)

    def test_retry_invalidates_evidence(self):
        old = self.s
        old["step"] = "checks"
        for key in ("review", "decision", "application"):
            del old[key]
        new = json.loads(json.dumps(old))
        new["step"] = "candidate"
        new["candidate"]["revision"] = "second"
        new["attempts"].append(dict(inputs="changed", hypothesis="Иной подход", revision="second"))
        with self.assertRaisesRegex(ValueError, "результаты предыдущей"):
            tools["transition"](old, new, self.root)
        del new["evidence"], new["gates"]
        tools["transition"](old, new, self.root)

    def test_cli(self):
        import subprocess
        import sys
        tool = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
        entry = self.root / "next.json"
        current = self.root / "state.json"
        entry.write_bytes((ROOT / "templates/initial-v2.json").read_bytes())
        cmd = [sys.executable, str(tool), str(entry), "--advance"]
        subprocess.run(cmd, check=True)
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        data = json.loads(current.read_text(encoding="utf8"))
        data.update(step="evidencePlan", evidencePlan=self.s["evidencePlan"])
        data["evidencePlan"]["format"]["postcondition"] = {"id": "format"}
        entry.write_text(json.dumps(data))
        subprocess.run(cmd + ["--previous", str(current)], check=True)
        self.assertEqual(len(list((self.root / "history").glob("[0-9a-f]*.json"))), 1)
        self.assertEqual(len(list((self.root / "history").glob("transition-*.json"))), 1)
        self.assertGreater(len(tools["report"](data).splitlines()), 3)

    def test_packages(self):
        for kit in ("codex","claude-code","cursor","opencode","qwen-code","kimi-code"):
            skills = ROOT/"implementations"/kit/"skills"
            self.assertIn("proof_cycle.py",(skills/"sdlc-run/SKILL.md").read_text(encoding="utf8"))
            self.assertEqual((skills/"sdlc-verify/tools/proof_cycle.py").read_text(encoding="utf8"),
                             (ROOT/"implementations/runner-contract/tools/proof_cycle.py").read_text(encoding="utf8"))


if __name__ == "__main__":
    unittest.main()
