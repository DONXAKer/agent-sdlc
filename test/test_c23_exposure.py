"""Проверки контракта C 2.3: exposure, схема формы интерфейса, квитанции и миграции."""
import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
SCHEMA = ROOT / "implementations/runner-contract/schemas/agent-sdlc-state-v2.schema.json"
TOOLS = __import__("runpy").run_path(str(VALIDATOR))
STATE_SPEC = importlib.util.spec_from_file_location(
    "state_contract", ROOT / "implementations/runner-contract/tools/state_contract.py")
STATE_MODULE = importlib.util.module_from_spec(STATE_SPEC)
STATE_SPEC.loader.exec_module(STATE_MODULE)


class C23ExposureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.slug = Path(self.tmp.name) / ".sdlc" / "c23-run"
        self.slug.mkdir(parents=True)
        self.revision = "a" * 40

    def store(self, name, value):
        path = self.slug / name
        path.write_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        return {"path": name, "sha256": TOOLS["digest"](path), "revision": self.revision, "passed": True}

    def schema(self):
        return {
            "type": "object",
            "required": ["reportDay", "limit"],
            "properties": {
                "reportDay": {"type": "integer", "minimum": 1, "maximum": 7},
                "limit": {"type": "number"},
            },
            "additionalProperties": False,
        }

    def build(self):
        task = "Показать дневной лимит"
        schema = self.schema()
        claim = {
            "id": "limit",
            "observationInterface": "quota-json",
            "action": "Запросить дневной лимит",
            "expected": "Возвращены reportDay от 1 до 7 и limit",
            "status": "PROVEN",
            "postcondition": {"id": "limit"},
        }
        observation = dict(
            interface=claim["observationInterface"], action=claim["action"], expected=claim["expected"],
            actual={"reportDay": 2, "limit": 100}, passed=True, executedChecks=2,
            testsExpected=1, testsFound=1, testsStarted=1, testsCompleted=1, testsSkipped=0,
            testsFailed=0, unexpectedFailures=0, outcome="PASSED", failureKind="criterion",
        )
        bad = dict(observation, actual={"reportDay": 99, "limit": 0}, passed=False, testsFailed=1, outcome="REFUTED",
                   failedCriterion="limit", failedPhase="postcondition", failedCheck="limit",
                   failures=[dict(failedCriterion="limit", failedPhase="postcondition",
                                  failedCheck="limit", trace=[{"id": "limit"}])])
        controls = {}
        for kind, good in (("good", True), ("bad", False)):
            pair = {}
            for channel in ("open", "hidden"):
                pair[channel] = dict(observation if good else bad, scenario=channel,
                                     revision="image/" + kind, inputs={"day": 1 if channel == "open" else 3})
            controls[kind] = self.store(kind + ".json", pair)
            controls[kind]["passed"] = good
            controls[kind]["revision"] = "image/" + kind
        baseline = self.store("base.json", {
            "open": False, "hidden": False,
            "openObservation": dict(bad, scenario="open", revision="old", inputs={"day": 1}),
            "hiddenObservation": dict(bad, scenario="hidden", revision="old", inputs={"day": 3}),
        })
        baseline["passed"] = False
        baseline["revision"] = "old"
        evidence = {}
        review_claims = {}
        for channel in ("open", "hidden"):
            value = dict(observation, scenario=channel, revision=self.revision,
                         inputs={"day": 1 if channel == "open" else 3})
            evidence[channel] = self.store(channel + ".json", value)
            review_claims[channel + "Evidence"] = json.dumps({"inputs": value["inputs"], "actual": value["actual"]})
        gates = {}
        for name in ("scope", "secrets", "antiBypass", "project"):
            gates[name] = self.store(name + ".json", {"exitCode": 0, "status": "pass", "passed": True, "output": "OK"})
        for name, command in (("regression", "python -m unittest"), ("compatibility", "python -m unittest discover")):
            gates[name] = self.store(name + ".json", [dict(kind=name, command=command, passed=True,
                                                          exitCode=0, status="pass", output="OK")])
        receipt_file = self.store("exposure-receipt.json", {
            "revision": self.revision,
            "results": [
                {"id": "exp-get", "channel": "open", "passed": True, "schemaValid": True, "exitCode": 0},
                {"id": "exp-get", "channel": "hidden", "passed": True, "schemaValid": True, "exitCode": 0},
            ],
            "badControl": [{"id": "exp-get", "sensitive": True,
                            "resultObserved": True, "passedOnBad": False}],
        })
        return {
            "schema_version": "agent-sdlc/state/v2",
            "step": "verified",
            "contract": {
                "contractVersion": "2.3",
                "task": task,
                "allowed": ["guide.md"],
                "protected": ["rules.md"],
                "author": "writer",
                "reviewer": "reader",
                "verificationProfile": "independent-v1",
                "coverage": {"limit": [task]},
                "uncovered": [],
                "protectedChecks": ["rules.md"],
                "regression": [{"name": "регрессия", "command": "python -m unittest"}],
                "compatibility": [{"name": "совместимость", "command": "python -m unittest discover"}],
                "claims": [claim],
                "sourceTextRef": {
                    "text": task,
                    "sha256": hashlib.sha256(task.encode("utf-8")).hexdigest(),
                    "lines": {"1": {"kind": "requirement", "claims": ["limit"]}},
                },
                "seriesId": "series-c23",
                "projectGates": {},
                "observationInterfaces": {
                    "quota-json": {
                        "description": "Сериализованный JSON ответа дневного лимита с целым днем от 1 до 7 и суммой",
                        "jsonSchema": schema,
                        "environment": ["JdbcTemplate", "Clock"],
                    }
                },
                "exposure": [{
                    "id": "exp-get",
                    "kind": "http-endpoint",
                    "locator": "GET /api/quota",
                    "command": "python probe.py --state {state}",
                    "responseSchema": schema,
                    "claims": ["limit"],
                    "inspect": {
                        "summary": "JSON дневного лимита",
                        "steps": ["Открыть URL", "Проверить reportDay"],
                        "url": "http://127.0.0.1:8080/api/quota",
                        "replayCommand": "curl -s http://127.0.0.1:8080/api/quota",
                    },
                }],
                "authorCallLimit": 15,
                "independence": {
                    "profile": "isolated",
                    "externalValidation": "local-analog",
                    "externalStand": False,
                    "levels": {
                        "open": {"context": "author", "model": "author", "isolation": "shared",
                                 "inputAccess": "author", "oracleIndependent": False, "hostCheck": "none"},
                        "additional": {"context": "reviewer", "model": "reviewer", "isolation": "separate",
                                       "inputAccess": "reviewer", "oracleIndependent": True, "hostCheck": "none"},
                        "hidden": {"classification": "additional", "context": "host", "model": "host",
                                   "isolation": "host", "inputAccess": "host", "oracleIndependent": True,
                                   "hostCheck": "local-analog"},
                    },
                },
            },
            "budget": {"limit": 3, "used": 1},
            "evidencePlan": {"limit": {"procedure": "open|hidden", "expected": claim["expected"],
                                       "postcondition": {"id": "limit"}}},
            "usage": None,
            "previousRuns": [],
            "attempts": [{"inputs": self.revision, "hypothesis": "Показать лимит", "revision": self.revision}],
            "controls": {"limit": controls},
            "baseline": {"revision": "old", "results": {"limit": baseline}},
            "candidate": {"revision": self.revision, "paths": ["guide.md"]},
            "evidence": {"limit": evidence},
            "gates": gates,
            "exposureChecks": receipt_file,
            "review": {"reviewer": "reader", "revision": self.revision,
                       "claims": {"limit": dict(approved=True, reason="Сверено через quota-json", **review_claims)}},
        }

    def assertInvalid(self, state, fragment):
        with self.assertRaisesRegex(ValueError, fragment):
            TOOLS["validate"](state, self.slug)

    def test_valid_23_passes_validate_and_json_schema(self):
        state = self.build()
        TOOLS["validate"](state, self.slug)
        schema_doc = json.loads(SCHEMA.read_text(encoding="utf-8"))
        self.assertEqual([], STATE_MODULE.schema_errors(state, schema_doc, schema_doc, "$"))
        broken = copy.deepcopy(state)
        broken["contract"]["exposure"][0].pop("kind")
        self.assertTrue(STATE_MODULE.schema_errors(broken, schema_doc, schema_doc, "$"))

    def test_claim_without_exposure_rejected(self):
        state = self.build()
        state["contract"]["exposure"] = []
        self.assertInvalid(state, "exposure")
        state = self.build()
        state["contract"]["exposure"][0]["claims"] = ["unknown"]
        self.assertInvalid(state, "exposure.claims")

    def test_exposure_command_cannot_call_procedure(self):
        state = self.build()
        state["contract"]["exposure"][0]["command"] = "/opt/proof/check open current"
        self.assertInvalid(state, "процедуру проверки")

    def test_bad_response_schema_keyword_rejected(self):
        state = self.build()
        state["contract"]["exposure"][0]["responseSchema"] = {"type": "object", "minimumProperties": 1}
        self.assertInvalid(state, "Неподдерживаемое ключевое слово")

    def test_missing_environment_rejected(self):
        state = self.build()
        del state["contract"]["observationInterfaces"]["quota-json"]["environment"]
        self.assertInvalid(state, "environment")

    def test_library_api_requires_justification(self):
        state = self.build()
        exp = state["contract"]["exposure"][0]
        exp["kind"] = "library-api"
        exp.pop("responseSchema")
        self.assertInvalid(state, "libraryScopeJustification")

    def test_http_start_command_requires_ready_command(self):
        state = self.build()
        state["contract"]["exposure"][0]["startCommand"] = "python3 -m http.server 8080"
        self.assertInvalid(state, "readyCommand")

    def test_secret_in_inspect_rejected(self):
        state = self.build()
        state["contract"]["exposure"][0]["inspect"]["replayCommand"] = "curl 'http://x/?token=abc123'"
        self.assertInvalid(state, "секреты")

    def test_schema_value_rules_and_pointer_payload(self):
        schema = self.schema()
        self.assertTrue(TOOLS["check_schema_value"](schema, {"reportDay": 9, "limit": 10}))
        self.assertTrue(any("лишнее поле" in e for e in
                            TOOLS["check_schema_value"](schema, {"reportDay": 1, "limit": 10, "extra": 1})))
        self.assertEqual([], TOOLS["check_schema_value"](schema, {"reportDay": 7, "limit": 0}))
        entry = {"payloadPath": "/response"}
        obs = {"actual": {"response": {"reportDay": 3, "limit": 5}}}
        self.assertEqual([], TOOLS["check_schema_value"](schema, TOOLS["observation_payload"](entry, obs)))

    def test_receipt_flag_or_payload_tampering_rejected(self):
        state = self.build()
        state["exposureChecks"]["passed"] = False
        self.assertInvalid(state, "exposureChecks")

        state = self.build()
        payload = json.loads((self.slug / state["exposureChecks"]["path"]).read_text(encoding="utf-8"))
        payload["results"][0]["passed"] = False
        state["exposureChecks"] = self.store("tampered-exposure.json", payload)
        self.assertInvalid(state, "exposure не подтверждён")

    def test_insensitive_bad_control_rejected(self):
        state = self.build()
        payload = json.loads((self.slug / state["exposureChecks"]["path"]).read_text(encoding="utf-8"))
        payload["badControl"][0]["sensitive"] = False
        state["exposureChecks"] = self.store("tampered-bad.json", payload)
        self.assertInvalid(state, "отрицательного контроля")

    def test_legacy_receipt_only_supports_historical_reading(self):
        state = self.build()
        payload = json.loads((self.slug / state["exposureChecks"]["path"]).read_text(encoding="utf-8"))
        bad = payload["badControl"][0]
        del bad["resultObserved"], bad["passedOnBad"]
        state["exposureChecks"] = self.store("historical.json", payload)
        TOOLS["validate"](state, self.slug, historical=True)
        self.assertInvalid(state, "отрицательного контроля")
        state_file = self.slug / "state.json"
        state_file.write_text(json.dumps(state), encoding="utf-8")
        history = self.slug / "history"
        history.mkdir(exist_ok=True)
        (history / (TOOLS["digest"](state_file) + ".json")).write_bytes(state_file.read_bytes())

        def cli(*args):
            return subprocess.run([sys.executable, "-X", "utf8", str(VALIDATOR), str(state_file), *args],
                                  capture_output=True, encoding="utf-8")

        for mode in ("--report", "--check-history"):
            result = cli(mode)
            self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Ретро проверяется после applied", cli("--check-retro").stderr)
        self.assertIn("отрицательного контроля", cli("--report", "--check-completed").stderr)
        bad["passedOnBad"] = True
        state["exposureChecks"] = self.store("contradiction.json", payload)
        with self.assertRaisesRegex(ValueError, "отрицательного контроля"):
            TOOLS["validate"](state, self.slug, historical=True)

    def test_operator_diagnostic_cannot_replace_observed_failure(self):
        for key, invalid in (("resultObserved", False), ("passedOnBad", True), ("sensitive", False)):
            for value in (None, invalid, int(not invalid), "false"):
                with self.subTest(key=key, value=value):
                    state = self.build()
                    path = self.slug / state["exposureChecks"]["path"]
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    bad = payload["badControl"][0]
                    bad.update(diagnosticSource="operator", diagnosticAvailable=True,
                               operatorDiagnostic={"probeId": "exp-get", "message": "Нет ответа"})
                    if value is None:
                        del bad[key]
                    else:
                        bad[key] = value
                    state["exposureChecks"] = self.store("operator-only.json", payload)
                    self.assertInvalid(state, "отрицательного контроля")

    def test_interface_json_schema_enforced_on_passed_evidence(self):
        state = self.build()
        ref = state["evidence"]["limit"]["open"]
        value = json.loads((self.slug / ref["path"]).read_text(encoding="utf-8"))
        value["actual"] = {"reportDay": 42, "limit": 5}
        path = self.slug / "bad-shape.json"
        path.write_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        ref["path"] = "bad-shape.json"
        ref["sha256"] = TOOLS["digest"](path)
        self.assertInvalid(state, "Форма ответа интерфейса")

    def test_migration_checks_required_for_sql_create(self):
        state = self.build()
        state["contract"]["create"] = ["migrations/V2__quota.sql"]
        state["contract"]["allowed"].append("migrations/V2__quota.sql")
        self.assertInvalid(state, "migrationChecks")

    def test_migration_checks_receipt_positive_and_negative_on_verified(self):
        state = self.build()
        state["contract"]["migrationChecks"] = {
            "clean": {"name": "clean", "command": "sh migrate-clean.sh"},
            "upgrade": {"name": "upg", "command": "sh migrate-upgrade.sh"},
        }
        rows = [
            {"kind": "migration", "phase": "clean", "command": "sh migrate-clean.sh", "passed": True, "exitCode": 0},
            {"kind": "migration", "phase": "upgrade", "command": "sh migrate-upgrade.sh", "passed": True, "exitCode": 0},
        ]
        state["migrationChecks"] = self.store("mig-ok.json", rows)
        TOOLS["validate"](state, self.slug)
        rows[1]["passed"] = False
        rows[1]["exitCode"] = 1
        state["migrationChecks"] = self.store("mig-bad.json", rows)
        state["migrationChecks"]["passed"] = False
        self.assertInvalid(state, "migrationChecks")

    def test_migration_registry_requires_writable_and_required_writable(self):
        state = self.build()
        state["contract"]["migrationRegistry"] = {"registry": "changelog.xml"}
        self.assertInvalid(state, "migrationRegistry")

    def test_author_limits_range_enforced(self):
        for bad in (0, 201, True):
            state = self.build()
            state["contract"]["authorCallLimit"] = bad
            self.assertInvalid(state, "authorCallLimit")
        state = self.build()
        state["contract"]["authorReadLimits"] = {"maxTurns": 100, "maxToolCalls": 10}
        self.assertInvalid(state, "authorReadLimits")

    def test_series_summary_runner_build_mixing(self):
        state = self.build()
        sdlc_root = self.slug.parent
        prev_dir = sdlc_root / "run-prev"
        prev_dir.mkdir()
        prev = {
            "contract": {"seriesId": "series-c23",
                         "sourceTextRef": state["contract"]["sourceTextRef"]},
            "previousRuns": [],
            "budget": {"limit": 3},
            "attempts": [{"inputs": "i1", "hypothesis": "h1", "revision": "r1"}],
            "runnerBuild": {"sha": "build-A", "jarSha256": "aa"},
        }
        prev_path = prev_dir / "state.json"
        prev_path.write_bytes(TOOLS["encoded"](prev))
        state["previousRuns"] = [{"slug": "run-prev", "sha256": TOOLS["digest"](prev_path)}]
        state["runnerBuild"] = {"sha": "build-B", "jarSha256": "bb"}
        with self.assertRaisesRegex(ValueError, "сборках Runner"):
            TOOLS["series_summary"](state, self.slug)
        state["contract"]["contractVersion"] = "2.4"
        with self.assertRaisesRegex(ValueError, "сборках Runner"):
            TOOLS["series_summary"](state, self.slug)
        state["contract"]["contractVersion"] = "2.2"
        summary = TOOLS["series_summary"](state, self.slug)
        self.assertTrue(summary["mixedRunnerBuild"])
        state["runnerBuild"] = {"sha": "build-A", "jarSha256": "aa"}
        summary = TOOLS["series_summary"](state, self.slug)
        self.assertNotIn("mixedRunnerBuild", summary)

    def test_v22_contract_does_not_require_exposure(self):
        state = self.build()
        state["contract"]["contractVersion"] = "2.2"
        del state["contract"]["exposure"]
        del state["contract"]["observationInterfaces"]
        del state["exposureChecks"]
        TOOLS["validate"](state, self.slug)


if __name__ == "__main__":
    unittest.main()
