from __future__ import annotations

import contextlib
import fcntl
import hmac
import json
import os
import re
import secrets
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from faker_kit_gh import TOKEN_SHAPES
from faker_kit_guard.t3code import SECRET_SHAPES
from faker_kit_machine import route_url, session_report_key, session_route_name, session_secret

KIT_OWNED = True

NONCE_FIELD = "Launch-nonce"
OPS_FIELD = "Ops"
MOCKUP_KIND = "mockup"
STATE_FIELD = "Session-state"
NOTE_FIELD = "Session-note"
FOLDER = "reports"
LOCK = ".lock"
RETIRED = "retired"
VERSION = 1
LAUNCHED = "launched"
WORKING = "working"
IDLE = "idle"
BLOCKED = "blocked"
DONE = "done"
FAILED = "failed"
STOPPED = "stopped"
SILENT = "silent"
STATES = (WORKING, IDLE, BLOCKED, DONE, FAILED)
WAKING = (BLOCKED, DONE, FAILED)
FINISHED = (DONE, FAILED)
UNIT = re.compile(r"\A[a-z0-9][a-z0-9-]{0,63}\Z")
VERIFY_SUFFIX = "-verify"
VERIFY_TOTAL_SECONDS = 90 * 60
NONCE = re.compile(r"\A[0-9a-f]{16}\Z")
KEY = re.compile(r"\A[0-9a-f]{32}\Z")
NEVER_STARTED_SECONDS = 20 * 60
IDLE_SECONDS = 15 * 60
IDLE_THRESHOLDS = (IDLE_SECONDS, 3 * IDLE_SECONDS)
QUIET_SECONDS = 30 * 60
BEAT = "1"
NOTE_CHARS = 300
ANSWER_CHARS = 2000
FOLLOWUP_CHARS = 6000
ANSWER_HOLD_SECONDS = 600
FIELD_CHARS = 4000
SUMMARY_CHARS = 12_000
MAX_PAYLOAD_BYTES = 100_000
KEEP_SECONDS = 14 * 24 * 3600
NONCE_BYTES = 8
SESSION_ID = re.compile(r"\A[A-Za-z0-9_.:/-]{1,120}\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[ -/]*[0-~]")
LONG_HEX = re.compile(r"[0-9a-fA-F]{24,}")
REMOVED = "[removed]"


class ReportRefused(Exception):
    pass


def reserved_refusal(unit: str) -> str | None:
    if unit.endswith(VERIFY_SUFFIX):
        return f"a unit id may not end in {VERIFY_SUFFIX}: the kit names the verification session of a pull request that way; pick another id"
    return None


@dataclass(frozen=True)
class Reporting:
    url: str
    token: str
    secret: str
    project: str
    mac_bot: str | None = None

    def key(self, unit: str, nonce: str) -> str:
        return session_report_key(self.secret, self.project, unit, nonce)


@dataclass(frozen=True)
class Fields:
    unit: str
    launch: str
    key: str
    state: str
    note: str
    session: str
    summary: str = ""
    beat: bool = False


def reporting_for(webhook_url: str | None, bot: str, project: str, webhook_secret: str) -> Reporting | None:
    if not webhook_url or not webhook_secret:
        return None
    return Reporting(route_url(webhook_url, bot, session_route_name(bot)), session_secret(webhook_secret), webhook_secret, project)


