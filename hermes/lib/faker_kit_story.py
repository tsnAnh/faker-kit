from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping
from dataclasses import dataclass

KIT_OWNED = True

RED, STUCK, GREEN, MERGED, DONE = "red", "stuck", "green", "merged", "done"
OWNER_DECIDES = "owner-decides"
MAIN_RED = "main-red"
MAIN_KEY_PREFIX = "main|"
TWO_WRITERS = "two-writers"
WRITERS_KEY_PREFIX = "writers|"
ITEM_STALLED = "item-stalled"
STALLED_KEY_PREFIX = "stalled|"
EVENTS = (RED, STUCK, GREEN, OWNER_DECIDES, MERGED, DONE)
ONCE_PER_PULL = (MERGED, DONE)
MESSAGE = "msg"
MAX_MESSAGES = 4
STUCK_IDLE_SECONDS = 90 * 60
START_WINDOW_SECONDS = 24 * 3600
MERGED_WINDOW_SECONDS = 24 * 3600
DONE_WINDOW_SECONDS = 24 * 3600
TITLE_CHARS = 80
CHIEF_ORIGIN, OWNER_ORIGIN = "chief", "owner"
TOLD_ORIGINS = (CHIEF_ORIGIN, OWNER_ORIGIN)
OPEN, CLOSED, MERGED_STATE = "open", "closed", "merged"
CI_RED, CI_GREEN, CI_OTHER = "red", "green", "other"
CI_STATES = (CI_RED, CI_GREEN, CI_OTHER)
PR_STATES = (OPEN, CLOSED, MERGED_STATE)
CI_WORDS = {"passed": "passed", "pending": "running", "running_over_limit": "running", "failed": "failed", "billing_blocked": "not started: billing",
            "never_started": "not started: no runner", "queued_over_threshold": "not started: no runner"}
CI_UNREAD = ""
DRAFT_REASON = "it is a draft waiting for the owner's review"
CI_NOTES = (CI_UNREAD, *dict.fromkeys(CI_WORDS.values()))


@dataclass(frozen=True)
class Seen:
    """One pull request of the owner's work as GitHub and the unit cards show it right now."""

    project: str
    number: int
    unit: str
    origin: str
    url: str
    state: str
    draft: bool
    ci: str
    failed: tuple[str, ...]
    idle: float | None
    merged_ago: float | None
    followup_ended: bool
    asked: bool
    owner_reason: str
    fixing: str
    jobs: tuple[int, ...]
    title: str
    ci_note: str
    finished_ago: float | None
    asks: tuple[str, ...]

    def row(self) -> dict:
        return {"project": self.project, "pr": self.number, "unit": self.unit, "origin": self.origin, "url": self.url, "state": self.state, "draft": self.draft, "ci": self.ci,
                "failed": list(self.failed), "idle": self.idle, "merged_ago": self.merged_ago, "followup_ended": self.followup_ended, "asked": self.asked,
                "owner_reason": self.owner_reason, "fixing": self.fixing, "jobs": list(self.jobs), "title": self.title, "ci_note": self.ci_note, "finished_ago": self.finished_ago,
                "asks": list(self.asks)}


def seen_of(row: object) -> Seen | None:
    if not isinstance(row, Mapping):
        return None
    texts = [row.get(name) for name in ("project", "unit", "origin", "url", "state", "ci", "fixing", "owner_reason", "title", "ci_note")]
    flags = [row.get(name) for name in ("draft", "followup_ended", "asked")]
    seconds = [row.get(name) for name in ("idle", "merged_ago", "finished_ago")]
    failed, jobs, asks = row.get("failed"), row.get("jobs"), row.get("asks")
    number = row.get("pr")
    if (not all(isinstance(text, str) for text in texts) or not all(isinstance(flag, bool) for flag in flags) or not isinstance(number, int) or isinstance(number, bool)
            or not all(value is None or (isinstance(value, int | float) and not isinstance(value, bool)) for value in seconds)
            or not isinstance(failed, list) or not all(isinstance(name, str) for name in failed)
            or not isinstance(jobs, list) or not all(isinstance(job, int) and not isinstance(job, bool) for job in jobs)
            or not isinstance(asks, list) or not all(isinstance(name, str) for name in asks)):
        return None
    project, unit, origin, url, state, ci, fixing, owner_reason, title, ci_note = (str(text) for text in texts)
    if state not in PR_STATES or ci not in CI_STATES or ci_note not in CI_NOTES:
        return None
    idle, merged_ago, finished_ago = (None if value is None else float(value) for value in seconds)
    draft, ended, asked = (bool(flag) for flag in flags)
    return Seen(project, number, unit, origin, url, state, draft, ci, tuple(str(name) for name in failed), idle, merged_ago, ended, asked, owner_reason, fixing, tuple(jobs),
                title, ci_note, finished_ago, tuple(str(name) for name in asks))


