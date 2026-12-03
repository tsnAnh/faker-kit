from __future__ import annotations

import re

from faker_kit_conflicts import BRANCH, FOLLOWUP_TIMEOUT_SECONDS, Facts, not_ours
from faker_kit_merge import Outcome, parse_checks

RED_WINDOW_SECONDS = FOLLOWUP_TIMEOUT_SECONDS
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


def decide(facts: Facts, replacement: bool) -> str:
    if not_ours(facts) is not None:
        return NO_ACTION
    here = [at for head, at in facts.followups if head == facts.head]
    if here:
        if facts.now - max(here) < RED_WINDOW_SECONDS:
            return NO_ACTION
        return TELL_OWNER if replacement or len(facts.unit or "") + len(REPLACEMENT_SUFFIX) > UNIT_ID_CHARS else REPLACE
    return TELL_OWNER if len(facts.followups) >= MAX_STEERS else STEER


def failed_checks(runs: list[dict], statuses: list[dict]) -> list[str]:
    names = [check.name for check in parse_checks(runs, statuses) if check.outcome is Outcome.FAILED]
    cleaned = [UNSAFE_NAME.sub("?", " ".join(name.split()))[:NAME_CHARS] for name in names]
    shown = list(dict.fromkeys(cleaned))
    more = len(shown) - MAX_NAMES
    return shown[:MAX_NAMES] + ([f"and {more} more"] if more > 0 else [])


def owner_line(facts: Facts, reason: str) -> str:
    head = f"PR #{facts.number}"
    if reason == "replaced":
        return f"{head} still has failing checks after the follow-up and no new push in {RED_WINDOW_SECONDS // 60} minutes, and this unit is already a replacement, head {facts.head}"
    if reason == "cap":
        return f"{head} has failing checks again after {MAX_STEERS} follow-ups, head {facts.head}"
    if reason == "no-session":
        return f"{head} has failing checks and its unit has no session to ask, head {facts.head}"
    return f"{head} has failing checks and the follow-up was not delivered, head {facts.head}"


def followup_message(number: int, names: list[str]) -> str:
    listed = ", ".join(names) or "its checks"
    return (f"PR #{number} has failing checks: {listed}. Read the failing logs, fix the cause on your existing branch, rerun the checks you ran and push. "
            "Do not open a new pull request or branch.")


def replace_line(facts: Facts, unit: str, branch: str, names: list[str]) -> str:
    target = branch if BRANCH.match(branch) else "the pull request's branch"
    listed = ", ".join(names) or "its checks"
    reason = f"failing checks, no push after the follow-up; replaced by {unit}{REPLACEMENT_SUFFIX}"
    return (f"PR #{facts.number} still fails {listed} on head {facts.head}, {RED_WINDOW_SECONDS // 60} minutes after the follow-up and with no new push. "
            f"The kit never relaunches it (a second paid session); you replace it once, never while the first session can still push. "
            f"Run faker-kit loop close {unit} --as superseded --reason \"{reason}\", then faker-kit loop unit {unit}{REPLACEMENT_SUFFIX} --title \"<the unit's title>\", "
            f"write its brief again (continue branch {target}, open no new pull request, name {listed}) and launch it; a second replacement needs the owner")


FIX_ACTION = "launch-fix"
FIX_UNIT_PREFIX = "fix-pr-"
HEAD_CHARS = 7


def fix_unit(number: int, head: str) -> str:
    return f"{FIX_UNIT_PREFIX}{number}-{head[:HEAD_CHARS]}"


def fix_line(number: int, head: str, unit: str, branch: str, names: list[str]) -> str:
    target = branch if BRANCH.match(branch) else "the pull request's branch"
    listed = ", ".join(names) or "its checks"
    return (f"PR #{number} fails {listed} on head {head} and no unit card owns it. Fix it on its own head, once: run faker-kit loop unit {unit} --title \"<what the fix changes>\" --pr {number}, "
            f"write its brief (CHANGES: repository: fix the failing checks of PR #{number}; continue branch {target}, open no new pull request, name {listed}) and launch it with faker-kit launch. "
            "Launch one session only (the launch refuses a second while a card or claim for the pull request exists), never merge, never open a second pull request, and do not ask the owner")