@dataclass(frozen=True)
class Report:
    unit: str
    nonce: str
    launched: float
    session: str | None
    state: str
    note: str
    at: float
    explicit_state: str | None
    explicit_note: str
    explicit_at: float | None
    answering: float | None
    answered: float | None
    pr: int | None = None
    head: str = ""
    summary: str = ""
    summary_at: float | None = None
    alive: float | None = None
    beats: bool = False
    first_at: float | None = None

    @property
    def heard_at(self) -> float:
        return self.at if self.alive is None else self.alive

    @property
    def unanswered(self) -> bool:
        return self.at > self.heard_at

    def quiet_since(self, now: float) -> float | None:
        effective = self.effective
        since = max(self.heard_at, self.at)
        if not self.beats or effective is None or effective[0] != WORKING or self.unit.endswith(VERIFY_SUFFIX) or now - since < QUIET_SECONDS:
            return None
        return since

    @property
    def reported(self) -> bool:
        return self.state != LAUNCHED

    @property
    def effective(self) -> tuple[str, str, float] | None:
        if not self.reported:
            return None
        if self.state == IDLE and self.explicit_state in (BLOCKED, DONE, FAILED) and self.explicit_at is not None:
            return self.explicit_state, self.explicit_note, self.explicit_at
        return self.state, self.note, self.at

    def said_at(self, nonce: str) -> float | None:
        return self.summary_at if self.summary and self.nonce == nonce else None

    def asking(self, now: float) -> bool:
        return (self.explicit_state == BLOCKED and self.explicit_at is not None and self.answered is None
                and (self.answering is None or now - self.answering >= ANSWER_HOLD_SECONDS))


@dataclass(frozen=True)
class Outcome:
    state: str
    wake: bool
    duplicate: bool


def new_nonce() -> str:
    return secrets.token_hex(NONCE_BYTES)


def without_secrets(text: str, known: tuple[str, ...]) -> str:
    for value in known:
        if value:
            text = text.replace(value, REMOVED)
    return LONG_HEX.sub(REMOVED, SECRET_SHAPES.sub(REMOVED, TOKEN_SHAPES.sub(REMOVED, text)))


def clean_note(raw: str, known: tuple[str, ...] = ()) -> str:
    return " ".join(without_secrets(CONTROL.sub(" ", ANSI.sub(" ", raw)), known).split())[:NOTE_CHARS]


def clean_summary(raw: str, known: tuple[str, ...] = ()) -> str:
    lines = without_secrets("\n".join(CONTROL.sub(" ", line).rstrip() for line in ANSI.sub(" ", raw).splitlines()), known).strip()
    return lines if len(lines) <= SUMMARY_CHARS else f"{lines[:SUMMARY_CHARS]}\n[cut at {SUMMARY_CHARS} characters]"


def number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def text_of(value: object) -> str:
    return value if isinstance(value, str) else ""


def read_report(path: Path) -> Report | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return None
    unit, nonce, launched, at = data.get("unit"), data.get("nonce"), number(data.get("launched")), number(data.get("at"))
    state = data.get("state")
    if not isinstance(unit, str) or not UNIT.match(unit) or not isinstance(nonce, str) or not NONCE.match(nonce) or launched is None or at is None or not isinstance(state, str):
        return None
    explicit = data.get("explicit_state")
    session, bound = data.get("session"), data.get("pr")
    return Report(unit, nonce, launched, session if isinstance(session, str) else None, state, text_of(data.get("note")), at,
                  explicit if isinstance(explicit, str) else None, text_of(data.get("explicit_note")), number(data.get("explicit_at")),
                  number(data.get("answering")), number(data.get("answered")), bound if isinstance(bound, int) and not isinstance(bound, bool) else None,
                  text_of(data.get("head")), text_of(data.get("summary")), number(data.get("summary_at")),
                  number(data.get("alive")), data.get("beats") is True, number(data.get("first_at")))


def fields_of(report: Report) -> dict[str, object]:
    return {"version": VERSION, "unit": report.unit, "nonce": report.nonce, "launched": report.launched, "session": report.session, "state": report.state, "note": report.note,
            "at": report.at, "explicit_state": report.explicit_state, "explicit_note": report.explicit_note, "explicit_at": report.explicit_at,
            "answering": report.answering, "answered": report.answered, "pr": report.pr, "head": report.head,
            "summary": report.summary, "summary_at": report.summary_at, "alive": report.alive, "beats": report.beats, "first_at": report.first_at}


