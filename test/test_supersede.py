"""#195: санкционированные пути замены квитанции chunk (prepare --amend) и пересмотра
ответа ревью (review-validate --supersede) без ручного трогания программных квитанций.

Положительные и отрицательные контроли: замена сохраняет прежнюю редакцию программой,
связывает новую через supersedes, машинный вердикт принимает цепочку и ловит её подмену;
без флага повторная запись с другими входами по-прежнему отклоняется.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test import test_snapshot_base as snapshot_fixtures
from test import test_review_path_and_secrets as review_fixtures

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))
import chunk_preconditions
import snapshot_base


class PrepareAmendTests(unittest.TestCase):
    setUp = snapshot_fixtures.SnapshotTests.setUp
    git = snapshot_fixtures.SnapshotTests.git
    tool = snapshot_fixtures.SnapshotTests.tool
    snapshot = snapshot_fixtures.SnapshotTests.snapshot
    write = snapshot_fixtures.SnapshotTests.write

    def prepare(self, n=1, extra=()):
        journal = self.d / f'chunk-{n}-journal.md'
        if not journal.exists():
            journal.write_text('**Подтвердил:** Оператор\n## Попытки\n', encoding='utf-8')
        locator = self.d / f'locator-{n}.md'
        locator.write_text('Точка правки: app.py, answer.\n', encoding='utf-8')
        return self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', n, '--locator', locator.name, *extra)

    def test_amend_reprepares_plan_mid_chunk_and_preserves_prior(self):
        """claim-1/claim-3: правка плана посреди chunk через --amend даёт новую валидную
        квитанцию, прежняя сохранена программой, цепочка supersedes проверяется вердиктом."""
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        receipt = chunk_preconditions.receipt_path(self.d, 1)
        prior_sha = snapshot_base.digest(receipt.read_bytes())

        # Код chunk уже написан; при реализации обнаружен новый путь files_to_touch.
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        (self.root / 'extra.py').write_text('helper = True\n', encoding='utf-8')

        # Обычный повтор prepare отклонён — квитанция существует (это и есть симптом #195).
        blocked = self.prepare()
        self.assertEqual(blocked.returncode, 1)
        self.assertIn('Квитанция уже существует', blocked.stdout + blocked.stderr)

        # Санкционированная правка плана: добавлен обнаруженный путь.
        self.plan.write_text(self.plan.read_text(encoding='utf-8') + '| extra.py | [new] создать |\n',
                             encoding='utf-8')

        # --amend без владельца/причины отклонён.
        no_owner = self.prepare(extra=('--amend',))
        self.assertEqual(no_owner.returncode, 1)
        self.assertIn('владельца', no_owner.stdout + no_owner.stderr)
        self.assertEqual(snapshot_base.digest(receipt.read_bytes()), prior_sha)  # живая квитанция цела

        result = self.prepare(extra=('--amend', '--owner', 'Оператор', '--reason', 'добавлен путь extra.py'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        # Новая квитанция валидна и несёт supersedes на прежнюю.
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        rec = json.loads(receipt.read_bytes())
        self.assertEqual(rec['supersedes']['sha256'], prior_sha)
        archived = chunk_preconditions.artifact(self.d, rec['supersedes']['path'])
        self.assertEqual(snapshot_base.digest(archived.read_bytes()), prior_sha)  # прежняя сохранена байт-в-байт

        # Журнал фиксирует владельца и причину — порядок доказан записью, не удалением.
        journal = (self.d / 'chunk-1-journal.md').read_text(encoding='utf-8')
        self.assertIn('Замена квитанции', journal)
        self.assertIn('добавлен путь extra.py', journal)

        # Попытка пишется и верифицируется на новой квитанции.
        self.write()
        verified = self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1)
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)

        # Подмена архива замещённой квитанции ломает цепочку; восстановление — снимает ошибку.
        before = archived.read_bytes()
        archived.write_bytes(before + b' ')
        self.assertTrue(chunk_preconditions.errors(self.root, self.d, 1))
        archived.write_bytes(before)
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])

    def test_amend_preserves_initial_tree_and_history(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        receipt = chunk_preconditions.receipt_path(self.d, 1)
        initial = snapshot_base.digest(receipt.read_bytes())
        amend = ('--amend', '--owner', 'Оператор', '--reason', 'уточнение')
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write(1)
        for k in (2, 3):
            result = self.prepare(extra=amend)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertEqual(json.loads(receipt.read_bytes())['initial_receipt_sha256'], initial)
            self.write(k)
            self.assertIn(b'answer = 2', (self.d / f'chunk-1-attempt-{k}-chunk.patch').read_bytes())
        files, hashes = chunk_preconditions.history_files(self.d, 1)
        self.assertEqual(len(hashes), 3)
        self.assertIn(initial, hashes)
        self.assertEqual(files['chunk-1-attempt-1-tests.txt'].parent, self.d)
        # Архивная раскладка старой поставки.
        archive = self.d / 'superseded' / ('chunk-1-' + initial)
        for path in self.d.glob('chunk-1-attempt-1-*'):
            path.rename(archive / path.name)
        files, _ = chunk_preconditions.history_files(self.d, 1)
        self.assertEqual(files['chunk-1-attempt-1-tests.txt'].parent, archive)
        for stage in ('verify', 'handoff'):
            result = self.tool('flow-verdict.py', self.root, 'T-1', '--at', stage)
            out = result.stdout + result.stderr
            self.assertNotIn('Traceback', out)
            self.assertNotIn('Квитанция изменена после записи evidence', out)
            self.assertIn('квитанция chunk-1-attempt-1-evidence.json сохранена до попытки', out)
        ev = files['chunk-1-attempt-1-evidence.json']
        data = json.loads(ev.read_bytes())
        data['preconditions']['receipt_sha256'] = '0' * 64
        ev.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            chunk_preconditions.history_files(self.d, 1)

    def test_amend_checks_tree_before_moving_live_receipt(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        receipt = chunk_preconditions.receipt_path(self.d, 1)
        before = receipt.read_bytes()
        (self.d / '.chunk-1-tree.json').write_bytes(b'{}')
        result = self.prepare(extra=('--amend', '--owner', 'Оператор', '--reason', 'уточнение'))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('сбросьте пути плана к HEAD', result.stdout + result.stderr)
        self.assertEqual(receipt.read_bytes(), before)

    def test_amend_requires_existing_receipt(self):
        """--amend без прежней квитанции — ошибка, а не обычная первая подготовка."""
        self.snapshot()
        result = self.prepare(extra=('--amend', '--owner', 'Оператор', '--reason', 'нет прежней'))
        self.assertEqual(result.returncode, 1)
        self.assertIn('Нечего заменять', result.stdout + result.stderr)
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())

    def test_prepare_rejects_placeholder_before_pinning_edition(self):
        """#201: незаполненный ‹…› в закрепляемом артефакте отклоняется fail-fast на prepare.

        Иначе плейсхолдер уходит в хэш-закреплённый архив и всплывает гейтом «нет ‹…›» лишь
        на handoff, когда ни архив (хэш), ни текущий intent (квитанция) уже не поправить."""
        self.snapshot()
        intent = self.d / 'intent.md'
        base = intent.read_text(encoding='utf-8')
        intent.write_text(base + '\n## Что придётся тронуть\n\n- ‹заполняется разведкой›\n', encoding='utf-8')
        blocked = self.prepare()
        self.assertEqual(blocked.returncode, 1)
        self.assertIn('intent.md: незаполненный плейсхолдер', blocked.stdout + blocked.stderr)
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())
        # ‹…› внутри бэктиков — упоминание символа формы, не дыра: prepare не ложно-срабатывает
        # (тот же детектор holes_in, что и гейт «нет ‹…›» этапа 6 — единый источник).
        intent.write_text(base + '\n## Что придётся тронуть\n\n- `‹символ›` — пример формы\n- app.py — правка\n',
                          encoding='utf-8')
        allowed = self.prepare()
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        # Восстановление доисторического витка, где ‹…› уже закреплён в архиве, идёт штатным
        # prepare --amend: он дозаполняет редакцию и уводит прежнюю в superseded/ (её гейт «нет
        # ‹…›» не сканирует). Механизм замены квитанции покрыт
        # test_amend_reprepares_plan_mid_chunk_and_preserves_prior.

    def test_prepare_accepts_generated_readiness_placeholder_mention(self):
        """#311: штатный readiness.md упоминает маркер формы в имени проверки и не блокирует prepare."""
        for mention in ('Плейсхолдеров ‹…› не осталось', 'Плейсхолдеров `‹…›` не осталось'):
            with self.subTest(mention=mention):
                self.setUp()
                self.snapshot()
                readiness = self.d / 'readiness.md'
                ready_base = readiness.read_text(encoding='utf-8')
                readiness.write_text(ready_base + f'\n| 7 | {mention} | ✅ | дыр нет |\n', encoding='utf-8')
                generated = self.prepare()
                self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        self.setUp()
        self.snapshot()
        readiness = self.d / 'readiness.md'
        readiness.write_text(readiness.read_text(encoding='utf-8') + '\n- **Вердикт прогона 2:** ‹…›\n',
                             encoding='utf-8')
        blocked_ready = self.prepare()
        self.assertEqual(blocked_ready.returncode, 1)
        self.assertIn('readiness.md: незаполненный плейсхолдер', blocked_ready.stdout + blocked_ready.stderr)
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())


