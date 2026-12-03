from __future__ import annotations

from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1] / "skills" / "dispatch"
REFERENCES = SKILL_DIR / "references"


def core() -> str:
    return (SKILL_DIR / "SKILL.md").read_text()


def reference(name: str) -> str:
    return (REFERENCES / name).read_text()


def reference_names() -> list[str]:
    return sorted(path.name for path in REFERENCES.glob("*.md"))


def all_text() -> str:
    return "\n".join([core(), *(reference(name) for name in reference_names())])
