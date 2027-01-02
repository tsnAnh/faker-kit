from __future__ import annotations

import calendar
import time
from dataclasses import dataclass

from faker_kit_kanban import Header
from faker_kit_reports import BLOCKED, IDLE, IDLE_SECONDS, NEVER_STARTED_SECONDS, NONCE_FIELD, OPS_FIELD, QUIET_SECONDS, STATE_FIELD, Report
from faker_kit_review import REVIEW_KIND
from faker_kit_session_card import ci_followups, conflict_followups, steered_at, verify_followups

KIT_OWNED = True

TIMEBOX_SECONDS = 3 * 3600
SILENCE_SECONDS = 2 * 3600
STEER_WINDOW_SECONDS = 3600
STUCK_LONG_SECONDS = 24 * 3600
CHECKED_REFRESH_SECONDS = 3600
BRANCH_PREFIX = "claude/"
UNATTRIBUTED = "unattributed"
UNREADABLE = "unreadable"
NO_PUSH = "no_push"
SILENT = "silent_session"
REPLACE = "replace"
NEVER_STARTED = "never_started"
FINISHED_NO_OUTPUT = "finished_no_output"
PARKED = "parked_pr"
CLASSES = (NO_PUSH, SILENT, REPLACE, NEVER_STARTED, FINISHED_NO_OUTPUT, PARKED)

NO_OUTPUT = "no output"
FACTS = "GitHub facts: "
OUTPUT_SEP = " || "
FACTS_CHARS = 330
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def stamp_time(text: object) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(text), STAMP)))
    except ValueError:
        return None


def last_message_at(header: Header) -> float | None:
    sent = (steered_at(header), *(at for _, at in (*ci_followups(header), *conflict_followups(header), *verify_followups(header))))
    return max((at for at in map(stamp_time, sent) if at is not None), default=None)


def stamp_of(moment: float) -> str:
    return time.strftime(STAMP, time.gmtime(moment))


def number(fields: dict[str, str], name: str) -> float | None:
    try:
        return float(fields[name])
    except (KeyError, ValueError):
        return None


def launched_at(fields: dict[str, str]) -> float | None:
    started = number(fields, "Launch-at")
    return started if started is not None else number(fields, "Added")


def reported_state(fields: dict[str, str]) -> tuple[str, float] | None:
    name, _, stamp = fields.get(STATE_FIELD, "").partition(" ")
    moment = stamp_time(stamp)
    return (name, moment) if name and moment is not None else None


def hours(seconds: float) -> str:
    return f"{max(seconds, 0) / 3600:.1f} h"


def span(seconds: float) -> str:
    return f"{int(max(seconds, 0) // 60)} min" if seconds < SILENCE_SECONDS else hours(seconds)


@dataclass(frozen=True)
class Flag:
    cls: str
    age: float
    pushed: float | None
    long: bool
    quiet_since: float | None = None
    reports_only: bool = False


def quiet_flag(report: Report | None, launched: float, pushed: float | None, steer_at: float | None, now: float) -> Flag | None:
    since = report.quiet_since(now) if report is not None else None
    if report is None or since is None:
        return None
    steer_spent = steer_at is not None and now - steer_at >= STEER_WINDOW_SECONDS and (pushed is None or pushed <= steer_at)
    return Flag(REPLACE if report.unanswered or steer_spent else SILENT, now - report.heard_at, pushed, now - launched >= STUCK_LONG_SECONDS, since)


def still_since(fields: dict[str, str], told_at: float | None, report: Report | None) -> float | None:
    finished = stamp_time(fields.get("Finished", "").partition(" ")[0])
    if finished is None or fields.get("Checks") == "pending":
        return None
    heard = (report.at, report.heard_at) if report is not None else ()
    return max(at for at in (finished, number(fields, "Pushed"), told_at, *heard) if at is not None)


