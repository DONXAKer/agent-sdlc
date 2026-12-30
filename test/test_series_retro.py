"""Проверки источника, процедуры и завершения C v2 на вымышленном проекте."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import unittest

import test_proof_v2

ROOT = test_proof_v2.ROOT
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
TEMPLATE = ROOT / "templates/initial-v2.json"
tools = runpy.run_path(str(TOOL))


class SeriesTest(unittest.TestCase):
    def accept_plan(self, state, root):
        review = tools["prevention_plan"](state, root)
        review.update(reviewer="reader", approved=True)
        review["challenges"]["format"] = dict(counterexample="Нет раздела", detection="Проверить структуру")
        state["prevention"] = review

    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root, self.state = fixture.root, fixture.s
        initial = tools["load"](TEMPLATE)
        self.state["contract"] = initial["contract"]
        self.state["contract"]["independence"]["externalValidation"] = "local-analog"
        self.state["contract"]["claims"][0]["status"] = "PROVEN"
        self.state.update(previousRuns=[], reviewCounts={"new": 1})
        self.state["evidencePlan"]["format"]["postcondition"] = dict(file="probe", lines=[41])
        exposure = self.state["contract"].get("exposure", [])
        revision = self.state["candidate"]["revision"]
        exposure_ref = dict(path="exposure.json", sha256="", revision=revision, passed=True)
        self.state["exposureChecks"] = exposure_ref
        fixture.store(exposure_ref, {
            "revision": revision,
            "results": [dict(id=item["id"], passed=True, schemaValid=True) for item in exposure],
            "badControl": [dict(id=item["id"], sensitive=True, resultObserved=True, passedOnBad=False) for item in exposure],
        })
        for kind, ref in self.state["controls"]["format"].items():
            pair = tools["load"](self.root / ref["path"])
            for value in pair.values():
                value.update(testsExpected=11, testsFound=11, testsStarted=11, testsCompleted=11, testsSkipped=0,
                             testsFailed=int(kind == "bad"), unexpectedFailures=0,
                             outcome="REFUTED" if kind == "bad" else "PASSED")
                if kind == "bad":
                    value.update(failedCriterion="format", failedPhase="postcondition", failedLine=41,
                                 trace=[dict(file="probe", line=41)])
            fixture.store(ref, pair)
        for key, ref in self.state["gates"].items():
            result = dict(exitCode=0, status="pass")
            if key in ("compatibility", "regression"):
                result = [dict(result, kind=key, passed=True, command=self.state["contract"][key][0]["command"])]
            fixture.store(ref, result)
        self.store = fixture.store
        self.bind_decision()
        self.store(self.state["application"], {"revision":"new", "appliedRevision":"new"})
        tools["validate"](self.state, self.root)

    def test_only_historical_v23_can_lack_exposure_receipt(self):
        legacy = deepcopy(self.state)
        legacy["contract"]["contractVersion"] = "2.3"
        legacy.pop("exposureChecks")
        with self.assertRaisesRegex(ValueError, "exposureChecks"):
            tools["validate"](legacy, self.root)
        tools["validate"](legacy, self.root, historical=True)

        current = deepcopy(self.state)
        current.pop("exposureChecks")
        with self.assertRaisesRegex(ValueError, "exposureChecks"):
            tools["validate"](current, self.root)

    def bind_decision(self):
        subject = tools["decision_subject"](self.state)
        decision = self.state["decision"]
        decision.update(subject=subject, reason=tools["decision_reason"](subject))
        self.store(decision, {key:decision[key] for key in ("subject","reason","revision","approved")})

    def test_decision_is_bound_to_source_task_claims_and_revision(self):
        decision = self.state["decision"]
        for key in ("seriesId", "revision", "sourceSha256", "task", "claims"):
            saved = decision["subject"][key]
            decision["subject"][key] = "other"
            with self.assertRaisesRegex(ValueError, "Решение"):
                tools["validate"](self.state, self.root)
            decision["subject"][key] = saved
        decision["reason"] = "Другой отчёт"
        with self.assertRaisesRegex(ValueError, "Решение"):
            tools["validate"](self.state, self.root)

    def test_changed_observation_invalidates_approval_even_if_status_passes(self):
        ref = self.state["evidence"]["format"]["open"]
        observed = tools["load"](self.root / ref["path"])
        observed["actual"] = "different passing result"
        self.store(ref, observed)
        self.state["review"]["claims"]["format"]["openEvidence"] = json.dumps({"actual":observed["actual"]})
        with self.assertRaisesRegex(ValueError, "Решение"):
            tools["validate"](self.state, self.root)

    def test_gradle_success_with_no_tests_is_not_a_pass(self):
        command = "gradlew test --tests example.*"
        self.state["contract"]["projectGates"] = {"suite": command}
        row = dict(projectGate="suite", command=command, revision="new", exitCode=0, status="pass",
                   junitXml={"example.Test":dict(tests=1,errors=0,failures=0,skipped=0)})
        for status in ("NO-SOURCE","SKIPPED","UP-TO-DATE","FROM-CACHE"):
            row["output"] = "> Task :test " + status + chr(10) + "BUILD SUCCESSFUL"
            self.store(self.state["gates"]["project"], row)
            with self.assertRaisesRegex(ValueError,"свежего"):
                tools["verify_required_gates"](self.state, self.root)
        row["output"] = "> Task :test"
        self.store(self.state["gates"]["project"], row)
        tools["verify_required_gates"](self.state, self.root)

    def test_inconsistent_target_requires_incident(self):
        self.store(self.state["application"],dict(revision="new", appliedRevision="new",mergedToLocalMain=False,
                                                  mainBefore="base",mainAfter="other"))
        self.assertEqual("full", tools["retro_mode"](tools["series_summary"](self.state,self.root),
                                                    tools["process_incidents"](self.state,self.root), []))
        with self.assertRaisesRegex(ValueError, "инцидент"):
            tools["incident_ids"](dict(causes=[]), self.state, self.root)

    def test_gate_policy_requires_actual_project_test(self):
        root = self.root / ".sdlc/demo"
        root.mkdir(parents=True)
        (root.parent / "gates.md").write_text(
            "| Сборка | да | этап 6 | \x60build\x60 |\n"
            "| Тесты | да — минимум | этап 6 | \x60run suite\x60 |\n"
            "| Лишний | нет | этап 6 | \x60disabled\x60 |\n", encoding="utf8")
        contract = self.state["contract"]
        contract["projectGates"] = tools["project_gates"](root)
        self.assertEqual(contract["projectGates"], {"Сборка":"build", "Тесты":"run suite"})
        gate = self.state["gates"]["project"]
        rows = [dict(projectGate=k, command=v, revision="new", exitCode=0, status="pass", output="OK")
                for k,v in contract["projectGates"].items()]
        self.store(gate, rows)
        self.bind_decision()
        tools["validate"](self.state, self.root)
        for patch in (dict(command="compile"), dict(revision="old"), dict(output="")):
            self.store(gate, [rows[0], rows[1] | patch])
            with self.assertRaisesRegex(ValueError, "гейт"):
                tools["validate"](self.state, self.root)
        self.store(gate, rows[:1])
        with self.assertRaisesRegex(ValueError, "Пропущены"):
            tools["validate"](self.state, self.root)

    def test_version_required_for_new_runs(self):
        state = tools["load"](TEMPLATE)
        entry = self.root / "next.json"
        for version in (None, "2.1"):
            if version is None:
                del state["contract"]["contractVersion"]
            else:
                state["contract"]["contractVersion"] = version
            entry.write_text(json.dumps(state))
            result = subprocess.run([sys.executable,str(TOOL),str(entry),"--advance"], capture_output=True)
            self.assertNotEqual(0, result.returncode)
            self.assertFalse((self.root / "state.json").exists())

    def test_private_input_does_not_enter_project(self):
        import os
        project = self.root / "isolated-project"
        project.mkdir()
        secret = self.root / "hidden"
        secret.write_text("test data")
        if os.name != "posix":
            with self.assertRaisesRegex(ValueError, "отдельный пользователь"):
                tools["hidden_receipt"](project, secret, 1)
            return
        secret.chmod(0o644)
        uid = os.geteuid()
        with self.assertRaises(ValueError):
            tools["hidden_receipt"](project, secret, uid+1)
        secret.chmod(0o600)
        with self.assertRaises(ValueError):
            tools["hidden_receipt"](project, secret, uid)
        receipt = tools["hidden_receipt"](project, secret, uid+1)
        self.assertNotIn("test data", str(receipt))
        with self.assertRaises(ValueError):
            tools["hidden_receipt"](self.root, secret, uid+1)
        hidden = self.state["contract"]["independence"]["levels"]["hidden"]
        hidden.update(classification="hidden", receipt=receipt)
        with self.assertRaisesRegex(ValueError, "Скрытые данные"):
            tools["validate"](self.state, self.root)

    def test_incident_requires_a_cause_even_when_first_try_passed(self):
        receipt = dict(causes=[], incidents=[])
        tools["record_incident"](self.root, "wrong-decision", "Другой отчёт")
        with self.assertRaisesRegex(ValueError, "Пропущен инцидент"):
            tools["incident_ids"](receipt, self.state, self.root)
        receipt["incidents"].append(dict(kind="wrong-decision", detail="Другой отчёт", causeId="RC-100"))
        with self.assertRaisesRegex(ValueError, "без зарегистрированной"):
            tools["incident_ids"](receipt, self.state, self.root)
        receipt["causes"].append(dict(id="RC-100"))
        self.assertEqual({"RC-100"}, tools["incident_ids"](receipt, self.state, self.root))

    def test_combined_costs_only_for_complete_measurements(self):
        events = [dict(kind="attempt", stage="preparation"), dict(kind="retry",stage="procedure"),
                  dict(kind="model",stage="solution",inputTokens=0,cost=0,currency="USD"),
                  dict(kind="model",stage="retro",inputTokens=20,cost=0.25,currency="USD")]
        result = tools["summarize_operations"](events)
        self.assertEqual(1, result["attemptsByKind"]["procedure"])
        self.assertEqual(20, result["measuredTotals"]["inputTokens"])
        self.assertEqual(0.25, result["measuredTotals"]["cost"])
        self.assertIsNone(result["measuredTotals"]["outputTokens"])
        events[-1]["currency"] = "EUR"
        self.assertIsNone(tools["measured_totals"](events)["cost"])

    def test_promotion_refuses_busy_target_then_moves_only_free_ref(self):
        project = self.root / "repo"
        project.mkdir()
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Tester", "-c", "user.email=test@example.invalid",
                                            *args], cwd=project, text=True, encoding="utf-8",
                                           errors="replace", stderr=subprocess.STDOUT).strip()
        git("init","-b","main")
        git("commit","--allow-empty","-m","base")
        base = git("rev-parse","HEAD")
        git("switch","-c","sdlc/demo")
        git("commit","--allow-empty","-m","candidate")
        revision = git("rev-parse","HEAD")
        root = project / ".sdlc/demo"
        root.mkdir(parents=True)
        git("worktree","add",str(self.root / "busy"),"main")
        with self.assertRaisesRegex(ValueError,"занята"):
            tools["promote"](project, root, "main", base, revision)
        self.assertEqual(base, git("rev-parse","main"))
        git("branch", "release", base)
        with self.assertRaisesRegex(ValueError,"изменилась"):
            tools["promote"](project, root, "release", revision, revision)
        self.assertFalse((root / "promotion.json").exists())
        result = tools["promote"](project, root, "release", base, revision)
        self.assertEqual("promoted", result["status"])
        self.assertEqual(revision, git("rev-parse","release"))
        self.assertEqual("sdlc/demo", git("branch","--show-current"))

    def test_source_on_first_step(self):
        state = tools["load"](TEMPLATE)
        contract = state["contract"]
        src = contract["sourceTextRef"]
        source = self.root / "source.txt"
        source.write_text(src.pop("text") + "\nСохранить поле даты.", encoding="utf8")
        src.update(path=source.name, sha256=tools["digest"](source))
        src["lines"]["2"] = dict(kind="invariant", claims=["format"])
        with self.assertRaisesRegex(ValueError, "первоисточника"):
            tools["validate"](state, self.root)
        contract["task"] += "\nСохранить поле даты."
        contract["coverage"]["format"].append("Сохранить поле даты.")
        tools["validate"](state, self.root)
        source.write_text("Изменено", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "первоисточник"):
            tools["validate"](state, self.root)

    def test_unpunctuated_cells_are_checked_before_freezing_contract(self):
        rows = ["Сравнить форматы", "Прочитать текст. Проверить длину", "Сохранить отступы. Сохранить даты."]
        state = self.state
        contract = state["contract"]
        text = "\n".join(rows)
        contract.update(task=" ".join(rows), coverage={"format":rows},
                        sourceTextRef=dict(text=text, sha256=hashlib.sha256(text.encode()).hexdigest(),
                                           lines={str(i):dict(kind="requirement",claims=["format"])
                                                  for i in range(1,len(rows)+1)}))
        for step in ("contract", "checks"):
            state["step"] = step
            tools["validate"](state, self.root)
            invalid = deepcopy(state)
            invalid["contract"]["coverage"]["format"].pop()
            with self.assertRaises(ValueError):
                tools["validate"](invalid, self.root)
        self.assertEqual(contract["uncovered"], [])

    def test_legacy_coverage_rejects_truncated_cells_and_short_invariants(self):
        state = self.state
        contract = state["contract"]
        del contract["sourceTextRef"], contract["seriesId"]
        contract["contractVersion"] = "2.1"
        rows = ["Сравнить форматы", "Прочитать текст. Проверить длину", "Не удалять."]
        contract.update(task=" ".join(rows), coverage={"format": rows})
        for step in ("contract", "checks"):
            state["step"] = step
            tools["validate"](state, self.root)
            for partial in (rows[:-1], ["Сравнить", rows[1], rows[2]], ["р"]):
                with self.subTest(step=step, partial=partial):
                    invalid = deepcopy(state)
                    invalid["contract"]["coverage"]["format"] = partial
                    with self.assertRaisesRegex(ValueError, "вне покрытия"):
                        tools["validate"](invalid, self.root)

    def test_controls_startup_mixed_and_precondition(self):
        for kind, patch in (("bad", dict(testsStarted=0, outcome="BLOCKED_ENV")),
                            ("bad", dict(testsStarted=3)), ("bad", dict(testsCompleted=1)), ("bad", dict(failedLine=8)),
                            ("bad", dict(failedPhase="precondition")), ("bad", dict(unexpectedFailures=1)),
                            ("good", dict(testsFound=0, testsStarted=0))):
            ref = self.state["controls"]["format"][kind]
            pair = tools["load"](self.root / ref["path"])
            bad = deepcopy(pair)
            bad["hidden"].update(patch)
            self.store(ref, bad)
            with self.assertRaises(ValueError):
                tools["validate"](self.state, self.root)
            self.store(ref, pair)
        tools["validate"](self.state, self.root)

    def test_structured_check_id_and_several_failures(self):
        plan = dict(postcondition={"id":"expected-format"})
        point = dict(failedCriterion="format", failedPhase="postcondition", failedCheck="expected-format",
                     trace=[dict(id="expected-format")])
        observed = dict(testsExpected=2, testsFound=2, testsStarted=2, testsCompleted=2, testsFailed=2,
                        unexpectedFailures=0, testsSkipped=0, outcome="REFUTED", failures=[point,deepcopy(point)])
        tools["check_control"](observed,"format",False,plan)
        observed["failures"][1]["trace"][0]["id"] = "setup"
        with self.assertRaisesRegex(ValueError, "точка"):
            tools["check_control"](observed,"format",False,plan)

    def test_revision_and_invalidation(self):
        old = deepcopy(self.state)
        old["step"] = "review"
        old["evidencePlan"]["format"]["procedure"] = "Read /Users/demo/source"
        old.pop("application")
        old.pop("decision")
        old["review"]["claims"]["format"]["approved"] = False
        new = deepcopy(old)
        new["step"] = "evidencePlan"
        new["contract"]["claims"][0]["status"] = "UNVERIFIED"
        new["evidencePlan"]["format"]["procedure"] = "Исправленная процедура"
        new["procedureRevisions"] = [dict(reason="review-rejected", detail="Не исполнено постусловие",
            previousSha256=hashlib.sha256(tools["canonical"](old).encode()).hexdigest())]
        with self.assertRaisesRegex(ValueError, "старой процедуры"):
            tools["transition"](old, new, self.root)
        for key in ("controls","baseline","candidate","evidence","gates","review"):
            new.pop(key)
        tools["transition"](old, new, self.root)
        self.assertEqual(len(tools["series_summary"](new, self.root)["negativeReviews"]), 1)
        history = self.root / "history"
        history.mkdir(exist_ok=True)
        data = tools["encoded"](old)
        (history / (tools["sha"](data) + ".json")).write_bytes(data)
        (self.root / "state.json").write_bytes(tools["encoded"](new))
        archive = self.root / "revised.zip"
        tools["export_archive"](new, self.root, archive)
        restored = self.root / "restored"
        after = tools["restore_archive"](archive, restored)
        before = tools["load"](next((restored / "history").glob("*.json")))
        tools["transition"](before, after, restored)

    def test_inline_source_is_checked_and_redacted(self):
        contract = self.state["contract"]
        text = "Read /Users/demo/source"
        contract.update(task=text, coverage={"format":[text]})
        source = contract["sourceTextRef"]
        source.update(text=text, sha256=tools["sha"](text.encode()))
        self.bind_decision()
        archive = self.root / "source.zip"
        tools["export_archive"](self.state, self.root, archive)
        copy = tools["restore_archive"](archive, self.root / "restore")
        self.assertEqual("Read [local-path]", copy["contract"]["sourceTextRef"]["text"])
        source["text"] += "!"
        with self.assertRaisesRegex(ValueError, "первоисточник"):
            tools["export_archive"](self.state, self.root, archive)

    def test_consumer_requires_actual_observation(self):
        self.state["contract"]["compatibility"][0]["consumer"] = "report"
        ref = self.state["gates"]["compatibility"]
        with self.assertRaisesRegex(ValueError, "потребителя"):
            tools["validate"](self.state, self.root)
        rows = tools["load"](self.root / ref["path"])
        rows[0].update(consumer="report", revision="new", observed=0)
        self.store(ref, rows)
        self.bind_decision()
        tools["validate"](self.state, self.root)

    def test_other_slug_keeps_attempts(self):
        parent = self.root / "series"
        for name in ("first", "second", "third"):
            (parent / name).mkdir(parents=True)
        for name in ("first", "second"):
            path = parent / name / "state.json"
            state = deepcopy(self.state)
            state["review"]["claims"]["format"]["approved"] = False
            state["step"] = "review"
            state.pop("application")
            state.pop("decision")
            path.write_text(json.dumps(state), encoding="utf8")
            self.state["previousRuns"].append(dict(slug=name,sha256=tools["digest"](path)))
        root = parent / "third"
        summary = tools["series_summary"](self.state, root)
        self.assertEqual(summary["solutionAttempts"], 3)
        self.assertEqual(summary["negativeReviews"], ["first/1","second/1"])
        for f in self.root.iterdir():
            if f.is_file():
                (root / f.name).write_bytes(f.read_bytes())
        archive = self.root / "series.zip"
        tools["export_archive"](self.state, root, archive)
        target = self.root / "restored"
        packed = tools["restore_archive"](archive, target)
        self.assertEqual(summary,tools["series_summary"](packed,target,archive=target / "series"))
        with self.assertRaisesRegex(ValueError, "Пропущен виток"):
            tools["verify_series_head"](dict(self.state, previousRuns=[]), root)
        self.state["attempts"].append(self.state["attempts"][0])
        with self.assertRaisesRegex(ValueError, "бюджет серии"):
            tools["series_summary"](self.state, root)

    def test_release_path_all_kits(self):
        for kit in ("codex","claude-code","cursor","opencode","qwen-code","kimi-code"):
            tool = ROOT / "implementations" / kit / "skills/sdlc-verify/tools/proof_cycle.py"
            self.assertEqual(tool.read_bytes(), TOOL.read_bytes())
        project = self.root / "product"
        project.mkdir()
        (project / "guide.md").write_text("Описание", encoding="utf8")
        (project / "rules.md").write_text("Правила", encoding="utf8")
        revision = tools["revision_of"](tools["snapshot_files"](project))
        self.state = json.loads(json.dumps(self.state).replace('"new"', '"' + revision + '"'))
        refs = []
        tools["collect_refs"](self.state, refs)
        for ref in refs:
            path = self.root / ref["path"]
            path.write_text(path.read_text(encoding="utf-8").replace('"new"', '"' + revision + '"'), encoding="utf-8")
            ref["sha256"] = tools["digest"](path)
        self.bind_decision()
        root = project / ".sdlc" / "demo"
        root.mkdir(parents=True)
        for file in self.root.iterdir():
            if file.is_file():
                (root / file.name).write_bytes(file.read_bytes())
        entry, current = root / "next.json", root / "state.json"
        state = tools["load"](TEMPLATE)
        state["contract"]["independence"]["externalValidation"] = "local-analog"
        stages = ((), ("evidencePlan",), ("controls",), ("baseline",),
                  ("candidate", "attempts", "exposureChecks"),
                  ("evidence","gates"), ("review","reviewCounts"), (), ("decision",), ("application",))
        for step, fields in zip(tools["STEPS"], stages, strict=True):
            state["step"] = step
            for key in fields:
                state[key] = self.state[key]
            if step == "controls":
                self.accept_plan(state, root)
            if step == "verified":
                state["contract"]["claims"][0]["status"] = "PROVEN"
            entry.write_text(json.dumps(state),encoding="utf8")
            args = ["--previous", str(current)] if current.exists() else []
            subprocess.run([sys.executable,str(TOOL),str(entry),"--advance",*args],check=True)
        receipt = dict(revision=revision, stateSha256=tools["digest"](current), methodologist="reader",
                       contextId="fresh", mode="brief", acceptanceDisputed=False,
                       series=tools["series_summary"](state, root), causes=[], facts=[state["gates"]["scope"]])
        report, meta = root / "retro-a3.md", root / "retro.json"
        def save():
            receipt["reportSha256"] = tools["digest"](report)
            meta.write_text(json.dumps(receipt),encoding="utf8")
        report.write_text(f"Редакция: {revision}\n## Сводка\nПроверено\n## Проверка\nscope\n", encoding="utf8")
        save()
        summary = subprocess.check_output([sys.executable,str(TOOL),str(current),"--series-summary"],
                                          text=True, encoding="utf-8", errors="replace")
        self.assertEqual(receipt["series"],json.loads(summary))
        cmd = [sys.executable,str(TOOL),str(current),"--check-completed"]
        flow = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/flow-verdict.py"
        verdict = [sys.executable, str(flow), str(project), "demo"]
        subprocess.run(cmd, check=True)
        subprocess.run(verdict, check=True)
        metrics = subprocess.check_output([sys.executable,str(flow),"--metrics",str(project)],
                                          text=True, encoding="utf-8", errors="replace")
        self.assertIn("demo", metrics)
        archive = self.root / "archive.zip"
        tools["export_archive"](state, root, archive)
        tools["restore_archive"](archive, self.root / "restored")
        subprocess.run([sys.executable, str(TOOL), "--restore-archive", str(archive),
                        "--work", str(self.root / "standalone")], check=True)
        self.assertTrue((self.root / "standalone/retro.json").exists())
        self.assertTrue((self.root / "standalone/history").is_dir())
        brief = report.read_text(encoding="utf8")
        report.write_text(brief + "детали " * 401, encoding="utf8")
        save()
        with self.assertRaisesRegex(ValueError, "400 слов"):
            tools["completion"](state, root)
        report.write_text(brief, encoding="utf8")
        receipt["acceptanceDisputed"] = True
        save()
        with self.assertRaises(ValueError):
            tools["completion"](state, root)
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        self.assertNotEqual(subprocess.run(verdict, capture_output=True).returncode, 0)
        receipt.update(acceptanceDisputed=False, causes=[dict(id="RC-001",description="Неполная проверка")])
        save()
        with self.assertRaisesRegex(ValueError, "полное ретро"):
            tools["completion"](state, root)
        receipt["mode"] = "full"
        report.write_text(f"Редакция: {revision}\n" + "".join("## " + title + "\nscope RC-001\n"
                          for title in tools["RETRO_HEADINGS"]), encoding="utf8")
        save()
        declared = receipt["causes"]
        receipt["causes"] = []
        save()
        with self.assertRaisesRegex(ValueError, "Ссылки RC"):
            tools["completion"](state, root)
        with self.assertRaisesRegex(ValueError, "Ссылки RC"):
            tools["completion"](state, root, historical=True)
        receipt["causes"] = declared
        save()
        registry = root.parent / "root-causes.json"
        registry.write_text(json.dumps({"RC-001":dict(description="Неполная проверка",
            runs={"former":"2025-01-01"}, status="transferred",transferRun="former",transfer={"id":"old"})}))
        subprocess.run(cmd,check=True)
        subprocess.run(cmd,check=True)
        record = tools["load"](registry)["RC-001"]
        self.assertEqual((record["count"],record["status"]),(2,"open"))
        self.assertEqual(record["pastTransfers"][0]["run"], "former")
        product = project / "guide.md"
        saved = product.read_bytes()
        product.write_text("Подмена", encoding="utf8")
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        subprocess.run(cmd[:-1] + ["--check-recorded"], check=True)
        self.assertTrue(record["recurring"])
        product.write_bytes(saved)
        meta.unlink()
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        save()
        report.write_text("Изменение",encoding="utf8")
        with self.assertRaises(ValueError):
            tools["completion"](state, root)

    def test_authorization_source_points_to_separate_owner_instruction(self):
        instruction = self.root / "owner-instruction.json"
        instruction.write_bytes(tools["encoded"](dict(candidateHash=self.state["candidate"]["revision"],
                                                     origin="owner-request")))
        decision = self.state["decision"]
        saved = decision.get("authorization")
        self.addCleanup(lambda: decision.__setitem__("authorization", saved) if saved is not None else decision.pop("authorization", None))
        decision["authorization"] = dict(source=dict(decision, path=instruction.name, sha256=tools["digest"](instruction)))
        tools["validate"](self.state, self.root)
        self.assertNotEqual(Path(decision["authorization"]["source"]["path"]).name, Path(decision["path"]).name)
        decision["authorization"] = dict(source=dict(path=decision["path"], sha256=decision["sha256"],
                                                     revision=decision["revision"]))
        with self.assertRaisesRegex(ValueError, "сам файл решения"):
            tools["validate"](self.state, self.root)

    def test_attempt_uniqueness_includes_candidate_revision(self):
        current = dict(self.state["attempts"][0])
        first = dict(inputs="base+" + "rev-a", hypothesis=current["hypothesis"], revision="rev-a")
        second = dict(current, inputs="base+" + current["revision"])
        self.state["budget"]["limit"] = max(self.state["budget"]["limit"], 3)
        self.state["attempts"] = [first, second]
        tools["validate"](self.state, self.root)
        self.state["attempts"] = [dict(second), dict(second, hypothesis="Другая формулировка")]
        with self.assertRaisesRegex(ValueError, "Повтор"):
            tools["validate"](self.state, self.root)

    def test_completed_artifacts_are_lf_and_match_canonical_json_bytes(self):
        project = self.root / "portable-product"
        project.mkdir()
        (project / "guide.md").write_text("Описание", encoding="utf8")
        (project / "rules.md").write_text("Правила", encoding="utf8")
        revision = tools["revision_of"](tools["snapshot_files"](project))
        self.state = json.loads(json.dumps(self.state).replace('"new"', '"' + revision + '"'))
        refs = []
        tools["collect_refs"](self.state, refs)
        for ref in refs:
            path = self.root / ref["path"]
            path.write_text(path.read_text(encoding="utf-8").replace('"new"', '"' + revision + '"'), encoding="utf-8")
            ref["sha256"] = tools["digest"](path)
        self.bind_decision()
        instruction = self.root / "owner-instruction.json"
        instruction.write_bytes(tools["encoded"](dict(candidateHash=revision, origin="owner-request")))
        self.state["decision"]["authorization"] = dict(source=dict(
            path=instruction.name, sha256=tools["digest"](instruction), revision=revision, passed=True))
        root = project / ".sdlc" / "portable"
        root.mkdir(parents=True)
        for file in self.root.iterdir():
            if file.is_file():
                (root / file.name).write_bytes(file.read_bytes())
        entry, current = root / "next.json", root / "state.json"
        state = tools["load"](TEMPLATE)
        state["contract"]["independence"]["externalValidation"] = "local-analog"
        stages = ((), ("evidencePlan",), ("controls",), ("baseline",),
                  ("candidate", "attempts", "exposureChecks"),
                  ("evidence", "gates"), ("review", "reviewCounts"), (), ("decision",), ("application",))
        for step, fields in zip(tools["STEPS"], stages, strict=True):
            state["step"] = step
            for key in fields:
                state[key] = self.state[key]
            if step == "controls":
                self.accept_plan(state, root)
            if step == "verified":
                state["contract"]["claims"][0]["status"] = "PROVEN"
            entry.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
            args = ["--previous", str(current)] if current.exists() else []
            subprocess.run([sys.executable, str(TOOL), str(entry), "--advance", *args], check=True)

        cause_id = "RC-002"
        report = root / "retro-a3.md"
        receipt = dict(revision=revision, stateSha256=tools["digest"](current), methodologist="reader",
                       contextId="fresh", mode="full", acceptanceDisputed=False,
                       series=tools["series_summary"](state, root), facts=[state["gates"]["scope"]],
                       causes=[dict(id=cause_id, description="Портативная запись состояния")])
        report.write_text(f"Редакция: {revision}\n" + "".join(
            "## " + title + f"\nСверено по {state['gates']['scope']['path']} ({cause_id})\n"
            for title in tools["RETRO_HEADINGS"]), encoding="utf8")
        receipt["reportSha256"] = tools["digest"](report)
        (root / "retro.json").write_bytes(tools["encoded"](receipt))
        subprocess.run([sys.executable, str(TOOL), str(current), "--check-completed"], check=True)

        def assert_canonical(path):
            raw = path.read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertEqual(tools["digest"](path),
                             hashlib.sha256(tools["encoded"](tools["load"](path))).hexdigest())
            return raw

        assert_canonical(current)
        for transition_path in (root / "history").glob("transition-*.json"):
            row = json.loads(assert_canonical(transition_path))
            key = transition_path.stem.removeprefix("transition-")
            snapshot = root / "history" / (key + ".json")
            assert_canonical(snapshot)
            self.assertTrue((key == row["from"] or snapshot.exists()))
        registry = root.parent / "root-causes.json"
        assert_canonical(registry)
        self.assertIn(cause_id, tools["load"](registry))
        self.assertTrue((root / "owner-instruction.json").is_file())
        self.assertEqual(tools["load"](current)["decision"]["authorization"]["source"]["path"],
                         "owner-instruction.json")

        broken = project / ".sdlc" / "broken-history"
        shutil.copytree(root, broken)
        shutil.rmtree(broken / "history")
        self.assertNotEqual(subprocess.run(
            [sys.executable, str(TOOL), str(broken / "state.json"), "--check-completed"],
            capture_output=True).returncode, 0)

        self_ref_dir = project / ".sdlc" / "self-ref"
        shutil.copytree(root, self_ref_dir)
        self_ref = tools["load"](self_ref_dir / "state.json")
        self_ref["decision"]["authorization"] = dict(source=dict(
            path=self_ref["decision"]["path"], sha256=self_ref["decision"]["sha256"],
            revision=revision, passed=True))
        (self_ref_dir / "state.json").write_bytes(tools["encoded"](self_ref))
        self.assertNotEqual(subprocess.run(
            [sys.executable, str(TOOL), str(self_ref_dir / "state.json"), "--check-completed"],
            capture_output=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
