from __future__ import annotations

import re
from dataclasses import dataclass, field

from faker_kit_conflicts import BRANCH, FOLLOWUP_TIMEOUT_SECONDS, Facts, not_ours
from faker_kit_gh import Gh, Refused
from faker_kit_merge import Outcome, parse_checks
from faker_kit_reviews import instant

RED_WINDOW_SECONDS = FOLLOWUP_TIMEOUT_SECONDS
RESTED_WINDOW_SECONDS = 12 * 60
SETTLE_SECONDS = 10 * 60
BASE_EXCUSE_SECONDS = 60 * 60
CONTAINS_FIX = ("ahead", "identical")
SETTLING = "other checks of this head still run, so the follow-up waits for the whole list"
MAX_STEERS = 2
REPLACEMENT_SUFFIX = "-2"
UNIT_ID_CHARS = 64
MAX_NAMES = 5
NAME_CHARS = 60
UNSAFE_NAME = re.compile(r"[^A-Za-z0-9 ._/()+:-]")

NO_ACTION = "none"
STEER = "steer"
REPLACE = "replace"
TELL_OWNER = "tell-owner"
FIX_ACTION = "launch-fix"
FIX_UNIT_PREFIX = "fix-pr-"
MAIN_ACTION = "launch-main-fix"
MAIN_UNIT_PREFIX = "fix-main-"
UPDATE_ACTION = "update-branch"
REVIVE_ACTION = "revive"
MERGE_PARENTS = 2
LACKS_BASE = ("behind", "diverged")
RERUN_CONCLUSIONS = ("failure", "timed_out")


def fix_unit(number: int) -> str:
    return f"{FIX_UNIT_PREFIX}{number}"


def successor(unit: str, number: int) -> str | None:
    if unit.startswith(FIX_UNIT_PREFIX):
        return None
    again = f"{unit}{REPLACEMENT_SUFFIX}"
    return fix_unit(number) if unit.endswith(REPLACEMENT_SUFFIX) or len(again) > UNIT_ID_CHARS else again


