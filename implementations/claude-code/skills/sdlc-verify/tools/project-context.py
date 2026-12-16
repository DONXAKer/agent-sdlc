"""Создание недостающих бланков и сверка источников карты проекта без вызова модели."""
import argparse
import hashlib
from pathlib import Path
import re
import sys

SECTIONS = ("index", "product", "architecture", "glossary", "api", "database", "integrations")
TOOLS = Path(__file__).resolve().parent
TEMPLATES = TOOLS.parent / "templates"
if not (TEMPLATES / "project-index.template.md").is_file():
    TEMPLATES = TOOLS.parents[1] / "sdlc-context/templates"


def local(root, name):
    path = Path(name)
    if path.anchor or ".." in path.parts or not path.parts:
        raise ValueError(f"Недопустимый путь {name!r}")
    current = root
    for part in path.parts:
        current /= part
        if current.is_symlink() or current.resolve() != current:
            raise ValueError(f"Непрямой путь {name!r}")
    return current


def fingerprint(root, name):
    path = local(root, name)
    if not path.is_file() or path.name.startswith(".env") or ".git" in path.relative_to(root).parts:
        raise ValueError(f"Недоступный источник {name!r}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def check(root, path, kind):
    content = path.read_text(encoding="utf-8")
    if not content.startswith(f"<!-- sdlc-template: project-{kind} v1 -->\n"):
        print(path.name, "неизвестная версия")
        return False
    valid = True
    count = 0
    for line in content.splitlines():
        if not line.startswith("Источник:"):
            continue
        match = re.fullmatch(r"Источник: `([^`]+)` sha256=([a-f0-9]{64})", line)
        if not match:
            print(path.name, "неверная запись источника")
            valid = False
            continue
        count += 1
        name, expected = match.groups()
        try:
            if fingerprint(root, name) != expected:
                print(path.name, "изменился источник", name)
                valid = False
        except (ValueError, OSError) as exc:
            print(path.name, exc)
            valid = False
    if not count or "‹" in content:
        print(path.name, "неполная карта или нет источников")
        valid = False
    return valid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("source", help="строка источника после содержательной сверки").add_argument("path")
    for action in ("init", "check"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--full", action="store_true", help="все разделы и существующие домены")
        cmd.add_argument("--section", choices=SECTIONS, action="append", default=[])
        cmd.add_argument("--domain", action="append", default=[], help="имя домена латиницей")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not root.is_dir():
        parser.error("Нужен каталог проекта")
    if args.action == "source":
        if any(c in args.path for c in "\r\n`"):
            parser.error("Недопустимое имя источника")
        print(f"Источник: `{args.path}` sha256={fingerprint(root, args.path)}")
        return 0
    base = local(root, ".sdlc/project")
    if any((base / name).exists() for name in ("intent.md", "state.json", "handoff.md")):
        parser.error("Каталог занят витком project")
    sections = SECTIONS if args.full else args.section or ["index"]
    files = {f"{name}.md": name for name in sections}
    domains = set(args.domain)
    if args.full:
        domains.update(p.stem for p in local(base, "domains").glob("*.md"))
    for name in sorted(domains):
        if not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", name):
            parser.error("Недопустимое имя домена")
        files[f"domains/{name}.md"] = "domain"
    ok = True
    selected = [(name, kind, local(base, name)) for name, kind in files.items()]
    if args.action == "init":
        # Частичное расширение чужой карты затруднит восстановление.
        for name, kind in {"index.md": "index", **files}.items():
            path = local(base, name)
            if path.exists():
                if not path.is_file():
                    raise ValueError(f"Ожидался файл {name}")
                with path.open(encoding="utf-8") as existing:
                    if existing.readline().strip() != f"<!-- sdlc-template: project-{kind} v1 -->":
                        raise ValueError(f"Неизвестная версия карты {path.name}")
    for name, kind, path in selected:
        if args.action == "init":
            if path.is_file():
                continue
            template = (TEMPLATES / f"project-{kind}.template.md").read_text(encoding="utf-8")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as output:
                output.write(template)
            print("Создан бланк", name)
        elif not path.is_file() or not check(root, path, kind):
            print("Требуется сверка", name)
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))
