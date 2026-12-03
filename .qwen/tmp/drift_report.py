import hashlib
import io
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

if len(sys.argv) != 4:
    sys.exit("Укажите каталоги исходного комплекта, проектной и пользовательской установок.")
CANON, PROJ, GLOB = sys.argv[1:]

def tree(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".git", "node_modules")]
        for f in filenames:
            if f.endswith((".pyc", ".log")):
                continue
            p = os.path.join(dirpath, f)
            rel = os.path.relpath(p, root).replace("\\", "/")
            try:
                data = io.open(p, "rb").read().replace(b"\r\n", b"\n")
            except OSError:
                data = b"<unreadable>"
            out[rel] = hashlib.sha256(data).hexdigest()[:12]
    return out


c, pr, gl = tree(CANON), tree(PROJ), tree(GLOB)
print("файлов: канон=%d  проект=%d  глобально=%d" % (len(c), len(pr), len(gl)))

for label, t in (("проект", pr), ("пользовательская установка", gl)):
    missing = sorted(set(c) - set(t))
    extra = sorted(set(t) - set(c))
    differ = sorted(k for k in set(c) & set(t) if c[k] != t[k])
    same = len(set(c) & set(t)) - len(differ)
    print("\n=== %s: совпадает %d, отличается %d, отсутствует из канона %d, лишнее %d ===" %
          (label, same, len(differ), len(missing), len(extra)))
    print("отсутствует в установке (новое в каноне):")
    for k in missing[:25]:
        print("   +", k)
    if len(missing) > 25:
        print("   ... ещё", len(missing) - 25)
    print("отличается по содержимому:")
    for k in differ[:25]:
        print("   ~", k)
    if len(differ) > 25:
        print("   ... ещё", len(differ) - 25)
