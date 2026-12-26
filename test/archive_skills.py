"""Пути к сохранённым инструкциям архивных этапов v1."""

from pathlib import Path

V1_STAGES = ("intent", "explore", "ask", "plan", "chunk", "verify", "handoff")


def archived_skill(root, impl, skill):
    name = skill[5:] if str(skill).startswith("sdlc-") else str(skill)
    root = Path(root)
    if name in V1_STAGES:
        kit = "claude-code" if impl == "claude-code" else "codex"
        return root / "archive/v1/skills" / kit / f"{name}.md"
    return root / "implementations" / impl / "skills" / f"sdlc-{name}" / "SKILL.md"
