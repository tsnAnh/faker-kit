from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from pathlib import Path

from faker_kit_merge import NOT_CI_WORKFLOWS, WORKFLOW_FOLDER, from_github_actions, glob_regex, token, workflow_path

KIT_OWNED = True

WATCH_SECONDS = 24 * 60 * 60
REVERT_SECONDS = 7 * 24 * 60 * 60
RERUN_START_SECONDS = 30 * 60
MAX_RECORDS = 200
MAX_STEPS = 12
MAX_NAMES = 3
REVERT_UNIT_PREFIX = "revert-"
REVERT_BRANCH_PREFIX = "revert-"
REVERT_TITLE_PREFIX = "Revert "
NOT_TEST = re.compile(r"deploy|release|publish|testflight|app-?store|play-?store|review|claude|codeql|dependabot|notari[sz]e|distribut", re.IGNORECASE)
UNSAFE_GLOBS = (
    "**/migrations/**", "**/migration/**", "**/migrate/**", "**/alembic/**", "**/*.sql",
    ".github/**", ".gitlab-ci.yml", ".circleci/**",
    "**/fastlane/**", "**/Fastfile", "**/Appfile", "**/Matchfile", "**/release/**", "**/releases/**", "**/release.*", "**/release-*", ".goreleaser*",
    "**/appstore/**", "**/app-store/**", "**/playstore/**", "**/play-store/**", "**/*.entitlements", "**/*.mobileprovision", "**/ExportOptions*.plist", "**/*.keystore", "**/*.jks",
)
UNSAFE = tuple(re.compile(glob_regex(glob).pattern, re.IGNORECASE) for glob in UNSAFE_GLOBS)


class Result(Enum):
    PASSED = "passed"
    FAILED = "failed"
    PENDING = "pending"
    VOID = "void"


class Phase(Enum):
    WATCHING = "watching"
    RERUN_INTENT = "rerun-intent"
    RERUNNING = "rerunning"
    REVERT_INTENT = "revert-intent"
    REVERTING = "reverting"
    TRACE = "trace"
    HANDOVER = "handover"


class Need(Enum):
    NONE = ""
    MERGE = "merge"
    PARENT = "parent"
    TIP = "tip"
    FILES = "files"
    REVERT = "revert"
    MAIN = "main"


class Act(Enum):
    NONE = ""
    RERUN = "rerun"
    REVERT = "revert"
    PREPARE = "prepare"
    TRACE = "trace"


class Did(Enum):
    NOTHING = ""
    DONE = "done"
    REFUSED = "refused"


class Pull(Enum):
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


@dataclass(frozen=True)
class Check:
    name: str
    result: Result
    test: bool
    run: int
    attempt: int


@dataclass(frozen=True)
class Tip:
    sha: str
    checks: tuple[Check, ...]
    later: tuple[str, ...] | None


@dataclass(frozen=True)
class Revert:
    number: int
    state: Pull


@dataclass(frozen=True)
class Main:
    unit: str
    passes: bool


@dataclass(frozen=True)
class Facts:
    merge: tuple[Check, ...] | None = None
    parent: tuple[Check, ...] | None = None
    tip: Tip | None = None
    files: tuple[str, ...] | None = None
    looked: bool = False
    revert: Revert | None = None
    main: Main | None = None
    did: Did = Did.NOTHING


@dataclass(frozen=True)
class Landing:
    repo: str
    pr: int
    unit: str
    title: str
    branch: str
    at: float
    merge_commit: str = ""
    parent: str = ""
    phase: Phase = Phase.WATCHING
    blamed: tuple[str, ...] = ()
    runs: tuple[int, ...] = ()
    asked_at: float = 0.0
    revert_at: float = 0.0
    revert_pr: int = 0
    prepared: bool = False
    note: str = ""

    @property
    def key(self) -> tuple[str, int]:
        return self.repo, self.pr

    def row(self) -> dict:
        return {**asdict(self), "phase": self.phase.value, "blamed": list(self.blamed), "runs": list(self.runs)}


@dataclass(frozen=True)
class Move:
    record: Landing | None
    need: Need = Need.NONE
    act: Act = Act.NONE
    note: str = ""


