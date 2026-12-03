"""Проверь чувствительность теста в отдельной временной копии."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = Path("implementations/claude-code/skills/sdlc-verify/tools/chunk_preconditions.py")
NEW = ("    if len(planned) > CHUNK_FILES and not size_explained(plan):")
OLD = ('    deferred = re.search(r"\u0423\u0445\u043e\u0434\u0438\u0442 \u0441\u043b\u0435\u0434\u0443\u044e\u0449\u0438\u043c chunk.\u0430\u043c:\\*\\*[^\\n]*claim-\\d+", plan, re.I)\n'
       "    if len(planned) > CHUNK_FILES and not deferred and not size_explained(plan):")

TEST = ('test.test_context_evidence.ContextEvidenceTests'
        '.test_prepare_deferred_claims_do_not_waive_chunk_size')



def run_test(root):
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "unittest", TEST],
        cwd=root, capture_output=True, text=True, encoding="utf-8",
    )


def main():
    files = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=ROOT, encoding="utf-8"
    ).split("\0")
    with tempfile.TemporaryDirectory(prefix="sdlc-falsify-") as directory:
        root = Path(directory)
        for name in filter(None, files):
            source = ROOT / name
            if source.is_file():
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)

        baseline = run_test(root)
        if baseline.returncode:
            sys.exit("Исходный тест не прошёл.\n" + baseline.stdout + baseline.stderr)

        target = root / TARGET
        source = target.read_text(encoding="utf-8")
        if source.count(NEW) != 1:
            sys.exit("Ожидаемое условие должно встречаться ровно один раз.")
        target.write_text(source.replace(NEW, OLD, 1), encoding="utf-8")
        subprocess.run(
            [sys.executable, "-X", "utf8", "tools/distribution.py", "sync"],
            cwd=root, check=True,
        )
        result = run_test(root)
        output = result.stdout + result.stderr
        print(output)
        if result.returncode != 1 or "AssertionError: 0 != 1" not in output:
            sys.exit("Тест не подтвердил ожидаемый отказ на прежнем условии.")


if __name__ == "__main__":
    main()
