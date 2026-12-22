import json
import subprocess
import sys
import time

import faker_kit_gate as gate
import faker_kit_story as story
import faker_kit_told as told

KIT_OWNED = True
JOB = told.LOOP_JOB
PART_KEYS = ("id", "project", "state", "prs", "waits_on")
MAX_TOLD_STORY = 600
MAX_NOTICE_PULLS = 12
OWNER_STORY, OUTCOMES, BOT_STORY = "owner_story", "outcomes", "bot_story"
STORY_ROUTES = {story.OWNER_DECIDES: OWNER_STORY, story.MERGED: OUTCOMES, story.SILENT: OUTCOMES, story.PARKED: OUTCOMES, story.LAUNCH_WAITS: OUTCOMES,
                story.UNPICKED_LATE: OUTCOMES}
KEPT_PREFIXES = (story.MAIN_KEY_PREFIX, story.SILENT_KEY_PREFIX, story.UNPICKED_KEY_PREFIX)
OWNER_PART_STATES = ("blocked", "ready-to-merge")
OUTCOME_PART_STATES = ("merged", "abandoned")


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


def notice_pulls(row: dict) -> list[dict]:
    pulls = row.get("pulls")
    found = [pull for pull in pulls if isinstance(pull, dict) and isinstance(pull.get("repo"), str) and isinstance(pull.get("number"), int)
             and isinstance(pull.get("url"), str)] if isinstance(pulls, list) else []
    return sorted(found, key=lambda pull: (pull["repo"], pull["number"]))


def notice_line(row: dict, pulls: list[dict], key: str) -> str:
    held_up = "; ".join(f'{pull["repo"]}#{pull["number"]} {pull["url"]}' for pull in pulls[:MAX_NOTICE_PULLS])
    more = f"; and {len(pulls) - MAX_NOTICE_PULLS} more" if len(pulls) > MAX_NOTICE_PULLS else ""
    return (f"{gate.NOTICE} CI is {str(row['kind']).replace('_', ' ')} on {len(row['repos'])} repositories of {row['org']} ({', '.join(row['repos'])}): {row['cause']}. "
            f"Pull requests that wait on it: {held_up or 'none open'}{more}. Bots plan no fix for it; the owner fixes the account or the runner. Told key: {key}")


def ci_notices(now: float) -> list[str]:
    try:
        done = subprocess.run([gate.WRAPPER, "loop", "ci"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
        rows = json.loads(done.stdout).get("causes") if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return []
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    held = gate.read_told(JOB, told.CI_CAUSES)
    shown = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("repos"), list) and isinstance(row.get("org"), str) and isinstance(row.get("cause"), str) and isinstance(row.get("kind"), str):
            pulls = notice_pulls(row)
            key = told.ci_key(day, row["org"], row["kind"], row["cause"], [f"{pull['repo']}#{pull['number']}" for pull in pulls])
            if key not in held:
                shown.append(notice_line(row, pulls, key))
    gate.keep_told(JOB, told.CI_CAUSES, lambda kept: {key for key in kept if key.startswith(day)})
    return shown


def owner_asks() -> list[dict]:
    try:
        done = subprocess.run([gate.WRAPPER, "loop", "asks"], env=gate.child_env(), capture_output=True, text=True, timeout=gate.TIMEOUT_SECONDS, check=False)
        rows = json.loads(done.stdout).get("asks") if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return []
    current = {row["key"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("key"), str)} if isinstance(rows, list) else {}
    held = gate.read_told(JOB, told.ASKS)
    gate.keep_told(JOB, told.ASKS, lambda kept: kept & set(current))
    return [row for key, row in current.items() if key not in held]


def story_row(row: object) -> bool:
    return isinstance(row, dict) and isinstance(row.get("keys"), list) and all(isinstance(key, str) for key in row["keys"]) and isinstance(row.get("events"), list)


def owner_story() -> list[dict]:
    held = gate.read_told(JOB, told.STORY)
    try:
        done = subprocess.run([gate.WRAPPER, "loop", "story", "--told-stdin"], input=json.dumps({"told": sorted(held)}), env=gate.child_env(), capture_output=True, text=True,
                              timeout=gate.TIMEOUT_SECONDS, check=False)
        report = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        report = None
    rows = report.get("story") if isinstance(report, dict) else None
    scopes = report.get("scopes") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not isinstance(scopes, list) or not all(story_row(row) for row in rows):
        sys.stderr.write("faker-kit gate: faker-kit loop story could not be read this run; the next run tries again\n")
        return []
    forgotten = {key for key in report.get("forget") or [] if isinstance(key, str)}

    def forget(kept: set[str]) -> set[str]:
        kept = kept - forgotten
        return {key for key in kept if key.split("|", 1)[0] in scopes or key.startswith(KEPT_PREFIXES)} if len(kept) > MAX_TOLD_STORY else kept

    gate.keep_told(JOB, told.STORY, forget)
    return rows


def split_row(row: dict) -> dict[str, dict]:
    events, keys = row["events"], row["keys"]
    extra = keys[len(events):]
    parts: dict[str, dict] = {}
    for route in (OWNER_STORY, OUTCOMES, BOT_STORY):
        own = [index for index, event in enumerate(events) if STORY_ROUTES.get(event, BOT_STORY) == route]
        if own:
            parts[route] = {**row, "events": [events[i] for i in own], "keys": [keys[i] for i in own if i < len(keys)] + extra,
                            **({} if route == OWNER_STORY else {"owner_reason": ""})}
            extra = []
    return parts


def split_story(rows: list[dict]) -> dict[str, list[dict]]:
    split = [split_row(row) for row in rows]
    return {route: [parts[route] for parts in split if route in parts] for route in (OWNER_STORY, OUTCOMES, BOT_STORY)}


def split_report(parts: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    return ([part for part in parts if part["state"] in OWNER_PART_STATES], [part for part in parts if part["state"] in OUTCOME_PART_STATES],
            [part for part in parts if part["state"] not in (*OWNER_PART_STATES, *OUTCOME_PART_STATES)])


def main() -> None:
    settle_parts()
    if gate.cord_pulled():
        gate.quiet()
        return
    parts, to_report = read_report(gate.run_kit("loop", "--all"))
    due, to_report = distinct(due_waiting(parts)), distinct(to_report)
    notices = ci_notices(time.time())
    asks = owner_asks()
    stories = split_story(owner_story())
    to_report, closed, bot_report = split_report(to_report)
    news = {"owner_asks": asks, **stories, "outcome_parts": closed, "bot_report": bot_report}
    if not due and not to_report and not notices and not any(news.values()):
        gate.quiet()
        return
    gate.say(
        "The loop gate woke this tick because a waiting part is due, a part has news for the owner, something waits on the owner, or the owner's work has a turn to tell or went quiet.",
        *notices,
        "faker-kit loop:",
        json.dumps({"due_waiting": due, "to_report": to_report, **{name: rows for name, rows in news.items() if rows}}, sort_keys=True),
    )


main()
