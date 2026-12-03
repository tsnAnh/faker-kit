import json
import os
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

import faker_kit_cron_list as cron_list
import faker_kit_gate as gate

KIT_OWNED = True
LOOP_JOB = "faker-kit-loop"
SETTLED = ("merged", "closed")
ASK_PREFIX = "ask|"
START_SECONDS = 10
SKIPPED_TEXT = "already"
STARTED, BUSY, FAILED = "started", "busy", "failed"


def state_path() -> Path:
    return Path(gate.KIT_HOME) / "chief-news" / f"{gate.profile_name()}.json"


def wanted(key: str) -> bool:
    parts = key.split("|")
    return key.startswith(ASK_PREFIX) or (len(parts) == 3 and parts[1] in SETTLED)


def read_state() -> tuple[set[str] | None, set[str], bool]:
    try:
        data = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return None, set(), False
    sent = data.get("sent") if isinstance(data, dict) else None
    pending = data.get("pending") if isinstance(data, dict) else None
    told_by_old_job = isinstance(data, dict) and bool(data.keys() - {"sent", "pending"})
    return (({key for key in sent if isinstance(key, str)} if isinstance(sent, list) else set()),
            {key for key in pending if isinstance(key, str)} if isinstance(pending, list) else set(), told_by_old_job)


def write_state(sent: set[str], pending: set[str]) -> None:
    path = state_path()
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            out.write(json.dumps({"sent": sorted(sent), **({"pending": sorted(pending)} if pending else {})}))
        temp.replace(path)
    except OSError:
        with suppress(OSError):
            temp.unlink(missing_ok=True)


def news_report() -> dict | None:
    try:
        done = subprocess.run([gate.WRAPPER, "news"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
        report = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return report if isinstance(report, dict) else None


def current_events(report: dict) -> dict[str, bool]:
    found = {}
    tracked, asks = report.get("tracked"), report.get("asks")
    for row in tracked if isinstance(tracked, list) else []:
        if isinstance(row, dict) and row.get("state") in SETTLED and isinstance(row.get("number"), int):
            found[f"{row['number']}|{row['state']}|"] = True
    for row in asks if isinstance(asks, list) else []:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"].startswith(ASK_PREFIX):
            found[row["key"]] = False
    return found


def fire(chief: str, job_id: str) -> str:
    try:
        with tempfile.TemporaryFile("w+", errors="replace") as said:
            run = subprocess.Popen(["hermes", "-p", chief, "cron", "run", job_id], env=gate.child_env(), stdin=subprocess.DEVNULL, stdout=said,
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
        again = loop_job(chief)
        last = cron_list.last_run(again) if again is not None else None
        ended = again is not None and last is not None and last.finished
        sys.stderr.write(f"faker-kit gate: {LOOP_JOB} was already being fired, so the event stays pending"
                         f"{'; its in-flight run has ended, retrying once now' if ended else ''}\n")
        if again is not None and ended:
            answer = fire(chief, again["id"])
        if answer == BUSY:
            sys.stderr.write(f"faker-kit gate: {LOOP_JOB} is still being fired; the next gate run starts it\n")
    return answer


def wake_chief() -> None:
    report = news_report()
    chief = report.get("chief") if report else None
    if report is None or not isinstance(chief, str) or not chief:
        return
    current = current_events(report)
    stored, held, told_by_old_job = read_state()
    sent = {key for key, settled in current.items() if settled} if stored is None else {key for key in stored if wanted(key)}
    if told_by_old_job:
        sent |= {key for key, settled in current.items() if not settled}
    fresh = [key for key in current if key not in sent]
    kept = {key for key in sent if key in current or not key.startswith(ASK_PREFIX)}
    pending = {key for key in held if key in current and key not in kept}
    if fresh:
        answer = start_loop(chief)
        if answer == STARTED:
            kept |= set(fresh)
            pending = set()
        elif answer == BUSY:
            pending |= set(fresh)
    if stored is None or kept != stored or pending != held:
        write_state(kept, pending)