def finished_flag(fields: dict[str, str], launched: float, now: float, parkable: bool, told_at: float | None, report: Report | None) -> Flag | None:
    pushed = number(fields, "Pushed")
    if fields.get("Output", "").startswith(FACTS + NO_OUTPUT):
        return None if fields.get(OPS_FIELD) and not fields.get("PRs") else Flag(FINISHED_NO_OUTPUT, now - launched, pushed, False)
    since = still_since(fields, told_at, report) if parkable else None
    return Flag(PARKED, now - since, pushed, now - since >= STUCK_LONG_SECONDS) if since is not None and now - since >= QUIET_SECONDS else None


def flag_of(fields: dict[str, str], steer_at: float | None, now: float, open_pr: bool = False, report: Report | None = None, told_at: float | None = None,
            owner_waits: bool = False) -> Flag | None:
    launched = launched_at(fields)
    if launched is None:
        return None
    ops = bool(fields.get(OPS_FIELD)) and not fields.get("PRs")
    pushed = number(fields, "Pushed")
    if steer_at is not None and steer_at < launched:
        steer_at = None
    quiet = quiet_flag(report, launched, pushed, steer_at, now)
    if quiet is not None:
        return quiet
    if fields.get("Finished"):
        return finished_flag(fields, launched, now, open_pr and not owner_waits, told_at, report)
    if open_pr and pushed is None:
        return None
    reported = reported_state(fields)
    if reported is not None and reported[0] == BLOCKED:
        return None
    if fields.get(OPS_FIELD) == REVIEW_KIND:
        progress = max(v for v in (number(fields, "Updated"), launched, reported[1] if reported else None) if v is not None)
        if now - progress < SILENCE_SECONDS or now - launched < TIMEBOX_SECONDS:
            return None
        return Flag(SILENT, now - progress, None, now - launched >= STUCK_LONG_SECONDS, reports_only=True)
    seen = [v for v in (pushed, number(fields, "Updated"), launched, reported[1] if reported else None, report.heard_at if report is not None and report.beats else None) if v is not None]
    no_output = not fields.get("PRs") and pushed is None
    if no_output and reported is not None and reported[0] == IDLE and steer_at is not None and now - max(reported[1], steer_at) >= IDLE_SECONDS:
        return Flag(REPLACE, now - max(reported[1], steer_at), pushed, now - launched >= STUCK_LONG_SECONDS)
    if no_output and reported is not None and reported[0] == IDLE and fields.get("Backend") == "t3code" and now - reported[1] >= IDLE_SECONDS:
        return Flag(SILENT if ops else NO_PUSH, now - reported[1] if ops else now - launched, pushed, now - launched >= STUCK_LONG_SECONDS)
    if no_output:
        if fields.get("Branch") in (UNATTRIBUTED, UNREADABLE):
            return None
        if fields.get(NONCE_FIELD) and reported is None and now - launched >= NEVER_STARTED_SECONDS:
            cls, age = NEVER_STARTED, now - launched
        elif (now - max(seen) < SILENCE_SECONDS and reported is not None) or now - launched < TIMEBOX_SECONDS:
            return None
        else:
            cls, age = (SILENT, now - max(seen)) if ops else (NO_PUSH, now - launched)
    elif now - max(seen) >= SILENCE_SECONDS and fields.get("Checks") != "pending":
        cls, age = SILENT, now - max(seen)
    else:
        return None
    if steer_at is not None and now - steer_at >= STEER_WINDOW_SECONDS and (pushed is None or pushed <= steer_at):
        cls = REPLACE
    return Flag(cls, age, pushed, now - max(pushed or launched, launched) >= STUCK_LONG_SECONDS)