def parse_report(raw: bytes, known: tuple[str, ...] = ()) -> Fields:
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ReportRefused("the report is too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ReportRefused("the report is not a JSON object") from None
    if not isinstance(data, dict):
        raise ReportRefused("the report is not a JSON object")
    found: dict[str, str] = {}
    for name in ("unit", "launch", "key", "state", "note", "session", "beat"):
        value = data.get(name, "")
        if not isinstance(value, str) or len(value) > FIELD_CHARS:
            raise ReportRefused("the report holds a field that is not short text")
        found[name] = value
    said = data.get("summary", "")
    if not isinstance(said, str):
        raise ReportRefused("the report holds a summary that is not text")
    if not UNIT.match(found["unit"]):
        raise ReportRefused("the report names no unit")
    if not NONCE.match(found["launch"]) or not KEY.match(found["key"]):
        raise ReportRefused("the report carries no valid launch")
    if found["state"] not in STATES:
        raise ReportRefused("the report names no known state")
    if found["beat"] not in ("", BEAT) or (found["beat"] and found["state"] != WORKING):
        raise ReportRefused("the report carries a sign of life it does not know")
    if found["session"] and not SESSION_ID.match(found["session"]):
        found["session"] = ""
    return Fields(found["unit"], found["launch"], found["key"], found["state"], clean_note(found["note"], known), found["session"], clean_summary(said, known), bool(found["beat"]))


class SessionReports:
    def __init__(self, home: Path, bot: str, now: Callable[[], float]) -> None:
        self.folder = home / FOLDER / bot
        self.now = now

    def path(self, unit: str) -> Path:
        if not UNIT.match(unit):
            raise ReportRefused("a unit id is lowercase letters, digits and hyphens")
        return self.folder / f"{unit}.json"

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.folder / LOCK).open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def read(self, unit: str) -> Report | None:
        return read_report(self.path(unit)) if UNIT.match(unit) else None

    def current(self, unit: str, nonce: str) -> Report | None:
        report = self.read(unit)
        return report if report is not None and report.nonce == nonce else None

    def rested_at(self, unit: str) -> float | None:
        report = self.read(unit)
        return report.at if report is not None and report.state in (IDLE, BLOCKED, DONE, FAILED) else None

    def write(self, report: Report) -> None:
        target = self.path(report.unit)
        temp = target.with_name(f".{target.name}.{os.getpid()}")
        try:
            with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
                out.write(json.dumps(fields_of(report), sort_keys=True))
                out.flush()
                os.fsync(out.fileno())
            temp.replace(target)
        except OSError:
            with contextlib.suppress(OSError):
                temp.unlink()
            raise

    def launch(self, unit: str, nonce: str, pr: int | None = None, head: str = "") -> Report | None:
        with self.locked():
            before = self.read(unit)
            now = self.now()
            self.write(Report(unit, nonce, now, None, LAUNCHED, "", now, None, "", None, None, None, pr, head))
            return before

    def restore(self, unit: str, before: Report | None) -> None:
        with self.locked():
            if before is None:
                with contextlib.suppress(OSError):
                    self.path(unit).unlink()
            else:
                self.write(before)

    def record(self, unit: str, nonce: str, state: str, note: str, session: str = "", summary: str = "", heard: bool = True) -> Outcome:
        with self.locked():
            found = self.read(unit)
            if found is None or not hmac.compare_digest(found.nonce, nonce):
                raise ReportRefused("the report is not for this unit's current launch")
            now = self.now()
            known = session or found.session
            found = replace(found, alive=now if heard else found.heard_at, first_at=found.first_at or (now if heard else None))
            said = bool(summary) and summary != found.summary
            if said:
                found = replace(found, summary=summary, summary_at=now)
            if state in WAKING:
                if found.explicit_state == state and found.explicit_note == note and found.explicit_at is not None:
                    self.write(found)
                    return Outcome(state, said, not said)
                self.write(replace(found, session=known, state=state, note=note, at=now, explicit_state=state, explicit_note=note, explicit_at=now, answering=None, answered=None))
                return Outcome(state, True, False)
            if state == IDLE:
                self.write(replace(found, session=known, state=IDLE, note="", at=found.at if found.state == IDLE else now))
            else:
                self.write(replace(found, session=known, state=WORKING, note="", at=now, explicit_state=None, explicit_note="", explicit_at=None, answering=None, answered=None))
            return Outcome(state, said, False)

    def beat(self, unit: str, nonce: str) -> Outcome:
        with self.locked():
            found = self.read(unit)
            if found is None or not hmac.compare_digest(found.nonce, nonce):
                raise ReportRefused("the report is not for this unit's current launch")
            now = self.now()
            started = found if found.reported else replace(found, state=WORKING, at=now)
            self.write(replace(started, alive=now, beats=True, first_at=found.first_at or now))
            return Outcome(WORKING, False, False)

    def begin_answer(self, unit: str) -> Report:
        with self.locked():
            found = self.read(unit)
            if found is None or not found.asking(self.now()):
                raise ReportRefused("this unit's session has no unanswered question")
            self.write(replace(found, answering=self.now()))
            return found

    def end_answer(self, unit: str, nonce: str, sent: bool) -> None:
        with self.locked():
            found = self.read(unit)
            if found is None or found.nonce != nonce or found.answering is None:
                return
            self.write(replace(found, answering=None, answered=self.now() if sent else None))

    def all(self) -> list[Report]:
        found = [read_report(path) for path in sorted(self.folder.glob("*.json"))] if self.folder.is_dir() else []
        return [report for report in found if report is not None]

    def history(self, since: float) -> tuple[list[Report], list[Path]]:
        found: list[Report] = []
        unreadable: list[Path] = []
        if not self.folder.is_dir():
            return found, unreadable
        with self.locked():
            for path in (*sorted(self.folder.glob("*.json")), *sorted((self.folder / RETIRED).glob("*.json"))):
                report = read_report(path)
                if report is not None:
                    found.append(report)
                elif path.stat().st_mtime >= since:
                    unreadable.append(path)
        return found, unreadable

    def prune(self, keep: Collection[str]) -> list[str]:
        removed: list[str] = []
        if not self.folder.is_dir():
            return removed
        with self.locked():
            now = self.now()
            retired = self.folder / RETIRED
            for path in sorted(retired.glob("*.json")):
                if expired(path, read_report(path), now):
                    with contextlib.suppress(OSError):
                        path.unlink()
            for path in sorted(self.folder.glob("*.json")):
                report = read_report(path)
                if report is None or path.name.startswith(".") or report.unit not in keep or expired(path, report, now):
                    with contextlib.suppress(OSError):
                        if path.name.startswith(".") or expired(path, report, now):
                            path.unlink()
                        else:
                            retired.mkdir(mode=0o700, exist_ok=True)
                            path.replace(retired / path.name)
                    removed.append(path.stem)
        return removed


