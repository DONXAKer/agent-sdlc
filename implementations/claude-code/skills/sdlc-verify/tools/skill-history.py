"""Файл истории результата навыка .sdlc/<slug>/history.json для загрузки в Agent Runner."""
import argparse
import importlib.util
from pathlib import Path
import re
import sys


def proof_tools():
    path = Path(__file__).resolve().with_name("proof_cycle.py")
    spec = importlib.util.spec_from_file_location("proof_cycle_for_history", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_add = sub.add_parser("append", help="Добавить результат навыка в history.json")
    p_add.add_argument("cycle", type=Path)
    p_add.add_argument("--skill", required=True)
    p_add.add_argument("--summary", required=True)
    p_add.add_argument("--status", default="completed", choices=sorted((
        "completed", "stopped", "needs_decision", "refuted")))
    p_add.add_argument("--files", action="append", default=[])
    p_check = sub.add_parser("check", help="Проверить целостность цепочки history.json")
    p_check.add_argument("cycle", type=Path)
    p_export = sub.add_parser("export", help="Собрать загружаемый ZIP с history.json")
    p_export.add_argument("cycle", type=Path)
    p_export.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    tools = proof_tools()
    cycle = args.cycle.resolve()
    if args.command == "append":
        if cycle.is_symlink() or not cycle.is_dir():
            raise ValueError("Каталог витка не существует или является ссылкой")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", args.skill):
            raise ValueError("Недопустимое имя навыка: " + args.skill)
        rels = []
        for chunk in args.files:
            for item in chunk.split(","):
                item = item.strip()
                if item and item not in rels:
                    rels.append(item)
        doc = tools.append_skill_history(cycle, args.skill, args.status, args.summary.strip(), rels)
        print(f"Записана история: {len(doc['entries'])} записей, последний хеш {doc['entries'][-1]['sha256']}")
    elif args.command == "check":
        doc = tools.load_history(cycle / "history.json", slug=cycle.name, require_exists=True)
        print(f"История подтверждена: {len(doc['entries'])} записей")
    elif args.command == "export":
        target = tools.export_history_zip(cycle, args.out.resolve())
        print(str(target))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, UnicodeDecodeError, ImportError) as exc:
        raise SystemExit(f"Файл истории отклонён: {exc}")
