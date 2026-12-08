"""L3 procedural memory: skills and identity files from `agent_workspace/`.

A skill is `skills/<name>.md` with YAML front matter (`name`, `description`, `agents`,
`tools`) followed by instructions. The planner sees only names and descriptions
(progressive disclosure); the chosen agent gets the full body. Identity files
(SOUL.md, AGENTS.md, TOOLS.md, MEMORY.md, GUARDRAILS.md) are composed into system prompts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

IDENTITY_FILES = ("SOUL.md", "AGENTS.md", "TOOLS.md", "MEMORY.md", "GUARDRAILS.md")


class SkillFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    agents: tuple[str, ...]
    tools: tuple[str, ...]
    body: str

    def render(self) -> str:
        return f"### Скилл «{self.name}»\n{self.body.strip()}"


def parse_skill(text: str, source: str) -> Skill:
    if not text.startswith("---"):
        raise SkillFormatError(f"{source}: нет YAML front matter")
    try:
        _, header, body = text.split("---", 2)
    except ValueError as exc:
        raise SkillFormatError(f"{source}: front matter не закрыт") from exc
    meta = yaml.safe_load(header) or {}
    if not isinstance(meta, dict):
        raise SkillFormatError(f"{source}: front matter должен быть словарём")
    try:
        name = str(meta["name"]).strip()
        description = " ".join(str(meta["description"]).split())
    except KeyError as exc:
        raise SkillFormatError(f"{source}: нет поля {exc.args[0]}") from exc
    if not body.strip():
        raise SkillFormatError(f"{source}: пустое тело скилла")
    return Skill(
        name=name,
        description=description,
        agents=tuple(str(a) for a in meta.get("agents") or ()),
        tools=tuple(str(t) for t in meta.get("tools") or ()),
        body=body,
    )


class Workspace:
    """Read-only view of agent_workspace/ loaded once at process start."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.identity: dict[str, str] = {}
        for name in IDENTITY_FILES:
            path = root / name
            if not path.is_file():
                raise FileNotFoundError(f"agent workspace is missing {path}")
            self.identity[name] = path.read_text(encoding="utf-8").strip()
        self.skills: dict[str, Skill] = {}
        for path in sorted((root / "skills").glob("*.md")):
            skill = parse_skill(path.read_text(encoding="utf-8"), path.name)
            if skill.name in self.skills:
                raise SkillFormatError(f"duplicate skill name {skill.name}")
            self.skills[skill.name] = skill
        logger.info("agent workspace loaded", extra={"skills": sorted(self.skills)})

    def skills_for(self, agent: str) -> list[Skill]:
        return [s for s in self.skills.values() if not s.agents or agent in s.agents]

    def catalog(self) -> str:
        return "\n".join(f"- {s.name}: {s.description}" for s in self.skills.values())

    def select(self, agent: str, names: list[str]) -> list[Skill]:
        wanted = set(names)
        return [s for s in self.skills_for(agent) if s.name in wanted]

    def system_prompt(self, role_instructions: str, *, skills: list[Skill] | None = None) -> str:
        """SOUL + guardrails + the agent's own instructions + selected skills."""
        parts = [
            self.identity["SOUL.md"],
            self.identity["GUARDRAILS.md"],
            "## Твоя роль в этом шаге\n" + role_instructions.strip(),
        ]
        if skills:
            parts.append("## Применимые скиллы\n" + "\n\n".join(s.render() for s in skills))
        return "\n\n".join(parts)
