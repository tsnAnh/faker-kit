from __future__ import annotations

import contextlib
import fcntl
import hashlib
import itertools
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from faker_kit_cron_list import StoreUnreadable, stored_last_run
from faker_kit_gh import Gh, Refused, stamp_of
from faker_kit_reports import VERIFY_SUFFIX, SessionReports

FOLDER = "canary"
STATE_FILE = "state.json"
JOB = "faker-kit-canary"
VERSION = 1
FILE = "canary.txt"
KEEP_DAYS = 30
IDLE = "idle"
ASKED, LAUNCHED, REPORTED, OPENED, MERGED = "asked", "launched", "reported", "opened", "merged"
STAGES = (ASKED, LAUNCHED, REPORTED, OPENED, MERGED)
MINUTE = 60
ANSWERED = "answered"
ANSWER_SECONDS = 30 * MINUTE
DEADLINE_SECONDS = {ASKED: 30 * MINUTE, LAUNCHED: 30 * MINUTE, REPORTED: 60 * MINUTE, OPENED: 90 * MINUTE}
ANSWER_SHAPE = "[message_agent outcome from %Outcome: @{bot} answered.%"
CHAT_READ_SECONDS = 5
TASK_PREFIX = "Canary task for project"
FAULT_PREFIX = "Canary fault:"
MISSING = {
    LAUNCHED: "the project bot started no coding session for the task",
    ANSWERED: "the project bot's answer did not reach the chief of staff",
    REPORTED: "the coding session reported nothing to the kit",
    OPENED: "the coding session opened no pull request",
    MERGED: "the pull request was not verified and merged",
}


@dataclass(frozen=True)
class Plan:
    bot: str
    project: str
    repo: str
    at: str


@dataclass(frozen=True)
class Seen:
    launched_at: float | None = None
    reported_at: float | None = None
    answered_at: float | None = None
    unit: str | None = None
    pr: int | None = None
    pr_url: str | None = None
    opened_at: float | None = None
    landed_at: float | None = None


class World(Protocol):
    def seen(self, line: str, asked_at: float) -> Seen: ...

    def quota_held(self) -> bool: ...

    def turn_failed(self, since: float) -> bool: ...


@dataclass
class Record:
    stage: str = IDLE
    day: str = ""
    skip: str = ""
    key: str = ""
    bot: str = ""
    entered: dict[str, float] = field(default_factory=dict)
    answered: float | None = None
    told_at: float = 0.0
    unit: str | None = None
    pr: int | None = None
    pr_url: str | None = None
    history: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Said:
    kind: str | None = None
    text: str = ""
    stage: str = IDLE


def next_stage(stage: str) -> str:
    return STAGES[STAGES.index(stage) + 1]


