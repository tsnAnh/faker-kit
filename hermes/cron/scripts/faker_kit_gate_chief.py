import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path

import faker_kit_cron_list as cron_list
import faker_kit_gate as gate
import faker_kit_story as story

KIT_OWNED = True
LOOP_JOB = "faker-kit-loop"
SETTLED = ("merged", "closed")
ASK_PREFIX = "ask|"
START_SECONDS = 10
SKIPPED_TEXT = "already"
STARTED, BUSY, FAILED = "started", "busy", "failed"
STORY_FIELD = "story"
THREAD_KEYS = 400
TRANSIENT = (ASK_PREFIX, story.MAIN_KEY_PREFIX, story.WRITERS_KEY_PREFIX, story.STALLED_KEY_PREFIX, story.CONFLICT_KEY_PREFIX)


def state_path() -> Path:
    return Path(gate.KIT_HOME) / "chief-news" / f"{gate.profile_name()}.json"


def wanted(key: str) -> bool:
    parts = key.split("|")
    return key.startswith(TRANSIENT) or (len(parts) == 3 and parts[1] in (*SETTLED, *story.EVENTS, story.MESSAGE))


def read_sent() -> tuple[set[str] | None, bool]:
    try:
        data = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return None, False
    sent = data.get("sent") if isinstance(data, dict) else None
    told_by_old_job = isinstance(data, dict) and bool(data.keys() - {"sent", STORY_FIELD})
    return ({key for key in sent if isinstance(key, str)} if isinstance(sent, list) else set()), told_by_old_job


def write_sent(sent: set[str], snapshot: dict | None = None) -> None:
    path = state_path()
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            out.write(json.dumps({"sent": sorted(sent), **({STORY_FIELD: snapshot} if snapshot is not None else {})}))
        temp.replace(path)
    except OSError:
        with suppress(OSError):
            temp.unlink(missing_ok=True)


def current_events(report: dict) -> dict[str, bool]:
    found = {}
    tracked, asks = report.get("tracked"), report.get("asks")
    for row in tracked if isinstance(tracked, list) else []:
        if isinstance(row, dict) and row.get("state") in SETTLED and isinstance(row.get("number"), int):
            found[f"{row['number']}|{row['state']}|"] = True
    for row in asks if isinstance(asks, list) else []:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"].startswith(ASK_PREFIX):
            found[row["key"]] = False
    for row in main_rows(report) or []:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"].startswith(story.MAIN_KEY_PREFIX):
            found[row["key"]] = False
    writers = report.get("writers")
    for row in writers if isinstance(writers, list) else []:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"].startswith(story.WRITERS_KEY_PREFIX):
            found[row["key"]] = False
    stalled = report.get("stalled")
    for row in stalled if isinstance(stalled, list) else []:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"].startswith(story.STALLED_KEY_PREFIX):
            found[row["key"]] = False
    conflicts = report.get("conflicts")
    for row in conflicts if isinstance(conflicts, list) else []:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"].startswith(story.CONFLICT_KEY_PREFIX):
            found[row["key"]] = False
    return found


def main_rows(report: dict) -> list | None:
    rows = report.get("main")
    return rows if isinstance(rows, list) else None