def key(scope: str, event: str, phase: int | None = None) -> str:
    return f"{scope}|{event}|{'' if phase is None else phase}"


@dataclass(frozen=True)
class Story:
    events: tuple[str, ...]
    keys: tuple[str, ...]


def phase_of(scope: str, told: Collection[str]) -> int:
    return 1 + sum(1 for held in told if held.startswith(f"{scope}|{GREEN}|"))


def messages_of(scope: str, told: Collection[str]) -> int:
    return sum(1 for held in told if held.startswith(f"{scope}|{MESSAGE}|"))


def owner_key(seen: Seen, scope: str) -> str:
    return f"{scope}|{OWNER_DECIDES}|{hashlib.sha256(seen.owner_reason.encode()).hexdigest()[:12]}"


def stuck_now(seen: Seen) -> bool:
    return not seen.asked and (seen.followup_ended or (seen.idle is not None and seen.idle >= STUCK_IDLE_SECONDS))


def started_recently(seen: Seen) -> bool:
    return seen.idle is not None and seen.idle <= START_WINDOW_SECONDS


def merged_now(seen: Seen) -> bool:
    return seen.origin == OWNER_ORIGIN and seen.merged_ago is not None and seen.merged_ago <= MERGED_WINDOW_SECONDS


def ci_words(kind: str, running: bool) -> str:
    return CI_WORDS["pending"] if kind == "failed" and running else CI_WORDS.get(kind, CI_UNREAD)


def done_now(seen: Seen) -> bool:
    return seen.finished_ago is not None and seen.finished_ago <= DONE_WINDOW_SECONDS


def open_events(seen: Seen, scope: str, told: Collection[str]) -> list[str]:
    done = [DONE] if done_now(seen) and key(scope, DONE) not in told else []
    return done + ci_events(seen, scope, told)


def draft_events(seen: Seen, scope: str, told: Collection[str]) -> list[str]:
    if not done_now(seen):
        return []
    return ([DONE] if key(scope, DONE) not in told else []) + ([OWNER_DECIDES] if seen.owner_reason and owner_key(seen, scope) not in told else [])


def ci_events(seen: Seen, scope: str, told: Collection[str]) -> list[str]:
    phase = phase_of(scope, told)
    red_told = key(scope, RED, phase) in told
    if seen.ci == CI_RED:
        found = [RED] if not red_told and started_recently(seen) else []
        if (red_told or found) and stuck_now(seen) and key(scope, STUCK, phase) not in told:
            found.append(STUCK)
        return found
    if seen.ci != CI_GREEN:
        return []
    return ([GREEN] if red_told and key(scope, GREEN, phase) not in told else []) + ([OWNER_DECIDES] if seen.owner_reason and owner_key(seen, scope) not in told else [])


def decide(seen: Seen, scope: str, told: Collection[str]) -> Story | None:
    """What the owner has not heard about this pull request yet, as at most one message. `told` holds every key already handed to the chief."""
    if seen.origin not in TOLD_ORIGINS:
        return None
    if seen.state == MERGED_STATE:
        events = [MERGED] if merged_now(seen) and key(scope, MERGED) not in told else []
    elif seen.state == OPEN:
        events = draft_events(seen, scope, told) if seen.draft else open_events(seen, scope, told)
    else:
        events = []
    if messages_of(scope, told) >= MAX_MESSAGES:
        events = [event for event in events if event == OWNER_DECIDES]
    if not events:
        return None
    phase = phase_of(scope, told)
    keys = [owner_key(seen, scope) if event == OWNER_DECIDES else key(scope, event, None if event in ONCE_PER_PULL else phase) for event in events]
    return Story(tuple(events), (*keys, key(scope, MESSAGE, messages_of(scope, told) + 1)))
