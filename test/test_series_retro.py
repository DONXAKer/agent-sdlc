"""Проверки источника, процедуры и завершения C v2 на вымышленном проекте."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest

import test_proof_v2

ROOT = test_proof_v2.ROOT
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
TEMPLATE = ROOT / "templates/initial-v2.json"
tools = runpy.run_path(str(TOOL))


class SeriesTest(unittest.TestCase):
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
        tools["validate"](self.state, self.root)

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
            path.write_text(path.read_text().replace('"new"', '"' + revision + '"'))
            ref["sha256"] = tools["digest"](path)
        root = project / ".sdlc" / "demo"
        root.mkdir(parents=True)
        for file in self.root.iterdir():
            if file.is_file():
                (root / file.name).write_bytes(file.read_bytes())
        entry, current = root / "next.json", root / "state.json"
        state = tools["load"](TEMPLATE)
        state["contract"]["independence"]["externalValidation"] = "local-analog"
        stages = ((), ("evidencePlan",), ("controls",), ("baseline",), ("candidate", "attempts"),
                  ("evidence","gates"), ("review","reviewCounts"), (), ("decision",), ("application",))
        for step, fields in zip(tools["STEPS"], stages, strict=True):
            state["step"] = step
            for key in fields:
                state[key] = self.state[key]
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
        summary = subprocess.check_output([sys.executable,str(TOOL),str(current),"--series-summary"], text=True)
        self.assertEqual(receipt["series"],json.loads(summary))
        cmd = [sys.executable,str(TOOL),str(current),"--check-completed"]
        flow = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/flow-verdict.py"
        verdict = [sys.executable, str(flow), str(project), "demo"]
        subprocess.run(cmd, check=True)
        subprocess.run(verdict, check=True)
        metrics = subprocess.check_output([sys.executable,str(flow),"--metrics",str(project)],text=True)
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


if __name__ == "__main__":
    unittest.main()
