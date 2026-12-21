"""Размер chunk считается по фактической дельте, а не по полной замене файла."""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test.test_open_issues import OpenIssueTests
from test.test_issue_regressions import flow
from sdlc_common import content_diffstat, diffstat

TOOLS = ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))


def full_replace(path, old_lines, new_lines):
    body = ''.join('-' + line + '\n' for line in old_lines) + ''.join('+' + line + '\n' for line in new_lines)
    return (
        f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
        f'@@ -1,{len(old_lines)} +1,{len(new_lines)} @@\n' + body
    )


class ChunkContentSizeTests(OpenIssueTests):
    def test_explicit_refusal_is_not_human_acceptance(self):
        self.assertFalse(flow.acceptance_recorded('- **Приёмка:** Иван не принял · 2026-12-21'))
        self.assertTrue(flow.acceptance_recorded('- **Приёмка:** Иван принял · 2026-12-21'))

    def test_moves_and_empty_lines_count(self):
        patch = ('diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n'
                 '@@ -1,3 +1,4 @@\n-same\n middle\n+same\n+\n last\n')
        result = content_diffstat(patch)
        self.assertEqual((result['added'], result['deleted']), (2, 1))

    def test_repeated_full_replace_only_counts_changed_middle(self):
        old = ['same'] * 10_000
        new = list(old)
        new[5000] = 'changed'
        result = content_diffstat(full_replace('repeat.txt', old, new))
        self.assertEqual((result['added'], result['deleted']), (1, 1))

    def test_full_replace_counts_actual_lines(self):
        old = [f'line {n}' for n in range(30)]
        new = list(old)
        new[3] = 'line changed'
        patch = full_replace('ui.txt', old, new)
        raw = diffstat(patch)
        measured = content_diffstat(patch)
        self.assertEqual(raw['added'] + raw['deleted'], 60)
        self.assertEqual(measured['added'] + measured['deleted'], 2)
        self.assertEqual(measured['files'], 1)

    def test_line_endings_do_not_inflate_size(self):
        patch = (
            'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n'
            '@@ -1,3 +1,3 @@\n-one\n-two\n-three\n+one\r\n+two\r\n+three\r\n'
        )
        self.assertEqual(content_diffstat(patch)['added'] + content_diffstat(patch)['deleted'], 0)
        bare = (
            'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n'
            '@@ -1,3 +1 @@\n-one\n-two\n-three\n+one\rtwo\rthree\r\n'
        )
        self.assertEqual(content_diffstat(bare)['added'] + content_diffstat(bare)['deleted'], 0)

    def test_three_file_replace_under_limit_and_real_overflow(self):
        for kind in ('git', 'snapshot'):
            with self.subTest(kind=kind):
                self.setUp()
                names = ('one.txt', 'two.txt', 'three.txt')
                rows = []
                for name in names:
                    (self.root / name).write_text(''.join(f'{name} {n}\n' for n in range(80)), encoding='utf-8')
                    rows.append(f'| {name} | правка |')
                self.git('add', '.')
                self.git('commit', '-qm', 'files')
                head = self.git('rev-parse', 'HEAD').stdout.strip()
                plan = self.plan.read_text(encoding='utf-8').replace('snapshot', kind)
                plan = plan.replace(self.base, head)
                plan = plan.replace('| app.py | правка |', '| app.py | правка |\n' + '\n'.join(rows))
                self.plan.write_text(plan, encoding='utf-8')
                if kind == 'snapshot':
                    self.snapshot()
                self.assertEqual(self.prepare().returncode, 0)
                for name in names:
                    lines = [f'{name} {n}' for n in range(80)]
                    lines[1] = f'{name} changed'
                    (self.root / name).write_text('\n'.join(lines) + '\n', encoding='utf-8')
                self.write()
                evidence = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_bytes())
                patch_path = self.d / 'chunk-1-attempt-1-chunk.patch'
                original = patch_path.read_text(encoding='utf-8')
                # Подменяем обычный патч полной заменой тех же файлов и пересчитываем только сырой diffstat.
                rewritten = ''
                for name in names:
                    old = [f'{name} {n}' for n in range(80)]
                    new = list(old)
                    new[1] = f'{name} changed'
                    rewritten += full_replace(name, old, new)
                patch_path.write_text(rewritten, encoding='utf-8')
                raw = diffstat(rewritten)
                self.assertGreater(raw['added'] + raw['deleted'], 400)
                evidence['chunk_diff']['sha256'] = __import__('hashlib').sha256(patch_path.read_bytes()).hexdigest()
                evidence['chunk_diff']['diffstat'] = raw
                (self.d / 'chunk-1-attempt-1-evidence.json').write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    flow.main(self.root, 'T-1', 'verify')
                text = output.getvalue()
                self.assertIn('размер chunk-1 в ориентире', text)
                self.assertNotIn('при ориентире 400', text)
                self.assertEqual(content_diffstat(rewritten)['added'] + content_diffstat(rewritten)['deleted'], 6)
                patch_path.write_text(original, encoding='utf-8')

    def test_real_large_replace_still_exceeds_limit(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_text('answer = 2\n' * 401, encoding='utf-8')
        self.write()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            flow.main(self.root, 'T-1', 'verify')
        self.assertIn('**размер chunk-1 в ориентире или объяснён**', output.getvalue())
        patch = self.d / 'chunk-1-attempt-1-chunk.patch'
        patch.write_bytes(patch.read_bytes() + b'changed')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            flow.main(self.root, 'T-1', 'verify')
        self.assertIn('Патч chunk изменён', output.getvalue())


if __name__ == '__main__':
    unittest.main()