def parse_landing(row: dict) -> Landing:
    try:
        return Landing(str(row["repo"]), int(row["pr"]), str(row["unit"]), str(row["title"]), str(row["branch"]), float(row["at"]), str(row["merge_commit"]), str(row["parent"]),
                       Phase(row["phase"]), tuple(str(n) for n in row["blamed"]), tuple(int(n) for n in row["runs"]), float(row["asked_at"]), float(row["revert_at"]),
                       int(row["revert_pr"]), bool(row["prepared"]), str(row["note"]))
    except (KeyError, TypeError, ValueError) as err:
        raise ValueError(f"a landing record holds a value the kit never writes ({err})") from None


@dataclass
class Store:
    home: Path
    bot: str
    path: Path = field(init=False)

    def __post_init__(self) -> None:
        self.path = self.home / "aftermath" / f"{self.bot}.json"

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def read(self) -> list[Landing]:
        try:
            rows = json.loads(self.path.read_text()).get("landings", [])
        except (OSError, ValueError, AttributeError):
            return []
        found = []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict):
                with contextlib.suppress(ValueError):
                    found.append(parse_landing(row))
        return found

    def write(self, landings: list[Landing]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staged = self.path.with_name(f".{self.path.name}.{os.getpid()}")
        staged.touch(mode=0o600)
        staged.write_text(json.dumps({"version": 1, "landings": [item.row() for item in landings[-MAX_RECORDS:]]}, sort_keys=True))
        staged.replace(self.path)

    def add(self, landing: Landing) -> None:
        with self.locked():
            kept = [item for item in self.read() if item.key != landing.key]
            self.write([*kept, landing])

    def reverting(self) -> dict[str, str]:
        held = (Phase.REVERT_INTENT, Phase.REVERTING)
        return {name: revert_unit(item.pr) for item in self.read() if item.phase in held for name in item.blamed}


def revert_unit(pr: int) -> str:
    return f"{REVERT_UNIT_PREFIX}{pr}"


def unsafe_paths(files: tuple[str, ...]) -> list[str]:
    return sorted({name for name in files if any(rule.match(name) for rule in UNSAFE)})


def is_revert(landing: Landing) -> bool:
    return (landing.title.startswith(REVERT_TITLE_PREFIX) or landing.unit.startswith(REVERT_UNIT_PREFIX) or landing.branch.startswith(REVERT_BRANCH_PREFIX))


def real_test(flow: dict, name: str) -> bool:
    path = workflow_path(flow)
    return (flow.get("event") == "push" and path.startswith(WORKFLOW_FOLDER) and path not in NOT_CI_WORKFLOWS and isinstance(flow.get("id"), int)
            and not NOT_TEST.search(path.rsplit("/", 1)[-1]) and not NOT_TEST.search(name))


def result_of(row: dict) -> Result:
    if row.get("status") != "completed":
        return Result.PENDING
    conclusion = str(row.get("conclusion") or "").lower()
    return Result.PASSED if conclusion == "success" else Result.FAILED if conclusion in ("failure", "timed_out") else Result.VOID


WORST = (Result.PENDING, Result.FAILED, Result.VOID, Result.PASSED)


def classify(check_runs: list[dict], workflow_runs: list[dict]) -> tuple[Check, ...]:
    flows = {run["check_suite_id"]: run for run in workflow_runs if isinstance(run.get("check_suite_id"), int)}
    found: dict[str, Check] = {}
    for row in check_runs:
        name = str(row.get("name") or "?")
        flow = flows.get((row.get("check_suite") or {}).get("id"))
        test = flow is not None and from_github_actions(row) and real_test(flow, name)
        run = int(flow["id"]) if test and flow is not None else 0
        attempt = int(flow.get("run_attempt") or 1) if flow is not None else 1
        check = Check(name, result_of(row), test, run, attempt)
        held = found.get(name)
        found[name] = check if held is None or WORST.index(check.result) < WORST.index(held.result) else replace(held, test=held.test and check.test)
    return tuple(found.values())


def shown(names: tuple[str, ...] | list[str]) -> str:
    listed = ", ".join(token(name) for name in names[:MAX_NAMES])
    return listed + (f" and {len(names) - MAX_NAMES} more" if len(names) > MAX_NAMES else "")


def unsafe_reason(landing: Landing, files: tuple[str, ...], later: tuple[str, ...] | None) -> str:
    if is_revert(landing):
        return "it is itself a revert, and the kit never reverts a revert"
    touched = unsafe_paths(files)
    if touched:
        return f"it touches migration, release, store or CI files ({shown(touched)})"
    if later is None:
        return "the later commits on the default branch could not be compared with it"
    overlap = sorted(set(files) & set(later))
    if overlap:
        return f"a later landing changed the same files ({shown(overlap)})"
    return ""


def drop(why: str) -> Move:
    return Move(None, note=why)


def watching(landing: Landing, facts: Facts, now: float) -> Move:
    if now - landing.at > WATCH_SECONDS:
        return drop("the 24 hour watch ended with no proof")
    if facts.merge is None:
        return Move(landing, Need.MERGE)
    if not facts.merge:
        return Move(landing, note="no check reported on the merge commit yet")
    tests = tuple(check for check in facts.merge if check.test)
    if any(check.result is Result.PENDING for check in tests):
        return Move(landing, note="its checks still run")
    failed = {check.name for check in tests if check.result is Result.FAILED}
    if not failed:
        return drop("its checks passed" if tests else "no real test run reported on the merge commit")
    if facts.parent is None:
        return Move(landing, Need.PARENT)
    before = {check.name: check.result for check in facts.parent if check.test}
    blamed = tuple(sorted(name for name in failed if before.get(name) is Result.PASSED))
    if not blamed:
        if any(before.get(name) is Result.PENDING for name in failed):
            return Move(landing, note="its first parent's check still runs")
        return drop("its first parent does not pass the failing check, so the pull request is not proven to be the cause")
    runs = tuple(sorted({check.run for check in tests if check.name in blamed and check.result is Result.FAILED}))
    return Move(replace(landing, phase=Phase.RERUN_INTENT, blamed=blamed, runs=runs, asked_at=now), act=Act.RERUN, note="the failed jobs are run again once")


def rerun_intent(landing: Landing, facts: Facts, _now: float) -> Move:
    if facts.did is Did.DONE:
        return Move(replace(landing, phase=Phase.RERUNNING), note="the failed jobs were run again")
    if facts.did is Did.REFUSED:
        return drop("GitHub refused the rerun, so the failure is not proven")
    if facts.merge is None:
        return Move(landing, Need.MERGE)
    sent = any(check.test and check.name in landing.blamed and check.run in landing.runs and check.attempt >= 2 for check in facts.merge)
    return Move(replace(landing, phase=Phase.RERUNNING)) if sent else drop("the rerun request was never confirmed, so the failure is not proven")


def rerunning(landing: Landing, facts: Facts, now: float) -> Move:
    if now - landing.at > WATCH_SECONDS:
        return drop("the 24 hour watch ended with no proof")
    if facts.merge is None:
        return Move(landing, Need.MERGE)
    mine = [check for check in facts.merge if check.test and check.name in landing.blamed]
    if any(check.result is Result.PENDING for check in mine):
        return Move(landing, note="the rerun still runs")
    ran = [check for check in mine if check.attempt >= 2]
    if not ran:
        return drop("the rerun never started") if now - landing.asked_at > RERUN_START_SECONDS else Move(landing, note="the rerun has not started")
    again = tuple(sorted(check.name for check in ran if check.result is Result.FAILED))
    if not again:
        return drop("the failure did not come back on the rerun, so it was flaky")
    if facts.tip is None:
        return Move(landing, Need.TIP)
    newest = {check.name: check.result for check in facts.tip.checks if check.test}
    if any(newest.get(name) is Result.PENDING for name in again):
        return Move(landing, note="the newest commit still runs the check")
    if any(newest.get(name) is not Result.FAILED for name in again):
        return drop("the newest commit on the default branch no longer fails the check")
    if facts.files is None:
        return Move(landing, Need.FILES)
    why = unsafe_reason(landing, facts.files, facts.tip.later)
    if why:
        return Move(replace(landing, phase=Phase.HANDOVER, blamed=again, note=why), note=why)
    return Move(replace(landing, phase=Phase.REVERT_INTENT, blamed=again, revert_at=now), act=Act.REVERT, note="the revert pull request is requested from GitHub")


def settled_revert(landing: Landing, found: Revert) -> Move:
    if found.state is Pull.MERGED:
        return Move(replace(landing, phase=Phase.TRACE, revert_pr=found.number), act=Act.TRACE, note="the revert landed")
    if found.state is Pull.CLOSED:
        why = "the revert pull request was closed without merging"
        return Move(replace(landing, phase=Phase.HANDOVER, revert_pr=found.number, note=why), note=why)
    held = replace(landing, phase=Phase.REVERTING, revert_pr=found.number)
    return Move(held) if landing.prepared else Move(held, act=Act.PREPARE, note="the revert pull request gets its label and unit card")


def revert_intent(landing: Landing, facts: Facts, _now: float) -> Move:
    if not facts.looked:
        return Move(landing, Need.REVERT)
    if facts.revert is not None:
        return settled_revert(landing, facts.revert)
    if facts.did is Did.REFUSED:
        why = "GitHub could not revert the pull request cleanly"
        return Move(replace(landing, phase=Phase.HANDOVER, note=why), note=why)
    return Move(landing, act=Act.REVERT)


def reverting(landing: Landing, facts: Facts, now: float) -> Move:
    if now - landing.at > REVERT_SECONDS:
        return drop("the revert pull request stayed open for 7 days")
    if facts.did is Did.DONE and not landing.prepared:
        return Move(replace(landing, prepared=True))
    if facts.did is Did.REFUSED:
        return Move(landing, note="the revert pull request could not be prepared yet; the kit tries again")
    if not facts.looked:
        return Move(landing, Need.REVERT)
    if facts.revert is None:
        why = "the revert pull request is gone"
        return Move(replace(landing, phase=Phase.HANDOVER, note=why), note=why)
    return settled_revert(landing, facts.revert)


def tracing(landing: Landing, facts: Facts, now: float) -> Move:
    if facts.did is Did.DONE or now - landing.at > REVERT_SECONDS:
        return drop("the revert landed and the unit carries a trace of it")
    if facts.did is Did.REFUSED:
        return Move(landing, note="the unit card could not be marked yet; the kit tries again")
    return Move(landing, act=Act.TRACE)


def handing_over(landing: Landing, facts: Facts, now: float) -> Move:
    if now - landing.at > WATCH_SECONDS:
        return drop("the 24 hour watch ended")
    if facts.main is None:
        return Move(landing, Need.MAIN)
    if facts.main.unit:
        return drop(f"{facts.main.unit} already fixes it on the default branch")
    if facts.main.passes:
        return drop("the default branch passes the check again")
    return Move(landing, note=landing.note)


PHASES: dict[Phase, Callable[[Landing, Facts, float], Move]] = {
    Phase.WATCHING: watching, Phase.RERUN_INTENT: rerun_intent, Phase.RERUNNING: rerunning, Phase.REVERT_INTENT: revert_intent,
    Phase.REVERTING: reverting, Phase.TRACE: tracing, Phase.HANDOVER: handing_over,
}


def advance(landing: Landing, facts: Facts, now: float) -> Move:
    return PHASES[landing.phase](landing, facts, now)


def revert_line(landing: Landing, revert_url: str) -> str:
    unit = f" (unit {landing.unit})" if landing.unit else ""
    return (f"PR #{landing.pr}{unit} landed through the kit and broke {shown(landing.blamed)} on the default branch: it failed on its merge commit and on a rerun, passed on the commit before it "
            f"and still fails on the newest one. The kit opened the revert pull request {revert_url} and it lands through the normal gate. Tell the chief once, in one line, with message_agent; "
            f"tell the owner nothing. When it lands the change is out of main and {landing.unit or 'its unit'} needs another session")
