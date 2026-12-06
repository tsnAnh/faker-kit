from __future__ import annotations

import importlib
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

SHA = "a" * 40


def landing_docs_scenario(run: Run) -> None:
    landing = importlib.import_module("faker_kit_landing")

    def verdict(*files: str) -> object:
        facts = landing.Facts(SHA, "alice", "kit-machine", 10, 5, len(files), tuple(files), "p", (), {}, 0, None, True)
        return landing.landing_verdict(facts)

    def lands(*files: str) -> bool:
        return isinstance(verdict(*files), landing.Land)

    waiting = [
        ("a docs page under a sensitive directory", ("docs/auth/overview.md",)),
        ("a docs page with a sensitive name", ("docs/security.md",)),
        ("a docs page in migrations", ("docs/migrations/plan.md",)),
        ("a docs page in a guard directory", ("docs/guard/how-to.md",)),
        ("a rename out of a sensitive docs path", ("docs/overview.md", "docs/auth/overview.md")),
        ("python named merge", ("hermes/lib/merge.py",)),
        ("python named guard", ("src/guard.py",)),
        ("python named landing", ("docs/landing.py",)),
        ("a non-markdown file under docs", ("docs/merge.txt",)),
        ("a markdown file outside docs", ("notes/merge-a-pull-request.md",)),
        ("a markdown file named merge at the root", ("merge.md",)),
    ]
    run.step("landing docs: a markdown page under docs/ named merge, landing or guard is not sensitive and lands by itself",
             lands("docs/how-to/merge-a-pull-request.md") and lands("docs/landing-page.md", "docs/guard-rails.md", "docs/a/b/merge.md")
             and lands("docs/how-to/merge-a-pull-request.md", "src/util.py"),
             json.dumps(landing.sensitive_paths(("docs/how-to/merge-a-pull-request.md", "docs/landing-page.md"))))
    held = {name: [type(verdict(*files)).__name__, landing.sensitive_paths(files)] for name, files in waiting if lands(*files)}
    run.step("landing docs: every other sensitive path, renames and python files named merge, guard or landing stay sensitive and wait for an approval",
             not held and landing.sensitive_paths(("docs/overview.md", "docs/auth/overview.md")) == ["docs/auth/overview.md"], json.dumps(held))