def fire(chief: str, job_id: str) -> str:
    try:
        with tempfile.TemporaryFile("w+", errors="replace") as said:
            run = subprocess.Popen(["hermes", "-p", chief, "cron", "run", job_id, "--if-needed"], env=gate.child_env(), stdin=subprocess.DEVNULL, stdout=said,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                if run.wait(timeout=START_SECONDS) != 0:
                    return FAILED
            except subprocess.TimeoutExpired:
                return STARTED
            said.seek(0)
            return BUSY if SKIPPED_TEXT in said.read().lower() else STARTED
    except (OSError, subprocess.SubprocessError):
        return FAILED


def loop_job(chief: str) -> dict | None:
    try:
        listed = subprocess.run(["hermes", "-p", chief, "cron", "list", "--all"], env=gate.child_env(), capture_output=True, text=True,
                                timeout=gate.HERMES_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    job = cron_list.cron_jobs(listed.stdout).get(LOOP_JOB) if listed.returncode == 0 else None
    return job if job is not None and job["enabled"] else None


def start_loop(chief: str) -> str:
    job = loop_job(chief)
    if job is None:
        return FAILED
    answer = fire(chief, job["id"])
    if answer == BUSY:
        sys.stderr.write(f"faker-kit gate: {LOOP_JOB} was already being fired, so its event stays unsent; retrying once now\n")
        answer = fire(chief, job["id"])
        if answer == BUSY:
            sys.stderr.write(f"faker-kit gate: {LOOP_JOB} is still being fired; the event stays unsent and the next gate run starts it\n")
    return answer


def watched(report: dict, owner_only: frozenset[int]) -> list[dict]:
    rows = report.get("story")
    kept = [{**row, "owner_only": row.get("owner_only") is True or row.get("pr") in owner_only} for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    return [row for row in kept if story.seen_of(row) is not None]


def fresh_story(rows: list[dict], sent: set[str]) -> set[str]:
    told, fresh = set(sent), set()
    for row in rows:
        seen = story.seen_of(row)
        verdict = story.decide(seen, str(seen.number), told) if seen is not None else None
        if verdict is not None:
            told |= set(verdict.keys)
            fresh |= set(verdict.keys)
    return fresh


def newest(keys: set[str], live: set[str]) -> set[str]:
    def number(held: str) -> int:
        tail = held.partition("|")[0].rpartition("#")[2]
        return int(tail) if tail.isdecimal() else 0

    kept = {held for held in keys if held.partition("|")[0] in live}
    gone = sorted(keys - kept, key=number)
    room = max(0, THREAD_KEYS - len(kept))
    return kept | set(gone[len(gone) - room:] if room else [])


def thread_posts(news: subprocess.CompletedProcess[str], told: set[str]) -> tuple[list[str], set[str]]:
    """One `post to <surface> <channel> <thread>: <text>` line for each pull request whose unit came from a chat thread and has a story event not yet posted there, and the keys told after them."""
    report = gate.report_of(news)
    rows = report.get("story") if isinstance(report, dict) else None
    lines, held, live = [], set(told), set()
    for row in rows if isinstance(rows, list) else []:
        seen = story.seen_of(row)
        live |= {f"{seen.project}#{seen.number}"} if seen is not None else set()
        post = story.thread_post(seen, held) if seen is not None else None
        if post is not None:
            lines.append(post[0])
            held |= set(post[1])
    return lines, newest(held, live)


def wake_chief(news: subprocess.CompletedProcess[str], owner_only: frozenset[int] = frozenset()) -> None:
    report = gate.report_of(news)
    chief = report.get("chief") if isinstance(report, dict) else None
    if not isinstance(report, dict) or not isinstance(chief, str) or not chief:
        return
    current = current_events(report)
    stored, told_by_old_job = read_sent()
    sent = {key for key, settled in current.items() if settled} if stored is None else {key for key in stored if wanted(key)}
    if told_by_old_job:
        sent |= {key for key, settled in current.items() if not settled}
    rows = watched(report, owner_only)
    main = main_rows(report)
    writers = report.get("writers")
    stalled = report.get("stalled")
    conflicts = report.get("conflicts")
    snapshot = {"at": time.time(), "rows": rows, **({"main": main} if main is not None else {}), **({"writers": writers} if isinstance(writers, list) else {}),
                **({"stalled": stalled} if isinstance(stalled, list) else {}), **({"conflicts": conflicts} if isinstance(conflicts, list) else {})}
    arrived = fresh_story(rows, sent)
    if stored is None:
        sent |= arrived
        arrived = set()
    fresh = [key for key in current if key not in sent]
    kept = {key for key in sent if key in current or not key.startswith(TRANSIENT) or (key.startswith(story.MAIN_KEY_PREFIX) and main is None)}
    write_sent(kept, snapshot)
    if (fresh or arrived) and start_loop(chief) == STARTED:
        write_sent(kept | {*fresh, *arrived}, snapshot)
