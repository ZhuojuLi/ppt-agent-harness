from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

BUILTIN_SKILLS = Path(__file__).parent / "skills"


class SkillRegistry:
    def __init__(self, directories=()) -> None:
        self.entries = {}
        for directory in [BUILTIN_SKILLS, *map(Path, directories)]:
            if not directory.is_dir():
                raise ValueError(f"Skill directory not found: {directory}")
            for file in sorted(directory.glob("*/SKILL.md")):
                body = file.read_text(encoding="utf-8")
                pieces = body.split("---", 2)
                if not body.startswith("---\n") or len(pieces) != 3:
                    raise ValueError(f"Invalid skill frontmatter: {file}")
                meta = yaml.safe_load(pieces[1])
                if not isinstance(meta, dict) or not isinstance(meta.get("name"), str) or not isinstance(meta.get("description"), str):
                    raise ValueError(f"Skill needs name and description: {file}")
                name = meta["name"]
                if name in self.entries and directory == BUILTIN_SKILLS:
                    raise ValueError(f"Duplicate skill: {name}")
                self.entries[name] = {"name": name, "description": meta["description"], "root": file.parent.resolve()}

    def catalog(self) -> list[Any]:
        return [{"name": e["name"], "description": e["description"], "path": str(e["root"])} for e in self.entries.values()]

    def read(self, name, resource="SKILL.md") -> dict[str, Any]:
        root = self.entries[name]["root"]
        file = (root / resource).resolve()
        if not file.exists() and (root / "references" / resource).exists():
            file = (root / "references" / resource).resolve()   # "editing.md" → references/editing.md
        if not file.is_relative_to(root):
            raise ValueError("Skill resource must remain inside its skill folder")
        if file.stat().st_size > 100000:
            raise ValueError("Skill resource too large; split into focused references")
        return {"path": str(file), "content": file.read_text(encoding="utf-8")}
