#!/usr/bin/env python3
"""Собери транзитивные ссылки changelog/manifest до файлов миграций.

  python manifest-refs.py <корень> <manifest> [--limit N]
  python manifest-refs.py <корень> [<manifest> ...] --pack [--source путь] [--candidate путь]
  python manifest-refs.py <корень> [<manifest> ...] --review пакет.json [--source путь]

Печатает JSON: files, missing, unsupported, cycles.
Обход не выходит за корень проекта и останавливается на лимите файлов.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

REF_KEYS = {
    "file", "path", "sqlfile", "include", "includes", "changelog",
    "changelogfile", "relativeto", "value",
}
DIR_KEYS = {"includeall", "path"}
DEFAULT_LIMIT = 200


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def inside_root(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def resolve_ref(root: Path, current: Path, raw: str, relative_to_changelog: bool) -> Path:
    text = (raw or "").strip().strip("'\"")
    if not text:
        return current
    candidate = Path(text)
    if candidate.is_absolute():
        return candidate
    base = current.parent if relative_to_changelog else root
    return (base / candidate).resolve()


def add_unique(items, value):
    if value not in items:
        items.append(value)


class Walker:
    def __init__(self, root: Path, limit: int):
        self.root = root.resolve()
        self.limit = limit
        self.files = []
        self.missing = []
        self.unsupported = []
        self.cycles = []
        self.seen = set()
        self.active = set()

    def walk(self, start: Path):
        self._visit(start.resolve())
        return self.result()

    def result(self):
        return {
            "files": self.files,
            "missing": self.missing,
            "unsupported": self.unsupported,
            "cycles": self.cycles,
        }

    def _rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def _visit(self, path: Path):
        key = path.resolve()
        if key in self.active:
            add_unique(self.cycles, self._rel(path))
            return
        if key in self.seen:
            return
        self.seen.add(key)
        self.active.add(key)
        try:
            self._read_path(path)
        finally:
            self.active.remove(key)

    def _read_path(self, path: Path):
        if len(self.files) >= self.limit:
            add_unique(self.unsupported, f"{self._rel(path)}: превышен лимит обхода {self.limit}")
            return
        if not inside_root(self.root, path):
            add_unique(self.unsupported, f"{path}: путь вне корня проекта")
            return
        if not path.exists():
            add_unique(self.missing, self._rel(path) if inside_root(self.root, path) else str(path))
            return
        if path.is_dir():
            for child in sorted(p for p in path.iterdir() if p.is_file()):
                self._visit(child)
            return
        add_unique(self.files, self._rel(path))
        suffix = path.suffix.lower()
        try:
            if suffix == ".xml":
                self._walk_xml(path)
            elif suffix == ".json":
                self._walk_json(path)
            elif suffix in {".yml", ".yaml"}:
                self._walk_yaml(path)
        except (ET.ParseError, json.JSONDecodeError, OSError, UnicodeError) as error:
            add_unique(self.unsupported, f"{self._rel(path)}: {error}")

    def _follow(self, current: Path, raw: str, relative_to_changelog: bool, directory=False):
        target = resolve_ref(self.root, current, raw, relative_to_changelog)
        if directory and target.exists() and target.is_file():
            directory = False
        self._visit(target)

    def _walk_xml(self, path: Path):
        tree = ET.parse(path)
        for node in tree.iter():
            name = local_name(node.tag)
            relative = str(node.attrib.get("relativeToChangelogFile", "true")).lower() != "false"
            if name == "include" and node.attrib.get("file"):
                self._follow(path, node.attrib["file"], relative)
            elif name == "includeall" and (node.attrib.get("path") or node.attrib.get("dir")):
                self._follow(path, node.attrib.get("path") or node.attrib.get("dir"), relative, directory=True)
            elif name == "sqlfile" and (node.attrib.get("path") or node.attrib.get("file")):
                self._follow(path, node.attrib.get("path") or node.attrib.get("file"), relative)

    def _walk_json(self, path: Path):
        data = json.loads(path.read_text(encoding="utf-8"))
        self._walk_obj(path, data)

    def _walk_obj(self, current: Path, node):
        if isinstance(node, dict):
            relative = str(node.get("relativeToChangelogFile", True)).lower() != "false"
            lowered = {str(k).lower(): v for k, v in node.items()}
            if "includeall" in lowered:
                value = lowered["includeall"]
                if isinstance(value, dict):
                    raw = value.get("path") or value.get("dir")
                    if raw:
                        self._follow(current, str(raw), relative, directory=True)
                elif isinstance(value, str):
                    self._follow(current, value, relative, directory=True)
            for key, value in node.items():
                name = str(key).lower()
                if name in {"include", "sqlfile", "changelog", "changelogfile"} and isinstance(value, str):
                    self._follow(current, value, relative)
                elif name in {"include", "sqlfile"} and isinstance(value, dict):
                    raw = (value.get("path") or value.get("file")) if name == "sqlfile" else value.get("file")
                    if raw:
                        nested_relative = str(value.get("relativeToChangelogFile", relative)).lower() != "false"
                        self._follow(current, str(raw), nested_relative)
                elif name in {"file", "path"} and isinstance(value, str) and any(
                    token in lowered for token in ("include", "sqlfile", "includeall")
                ):
                    self._follow(current, value, relative, directory=name == "path" and "includeall" in lowered)
                else:
                    self._walk_obj(current, value)
        elif isinstance(node, list):
            for item in node:
                self._walk_obj(current, item)

    def _walk_yaml(self, path: Path):
        # Без PyYAML читаем только явные ключи ссылок и элементы списка '- file.xml'.
        relative = True
        pending_dir = False
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip():
                continue
            stripped = line.strip()
            if "relativeToChangelogFile" in stripped:
                relative = "false" not in stripped.split(":", 1)[-1].lower()
            key, _, value = stripped.partition(":")
            name = key.strip("- ").lower()
            value = value.strip().strip("'\"")
            if name == "includeall":
                pending_dir = True
                if value:
                    self._follow(path, value, relative, directory=True)
                    pending_dir = False
                continue
            if pending_dir and name in {"path", "dir"} and value:
                self._follow(path, value, relative, directory=True)
                pending_dir = False
                continue
            if name in {"include", "file", "path", "sqlfile", "changelog", "changelogfile"} and value:
                self._follow(path, value, relative, directory=name == "path" and pending_dir)
            elif stripped.startswith("- ") and stripped[2:].strip():
                item = stripped[2:].strip().strip("'\"")
                if any(item.lower().endswith(ext) for ext in (".xml", ".sql", ".yml", ".yaml", ".json")):
                    self._follow(path, item, relative)


def check_repeat_step(root, repeat):
    """Проверь наличие процедуры. Ревьюер сверяет её с тестовым исходником."""
    from sdlc_common import plan_step_text

    plan, number = repeat
    step = plan_step_text((root / plan).read_text(encoding="utf-8-sig"), int(number))
    check = re.search(r"(?im)^- проверка:[ \t]*(.+?) из (.+?) · ожидаемо:[ \t]*(.+)$", step)
    if check and "‹" not in check[0] and all(part.strip(" `\t") for part in check.groups()):
        expected = check[3].casefold()
        if "процесс" in expected and "контейнер" in expected:
            return
    raise ValueError(f"Шаг {number}: укажи команду двух запусков и ожидаемое совпадение идентификаторов процесса и контейнера")


def source_pack(root, args, result):
    """Сначала зарезервируй обязательные файлы. Сверь переданные ревьюеру тексты с проектом."""
    for raw in args.source:
        path = (root / raw).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            add_unique(result["missing"], raw)
            continue
        name = path.relative_to(root).as_posix()
        if name not in result["files"] and len(result["files"]) >= args.limit:
            add_unique(result["unsupported"], f"{name}: превышен лимит пакета {args.limit}")
        else:
            add_unique(result["files"], name)
    if result["unsupported"] or result["missing"] or result["cycles"]:
        return
    for raw in args.candidate:
        if len(result["files"]) >= args.limit:
            break
        path = (root / raw).resolve()
        if path.is_relative_to(root) and path.is_file():
            add_unique(result["files"], path.relative_to(root).as_posix())
    sources = {}
    for name in result["files"]:
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            add_unique(result["missing"], name)
            continue
        filename = path.name.casefold()
        private_env = (filename == ".env" or filename.startswith(".env.")) and filename not in {
            ".env.example", ".env.sample", ".env.template",
        }
        if private_env or any(part.casefold() == ".git" for part in path.relative_to(root).parts):
            add_unique(result["unsupported"], f"{name}: закрытый источник")
            continue
        sources[name] = path.read_text(encoding="utf-8-sig")
    if args.review:
        package = json.loads((root / args.review).read_text(encoding="utf-8-sig"))
        delivered = package.get("sources") if isinstance(package, dict) else None
        if not isinstance(delivered, dict):
            raise ValueError("В пакете не найден словарь sources")
        for name, text in sources.items():
            if name not in delivered:
                add_unique(result["unsupported"], f"{name}: источник не передан на ревью")
            elif delivered[name] != text:
                add_unique(result["unsupported"], f"{name}: передана другая редакция источника")
        if args.repeat_step:
            check_repeat_step(root, args.repeat_step)
    elif not result["missing"] and not result["unsupported"]:
        result["sources"] = sources


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("manifest", nargs="*")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--pack", action="store_true")
    modes.add_argument("--review", metavar="JSON")
    parser.add_argument("--repeat-step", nargs=2, metavar=("PLAN", "N"))
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--candidate", action="append", default=[])
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not args.manifest and not args.source:
        parser.error("Укажи manifest или обязательный источник")
    if args.source and not (args.pack or args.review):
        parser.error("--source требует --pack или --review")
    if args.candidate and not args.pack:
        parser.error("--candidate требует --pack")
    if args.repeat_step and not args.review:
        parser.error("--repeat-step требует --review")
    walker = Walker(root, args.limit)
    for name in args.manifest:
        walker.walk(root / name)
    result = walker.result()
    if args.pack or args.review:
        try:
            source_pack(root, args, result)
        except (OSError, UnicodeError, ValueError) as error:
            add_unique(result["unsupported"], str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["missing"] or result["unsupported"] or result["cycles"] else 0


if __name__ == "__main__":
    sys.exit(main())
