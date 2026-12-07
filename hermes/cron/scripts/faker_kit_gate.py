import hashlib
import json
import math
import os
import pwd
import re
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

import faker_kit_cron_list as cron_list

KIT_OWNED = True
WRAPPER = "@WRAPPER@"
HERMES_HOME = "@HERMES_HOME@"
KIT_HOME = "@FAKER_KIT_HOME@"
PATH = "@PATH@"
SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
TIMEOUT_SECONDS = 240
BATCH_SECONDS = 1800
HERMES_TIMEOUT_SECONDS = 60
STDERR_TAIL = 400
HEARTBEAT_SECONDS = 24 * 60 * 60
LIVENESS_CLASSES = ("no_push", "silent_session", "replace", "never_started", "finished_no_output")
MAX_ASKED = 200
MAX_RUN_RETRIES = 3
NOTICE = "faker-kit notice:"
MACHINE_CORD = "_machine"
NO_PULLS = "no open pull requests"
BLOCKED = "blocked:"
SHA_LENGTH = 40
NOT_RECORDED = "no earlier tick of this gate is recorded"
NOTICE_REASON = "a faker-kit notice printed"
CHANGED = "the status changed"
LAST_GONE = "the last open pull request merged or closed"
HEARTBEAT_REASON = "a day passed since this gate last woke the agent while a pull request is open"
STUCK_REASON = "a unit session shows no push or status past its expected time, or finished"
RUN_FAILED = "the job's previous run after the last wake did not finish ok"


@dataclass(frozen=True)
class Mark:
    line: str
    stable: str
    blocked: bool


@dataclass(frozen=True)
class GateState:
    fingerprint: str
    woke_at: float
    retries: int = 0
    marks: dict[str, Mark] | None = None
    asked: tuple[str, ...] = ()
    units: dict[str, str] | None = None
    stuck: tuple[str, ...] = ()


@dataclass(frozen=True)
class Changes:
    shown: list[str]
    gone: list[str]

    @property
    def any(self) -> bool:
        return bool(self.shown or self.gone)


@dataclass(frozen=True)
class Wake:
    reason: str
    lines: list[str]
    summary: str | None = None
    stuck: tuple[str, ...] = ()


def fail(message: str, stderr: str = "") -> NoReturn:
    sys.stderr.write(message.strip() + "\n")
    tail = " ".join(stderr.split())[-STDERR_TAIL:]
    if tail:
        sys.stderr.write(f"stderr tail: {tail}\n")
    sys.exit(1)


def child_env() -> dict[str, str]:
    path = [part for part in PATH.split(os.pathsep) if part]
    path += [part for part in SYSTEM_PATH if part not in path]
    return {
        "HERMES_HOME": os.environ.get("HERMES_HOME") or HERMES_HOME,
        "HOME": pwd.getpwuid(os.getuid()).pw_dir,
        "PATH": os.pathsep.join(path),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }


