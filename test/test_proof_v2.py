import json
import runpy
import subprocess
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

    def as_v23(self, state):
        source = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))["contract"]
        contract = state["contract"]
        for key in ("contractVersion", "task", "coverage", "uncovered", "seriesId", "sourceTextRef"):
            contract[key] = json.loads(json.dumps(source[key]))
        contract["contractVersion"] = "2.3"
        interface = contract["claims"][0]["observationInterface"]
        contract["observationInterfaces"] = {
            interface: {
                "environment": ["Python unittest"],
                "description": "Проверь через публичную точку входа валидатора, что он принимает корректный документ и отклоняет ошибочный."
            }
        }
        contract["independence"]["externalStand"] = False
        contract["independence"]["externalValidation"] = "pending"
        contract["independence"]["levels"]["hidden"].update(
            classification="additional", hostCheck="none", inputAccess="reviewer")
        contract["independence"]["levels"]["hidden"].pop("receipt", None)
        contract["exposure"] = [{
            "id": "proof-cycle-validator",
            "kind": "job",
            "locator": "proof_cycle.validate",
            "command": "python -m unittest test.test_proof_v2",
            "claims": ["format"],
            "inspect": {"summary": "Сверь результат валидатора с отчётом теста.",
                        "steps": ["Запусти выбранный тест.", "Проверь результат утверждения."]}
        }]
        state["evidencePlan"]["format"]["postcondition"] = {"id": "format-control-result"}
        for kind in ("good", "bad"):
            ref = state["controls"]["format"][kind]
            record = json.loads((self.root / ref["path"]).read_text(encoding="utf8"))
            for observation in record.values():
                observation.update(testsExpected=2, testsFound=2, testsStarted=2, testsCompleted=2,
                                   testsSkipped=0, unexpectedFailures=0,
                                   testsFailed=0 if kind == "good" else 1)
                if kind == "bad":
                    observation["failures"] = [{
                        "failedCriterion": "format", "failedPhase": "postcondition",
                        "failedCheck": "format-control-result", "trace": [{"id": "format-control-result"}]
                    }]
            self.store(ref, record)
        exposure = {"revision": state["candidate"]["revision"],
                    "results": [{"id": "proof-cycle-validator", "passed": True}],
                    "badControl": [{"id": "proof-cycle-validator", "sensitive": True, "resultObserved": True, "passedOnBad": False}]}
        exposure_path = self.root / "exposure.json"
        exposure_path.write_text(json.dumps(exposure), encoding="utf8")
        state["exposureChecks"] = {"path": "exposure.json", "sha256": tools["digest"](exposure_path),
                                   "revision": state["candidate"]["revision"], "passed": True}
        for kind, ref in state["gates"].items():
            if kind in ("regression", "compatibility"):
                rows = [{"kind": kind, "command": item["command"], "passed": True,
                         "exitCode": 0, "status": "pass", "output": "PASS"}
                        for item in contract[kind]]
            else:
                rows = [{"exitCode": 0, "status": "pass", "passed": True, "output": "PASS"}]
            self.store(ref, rows)
        return state

    def as_v24(self, state):
        state = self.as_v23(state)
        state["contract"]["contractVersion"] = "2.4"
        return state

    def test_ordinary_controls_require_candidate_revision_only_in_v24(self):
        for version in ("2.3", "2.4"):
            for kind in ("good", "bad"):
                with self.subTest(version=version, kind=kind):
                    state = self.as_v24(json.loads(json.dumps(self.s)))
                    state["step"] = "checks"
                    state["contract"]["contractVersion"] = version
                    state["contract"]["claims"][0]["status"] = "UNVERIFIED"
                    validate(state, self.root)
                    ref = state["controls"]["format"][kind]
                    record = json.loads((self.root / ref["path"]).read_text(encoding="utf8"))
                    for observation in record.values():
                        observation["revision"] = "old"
                    ref["revision"] = "old"
                    self.store(ref, record)
                    try:
                        if version == "2.4":
                            with self.assertRaisesRegex(ValueError, "должен проверять редакцию кандидата"):
                                validate(state, self.root)
                        else:
                            validate(state, self.root)
                    finally:
                        for observation in record.values():
                            observation["revision"] = "new"
                        ref["revision"] = "new"
                        self.store(ref, record)

    def test_ordinary_controls_refresh_stale_evidence_at_checks_only(self):
        new = self.as_v24(json.loads(json.dumps(self.s)))
        new["step"] = "checks"
        new["contract"]["claims"][0]["status"] = "UNVERIFIED"
        old = json.loads(json.dumps(new))
        old["step"] = "candidate"
        for key in ("evidence", "gates", "review", "decision", "application"):
            old.pop(key, None)
        for kind in ("good", "bad"):
            ref = old["controls"]["format"][kind]
            record = json.loads((self.root / ref["path"]).read_text(encoding="utf8"))
            for observation in record.values():
                observation["revision"] = "old"
            ref.update(path="baseline-" + kind + ".json", revision="old")
            self.store(ref, record)
        tools["transition"](old, new, self.root)
        old["controls"] = json.loads(json.dumps(new["controls"]))
        ref = new["controls"]["format"]["good"]
        record = json.loads((self.root / ref["path"]).read_text(encoding="utf8"))
        ref["path"] = "replacement.json"
        self.store(ref, record)
        with self.assertRaisesRegex(ValueError, "Изменён ранее проверенный контроль"):
            tools["transition"](old, new, self.root)

    def test_deferred_controls_allow_candidate_but_block_checks(self):
        candidate = self.as_v24(json.loads(json.dumps(self.s)))
        candidate["step"] = "candidate"
        candidate["contract"]["claims"][0]["status"] = "UNVERIFIED"
        for key in ("evidence", "gates", "review", "decision", "application"):
            candidate.pop(key, None)
        candidate["controls"] = {"format": {
            "status": "deferred-to-candidate",
            "reviewerReason": "Нужная точка входа появится только в candidate.",
            "acceptanceAssertions": [
                "Штатный вызов возвращает результат по контракту.",
                "Нарушение условия отклоняется после исполнения проверки."
            ]
        }}
        validate(candidate, self.root)
        rendered = tools["report"](candidate)
        self.assertIn("deferred-to-candidate", rendered)
        self.assertIn("Нужная точка входа появится только в candidate.", rendered)
        self.assertIn("Штатный вызов возвращает результат по контракту.", rendered)

        candidate["step"] = "checks"
        with self.assertRaisesRegex(ValueError, "не разрешает checks"):
            validate(candidate, self.root)

    def test_deferred_controls_require_contract_v24(self):
        template = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        deferred = {
            "status": "deferred-to-candidate",
            "reviewerReason": "В исходной версии нет требуемого поведения.",
            "acceptanceAssertions": ["Контроли проверяют точную редакцию кандидата."]
        }
        for version in ("2.1", "2.2", "2.3", None):
            state = json.loads(json.dumps(template))
            if version is None:
                state["contract"].pop("contractVersion", None)
                state["contract"].pop("sourceTextRef", None)
                state["contract"].pop("seriesId", None)
            else:
                state["contract"]["contractVersion"] = version
                if version == "2.1":
                    state["contract"].pop("sourceTextRef", None)
                    state["contract"].pop("seriesId", None)
            state["contract"]["independence"]["externalStand"] = False
            state["contract"]["independence"]["externalValidation"] = "pending"
            state["contract"]["independence"]["levels"]["hidden"].update(
                classification="additional", hostCheck="none", inputAccess="reviewer")
            state["contract"]["independence"]["levels"]["hidden"].pop("receipt", None)
            state["step"] = "controls"
            state["evidencePlan"] = {"format": {"procedure": "Проверь чувствительность процедуры."}}
            state["contract"]["claims"][0]["status"] = "UNVERIFIED"
            state["controls"] = {"format": json.loads(json.dumps(deferred))}
            with self.subTest(version=version):
                with self.assertRaisesRegex(ValueError, "только для контракта C 2.4"):
                    validate(state, self.root)

    def test_initial_v24_template_matches_state_schema(self):
        state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf-8"))
        contract = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/state_contract.py"))
        self.assertEqual([], contract["validate_state"](state))

    def test_deferred_controls_resolve_after_candidate_without_losing_assertions(self):
        old = self.as_v24(json.loads(json.dumps(self.s)))
        old["step"] = "candidate"
        old["contract"]["claims"][0]["status"] = "UNVERIFIED"
        for key in ("evidence", "gates", "review", "decision", "application"):
            old.pop(key, None)
        deferred = {
            "status": "deferred-to-candidate",
            "reviewerReason": "Точка входа ещё не существует в baseline.",
            "acceptanceAssertions": ["Реальный good проходит.", "Реальный bad опровергает критерий."]
        }
        old["controls"] = {"format": deferred}

        new = self.as_v24(json.loads(json.dumps(self.s)))
        new["step"] = "checks"
        new["contract"]["claims"][0]["status"] = "UNVERIFIED"
        new["controls"]["format"]["deferred"] = json.loads(json.dumps(deferred))
        tools["transition"](old, new, self.root)

        new["controls"]["format"]["good"]["revision"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "должен проверять редакцию кандидата"):
            validate(new, self.root)
        new["controls"]["format"]["good"]["revision"] = "new"
        new["controls"]["format"]["deferred"]["acceptanceAssertions"] = ["Ослаблено"]
        with self.assertRaisesRegex(ValueError, "Изменена причина или assertions"):
            tools["transition"](old, new, self.root)

    def test_blocked_environment_is_not_deferred(self):
        state = self.as_v24(json.loads(json.dumps(self.s)))
        state["step"] = "candidate"
        for key in ("evidence", "gates", "review", "decision", "application"):
            state.pop(key, None)
        state["contract"]["claims"][0]["status"] = "BLOCKED_ENV"
        state["controls"] = {"format": {
            "status": "deferred-to-candidate",
            "reviewerReason": "Нет среды для проверки.",
            "acceptanceAssertions": ["Good проходит.", "Bad опровергает критерий."]
        }}
        for status in ("BLOCKED_ENV", "PROVEN", "NEEDS_DECISION"):
            state["contract"]["claims"][0]["status"] = status
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "для " + status):
                validate(state, self.root)

    def test_baseline_blocked_environment_cannot_be_renamed(self):
        state = self.as_v24(json.loads(json.dumps(self.s)))
        state["step"] = "candidate"
        state["contract"]["claims"][0]["status"] = "UNVERIFIED"
        for key in ("evidence", "gates", "review", "decision", "application"):
            state.pop(key, None)
        ref = state["baseline"]["results"]["format"]
        record = json.loads((self.root / ref["path"]).read_text(encoding="utf8"))
        observation = record["openObservation"]
        observation.update(outcome="REFUTED", executedChecks=2,
                           actual={"suiteFailedAtStartup": True, "assertionsRun": 0})
        self.store(ref, record)
        state["controls"] = {"format": {
            "status": "deferred-to-candidate",
            "reviewerReason": "Нужная фича не реализована.",
            "acceptanceAssertions": ["Good проходит.", "Bad опровергает критерий."]
        }}
        with self.assertRaisesRegex(ValueError, "нельзя переклассифицировать"):
            validate(state, self.root)

    def test_resolved_deferred_controls_can_retry_candidate(self):
        old = self.as_v24(json.loads(json.dumps(self.s)))
        old["step"] = "checks"
        deferred = {
            "status": "deferred-to-candidate",
            "reviewerReason": "Точка входа отсутствует в baseline.",
            "acceptanceAssertions": ["Good проходит.", "Bad опровергает критерий."]
        }
        old["controls"]["format"]["deferred"] = json.loads(json.dumps(deferred))

        new = json.loads(json.dumps(old))
        new["step"] = "candidate"
        for key in ("evidence", "gates", "review", "decision", "application"):
            new.pop(key, None)
        new["candidate"]["revision"] = "second"
        new["attempts"].append(dict(inputs="changed", hypothesis="Новая правка", revision="second"))
        new["contract"]["claims"][0]["status"] = "UNVERIFIED"
        new["controls"]["format"] = deferred
        tools["transition"](old, new, self.root)

    def test_mixed_deferred_and_ready_controls_can_resolve(self):
        old = self.as_v24(json.loads(json.dumps(self.s)))
        old["step"] = "candidate"
        old["contract"]["claims"][0]["status"] = "UNVERIFIED"
        for key in ("evidence", "gates", "review", "decision", "application"):
            old.pop(key, None)
        second = json.loads(json.dumps(old["contract"]["claims"][0]))
        second["id"] = "second"
        old["contract"]["claims"].append(second)
        old["contract"]["coverage"]["second"] = list(old["contract"]["coverage"]["format"])
        old["contract"]["sourceTextRef"]["lines"]["1"]["claims"].append("second")
        old["contract"]["exposure"][0]["claims"].append("second")
        old["evidencePlan"]["second"] = dict(old["evidencePlan"]["format"])
        old["baseline"]["results"]["second"] = old["baseline"]["results"]["format"]
        deferred = {
            "status": "deferred-to-candidate",
            "reviewerReason": "Точка входа ещё не существует в baseline.",
            "acceptanceAssertions": ["Реальный good проходит.", "Реальный bad опровергает критерий."]
        }
        old["controls"] = {
            "format": deferred,
            "second": json.loads(json.dumps(self.s["controls"]["format"]))
        }
        for control_state in (old,):
            for kind in ("good", "bad"):
                ref = control_state["controls"]["second"][kind]
                ref["path"] = "second-old-" + kind + ".json"
                record = json.loads((self.root / self.s["controls"]["format"][kind]["path"]).read_text(encoding="utf8"))
                for observation in record.values():
                    observation.update(testsExpected=2, testsFound=2, testsStarted=2, testsCompleted=2,
                                       testsSkipped=0, unexpectedFailures=0,
                                       testsFailed=0 if kind == "good" else 1)
                    if kind == "bad":
                        observation["failures"] = [{
                            "failedCriterion": "second", "failedPhase": "postcondition",
                            "failedCheck": "format-control-result", "trace": [{"id": "format-control-result"}]
                        }]
                self.store(ref, record)

        new = self.as_v24(json.loads(json.dumps(self.s)))
        new["step"] = "checks"
        new["contract"]["claims"][0]["status"] = "UNVERIFIED"
        new["contract"]["claims"].append(second)
        new["contract"]["coverage"]["second"] = list(new["contract"]["coverage"]["format"])
        new["contract"]["sourceTextRef"]["lines"]["1"]["claims"].append("second")
        new["contract"]["exposure"][0]["claims"].append("second")
        new["evidencePlan"]["second"] = dict(new["evidencePlan"]["format"])
        new["baseline"]["results"]["second"] = new["baseline"]["results"]["format"]
        new["evidence"]["second"] = json.loads(json.dumps(new["evidence"]["format"]))
        new["controls"]["format"]["deferred"] = json.loads(json.dumps(deferred))
        new["controls"]["second"] = json.loads(json.dumps(old["controls"]["second"]))
        tools["transition"](old, new, self.root)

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