def day_of(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d")


def clock_of(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%H:%M")


def key_for(day: str, repo: str) -> str:
    return "c" + hashlib.sha256(f"{day}\n{repo}".encode()).hexdigest()[:7]


def line_for(day: str, key: str) -> str:
    return f"{day} {key}"


def durations(entered: dict[str, float], answered: float | None = None) -> dict[str, int]:
    steps = {stage: round(entered[stage] - entered[before]) for before, stage in itertools.pairwise(STAGES) if stage in entered and before in entered}
    return {**steps, **({ANSWERED: round(answered - entered[ASKED])} if answered is not None and ASKED in entered else {})}


def parse_record(data: object) -> Record:
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise Refused("the canary state is not in the expected shape; move canary/state.json aside and the next tick starts fresh")
    entered = data.get("entered")
    history = data.get("history")
    pr = data.get("pr")
    stage = data.get("stage")
    if (stage != IDLE and stage not in STAGES) or not isinstance(entered, dict) or not isinstance(history, list):
        raise Refused("the canary state is not in the expected shape; move canary/state.json aside and the next tick starts fresh")
    text = {name: str(data.get(name) or "") for name in ("day", "skip", "key", "bot")}
    told_at, answered = data.get("told_at"), data.get("answered")
    return Record(stage=stage, **text, told_at=float(told_at) if isinstance(told_at, (int, float)) else 0.0,
                  entered={str(k): float(v) for k, v in entered.items() if k in STAGES and isinstance(v, (int, float))},
                  answered=float(answered) if isinstance(answered, (int, float)) else None,
                  unit=str(data["unit"]) if data.get("unit") else None, pr=pr if isinstance(pr, int) and not isinstance(pr, bool) else None,
                  pr_url=str(data["pr_url"]) if data.get("pr_url") else None, history=[row for row in history if isinstance(row, dict)])


def record_fields(record: Record) -> dict[str, object]:
    return {"version": VERSION, "stage": record.stage, "day": record.day, "skip": record.skip, "key": record.key, "bot": record.bot, "entered": record.entered,
            "answered": record.answered, "told_at": record.told_at, "unit": record.unit, "pr": record.pr, "pr_url": record.pr_url, "history": record.history}


def clamp(stamp: float, low: float, high: float) -> float:
    return max(low, min(stamp, high))


class Canary:
    def __init__(self, home: Path, plan: Plan, world: World, now: Callable[[], float]) -> None:
        self.folder = home / FOLDER
        self.plan, self.world, self.now = plan, world, now

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.folder / f"{STATE_FILE}.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def read(self) -> Record:
        try:
            data = json.loads((self.folder / STATE_FILE).read_text())
        except FileNotFoundError:
            return Record()
        except (OSError, ValueError):
            raise Refused("the canary state cannot be read; move canary/state.json aside and the next tick starts fresh") from None
        return parse_record(data)

    def write(self, record: Record) -> None:
        target = self.folder / STATE_FILE
        temp = target.with_name(f".{target.name}.{os.getpid()}")
        try:
            with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
                out.write(json.dumps(record_fields(record), sort_keys=True))
                out.flush()
                os.fsync(out.fileno())
            temp.replace(target)
        except OSError:
            with contextlib.suppress(OSError):
                temp.unlink()
            raise

    def tick(self) -> Said:
        with self.locked():
            record = self.read()
            now = self.now()
            if record.bot != self.plan.bot and record.stage != IDLE:
                record = Record(day=record.day, history=record.history)
            said = self.advance(record, now) if record.stage != IDLE else self.start(record, now)
            record.bot = self.plan.bot
            self.write(record)
            return said

    def due(self, record: Record, now: float) -> bool:
        today = day_of(now)
        return today not in (record.day, record.skip) and clock_of(now) >= self.plan.at

    def start(self, record: Record, now: float) -> Said:
        if not self.due(record, now):
            return Said()
        today = day_of(now)
        if self.world.quota_held():
            record.skip = today
            return Said()
        record.stage, record.day, record.key = ASKED, today, key_for(today, self.plan.repo)
        record.entered, record.answered, record.told_at, record.unit, record.pr, record.pr_url = {ASKED: now}, None, now, None, None, None
        return Said("task", self.task(record), ASKED)

    def task(self, record: Record) -> str:
        return (f"{TASK_PREFIX} {self.plan.project} (bot {self.plan.bot}, repository {self.plan.repo}).\n"
                f"Set the whole content of {FILE} in the repository root to the single line `{line_for(record.day, record.key)}`. Change nothing else.\n"
                "What it should do: that file holds exactly that line. Platforms: none. Users: none. Failure behaviour: none.")

    def advance(self, record: Record, now: float) -> Said:
        asked = record.entered[ASKED]
        seen = self.world.seen(line_for(record.day, record.key), asked)
        record.unit, record.pr, record.pr_url = seen.unit or record.unit, seen.pr or record.pr, seen.pr_url or record.pr_url
        self.progress(record, seen, now)
        if record.stage == MERGED and record.answered is not None:
            self.settle(record, now, None)
            return Said()
        late = self.late(record, now)
        if late is not None:
            missing, waited, limit = late
            said = Said("fault", self.fault(record, missing, waited, limit, seen), missing)
            self.settle(record, now, missing)
            return said
        if record.stage == ASKED and self.world.turn_failed(record.told_at or asked):
            record.told_at = now
            return Said("task", self.task(record), ASKED)
        return Said()

    @staticmethod
    def late(record: Record, now: float) -> tuple[str, float, int] | None:
        waited = now - record.entered[record.stage]
        if record.stage in DEADLINE_SECONDS and waited > DEADLINE_SECONDS[record.stage]:
            return next_stage(record.stage), waited, DEADLINE_SECONDS[record.stage]
        waited = now - record.entered.get(LAUNCHED, now)
        return (ANSWERED, waited, ANSWER_SECONDS) if record.answered is None and waited > ANSWER_SECONDS else None

    def progress(self, record: Record, seen: Seen, now: float) -> None:
        record.answered = record.answered or seen.answered_at
        for stage, at in ((LAUNCHED, seen.launched_at), (REPORTED, seen.reported_at), (OPENED, seen.opened_at), (MERGED, seen.landed_at)):
            if record.stage != STAGES[STAGES.index(stage) - 1] or at is None:
                continue
            record.stage = stage
            record.entered[stage] = clamp(at, record.entered[STAGES[STAGES.index(stage) - 1]], now)

    def settle(self, record: Record, now: float, failed: str | None) -> None:
        row = {"day": record.day, "key": record.key, "ok": failed is None, "failed_stage": failed, "durations": durations(record.entered, record.answered)}
        cutoff = day_of((datetime.fromtimestamp(now) - timedelta(days=KEEP_DAYS)).timestamp())
        record.history = [*[old for old in record.history if str(old.get("day", "")) > cutoff], row]
        record.stage, record.entered = IDLE, {}

    def fault(self, record: Record, missing: str, waited: float, limit: int, seen: Seen) -> str:
        link = seen.pr_url or record.pr_url or f"https://github.com/{self.plan.repo}"
        return (f"{FAULT_PREFIX} the daily check of the coding flow for project {self.plan.project} failed at the `{missing}` step: {MISSING[missing]} "
                f"within {limit // MINUTE} minutes (waited {round(waited / MINUTE)} minutes). {link}")

    def view(self) -> dict:
        record = self.read()
        return {"configured": True, "bot": self.plan.bot, "project": self.plan.project, "repo": self.plan.repo, "at": self.plan.at, "stage": record.stage, "day": record.day,
                "key": record.key or None, "unit": record.unit, "pr": record.pr, "entered": record.entered, "durations": durations(record.entered, record.answered),
                "deadline_seconds": DEADLINE_SECONDS, "history": record.history}


def turn_failed(jobs_file: Path, since: float) -> bool:
    try:
        last = stored_last_run(jobs_file, JOB)
    except StoreUnreadable:
        return False
    ran = stamp_of(last.at) if last is not None else None
    return last is not None and ran is not None and ran > since and not last.finished


def quota_held(profiles: list[Path], moment: float) -> bool:
    for home in profiles:
        try:
            data = json.loads((home / "cron" / "jobs.json").read_text())
        except (OSError, ValueError):
            continue
        jobs = data.get("jobs") if isinstance(data, dict) else data
        for job in jobs if isinstance(jobs, list) else []:
            until = stamp_of(job.get("quota_hold_until")) if isinstance(job, dict) else None
            if until is not None and until > moment:
                return True
    return False


def answer_reached(chat: Path, bot: str, since: float) -> float | None:
    if not chat.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"file:{chat}?mode=ro", uri=True, timeout=CHAT_READ_SECONDS)) as store:
            found = store.execute("SELECT MIN(timestamp) FROM messages WHERE role = 'user' AND timestamp >= ? AND content LIKE ?", (since, ANSWER_SHAPE.format(bot=bot))).fetchone()
    except sqlite3.Error as err:
        raise Refused(f"the chief of staff's chat cannot be read ({err})") from None
    return float(found[0]) if found[0] is not None else None