def expired(path: Path, report: Report | None, now: float) -> bool:
    last = path.stat().st_mtime if report is None else max(report.at, report.heard_at, report.launched)
    return now - last >= KEEP_SECONDS


def crossings(reports: list[Report], now: float) -> dict[str, str]:
    found: dict[str, str] = {}
    for report in reports:
        effective = report.effective
        if report.unit.endswith(VERIFY_SUFFIX) and (effective is None or effective[0] in (WORKING, IDLE)) and now - report.launched >= VERIFY_TOTAL_SECONDS:
            found[f"{report.unit}|{report.nonce}|total"] = report.unit
        if effective is None:
            if now - report.launched >= NEVER_STARTED_SECONDS:
                found[f"{report.unit}|{report.nonce}|never"] = report.unit
        elif (quiet := report.quiet_since(now)) is not None:
            found[f"{report.unit}|{report.nonce}|quiet|{int(quiet)}"] = report.unit
        elif effective[0] in (DONE, FAILED) and now - effective[2] >= QUIET_SECONDS:
            found[f"{report.unit}|{report.nonce}|parked|{int(effective[2])}"] = report.unit
        elif effective[0] == IDLE:
            found.update({f"{report.unit}|{report.nonce}|idle|{int(effective[2])}|{limit}": report.unit for limit in IDLE_THRESHOLDS if now - effective[2] >= limit})
    return found
