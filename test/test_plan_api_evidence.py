"""Сверка внешнего API плана с разрешённой версией зависимости (#328)."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test import test_context_evidence as fixtures
from sdlc_common import verify_plan_external_api

INDEX = {
    "storelib": {
        "version": "1.2.3",
        "types": {
            "demo.Store": {
                "constructors": ["()"],
                "methods": ["open()"],
            }
        },
    }
}


class PlanApiEvidenceTests(fixtures.ContextEvidenceTests):
    def setUp(self):
        super().setUp()
        project = self.root / '.sdlc' / 'project'
        project.mkdir(parents=True)
        (project / 'api-index.json').write_text(json.dumps(INDEX), encoding='utf-8')
        (self.root / 'requirements.txt').write_text('storelib==1.2.3\n', encoding='utf-8')

    def plan_with(self, call, evidence=True):
        table = ''
        if evidence:
            table = (
                '\n## Внешний API\n\n'
                '| Версия | FQN | Сигнатура | Источник |\n'
                '|---|---|---|---|\n'
                '| 1.2.3 | demo.Store | open() | api-index.json |\n'
            )
        return self.plan.read_text(encoding='utf-8') + f'\nВызов: {call}\n' + table

    def test_confirmed_api_passes(self):
        ok, evidence = verify_plan_external_api(self.root, self.plan_with('demo.Store.open()'))
        self.assertTrue(ok, evidence)

    def test_table_only_is_checked(self):
        plan = self.plan_with('см. таблицу')
        self.assertTrue(verify_plan_external_api(self.root, plan)[0])
        self.assertFalse(verify_plan_external_api(self.root, plan.replace('open()', 'missing()'))[0])

    def test_version_of_another_dependency_does_not_confirm_api(self):
        (self.root / 'requirements.txt').write_text('storelib==9.0.0\nother==1.2.3\n', encoding='utf-8')
        ok, evidence = verify_plan_external_api(self.root, self.plan_with('demo.Store.open()'))
        self.assertFalse(ok)
        self.assertIn('не разрешена проектом', evidence)

    def test_maven_dependency_does_not_inherit_the_next_artifacts_version(self):
        (self.root / 'requirements.txt').unlink()
        (self.root / 'pom.xml').write_text(
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><dependencies>'
            '<dependency><artifactId>storelib</artifactId></dependency>'
            '<dependency><artifactId>other</artifactId><version>1.2.3</version></dependency>'
            '</dependencies></project>', encoding='utf-8')
        self.assertFalse(verify_plan_external_api(self.root, self.plan_with('demo.Store.open()'))[0])

    def test_maven_default_profile_only(self):
        (self.root / 'requirements.txt').unlink()
        for active, expected in (('true', True), ('false', False)):
            with self.subTest(active=active):
                (self.root / 'pom.xml').write_text(
                    '<project xmlns="http://maven.apache.org/POM/4.0.0"><profiles><profile>'
                    f'<id>sample</id><activation><activeByDefault>{active}</activeByDefault></activation>'
                    '<dependencies><dependency><artifactId>storelib</artifactId><version>1.2.3</version>'
                    '</dependency></dependencies></profile></profiles></project>', encoding='utf-8')
                ok, evidence = verify_plan_external_api(self.root, self.plan_with('demo.Store.open()'))
                self.assertEqual(ok, expected, evidence)

    def test_missing_method_is_unverified(self):
        plan = self.plan_with('demo.Store.missing()').replace('open()', 'missing()')
        ok, evidence = verify_plan_external_api(self.root, plan)
        self.assertFalse(ok)
        self.assertIn('не проверен', evidence)

    def test_missing_evidence_blocks_prepare(self):
        self.plan.write_text(self.plan_with('demo.Store.open()', evidence=False), encoding='utf-8')
        self.snapshot()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('не проверен', result.stdout + result.stderr)

    def test_confirmed_constructor_passes(self):
        plan = (
            self.plan.read_text(encoding='utf-8')
            + '\nВызов: new demo.Store()\n'
            + '\n## Внешний API\n\n'
            + '| Версия | FQN | Сигнатура | Источник |\n|---|---|---|---|\n'
            + '| 1.2.3 | demo.Store | () | api-index.json |\n'
        )
        ok, evidence = verify_plan_external_api(self.root, plan)
        self.assertTrue(ok, evidence)


if __name__ == '__main__':
    unittest.main()
