import hashlib
import io
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

if len(sys.argv) < 3:
    sys.exit("Укажите пути как минимум к двум копиям инструмента.")
FILES = sys.argv[1:]

PAT = re.compile(r"[^\n]*Отнесение пунктов приёмки[\s\S]{0,700}?размера не уменьшает\)'", re.M)

digests = {}
for label, p in enumerate(FILES, 1):
    raw = io.open(p, "rb").read()
    crlf = raw.count(b"\r\n")
    txt = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    m = PAT.search(txt)
    block = m.group(0) if m else None
    digests[label] = hashlib.sha256((block or "").encode("utf-8")).hexdigest()[:16]
    print("%-18s CRLF=%d  блок_найден=%s  sha=%s" % (label, crlf, block is not None, digests[label]))
    if block:
        print("      строк в блоке:", block.count("\n") + 1)
    print("      старый waiver остался:", "and not deferred" in txt)

values = set(digests.values())
empty_digest = hashlib.sha256(b"").hexdigest()[:16]
matched = len(values) == 1 and empty_digest not in values
print("Все блоки найдены и совпадают:", matched)
sys.exit(0 if matched else 1)
