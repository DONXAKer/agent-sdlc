"""Матрица результатов и ссылки SQL-плана на первичные источники."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = (Path(__file__).resolve().parents[1] /
        'implementations/claude-code/skills/sdlc-verify/tools/intent-sections.py')


class CoverageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.d = self.root/'.sdlc'/'sample'
        self.d.mkdir(parents=True)

    def verify(self, flag, expected):
        result = subprocess.run([sys.executable, str(TOOL), flag, str(self.root), 'sample'],
                                capture_output=True, encoding='utf-8')
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout)['errors']

    def test_unmapped_result_and_exclusion(self):
        intent = self.d/'intent.md'
        base = ('## Что делаем\n- Результат: отчёт\n- Веха: черновик\n'
                '## Приёмочный лист\n| claim-1 | Отчёт | Читать |\n'
                '## Источники и утверждение критериев\n- Покрытие: отчёт → claim-1\n')
        intent.write_text(base, encoding='utf-8')
        self.assertIn('черновик', self.verify('--check-coverage', 1)[0])
        for target, code in [('claim-2', 1), ('исключено', 1), ('исключено — принято автором в ответе 3', 0),
                             ('claim-1', 0)]:
            intent.write_text(base + '- Покрытие: черновик → ' + target, encoding='utf-8')
            self.verify('--check-coverage', code)

    def test_plan_requires_evidence_or_prior_creation(self):
        (self.root/'schema.sql').write_text('CREATE TABLE jobs (id INT);\n', encoding='utf-8')
        (self.root/'alter.sql').write_text('ALTER TABLE jobs ADD state TEXT;\n', encoding='utf-8')
        report = self.d/'exploration-report.md'
        report.write_text('- БД подтверждено: jobs.id ← schema.sql:1 → id INT\n'
                          '- БД подтверждено: jobs.state ← alter.sql:1 → state TEXT\n'
                          '- Открытый вопрос: jobs.parent_id\n', encoding='utf-8')
        plan = self.d/'plan.md'
        prefix = '## Шаги\n- БД использую: jobs.id\n- БД использую: jobs.state\n'
        create = '- БД создаю: jobs.parent_id\n'
        use = '- БД использую: jobs.parent_id\n'
        for part, code in [(use, 1), (use + create, 1), (create + use, 0),
                           ('- БД использую: jobs.state.UNKNOWN\n', 1),
                           ('- БД использую: jobs.fk_parent\n', 1)]:
            plan.write_text(prefix + part, encoding='utf-8')
            self.verify('--check-db-contracts', code)
        plan.write_text(prefix, encoding='utf-8')
        (self.root/'alter.sql').write_text('ALTER TABLE jobs ADD title TEXT;\n', encoding='utf-8')
        self.assertIn('jobs.state', self.verify('--check-db-contracts', 1)[0])


if __name__ == '__main__':
    unittest.main()
