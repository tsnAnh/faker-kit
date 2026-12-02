import json
import os
import subprocess
from contextlib import suppress
from pathlib import Path

import faker_kit_cron_list as cron_list
import faker_kit_gate as gate

KIT_OWNED = True
LOOP_JOB = "faker-kit-loop"
SETTLED = ("merged", "closed")
ASK_PREFIX = "ask|"
START_SECONDS = 10


def state_path() -> Path:
    return Path(gate.KIT_HOME) / "chief-news" / f"{gate.profile_name()}.json"


def wanted(key: str) -> bool:
    parts = key.split("|")
    return key.startswith(ASK_PREFIX) or (len(parts) == 3 and parts[1] in SETTLED)


def read_sent() -> set[str] | None:
    try:
        data = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return None
    sent = data.get("sent") if isinstance(data, dict) else None
    return {key for key in sent if isinstance(key, str)} if isinstance(sent, list) else set()


def write_sent(sent: set[str]) -> None:
    path = state_path()
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            out.write(json.dumps({"sent": sorted(sent)}))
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


def start_loop(chief: str) -> bool:
    try:
        listed = subprocess.run(["hermes", "-p", chief, "cron", "list", "--all"], env=gate.child_env(), capture_output=True, text=True,
                                timeout=gate.HERMES_TIMEOUT_SECONDS, check=False)
        job = cron_list.cron_jobs(listed.stdout).get(LOOP_JOB) if listed.returncode == 0 else None
        if job is None or not job["enabled"]:
            return False
        run = subprocess.Popen(["hermes", "-p", chief, "cron", "run", job["id"]], env=gate.child_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    except (OSError, subprocess.SubprocessError):
        return False
    try:
        return run.wait(timeout=START_SECONDS) == 0
    except subprocess.TimeoutExpired:
        return True


def wake_chief() -> None:
    report = news_report()
    chief = report.get("chief") if report else None
    if report is None or not isinstance(chief, str) or not chief:
        return
    current = current_events(report)
    stored = read_sent()
    sent = {key for key, settled in current.items() if settled} if stored is None else {key for key in stored if wanted(key)}
    fresh = [key for key in current if key not in sent]
    kept = {key for key in sent if key in current or not key.startswith(ASK_PREFIX)}
    if fresh and start_loop(chief):
        kept |= set(fresh)
    if stored is None or kept != stored:
        write_sent(kept)
