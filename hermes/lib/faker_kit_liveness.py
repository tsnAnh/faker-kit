from __future__ import annotations

import calendar
import re
import time
from dataclasses import dataclass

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
FINISHED_NO_OUTPUT = "finished_no_output"
CLASSES = (NO_PUSH, SILENT, REPLACE, FINISHED_NO_OUTPUT)
NO_OUTPUT = "no output"
FACTS = "GitHub facts: "
ACCOUNT = "Session account: "
OUTPUT_SEP = " || "
FACTS_CHARS = 330
ACCOUNT_CHARS = 330
STAMP = "%Y-%m-%dT%H:%M:%SZ"
PROBE_INTERVAL_SECONDS = 3 * 3600
PROBE_CLASSES = (NO_PUSH, SILENT, REPLACE)
PROBE_CHARS = 60_000
NOTE_CHARS = 600
MAX_QUESTIONS = 10
HEADING = re.compile(r"\A\s*(?:#{1,6}\s*|\*\*|__)?([A-Za-z][A-Za-z0-9 ,'/&()-]{1,70}?)\s*(?:\*\*|__)?\s*:?\s*(?:\*\*|__)?\s*\Z")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def stamp_time(text: object) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(text), STAMP)))
    except ValueError:
        return None


def stamp_of(moment: float) -> str:
    return time.strftime(STAMP, time.gmtime(moment))


def number(fields: dict[str, str], name: str) -> float | None:
    try:
        return float(fields[name])
    except (KeyError, ValueError):
        return None


def hours(seconds: float) -> str:
    return f"{max(seconds, 0) / 3600:.1f} h"


@dataclass(frozen=True)
class Flag:
    cls: str
    age: float
    pushed: float | None
    long: bool


def flag_of(fields: dict[str, str], steer_at: float | None, now: float, open_pr: bool = False) -> Flag | None:
    launched = number(fields, "Added")
    if launched is None:
        return None
    pushed = number(fields, "Pushed")
    if fields.get("Finished"):
        return Flag(FINISHED_NO_OUTPUT, now - launched, pushed, False) if fields.get("Output", "").startswith(FACTS + NO_OUTPUT) else None
    if open_pr and pushed is None:
        return None
    seen = [v for v in (pushed, number(fields, "Updated"), launched) if v is not None]
    if not fields.get("PRs") and pushed is None:
        if fields.get("Branch") in (UNATTRIBUTED, UNREADABLE) or now - launched < TIMEBOX_SECONDS:
            return None
        cls, age = NO_PUSH, now - launched
    elif now - max(seen) >= SILENCE_SECONDS and fields.get("Checks") != "pending":
        cls, age = SILENT, now - max(seen)
    else:
        return None
    if steer_at is not None and now - steer_at >= STEER_WINDOW_SECONDS and (pushed is None or pushed <= steer_at):
        cls = REPLACE
    return Flag(cls, age, pushed, now - (pushed or launched) >= STUCK_LONG_SECONDS)


def fix_text(flag: Flag, unit: str, session: str, steered: bool, has_pr: bool = False) -> str:
    if flag.cls == FINISHED_NO_OUTPUT:
        return (f"session unresponsive and nothing readable on GitHub; replace with a fresh brief: write a new brief, run faker-kit loop close {unit} --as superseded --reason TEXT, "
                "then launch it as a new unit; never a second session while the first can still push")
    if flag.cls == REPLACE:
        return (f"session unresponsive; replace with a fresh brief: write a new brief, run faker-kit loop close {unit} --as superseded --reason TEXT, then launch it as a new unit "
                "(one replacement per unit, logged by the close reason; a unit that already ends in -2 is the owner's decision: launch nothing); "
                "the kit never relaunches and a second session is never started while the first can still push")
    if has_pr:
        return (f"read-only: faker-kit session probe {unit} reads the session's own account (the kit runs it for you, at most every 3 hours, when GitHub shows nothing); "
                "a unit with a pull request is never steered by session steer, so if it stays silent replace it with a fresh brief")
    if steered:
        return "already steered once; the kit reports replace when nothing was pushed or posted within an hour of the steer"
    return f"steer once: faker-kit session steer {unit} --session {session}; if nothing is pushed or posted an hour later, replace it with a fresh brief"


def saw_text(flag: Flag, session: str, fields: dict[str, str]) -> str:
    last = f"last push {stamp_of(flag.pushed)}" if flag.pushed is not None else "last push none"
    probed = f", probe {stamp_of(float(fields['Probe']))}: {fields['Probe-note'][:120]}" if number(fields, "Probe") is not None and fields.get("Probe-note") else ""
    what = {NO_PUSH: "no pull request or branch commit since launch", SILENT: "no push or card change", REPLACE: "still no push since the steer",
            FINISHED_NO_OUTPUT: "finished with no output (inferred from GitHub only)"}[flag.cls]
    return f"{flag.cls}: {what} for {hours(flag.age)}, {last}{probed}, session {session}"


def compact_output(fields: dict[str, str]) -> str:
    facts = fields.get("Output", FACTS + NO_OUTPUT).split(OUTPUT_SEP, 1)[0].removeprefix(FACTS)
    return facts.split(" | ", 1)[0].split(" (", 1)[0]


def probe_due(fields: dict[str, str], steer_at: float | None, now: float) -> bool:
    flag = flag_of(fields, steer_at, now)
    probed = number(fields, "Probe")
    return flag is not None and flag.cls in PROBE_CLASSES and (probed is None or now - probed >= PROBE_INTERVAL_SECONDS)


@dataclass(frozen=True)
class Excerpt:
    state: str
    action: str
    questions: str
    skipped: str = ""


def clean_text(text: str) -> str:
    return CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))[:PROBE_CHARS]


def sections(text: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    name = ""
    for line in clean_text(text).split("\n"):
        head = HEADING.match(line) if line.strip() and len(line.strip()) <= 80 and (line.lstrip().startswith(("#", "**", "__")) or line.rstrip().endswith(":")) else None
        if head:
            name = head.group(1).strip().lower()
            found.setdefault(name, [])
        elif name and line.strip():
            found[name].append(line.rstrip())
    return found


def named(parts: dict[str, list[str]], *words: str) -> list[str]:
    return next((rows for name, rows in parts.items() if any(name.startswith(w) or w in name for w in words)), [])


def excerpt_of(text: str) -> Excerpt:
    parts = sections(text)
    state, progress = named(parts, "state"), named(parts, "progress")
    asked = named(parts, "open question")
    skipped = named(parts, "skipped", "not done")
    return Excerpt(" ".join(" ".join(state).split())[:240], " ".join((progress[-1:] or state[-1:] or [""])[0].split())[:160], "\n".join(asked), "\n".join(skipped))
