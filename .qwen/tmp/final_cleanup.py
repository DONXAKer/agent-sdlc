"""Покажи найденные кандидаты на ручную очистку."""
from pathlib import Path

root = Path(__file__).resolve().parents[2]
logs = [root / ".qwen-check-final.log", root / ".tmp-check-after.log"]
SCRATCH = ["attribute2.py", "compare_gate_copies.py", "cleanup_debris.py", "find_live_copies.py",
           "hunk_heads.py", "who_changed.py", "whose_hunk.py", "eol_check.py", "state_check.py",
           "diff_copies.py", "tail_check_log.py", "tail2.py"]

for path in logs + [Path(__file__).parent / name for name in SCRATCH]:
    if path.is_file():
        print(path)
