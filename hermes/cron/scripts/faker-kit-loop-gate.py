import json
import subprocess
import sys
import time

import faker_kit_gate as gate

KIT_OWNED = True
JOB = "faker-kit-loop"
PART_KEYS = ("id", "project", "state", "prs", "waits_on")
MAX_TOLD_STORY = 600


def valid_part(part: object) -> bool:
    return isinstance(part, dict) and all(key in part for key in PART_KEYS) and isinstance(part["prs"], list)


def read_report(done: subprocess.CompletedProcess[str]) -> tuple[list[dict], list[dict]]:
    report = gate.parse_json(done, "loop --all")
    parts = report.get("open") if isinstance(report, dict) else None
    to_report = report.get("to_report") if isinstance(report, dict) else None
    if not isinstance(parts, list) or not isinstance(to_report, list) or not all(valid_part(part) for part in [*parts, *to_report]):
        gate.fail("faker-kit loop --all printed an unexpected report shape", done.stderr)
    return parts, to_report


def distinct(parts: list[dict]) -> list[dict]:
    ids: set[object] = set()
    pulls: set[tuple[str, object]] = set()
    kept = []
    for part in parts:
        claimed = {(str(part["project"]), pr) for pr in part["prs"]}
        if part["id"] in ids or (claimed and claimed <= pulls):
            continue
        ids.add(part["id"])
        pulls |= claimed
        kept.append(part)
    return kept


def due_waiting(parts: list[dict]) -> list[dict]:
    merged = {(part["project"], pr) for part in parts if part["state"] == "merged" for pr in part["prs"]}
    due = []
    for part in parts:
        project, _, number = str(part["waits_on"] or "").rpartition("#")
        if part["state"] == "waiting" and number.isdecimal() and (project, int(number)) in merged:
            due.append(part)
    return due


def settle_parts() -> None:
    try:
        subprocess.run([gate.WRAPPER, "loop", "reconcile"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return


def ci_notices(now: float) -> list[str]:
    try:
        done = subprocess.run([gate.WRAPPER, "loop", "ci"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
        rows = json.loads(done.stdout).get("causes") if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return []
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    told = gate.read_told(JOB, "ci-causes")
    fresh = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("repos"), list) and isinstance(row.get("org"), str) and isinstance(row.get("cause"), str):
            key = f"{day}|{row['org']}|{row['kind']}|{row['cause']}"
            if key not in told:
                fresh[key] = (f"{gate.NOTICE} CI is {str(row['kind']).replace('_', ' ')} on {len(row['repos'])} repositories of {row['org']} "
                              f"({', '.join(row['repos'])}): {row['cause']}. Bots plan no fix for it; the owner fixes the account or the runner.")
    if fresh:
        gate.write_told(JOB, {key for key in told if key.startswith(day)} | set(fresh), "ci-causes")
    return list(fresh.values())


def owner_asks() -> list[dict]:
    try:
        done = subprocess.run([gate.WRAPPER, "loop", "asks"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
        rows = json.loads(done.stdout).get("asks") if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return []
    current = {row["key"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("key"), str)} if isinstance(rows, list) else {}
    told = gate.read_told(JOB, "asks")
    if told != set(current):
        gate.write_told(JOB, set(current), "asks")
    return [row for key, row in current.items() if key not in told]


def story_row(row: object) -> bool:
    return isinstance(row, dict) and isinstance(row.get("keys"), list) and all(isinstance(key, str) for key in row["keys"]) and isinstance(row.get("events"), list)


def owner_story() -> list[dict]:
    told = gate.read_told(JOB, "story")
    try:
        done = subprocess.run([gate.WRAPPER, "loop", "story", "--told-stdin"], input=json.dumps({"told": sorted(told)}), env=gate.child_env(), capture_output=True, text=True,
                              timeout=gate.TIMEOUT_SECONDS, check=False)
        report = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        report = None
    rows = report.get("story") if isinstance(report, dict) else None
    scopes = report.get("scopes") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not isinstance(scopes, list) or not all(story_row(row) for row in rows):
        sys.stderr.write("faker-kit gate: faker-kit loop story could not be read this run; the next run tries again\n")
        return []
    forgotten = report.get("forget") if isinstance(report, dict) else None
    kept = (told | {key for row in rows for key in row["keys"]}) - {key for key in forgotten or [] if isinstance(key, str)}
    if len(kept) > MAX_TOLD_STORY:
        kept = {key for key in kept if key.split("|", 1)[0] in scopes or key.startswith("main|")}
    if kept != told:
        gate.write_told(JOB, kept, "story")
    return [{name: value for name, value in row.items() if name != "keys"} for row in rows]


def main() -> None:
    settle_parts()
    if gate.cord_pulled():
        gate.quiet()
        return
    parts, to_report = read_report(gate.run_kit("loop", "--all"))
    due, to_report = distinct(due_waiting(parts)), distinct(to_report)
    notices = ci_notices(time.time())
    asks = owner_asks()
    stories = owner_story()
    if not due and not to_report and not notices and not asks and not stories:
        gate.quiet()
        return
    gate.say(
        "The loop gate woke this tick because a waiting part is due, a part has news for the owner, something waits on the owner, or a pull request of the owner's work has a turn to tell.",
        *notices,
        "faker-kit loop:",
        json.dumps({"due_waiting": due, "to_report": to_report, **({"owner_asks": asks} if asks else {}), **({"owner_story": stories} if stories else {})}, sort_keys=True),
    )


main()
