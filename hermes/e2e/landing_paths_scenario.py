from __future__ import annotations

from collections.abc import Callable

from faker_kit_landing import sensitive_paths

Step = Callable[[str, bool, str], None]

DOCS_STAY_SIMPLE = (
    "docs/how-to/merge-a-pull-request.md",
    "docs/guides/landing-pages.md",
    "docs/guard/overview.md",
    "docs/Guard/Merge-Landing.MD",
)
DOCS_STAY_SENSITIVE = (
    "docs/auth/overview.md",
    "docs/security.md",
    "docs/migrations/plan.md",
    "docs/auth/merge-guide.md",
    "docs/hooks/landing.md",
)
STILL_BY_NAME = (
    "src/merge.py",
    "tools/guard.py",
    "hermes/lib/faker_kit_landing.py",
    "docs/merge.py",
    "docs/merge.txt",
    "notes/merge-a-pull-request.md",
    "website/docs/merge.md",
)


def landing_paths_scenario(step: Step) -> None:
    flagged = sensitive_paths(DOCS_STAY_SIMPLE)
    step("landing paths: a Markdown page under docs/ is not sensitive only because its path says merge, landing or guard", flagged == [], f"flagged: {flagged}")
    kept = sensitive_paths(DOCS_STAY_SENSITIVE)
    step("landing paths: a Markdown page under docs/ that matches another sensitive pattern stays sensitive", kept == sorted(DOCS_STAY_SENSITIVE), f"flagged: {kept}")
    named = sensitive_paths(STILL_BY_NAME)
    step("landing paths: Python files and other files named merge, guard or landing, and Markdown outside docs/, stay sensitive", named == sorted(STILL_BY_NAME), f"flagged: {named}")
    renamed_in = sensitive_paths(("docs/merge-a-pull-request.md", "src/merge.py"))
    renamed_out = sensitive_paths(("docs/how-to/merge.md", "docs/overview.md"))
    step("landing paths: a rename counts by its old and its new name", renamed_in == ["src/merge.py"] and renamed_out == [], f"in: {renamed_in} out: {renamed_out}")
