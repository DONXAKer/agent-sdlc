"""Проверки инструкций Ask, Explore и журнала chunk."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test import test_snapshot_base as fixtures


class SkillInstructionsTests(unittest.TestCase):
    def test_codex_and_qwen_publish_the_same_rules(self):
        cases = {
            'ask': ('только открытые развилки', 'лимит ответа активного профиля',
                    'предварительная проверка контекста не выполнена',
                    'запись неуспешного запуска в архиве', 'Сохрани профиль и параметры модели',
                    'динамическую JSON Schema', 'прекрати сокращения и повторы',
                    'Передай владельцу Runner расхождение', 'Оставь Ask незавершённым'),
            'explore': ('Запрещено менять их для прохождения оценки',
                        '5 000 слов', 'останови переход', 'contextWindow - max_tokens',
                        'Запрещено добавлять кандидатов самостоятельно'),
            'verify': ('останови этап с `blocked_env`', 'Не выставляй `⚠` из-за переполнения',
                       'после успеха всех применимых автогейтов, предшествующих ревью',
                       'повторно сверь хэши кода, плана',
                       'отбрось результат просмотра', 'Сам просмотр не закрывает гейт ревью'),
            'chunk': ('.sdlc/<slug>/chunk-N-journal.md',
                      'scaffold.py <корень> chunk-journal <slug> --chunk N',
                      'продолжай хранить `chunk-1-journal.md`',
                      '`chunk-N.md` не подходит'),
        }
        for variant in ('codex', 'qwen-code'):
            for stage, rules in cases.items():
                with self.subTest(variant=variant, stage=stage):
                    path = ROOT / 'implementations' / variant / f'skills/sdlc-{stage}/SKILL.md'
                    text = path.read_text(encoding='utf-8')
                    for rule in rules:
                        self.assertIn(rule, text)


    def test_codex_and_qwen_chunk_rules_match(self):
        codex = (ROOT / 'implementations/codex/skills/sdlc-chunk/SKILL.md').read_text(encoding='utf-8')
        qwen = (ROOT / 'implementations/qwen-code/skills/sdlc-chunk/SKILL.md').read_text(encoding='utf-8')
        for text in (codex, qwen):
            self.assertIn('Для каждого следующего chunk создай отдельный журнал.', text)
            self.assertIn('Имя `chunk-N.md` не подходит.', text)


class ChunkJournalInstructionsTests(unittest.TestCase):
    setUp = fixtures.SnapshotTests.setUp
    git = fixtures.SnapshotTests.git
    tool = fixtures.SnapshotTests.tool
    snapshot = fixtures.SnapshotTests.snapshot

    def test_prepare_requires_the_journal_name_and_scaffold_keeps_previous_journal(self):
        self.snapshot()
        (self.d / 'locator.md').write_text('Точка правки: app.py.\n', encoding='utf-8')
        (self.d / 'chunk-1.md').write_text('## Попытки\n', encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1,
                           '--locator', 'locator.md')
        self.assertEqual(result.returncode, 1)
        self.assertIn('chunk-1-journal.md', result.stdout + result.stderr)
        first = self.d / 'chunk-1-journal.md'
        for number in (1, 2):
            result = self.tool('scaffold.py', self.root, 'chunk-journal', 'T-1', '--chunk', number)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if number == 1:
                saved = first.read_bytes()
        self.assertEqual(first.read_bytes(), saved)
        self.assertTrue((self.d / 'chunk-2-journal.md').is_file())


    def test_reviewers_require_resolved_dependency_api_evidence(self):
        rule = 'разрешённой проектом'
        sources = [
            ROOT / 'archive/v1/SDLC.md',
            ROOT / 'review-workflow.md',
            ROOT / 'implementations/claude-code/skills/sdlc-plan/SKILL.md',
            ROOT / 'implementations/codex/skills/sdlc-plan/SKILL.md',
            ROOT / 'implementations/claude-code/agents/sdlc-reviewer.md',
            ROOT / 'implementations/codex/agents/sdlc-reviewer.toml',
            ROOT / 'implementations/cursor/agents/sdlc-reviewer.md',
            ROOT / 'implementations/kimi-code/agents/sdlc-reviewer.md',
            ROOT / 'implementations/opencode/agents/sdlc-reviewer.md',
            ROOT / 'implementations/qwen-code/agents/sdlc-reviewer.md',
        ]
        for path in sources:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertIn(rule, path.read_text(encoding='utf-8'))
                self.assertIn('первичн', path.read_text(encoding='utf-8'))

    def test_chunk_review_defers_runtime_criteria_to_verify(self):
        sources = [
            ROOT / 'archive/v1/SDLC.md',
            ROOT / 'review-workflow.md',
            ROOT / 'implementations/claude-code/skills/sdlc-chunk/SKILL.md',
            ROOT / 'implementations/codex/skills/sdlc-chunk/SKILL.md',
            ROOT / 'implementations/claude-code/skills/sdlc-verify/SKILL.md',
            ROOT / 'implementations/codex/skills/sdlc-verify/SKILL.md',
        ]
        for path in sources:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding='utf-8')
                self.assertRegex(text, r'(?i)runtime-критер')
                self.assertIn('Verify', text)

    def test_plan_can_allow_existing_test_infrastructure_changes(self):
        sources = [
            ROOT / 'archive/v1/SDLC.md',
            ROOT / 'templates/plan.template.md',
            ROOT / 'implementations/claude-code/skills/sdlc-plan/SKILL.md',
            ROOT / 'implementations/codex/skills/sdlc-plan/SKILL.md',
        ]
        for path in sources:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding='utf-8')
                self.assertIn('src/test/java', text)
                self.assertIn('src/test/kotlin', text)

    def test_environment_failure_does_not_consume_implementation_attempt(self):
        sources = [
            ROOT / 'archive/v1/SDLC.md',
            ROOT / 'implementations/claude-code/skills/sdlc-chunk/SKILL.md',
            ROOT / 'implementations/codex/skills/sdlc-chunk/SKILL.md',
            ROOT / 'implementations/claude-code/skills/sdlc-verify/SKILL.md',
            ROOT / 'implementations/codex/skills/sdlc-verify/SKILL.md',
        ]
        for path in sources:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding='utf-8')
                self.assertIn('blocked_env', text)
                self.assertIn('новых входов', text)

    def test_handoff_and_metrics_share_result_parsing(self):
        sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.assertIn('принял имя · дата', sdlc)
        self.assertIn('имя принял · дата', sdlc)
        self.assertIn('true / false', sdlc)
        self.assertIn('ожидание решения', sdlc)

    def test_operation_matrix_assigns_executor_for_seven_stages(self):
        sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        for fragment in ('Intent, Explore, Ask, Plan, Chunk, Verify и Handoff',
                         'Вычислимый результат', 'Смысловая оценка', 'Решение владельца',
                         'Модель не заменяет результат теста своим вердиктом'):
            self.assertIn(fragment, sdlc)

    def test_single_decision_protocol_distinguishes_unknown_and_format_error(self):
        sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        for fragment in ('Один вопрос модели задаёт одно проверяемое решение',
                         'запрос дополнительного источника', '`UNKNOWN`',
                         'ошибка формата',
                         'Недоступный источник, противоречие источников и исчерпание повторов не дают положительного решения',
                         'Контракт протокола версионируется'):
            self.assertIn(fragment, sdlc)

    def test_functional_roles_keep_separate_contexts(self):
        sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        for fragment in ('Аналитик', 'Исследователь', 'Читатель кода', 'Проектировщик',
                         'Программист', 'Тестировщик', 'Рецензент', 'Верификатор',
                         'Смена роли не создаёт независимое ревью',
                         'Запрещённая запись'):
            self.assertIn(fragment, sdlc)

    def test_state_projection_keeps_traceable_identifiers(self):
        sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        for fragment in ('типизированные факты', 'Сокращение не меняет смысл требования',
                         'Устаревший источник и неизвестный идентификатор отклоняются',
                         'Модель не обязана воспроизводить служебные поля'):
            self.assertIn(fragment, sdlc)

    def test_operation_qualification_defines_denominators_and_admission(self):
        quality = (ROOT / 'process-quality.md').read_text(encoding='utf-8')
        for fragment in ('Квалификация по операциям и устойчивости решений',
                         'Точность', 'Ложный допуск', '`UNKNOWN`', 'Ошибка формы',
                         'перестановкой вариантов', 'перефразированием',
                         'случаями без ответа', 'независимый разметчик',
                         'Нулевая приёмка', 'Недостаток наблюдений',
                         'Непроверенный профиль не получает допуск',
                         'токены и время на правильное решение'):
            self.assertIn(fragment, quality)


if __name__ == '__main__':
    unittest.main()
