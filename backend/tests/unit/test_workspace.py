from pathlib import Path

import pytest

from app.memory.procedural import IDENTITY_FILES, SkillFormatError, Workspace, parse_skill
from tests.factories import make_settings


def test_real_workspace_loads() -> None:
    workspace = Workspace(make_settings().workspace_dir)
    assert set(workspace.identity) == set(IDENTITY_FILES)
    assert {"apartment-search", "answer-validation", "memory-extraction"} <= set(workspace.skills)
    assert all(s.description for s in workspace.skills.values())
    validator_skills = [s.name for s in workspace.skills_for("validator")]
    assert validator_skills == ["answer-validation"]
    assert "mortgage-calculation" in workspace.catalog()


def test_system_prompt_composition() -> None:
    workspace = Workspace(make_settings().workspace_dir)
    skills = workspace.select("writer", ["answer-writing", "unknown"])
    prompt = workspace.system_prompt("Напиши ответ.", skills=skills)
    assert prompt.startswith("# SOUL")
    assert "GUARDRAILS" in prompt
    assert "Скилл «answer-writing»" in prompt
    assert "unknown" not in prompt


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no front matter", "нет YAML"),
        ("---\nname: x\n", "не закрыт"),
        ("---\nname: x\n---\nbody", "description"),
        ("---\nname: x\ndescription: y\n---\n   ", "пустое"),
    ],
)
def test_parse_errors(text: str, message: str) -> None:
    with pytest.raises(SkillFormatError, match=message):
        parse_skill(text, "s.md")


def test_missing_identity_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        Workspace(tmp_path)