def run_kit(*argv: str, accept: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess[str]:
    command = " ".join(argv)
    try:
        done = subprocess.run([WRAPPER, *argv], env=child_env(), capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as err:
        fail(f"faker-kit {command} did not run: {type(err).__name__}")
    return require(done, command, accept)


def require(done: subprocess.CompletedProcess[str], command: str, accept: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess[str]:
    if done.returncode not in accept:
        fail(f"faker-kit {command} exited {done.returncode}", done.stderr)
    return done


@dataclass(frozen=True)
class Answers:
    found: dict[tuple[str, ...], subprocess.CompletedProcess[str]]
    reason: str
    stderr: str

    def of(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return self.found.get(argv) or subprocess.CompletedProcess(list(argv), 1, "", self.stderr)

    def required(self, *argv: str) -> subprocess.CompletedProcess[str]:
        command = " ".join(argv)
        done = self.found.get(argv)
        if done is None:
            fail(f"faker-kit {command} did not run: {self.reason}", self.stderr)
        return require(done, command)


def answer_line(line: str) -> tuple[tuple[str, ...], subprocess.CompletedProcess[str]] | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    if not isinstance(row, dict) or not isinstance(row.get("argv"), list) or not isinstance(row.get("code"), int) or not isinstance(row.get("stdout"), str) or not isinstance(row.get("stderr"), str):
        return None
    argv = tuple(str(part) for part in row["argv"])
    return argv, subprocess.CompletedProcess(list(argv), row["code"], row["stdout"], row["stderr"])


def run_batch(steps: list[tuple[tuple[str, ...], bool]]) -> Answers:
    request = json.dumps([{"argv": list(argv), "required": required} for argv, required in steps])
    out, stderr, reason = "", "", "it gave no answer"
    try:
        done = subprocess.run([WRAPPER, "batch"], input=request, env=child_env(), capture_output=True, text=True, timeout=BATCH_SECONDS, check=False)
        out, stderr, reason = done.stdout, done.stderr, f"faker-kit batch exited {done.returncode}"
    except subprocess.TimeoutExpired as err:
        out, reason = err.stdout.decode(errors="replace") if isinstance(err.stdout, bytes) else err.stdout or "", type(err).__name__
    except (OSError, subprocess.SubprocessError) as err:
        reason = type(err).__name__
    answered = (answer_line(line) for line in out.splitlines())
    return Answers(dict(row for row in answered if row is not None), reason, " ".join(stderr.split())[-STDERR_TAIL:])


def report_of(done: subprocess.CompletedProcess[str]) -> object | None:
    if done.returncode != 0:
        return None
    try:
        return json.loads(done.stdout)
    except ValueError:
        return None


def parse_json(done: subprocess.CompletedProcess[str], command: str) -> object:
    try:
        return json.loads(done.stdout)
    except ValueError:
        fail(f"faker-kit {command} printed no JSON", done.stderr)


def status_lines(done: subprocess.CompletedProcess[str]) -> list[str]:
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    if not lines:
        fail("faker-kit status printed nothing", done.stderr)
    return lines


def pull_fields(line: str) -> list[str] | None:
    fields = line.split(" | ")
    return fields if len(fields) > 3 and fields[0].startswith("#") and fields[0][1:].isdecimal() else None


def pull_label(line: str) -> str | None:
    fields = pull_fields(line)
    if fields is None:
        return None
    for index, field in enumerate(fields[1:-1], 1):
        if field in ("draft", "ready"):
            return fields[index + 1] if fields[index + 1] in ("labeled", "unlabeled") else None
    return None


def labeled_lines(lines: list[str]) -> list[str]:
    dropped = [line for line in lines if pull_label(line) == "unlabeled"]
    kept = [line for line in lines if line not in dropped]
    if dropped and not any(pull_fields(line) for line in kept) and NO_PULLS not in kept:
        kept.append(NO_PULLS)
    return kept


def collapse(lines: list[str]) -> list[str]:
    kept: dict[str, str] = {}
    for line in lines:
        kept[mark_key(line)] = line
    return list(kept.values())


ELAPSED = re.compile(r"\b\d+ (?:min|h)\b")
CHECKS_RUNNING = re.compile(r"blocked: checks have not all passed \(\d+ failed, [1-9]\d* pending\)")


def digest_of(text: str) -> str:
    return hashlib.sha256(ELAPSED.sub("elapsed", text).replace(" | mergeable unknown | ", " | mergeable | ").encode()).hexdigest()


def checks_running(line: str) -> bool:
    fields = pull_fields(line)
    return fields is not None and CHECKS_RUNNING.fullmatch(fields[-1]) is not None


def stable_line(fields: list[str]) -> str:
    return " | ".join("updated" if field.startswith("updated ") else field for field in fields)


def mark_key(line: str) -> str:
    fields = pull_fields(line)
    return fields[0] if fields else f"line:{digest_of(line)[:16]}"


def marks_of(lines: list[str]) -> dict[str, Mark]:
    found: dict[str, Mark] = {}
    for line in lines:
        fields = pull_fields(line)
        if fields:
            found[fields[0]] = Mark(digest_of(line), digest_of(stable_line(fields)), fields[-1].startswith(BLOCKED))
        elif NOTICE not in line and line != NO_PULLS:
            found[mark_key(line)] = Mark(digest_of(line), digest_of(line), False)
    return found


def changes_since(stored: GateState | None, lines: list[str]) -> Changes:
    marks = marks_of(lines)
    before = stored.marks if stored is not None and stored.marks is not None else {}
    shown = []
    for line in lines:
        now = marks.get(mark_key(line))
        if now is None:
            continue
        old = before.get(mark_key(line))
        if old is not None and (old.line == now.line or checks_running(line)):
            continue
        if old is not None and old.stable == now.stable and not old.blocked and not now.blocked:
            continue
        shown.append(line)
    gone = [f"{key} merged or closed" for key in before if key.startswith("#") and key not in marks]
    return Changes(shown, gone)


def profile_name() -> str:
    home = Path(os.environ.get("HERMES_HOME") or HERMES_HOME)
    return home.name if home.parent.name == "profiles" else "default"


def cord_pulled() -> bool:
    folder = Path(KIT_HOME) / "andon"
    for name in (MACHINE_CORD, profile_name()):
        try:
            cord = json.loads((folder / f"{name}.json").read_text())
        except (OSError, ValueError):
            continue
        if isinstance(cord, dict) and cord.get("reason"):
            return True
    return False


def untold_notices(job: str, lines: list[str], now: float) -> list[str]:
    day = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    keys = {line: f"{digest_of(line)}|{day}" for line in lines if NOTICE in line}
    told = read_told(job, "notices")
    if told != set(keys.values()):
        write_told(job, set(keys.values()), "notices")
    return [line for line in lines if line not in keys or keys[line] not in told]


def state_path(job: str) -> Path:
    return Path(KIT_HOME) / "gates" / profile_name() / f"{job}.json"


def told_path(job: str, kind: str) -> Path:
    return Path(KIT_HOME) / "gates" / profile_name() / f"{job}-{kind}.json"


def read_told(job: str, kind: str) -> set[str]:
    try:
        data = json.loads(told_path(job, kind).read_text())
    except (OSError, ValueError):
        return set()
    return {key for key in data if isinstance(key, str)} if isinstance(data, list) else set()


def write_told(job: str, keys: set[str], kind: str) -> None:
    path = told_path(job, kind)
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            out.write(json.dumps(sorted(keys)))
        temp.replace(path)
    except OSError:
        with suppress(OSError):
            temp.unlink(missing_ok=True)


def read_marks(raw: object) -> dict[str, Mark] | None:
    if not isinstance(raw, dict):
        return None
    found = {}
    for key, entry in raw.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            return None
        line, stable, blocked = entry.get("line"), entry.get("stable"), entry.get("blocked")
        if not isinstance(line, str) or not isinstance(stable, str) or not isinstance(blocked, bool):
            return None
        found[key] = Mark(line, stable, blocked)
    return found


def read_state(path: Path) -> GateState | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    fingerprint, woke_at = data.get("fingerprint"), data.get("woke_at")
    if not isinstance(fingerprint, str) or isinstance(woke_at, bool) or not isinstance(woke_at, (int, float)) or not math.isfinite(woke_at):
        return None
    retries = data.get("retries", 0)
    asked, units, stuck = data.get("asked"), data.get("units"), data.get("stuck")
    return GateState(fingerprint, float(woke_at), retries if isinstance(retries, int) and not isinstance(retries, bool) and retries > 0 else 0, read_marks(data.get("pulls")),
                     tuple(a for a in asked if isinstance(a, str)) if isinstance(asked, list) else (),
                     {k: v for k, v in units.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(units, dict) else None,
                     tuple(k for k in stuck if isinstance(k, str)) if isinstance(stuck, list) else ())


def write_state(path: Path, state: GateState) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            pulls = {key: {"line": mark.line, "stable": mark.stable, "blocked": mark.blocked} for key, mark in (state.marks or {}).items()}
            out.write(json.dumps({"fingerprint": state.fingerprint, "woke_at": state.woke_at, "retries": state.retries, "pulls": pulls,
                                "asked": list(state.asked[-MAX_ASKED:]), "units": state.units or {}, "stuck": list(state.stuck[-MAX_ASKED:])}))
        temp.replace(path)
    except OSError as err:
        with suppress(OSError):
            temp.unlink(missing_ok=True)
        fail(f"could not store the gate state in {path.parent}: {type(err).__name__}")


def fingerprint(lines: list[str]) -> str:
    return digest_of("\n".join(lines))


def listed_last_run(job: str) -> cron_list.LastRun | None:
    try:
        done = subprocess.run(["hermes", "-p", profile_name(), "cron", "list", "--all"], env=child_env(), capture_output=True, text=True,
                              timeout=HERMES_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    entry = cron_list.cron_jobs(done.stdout).get(job) if done.returncode == 0 else None
    return cron_list.last_run(entry) if entry is not None else None


def last_run_of(job: str) -> cron_list.LastRun | None:
    try:
        return cron_list.stored_last_run(Path(os.environ.get("HERMES_HOME") or HERMES_HOME) / "cron" / "jobs.json", job)
    except cron_list.StoreUnreadable:
        return listed_last_run(job)


def failed_run_reason(job: str, since: float) -> str | None:
    last = last_run_of(job)
    if last is None:
        return None
    try:
        ran = datetime.fromisoformat(last.at).timestamp()
    except ValueError:
        return None
    return RUN_FAILED if ran > since and not last.finished else None


def wake_reason(job: str, stored: GateState | None, lines: list[str], now: float, news: str | None, change: Changes) -> str | None:
    if news:
        return news
    if any(NOTICE in line for line in lines):
        return NOTICE_REASON
    if lines == [NO_PULLS]:
        return LAST_GONE if stored is not None and stored.fingerprint != fingerprint(lines) else None
    if stored is None:
        return NOT_RECORDED
    if stored.fingerprint != fingerprint(lines) and change.any:
        return CHANGED
    elapsed = now - stored.woke_at
    if elapsed < 0 or elapsed >= HEARTBEAT_SECONDS:
        return HEARTBEAT_REASON
    if stored.retries >= MAX_RUN_RETRIES:
        return None
    return failed_run_reason(job, stored.woke_at)


def stuck_units(now: float, findings: list[object]) -> dict[str, str]:
    day = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    found = {}
    for row in findings:
        if isinstance(row, dict) and row.get("class") in LIVENESS_CLASSES and isinstance(row.get("wake_key"), str) and isinstance(row.get("line"), str):
            found[f"{row['wake_key']}|{day}" if row.get("daily") else row["wake_key"]] = f"faker-kit loop check: {row['line']}"
    return found


def unit_heads(lines: list[str]) -> dict[str, str]:
    found = {}
    for line in lines:
        fields = pull_fields(line)
        unit = next((f[5:] for f in fields[1:] if f.startswith("unit ")), None) if fields else None
        head = next((f[5:] for f in fields[1:] if f.startswith("head ")), None) if fields else None
        if fields and unit and head and len(head) == SHA_LENGTH:
            found[fields[0]] = f"{unit}|{head}|{'draft' if 'draft' in fields else 'ready'}"
    return found


def summaries_due(stored: GateState | None, shown: list[str], gone: list[str]) -> dict[str, str]:
    asked = set(stored.asked) if stored is not None else set()
    previous = stored.units if stored is not None and stored.units else {}
    due = {}
    for number, entry in unit_heads(shown).items():
        due[entry] = number
    for line in gone:
        number = line.split(" ", 1)[0]
        if number in previous:
            unit, head, _ = previous[number].split("|")
            due[f"{unit}|{head}|ended"] = number
    return {entry: number for entry, number in due.items() if entry not in asked}


def summary_line(due: dict[str, str]) -> str:
    named = ", ".join(f"unit {entry.split('|')[0]} ({number}, head {entry.split('|')[1][:7]}, {entry.split('|')[2]})" for entry, number in sorted(due.items()))
    return (f"Closing summaries to read: {named}. Run faker-kit session summary <unit> for each before you update its card, decide the next step, or report to the chief. "
            "The summary is the session's claim, never proof: verify the pull request, head, checks, and artifact on GitHub before acting on it.")


def forgotten(path: Path, stored: GateState, landed: tuple[str, ...], lines: list[str]) -> GateState:
    marks = {key: mark for key, mark in stored.marks.items() if key not in landed} if stored.marks is not None else None
    units = {key: value for key, value in stored.units.items() if key not in landed} if stored.units is not None else None
    settled = replace(stored, marks=marks, units=units, fingerprint=fingerprint(lines) if lines == [NO_PULLS] and not marks else stored.fingerprint)
    write_state(path, settled)
    return settled


def tick(job: str, lines: list[str], now: float, news: str | None = None, summaries: bool = False, stuck: dict[str, str] | None = None, landed: tuple[str, ...] = ()) -> Wake | None:
    path = state_path(job)
    stored = read_state(path)
    if landed and stored is not None:
        stored = forgotten(path, stored, landed, lines)
    change = changes_since(stored, lines)
    reason = wake_reason(job, stored, lines, now, news, change)
    seen = stored.stuck if stored else ()
    fresh = {key: line for key, line in (stuck or {}).items() if key not in seen}
    if reason is None and fresh:
        reason = STUCK_REASON
    empty = NO_PULLS in lines
    kept = [line for line in lines if NOTICE not in line] if empty else lines
    current = fingerprint(kept)
    marks = marks_of(lines)
    wake = None
    if reason is not None:
        wake = Wake(reason, [*change.shown, *change.gone] if reason == CHANGED else [*change.gone, *lines] if reason == LAST_GONE else lines)
    due = summaries_due(stored, [line for line in wake.lines if pull_fields(line)], [line for line in wake.lines if line.endswith(" merged or closed")]) if summaries and wake else {}
    asked = (*(stored.asked if stored else ()), *due)
    units = unit_heads(lines) if summaries else (stored.units if stored else None)
    if wake is not None:
        retries = stored.retries + 1 if stored is not None and reason == RUN_FAILED else stored.retries if stored is not None and reason == STUCK_REASON else 0
        write_state(path, GateState(current, now, retries, marks, asked, units, (*seen, *fresh)))
    elif lines == [NO_PULLS] and (stored is None or stored.fingerprint != current):
        write_state(path, GateState(current, stored.woke_at if stored else now, 0, marks, stored.asked if stored else (), units, seen))
    if wake is None:
        return None
    return Wake(wake.reason, wake.lines, summary_line(due) if due else None, tuple(fresh.values()))


def quiet() -> None:
    sys.stdout.write(json.dumps({"wakeAgent": False}) + "\n")


def say(*lines: str) -> None:
    sys.stdout.write("\n".join(lines) + "\n")