class GithubWorld:
    def __init__(self, gh: Gh, reports: SessionReports, quota_held: Callable[[], bool], turn_failed: Callable[[float], bool], answered: Callable[[float], float | None]) -> None:
        self.gh, self.reports, self.held, self.failed, self.answered = gh, reports, quota_held, turn_failed, answered

    def quota_held(self) -> bool:
        return self.held()

    def turn_failed(self, since: float) -> bool:
        return self.failed(since)

    def seen(self, line: str, asked_at: float) -> Seen:
        reports, unreadable = self.reports.history(asked_at)
        launched = sorted((r for r in reports if r.launched >= asked_at and not r.unit.endswith(VERIFY_SUFFIX)), key=lambda r: r.launched)
        report = launched[0] if launched else None
        reported = report.effective if report is not None else None
        torn = [path for path in unreadable if not path.stem.endswith(VERIFY_SUFFIX)]
        if torn and reported is None:
            raise Refused(f"the coding session's record {torn[0]} cannot be read; move it aside and the next tick goes on")
        found = self.pulls_since(asked_at)
        pull = found[0] if found else None
        merged = stamp_of(pull.get("merged_at")) if pull else None
        return Seen(report.launched if report else None, (report.first_at or reported[2]) if report and reported else None, self.answered(asked_at), report.unit if report else None,
                    int(pull["number"]) if pull else None, str(pull.get("html_url") or "") or None if pull else None,
                    stamp_of(pull.get("created_at")) if pull else None, merged if merged is not None and self.landed(self.gh.default_branch(), line) else None)

    def pulls_since(self, asked_at: float) -> list[dict]:
        rows = self.gh.pulls_newest_first(lambda rows: (stamp_of(rows[-1].get("created_at")) or 0.0) < asked_at)
        mine = [row for row in rows if (stamp_of(row.get("created_at")) or 0.0) >= asked_at]
        return sorted(mine, key=lambda row: stamp_of(row.get("created_at")) or 0.0)

    def landed(self, branch: str, line: str) -> bool:
        text = self.gh.file_text(FILE, branch)
        return text is not None and text.strip() == line
