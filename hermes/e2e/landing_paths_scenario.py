from __future__ import annotations

from typing import TYPE_CHECKING

from faker_kit_landing import sensitive_paths

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

QUIET = (
    "docs/how-to/merge-a-pull-request.md",
    "docs/landing-page.md",
    "docs/Guard-rails.MD",
    "docs/a/b/merge.md",
    "docs/readme.md",
)
STILL_SENSITIVE = (
    "docs/auth/overview.md",
    "docs/security.md",
    "docs/migrations/plan.md",
    "docs/guard/overview.md",
    "docs/merge-a-pull-request.md.bak",
    "docs/billing/merge.md",
    "scripts/merge.py",
    "hermes/lib/guard.py",
    "src/landing.py",
    "other/merge-a-pull-request.md",
    "docs/merge.py",
)


def landing_paths_scenario(run: Run) -> None:
    run.step("landing: a Markdown page under docs/ is not sensitive only because its name says merge, landing or guard",
             sensitive_paths(QUIET) == [], str(sensitive_paths(QUIET)))
    run.step("landing: every other sensitive path stays sensitive, including docs pages with another sensitive name and merge, guard or landing code",
             sensitive_paths(STILL_SENSITIVE) == sorted(STILL_SENSITIVE), str(sorted(set(STILL_SENSITIVE) - set(sensitive_paths(STILL_SENSITIVE)))))
    rename = ("docs/old-merge.md", "src/merge.py")
    run.step("landing: a rename counts by its old and its new name",
             sensitive_paths(rename) == ["src/merge.py"] and sensitive_paths(("src/merge.py", "docs/new-merge.md")) == ["src/merge.py"]
             and sensitive_paths(("docs/auth/old.md", "docs/new-merge.md")) == ["docs/auth/old.md"], "old and new names checked")
