"""Проверь установленную копию инструментов по указанному пути."""
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import test.test_snapshot_base as tsb          # noqa: E402
import test.test_context_evidence as tce       # noqa: E402

if len(sys.argv) != 2:
    sys.exit("Укажите каталог установленных инструментов.")
LIVE = Path(sys.argv[1]).resolve(strict=True)
print("исполняемый каталог инструментов:", LIVE)
tsb.TOOLS = LIVE

CASES = (
    "test_prepare_deferred_claims_do_not_waive_chunk_size",
    "test_prepare_checks_approval_and_planned_size_before_receipt",
)


class LiveTests(tce.ContextEvidenceTests):
    pass


loader = unittest.TestLoader()
suite = unittest.TestSuite()
for name in CASES:
    suite.addTest(LiveTests(name))
res = unittest.TextTestRunner(verbosity=2).run(suite)
print("\nИТОГ: run=%d failures=%d errors=%d" % (res.testsRun, len(res.failures), len(res.errors)))
sys.exit(0 if res.wasSuccessful() else 1)
