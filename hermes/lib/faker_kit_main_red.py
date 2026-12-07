from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass

import faker_kit_ci_red as red
from faker_kit_conflicts import BRANCH
from faker_kit_gh import Gh, Refused
from faker_kit_merge import PASSING_CONCLUSIONS, CiState
from faker_kit_story import MAIN_KEY_PREFIX

KIT_OWNED = True

OPEN_PREFIX = "main:"
SHA = re.compile(r"\A[0-9a-f]{40}\Z")
GITHUB_URL = re.compile(r"\Ahttps://github\.com/[A-Za-z0-9._/-]{1,200}\Z")
CiRead = Callable[[str, list[dict], list[dict]], CiState]


@dataclass(frozen=True)
class MainRed:
    branch: str
    head: str
    names: tuple[str, ...]
    url: str

    @property
    def cause(self) -> str:
        return hashlib.sha256("\n".join(sorted(self.names)).encode()).hexdigest()[:12]

    def shown(self) -> list[str]:
        return red.short(list(self.names))


def key_of(project: str, found: MainRed) -> str:
    return f"{MAIN_KEY_PREFIX}{project}|{found.cause}"


def link(candidates: list[object], fallback: str) -> str:
    return next((url for url in candidates if isinstance(url, str) and GITHUB_URL.match(url)), fallback)


def read(gh: Gh, ci_state: CiRead, now: float) -> MainRed | None:
    branch = gh.default_branch()
    head = str(gh.commit(branch).get("sha") or "")
    if not BRANCH.match(branch) or not SHA.match(head):
        raise Refused(f"GitHub reports no newest commit of the default branch {branch or '(none)'}")
    runs, statuses = gh.check_runs(head), gh.statuses(head)
    names = tuple(red.failed_names(runs, statuses))
    if not names or ci_state(head, runs, statuses).kind != "failed" or red.settling(runs, statuses, now):
        return None
    broken = [run for run in runs if run.get("status") == "completed" and str(run.get("conclusion") or "").lower() not in PASSING_CONCLUSIONS]
    urls: list[object] = [value for run in broken for value in (run.get("html_url"), run.get("details_url"))]
    urls += [status.get("target_url") for status in statuses if str(status.get("state") or "").lower() not in ("success", "pending")]
    return MainRed(branch, head, names, link(urls, f"https://github.com/{gh.repo}/commit/{head}/checks"))


def sentence(repo: str, found: MainRed) -> str:
    return f"{repo} {found.branch} is red at {found.head[:7]}: {', '.join(found.shown())} failed ({found.url})"


def wake_line(repo: str, found: MainRed, unit: str) -> str:
    listed = ", ".join(found.shown())
    return (f"{sentence(repo, found)}, so every pull request stays red until {found.branch} is green. "
            + red.main_steps(unit, listed, found.branch))


def act(base: red.BaseRed, repo: str, found: MainRed) -> dict:
    row = {"pr": 0, "head": found.head, "decision": red.MAIN_ACTION, "action": "none", "failing": found.shown(), "cause": found.cause}
    names = list(found.names)
    if base.being_reverted(names):
        return {**row, "reason": f"{found.branch} is red only where a revert pull request takes the change out"}
    if base.fix or base.told:
        return {**row, "reason": f"{base.fix.unit if base.fix else 'one new unit'} fixes it on {found.branch}"}
    unit, problem = base.fix_unit(found.branch, names)
    if unit is None:
        return {**row, "action": "unreadable", "reason": problem}
    return {**row, "action": red.MAIN_ACTION, "unit": unit, "line": wake_line(repo, found, unit)}