class ReviewSupersedeTests(review_fixtures.ReviewPathTests):
    def revised_answer(self, newline='\n'):
        """Тот же вердикт (все claims passed), другая форма: добавлен маркер семантики
        инвариантов и remediation — байты меняются, вердикт нет."""
        from sdlc_common import diffstat
        paths = diffstat((self.d / 'chunk-1-attempt-1-diff.patch').read_text(encoding='utf-8'))['paths']
        evidence = [{'path': paths[0], 'anchor': '1'}, {'path': 'qa/primary.json', 'anchor': 'value'}]
        value = {'invariants_semantics': 'confirmed-only',
                 'claims': [{'id': f'claim-{n}', 'status': 'passed', 'evidence': evidence, 'remediation': ''}
                            for n in (1, 2, 3)],
                 'findings': [], 'scope': [], 'invariants': [], 'regressions': [], 'retry_instruction': ''}
        return ('Пересмотренная форма.\n```json\n' + json.dumps(value, ensure_ascii=False, indent=2)
                + '\n```\n').replace('\n', newline).encode('utf-8')

    def test_supersede_rebinds_review_and_keeps_raw_history(self):
        """claim-2: пересмотр формы ответа через --supersede заменяет привязку без ручного
        удаления; прежний ответ и квитанция сохранены; без флага — прежний отказ."""
        source = self.root / 'review.md'
        first = self.answer()
        source.write_bytes(first)
        self.assertEqual(self.validate(source).returncode, 0)
        prior_receipt = self.receipt.read_bytes()
        prior_sha = snapshot_base.digest(prior_receipt)
        prior_canonical = self.canonical.read_bytes()

        # Форма изменена, вердикт тот же.
        revised = self.revised_answer()
        source.write_bytes(revised)

        # Без флага повторная валидация с другими входами по-прежнему отклоняется.
        blocked = self.validate(source)
        self.assertEqual(blocked.returncode, 1)
        self.assertIn('Квитанция ревью уже существует', blocked.stdout + blocked.stderr)
        self.assertEqual(self.receipt.read_bytes(), prior_receipt)       # квитанция не тронута
        self.assertEqual(self.canonical.read_bytes(), prior_canonical)   # ответ не тронут

        # Санкционированный пересмотр.
        from subprocess import run as _run
        superseded = _run([sys.executable, str(TOOLS / 'review-validate.py'), str(self.root), self.slug,
                           '1', '1', str(source), '--supersede', '--reason', 'форма статусов под [manual]'],
                          capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(superseded.returncode, 0, superseded.stdout + superseded.stderr)

        rec = json.loads(self.receipt.read_bytes())
        self.assertEqual(rec['review_sha256'], snapshot_base.digest(revised))   # привязка к новому ответу
        self.assertEqual(rec['supersedes']['sha256'], prior_sha)
        self.assertEqual(self.canonical.read_bytes(), revised)

        # Прежняя квитанция и ответ сохранены как raw-история, байт-в-байт.
        archived_receipt = chunk_preconditions.artifact(self.d, rec['supersedes']['path'])
        self.assertEqual(archived_receipt.read_bytes(), prior_receipt)
        archived_review = chunk_preconditions.artifact(self.d, rec['supersedes']['review_path'])
        self.assertEqual(archived_review.read_bytes(), prior_canonical)

        # Машинный вердикт принимает цепочку: handoff зелёный.
        self.assertEqual(self.handoff().returncode, 0, self.handoff().stdout)

        # Повтор того же пересмотра идемпотентен (та же привязка) — без флага проходит.
        self.assertEqual(self.validate(source).returncode, 0)

    def test_supersede_requires_reason(self):
        source = self.root / 'review.md'
        source.write_bytes(self.answer())
        self.assertEqual(self.validate(source).returncode, 0)
        source.write_bytes(self.revised_answer())
        from subprocess import run as _run
        result = _run([sys.executable, str(TOOLS / 'review-validate.py'), str(self.root), self.slug,
                       '1', '1', str(source), '--supersede'],
                      capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 1)
        self.assertIn('причину', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
