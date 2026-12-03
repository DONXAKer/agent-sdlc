import io
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

FILES = sys.argv[1:]
if not FILES:
    sys.exit("Укажите хотя бы один путь к файлу.")

total_bad = 0
for path in FILES:
    lines = io.open(path, encoding="utf-8", errors="replace").read().splitlines()
    expected = 0
    bad = []
    for i, line in enumerate(lines, 1):
        s = line.strip()
        is_row = s.startswith("|") and s.endswith("|") and len(s) > 2
        if not is_row:
            expected = 0
            continue
        cols = len(re.findall(r"(?<!\\)\|", s)) - 1
        is_sep = not set(s) - set("|-: ")
        if is_sep:
            continue
        if expected == 0:
            expected = cols
        elif cols != expected:
            bad.append((i, cols, expected, s[:80]))
    total_bad += len(bad)
    print("%-70s строк=%3d  нарушений=%d" % (path.split("\\")[-1], len(lines), len(bad)))
    for row in bad[:10]:
        print("      строка %d: колонок %d, ожидалось %d :: %s" % row)

print("\nИТОГО нарушений:", total_bad)
sys.exit(1 if total_bad else 0)