def slug_of(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "checks"


def failed_run_ends(runs: list[dict]) -> list[float]:
    ends = [instant(run.get("completed_at")) for run in runs if run.get("status") == "completed" and parse_checks([run], [])[0].outcome is Outcome.FAILED]
    return [at for at in ends if at is not None]


def red_since(runs: list[dict], statuses: list[dict]) -> float | None:
    ends = failed_run_ends(runs) + [at for at in (instant(s.get("updated_at") or s.get("created_at")) for s in statuses if parse_checks([], [s])[0].outcome is Outcome.FAILED) if at is not None]
    return min(ends) if ends else None


def settling(runs: list[dict], statuses: list[dict], now: float) -> bool:
    if not any(check.outcome is Outcome.PENDING for check in parse_checks(runs, statuses)):
        return False
    known = failed_run_ends(runs)
    return bool(known) and now - min(known) < SETTLE_SECONDS


def window(followups: tuple[tuple[str, float], ...], head: str, rested_at: float | None) -> float:
    here = [at for sent, at in followups if sent == head]
    return RESTED_WINDOW_SECONDS if here and rested_at is not None and rested_at >= max(here) else RED_WINDOW_SECONDS


def decide(facts: Facts, next_unit: str | None, wait: float = RED_WINDOW_SECONDS) -> str:
    if not_ours(facts) is not None:
        return NO_ACTION
    here = [at for head, at in facts.followups if head == facts.head]
    if here:
        if facts.now - max(here) < wait:
            return NO_ACTION
        return REPLACE if next_unit else TELL_OWNER
    return TELL_OWNER if len(facts.followups) >= MAX_STEERS else STEER


def shown_names(runs: list[dict], statuses: list[dict], outcome: Outcome) -> list[str]:
    names = [check.name for check in parse_checks(runs, statuses) if check.outcome is outcome]
    return list(dict.fromkeys(UNSAFE_NAME.sub("?", " ".join(name.split()))[:NAME_CHARS] for name in names))


def failed_names(runs: list[dict], statuses: list[dict]) -> list[str]:
    return shown_names(runs, statuses, Outcome.FAILED)


def short(shown: list[str]) -> list[str]:
    more = len(shown) - MAX_NAMES
    return shown[:MAX_NAMES] + ([f"and {more} more"] if more > 0 else [])


def owner_line(facts: Facts, reason: str) -> str:
    head = f"PR #{facts.number}"
    if reason == "replaced":
        return f"{head} still has failing checks after the follow-up and no new push, and the pull request already had its fix session, head {facts.head}"
    if reason == "cap":
        return f"{head} has failing checks again after {MAX_STEERS} follow-ups, head {facts.head}"
    if reason == "no-session":
        return f"{head} has failing checks and its unit has no session to ask, head {facts.head}"
    return f"{head} has failing checks and the follow-up was not delivered, head {facts.head}"


def own_green_note(on_base: list[str], target: str) -> str:
    listed = ", ".join(on_base)
    return f" {target} fails {listed} too, but this branch must become green by itself: fix {listed} here and do not wait for {target}."


def followup_message(number: int, names: list[str], on_base: list[str], base: str, holds: bool) -> str:
    listed = ", ".join(names) or "its checks"
    target = base if BRANCH.match(base) else "the base branch"
    inherited = (f" Leave {', '.join(on_base)}: {target} fails it too and another unit fixes it there." if holds else own_green_note(on_base, target)) if on_base else ""
    return (f"PR #{number} has failing checks: {listed}. If {target} is ahead of your branch, merge it first (it may hold the fix). Read the failing logs, fix the cause on your existing branch, "
            f"run the same commands CI runs and push. If you cannot run the checks here, push the fix from the logs anyway and say what was not run. "
            f"Do not open a new pull request or branch.{inherited}")


def replace_line(facts: Facts, unit: str, next_unit: str, branch: str, names: list[str]) -> str:
    target = branch if BRANCH.match(branch) else "the pull request's branch"
    listed = ", ".join(names) or "its checks"
    reason = f"failing checks, no push after the follow-up; replaced by {next_unit}"
    return (f"PR #{facts.number} still fails {listed} on head {facts.head} after the follow-up and with no new push. "
            f"The kit never relaunches it (a second paid session); you replace it once, never while the first session can still push. "
            f"Run faker-kit loop close {unit} --as superseded --reason \"{reason}\", then faker-kit loop unit {next_unit} --title \"<the unit's title>\" --pr {facts.number}, "
            f"write its brief again (continue branch {target}, open no new pull request, name {listed}) and launch it")


def main_steps(unit: str, listed: str, target: str) -> str:
    return (f"Fix it once: run faker-kit loop unit {unit} --title \"<what the fix changes>\", write its brief (CHANGES: repository: make {listed} pass on {target}; "
            f"a new branch from {target}, its own pull request to {target}) "
            "and launch it with faker-kit launch. Launch one session for it, never one per pull request, and do not ask the owner. "
            "Every other line of this wake still stands: do each one too")


def main_line(number: int, unit: str, names: list[str], base: str) -> str:
    listed, target = ", ".join(names), base if BRANCH.match(base) else "the default branch"
    return (f"PR #{number} fails only what {target} fails too ({listed}), so its own session cannot fix it and every pull request stays red until {target} is green. "
            + main_steps(unit, listed, target))


def broken_line(number: int, unit: str, names: list[str], base: str, why: str) -> str:
    listed, target = ", ".join(names), base if BRANCH.match(base) else "the default branch"
    return (f"PR #{number} landed through the kit and broke {listed} on {target}, and the kit did not revert it ({why}), so every pull request stays red until {target} is green. "
            + main_steps(unit, listed, target))


def fix_line(number: int, head: str, unit: str, branch: str, names: list[str], on_base: list[str], base: str) -> str:
    target = branch if BRANCH.match(branch) else "the pull request's branch"
    listed = ", ".join(names) or "its checks"
    own = own_green_note(on_base, base if BRANCH.match(base) else "the base branch") if on_base else ""
    return (f"PR #{number} fails {listed} on head {head} and no unit card owns it.{own} Fix it on its own head, once: run faker-kit loop unit {unit} --title \"<what the fix changes>\" --pr {number}, "
            f"write its brief (CHANGES: repository: fix the failing checks of PR #{number}; continue branch {target}, open no new pull request, name {listed}) and launch it with faker-kit launch. "
            "Launch one session only (the same unit id is the same card, and launch refuses a card that already has a session or a launch claim), "
            "never merge, never open a second pull request, and do not ask the owner")


@dataclass(frozen=True)
class MainFix:
    unit: str
    heads: tuple[str, ...]
    session: bool

    @property
    def live(self) -> bool:
        return self.session or bool(self.heads)


@dataclass
class BaseRed:
    gh: Gh
    fix: MainFix | None
    reverting: dict[str, str] = field(default_factory=dict)
    failing: dict[str, frozenset[str]] = field(default_factory=dict)
    told: bool = False

    def also_failing(self, pull: dict, names: list[str]) -> list[str]:
        base = pull.get("base") or {}
        branch = str(base.get("ref") or "")
        if not names or not BRANCH.match(branch) or "/" in branch:
            return []
        if branch not in self.failing:
            try:
                self.failing[branch] = frozenset(failed_names(self.gh.check_runs(branch), self.gh.statuses(branch)))
            except Refused:
                self.failing[branch] = frozenset()
        return [name for name in names if name in self.failing[branch]]

    def reaches(self, head: str, fix_head: str) -> bool:
        try:
            return self.gh.compare_status(fix_head, head) in CONTAINS_FIX
        except Refused:
            return True

    def being_reverted(self, names: list[str]) -> bool:
        return bool(names) and all(name in self.reverting for name in names)

    def waits(self, pull: dict, inherited: list[str], runs: list[dict], statuses: list[dict], now: float) -> bool:
        if self.being_reverted(inherited):
            return True
        since = red_since(runs, statuses)
        if since is None or now - since >= BASE_EXCUSE_SECONDS:
            return False
        if self.fix is None:
            return True
        head = str((pull.get("head") or {}).get("sha") or "")
        return self.fix.live and not any(self.reaches(head, fix_head) for fix_head in self.fix.heads)

    def update(self, pull: dict, names: list[str], dry_run: bool) -> dict | None:
        number, head = int(pull["number"]), str((pull.get("head") or {}).get("sha") or "")
        branch = str((pull.get("base") or {}).get("ref") or "")
        if not names or not BRANCH.match(branch) or "/" in branch or self.also_failing(pull, names):
            return None
        row = {"pr": number, "head": head, "decision": UPDATE_ACTION, "action": "none", "failing": short(names)}
        try:
            start = self.gh.merge_base(branch, head)
            if not start or not set(names) <= set(failed_names(self.gh.check_runs(start), self.gh.statuses(start))):
                return None
            runs, statuses = self.gh.check_runs(branch), self.gh.statuses(branch)
            if set(names) & set(shown_names(runs, statuses, Outcome.PENDING)):
                return {**row, "reason": f"{branch} still runs the checks it failed when this branch started"}
            if not set(names) <= set(shown_names(runs, statuses, Outcome.PASSED)):
                return None
            if not dry_run:
                self.gh.update_branch(number, head)
        except Refused as err:
            return {**row, "reason": "its head just moved"} if "expected head sha" in str(err).lower() else None
        return {**row, "action": f"would {UPDATE_ACTION}" if dry_run else "updated", "reason": f"{branch} fixed these checks after this branch started, so {branch} was merged in"}

    def revive(self, pull: dict, shown: object, dry_run: bool) -> dict | None:
        number, head = int(pull["number"]), str((pull.get("head") or {}).get("sha") or "")
        branch = str((pull.get("base") or {}).get("ref") or "")
        row = {"pr": number, "head": head, "decision": REVIVE_ACTION, "action": "none", "failing": shown}
        try:
            if BRANCH.match(branch) and "/" not in branch and len(self.gh.commit(head).get("parents") or []) < MERGE_PARENTS and self.gh.compare_status(branch, head) in LACKS_BASE:
                if not dry_run:
                    self.gh.update_branch(number, head)
                return {**row, "action": f"would {UPDATE_ACTION}" if dry_run else "updated", "reason": f"{branch} moved on since this head, so {branch} was merged in before anyone is asked"}
        except Refused as err:
            if "expected head sha" in str(err).lower():
                return {**row, "reason": "its head just moved"}
        try:
            failed = [run for run in self.gh.head_runs(head) if run.get("conclusion") in RERUN_CONCLUSIONS and run.get("status") == "completed"]
            first = [int(run["id"]) for run in failed if run.get("run_attempt") == 1]
            for run in first if not dry_run else ():
                self.gh.rerun_failed_jobs(run)
        except Refused:
            return None
        return {**row, "action": "would rerun" if dry_run else "rerun", "reason": "its failed jobs run once more on the same head, because the failure may be flaky"} if first else None

    def fix_unit(self, branch: str, names: list[str]) -> tuple[str | None, str]:
        try:
            tip = slug_of(str(self.gh.commit(branch).get("sha") or ""))[:7]
        except Refused as err:
            return None, str(err)[:160]
        self.told = True
        return f"{MAIN_UNIT_PREFIX}{slug_of(names[0])}-{tip}", ""

    def row(self, pull: dict, names: list[str]) -> dict:
        number, branch = int(pull["number"]), str((pull.get("base") or {}).get("ref") or "")
        row = {"pr": number, "head": str((pull.get("head") or {}).get("sha") or ""), "decision": MAIN_ACTION, "action": "none", "failing": short(names)}
        taken = sorted({self.reverting[name] for name in names if name in self.reverting})
        if self.being_reverted(names):
            return {**row, "reason": f"only what {branch} fails too is red, and {taken[0]} takes out the change that broke it"}
        if self.fix or self.told:
            return {**row, "reason": f"only what {branch} fails too is red, and {self.fix.unit if self.fix else 'one new unit'} fixes it there"}
        unit, problem = self.fix_unit(branch, names)
        if unit is None:
            return {**row, "action": "unreadable", "reason": problem}
        return {**row, "action": MAIN_ACTION, "unit": unit, "line": main_line(number, unit, short(names), branch)}

    def broken(self, number: int, head: str, names: list[str], branch: str, why: str) -> dict:
        row = {"pr": number, "head": head, "decision": MAIN_ACTION, "action": "none", "failing": short(names)}
        if self.fix or self.told:
            return {**row, "reason": f"{self.fix.unit if self.fix else 'one new unit'} fixes it on {branch}"}
        unit, problem = self.fix_unit(branch, names)
        if unit is None:
            return {**row, "action": "unreadable", "reason": problem}
        return {**row, "action": MAIN_ACTION, "unit": unit, "line": broken_line(number, unit, short(names), branch, why)}