def fix_text(flag: Flag, unit: str, session: str, steered: bool, has_pr: bool = False, t3code: bool = False, ops: bool = False, local: bool = False) -> str:
    if local and flag.cls == PARKED:
        return (f"its session is over and a local agent takes no message: run faker-kit loop land --dry-run and faker-kit item list; what is still to do on unit {unit} goes in a new unit "
                "whose brief says FOLLOW-UP-TO: #<its pull request>; when only the owner can unblock it, say so to the chief once")
    if local and flag.cls != FINISHED_NO_OUTPUT:
        return (f"a local agent takes no message: give it time, or stop it with faker-kit loop close {unit} --as superseded --reason TEXT, which ends its session within a minute or two, "
                "then launch a fresh brief as a new unit; never move it to another agent, the cloud or T3 Code without the owner's word")
    if ops and flag.cls == SILENT:
        return (f"an ops, mockup or review unit has no pull request to wait for: read its session ({session}); when it finished, record "
                f"faker-kit loop thread {unit} --state completed, then close it with "
                f"printf '%s' \"<its report, a review's findings, or a mockup's final message>\" | faker-kit loop close {unit} --as verified --evidence -; "
                f"when it is stuck or gone, faker-kit loop close {unit} --as abandoned --reason \"<why>\"")
    if flag.cls == FINISHED_NO_OUTPUT:
        return (f"session unresponsive and nothing readable on GitHub; replace with a fresh brief: write a new brief, run faker-kit loop close {unit} --as superseded --reason TEXT, "
                "then launch it as a new unit; never a second session while the first can still push")
    if flag.cls == PARKED:
        return (f"its session is over, so nothing moves this pull request but you: run faker-kit loop land --dry-run and faker-kit item list, and do what they name for unit {unit} "
                f"(close a handled item, send a failed check, a conflict or review feedback to the session with faker-kit session followup {unit} --text-file <file>); "
                "when only the owner can unblock it, say so to the chief once, with what the owner must do; when it is not wanted any more, close it and say why")
    if flag.cls == REPLACE:
        return (f"session unresponsive; replace with a fresh brief: write a new brief, run faker-kit loop close {unit} --as superseded --reason TEXT, then launch it as a new unit "
                "(one replacement per unit, logged by the close reason; a unit that already ends in -2 is the owner's decision: launch nothing); "
                "the kit never relaunches and a second session is never started while the first can still push")
    if t3code:
        return (f"read its thread ({session}) with mcp__t3code__t3_thread_read: when its turn ended unfinished, ask it once with mcp__t3code__t3_thread_send for the pull request or the "
                f"closing summary, then record what you read with faker-kit loop thread {unit} --state running|completed|failed|interrupted")
    if has_pr:
        return (f"ask its session once where it stands with faker-kit session followup {unit} --text-file <file>; if nothing is pushed or posted an hour later, replace it with a fresh brief")
    if steered:
        return "already steered once; the kit reports replace when nothing was pushed or posted within an hour of the steer"
    return f"steer once: faker-kit session steer {unit} --session {session}; if nothing is pushed or posted an hour later, replace it with a fresh brief"


def saw_text(flag: Flag, session: str) -> str:
    if flag.reports_only:
        return f"{flag.cls}: no report progress for {hours(flag.age)}, session {session}"
    last = f"last push {stamp_of(flag.pushed)}" if flag.pushed is not None else "last push none"
    what = {NO_PUSH: "no pull request or branch commit since launch", SILENT: "no push or card change", REPLACE: "still no push since the steer",
            NEVER_STARTED: "the session never reported, so it may not have started",
            FINISHED_NO_OUTPUT: "finished with no output (inferred from GitHub only)",
            PARKED: "the session finished and its open pull request has not moved"}[flag.cls]
    if flag.quiet_since is not None:
        return f"{flag.cls}: no sign of life{' after it was already asked' if flag.cls == REPLACE else ''} for {span(flag.age)}, {last}, session {session}"
    return f"{flag.cls}: {what} for {hours(flag.age)}, {last}, session {session}"


def compact_output(fields: dict[str, str]) -> str:
    facts = fields.get("Output", FACTS + NO_OUTPUT).split(OUTPUT_SEP, 1)[0].removeprefix(FACTS)
    return facts.split(" | ", 1)[0].split(" (", 1)[0]
