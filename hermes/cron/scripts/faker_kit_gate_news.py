import json
import os
import re
import subprocess
from contextlib import suppress
from datetime import datetime
from pathlib import Path

import faker_kit_cron_list as cron_list
import faker_kit_gate as gate

KIT_OWNED = True
JOB = "faker-kit-chief-news"
HANDED_OVER = ("ok", "finished;")
READY = "ready to merge"
LATE_SECONDS = 15 * 60
FALLBACK = " (found on the fallback tick, no delivery arrived)"
UNREADABLE_PARTS = ("reviews", "checks")
CHANGES_ITEM = "changes_requested"
MAX_CLEARED = 200


def state_path() -> Path:
    return Path(gate.KIT_HOME) / "chief-news" / f"{gate.profile_name()}.json"


def read_news() -> dict:
    try:
        data = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def pending_lines() -> list[str]:
    pending = read_news().get("pending")
    return [str(entry["line"]) for entry in pending if isinstance(entry, dict) and "line" in entry] if isinstance(pending, list) else []


def write_news(data: dict) -> None:
    path = state_path()
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            out.write(json.dumps(data, sort_keys=True))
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


def tracked(report: dict | None = None) -> list[dict] | None:
    rows = (report if report is not None else news_report() or {}).get("tracked")
    return [row for row in rows if isinstance(row, dict) and {"unit", "number", "url", "state", "draft", "head"} <= set(row)] if isinstance(rows, list) else None


def request_events(report: dict | None) -> list[tuple[str, str]]:
    rows = (report or {}).get("requests")
    return [(f"{row['number']}|merge request needs the owner|{row['head']}|{row['at']}",
             f"Chief news: pull request #{row['number']} {row['url']} has a merge request that needs the owner: its new head changed the diff the owner approved, "
             "so it is not merged; ask the owner whether it still merges.")
            for row in rows if isinstance(row, dict) and {"number", "url", "head", "at"} <= set(row)] if isinstance(rows, list) else []


def session_events(report: dict | None) -> list[tuple[str, str]]:
    rows = (report or {}).get("notices")
    if not isinstance(rows, list):
        return []
    return [(f"session|{row['key']}", str(row["line"])) for row in rows if isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("line"), str)]


def ready_numbers(lines: list[str]) -> set[int]:
    ready = set()
    for line in lines:
        fields = gate.pull_fields(line)
        if fields and fields[-1] == READY and "ready" in fields:
            ready.add(int(fields[0][1:]))
    return ready


def late(at: object, now: float) -> str:
    return FALLBACK if isinstance(at, (int, float)) and not isinstance(at, bool) and now - at > LATE_SECONDS else ""


def problem_events(row: dict, now: float) -> list[tuple[str, str]]:
    problems, head, number = row.get("problems"), str(row["head"]), int(row["number"])
    if not isinstance(problems, dict) or not head:
        return []
    base, on = f"Chief news: unit {row['unit']} pull request #{number} {row['url']}", f"on head {head[:7]}"
    found = []
    for item in problems.get("changes_requested") or []:
        if isinstance(item, dict) and isinstance(item.get("reviewer"), str):
            who = "an automated reviewer" if item.get("automated") else "a person"
            found.append((f"{number}|changes requested|{head}|{item['reviewer']}", f"{base} has changes requested by {item['reviewer']} ({who}) {on}{late(item.get('at'), now)}."))
    ci = problems.get("ci")
    if isinstance(ci, dict) and isinstance(ci.get("kind"), str):
        name = "red" if ci["kind"] == "failed" else ci["kind"].replace("_", " ")
        detail = re.sub(r"[^ -~]", "?", str(ci.get("detail") or ""))[:120]
        found.append((f"{number}|ci {name}|{head}", f"{base} CI is {name}{f' ({detail})' if detail else ''} {on}{late(ci.get('at'), now)}."))
    if problems.get("conflict") is True:
        found.append((f"{number}|conflict|{head}", f"{base} conflicts with its base branch {on}."))
    unread = [part for part in problems.get("unreadable") or [] if part in UNREADABLE_PARTS]
    if unread:
        found.append((f"{number}|could not classify|{head}", f"{base} {on}: could not classify its {' and '.join(unread)}; read the pull request on GitHub."))
    return found


def is_problem(key: str) -> bool:
    kind = key.split("|")[1]
    return kind in ("changes requested", "conflict", "could not classify") or kind.startswith("ci ")


def events(rows: list[dict], ready: set[int], now: float = 0.0) -> list[tuple[str, str]]:
    found = []
    for row in rows:
        number, state = int(row["number"]), row["state"]
        kinds = [(state, "")] if state in ("merged", "closed") else [("opened", "")]
        if state == "open" and not row["draft"] and number in ready:
            kinds.append(("needs the owner", str(row["head"])))
        for kind, head in kinds:
            key = f"{number}|{kind}|{head}"
            found.append((key, f"Chief news: unit {row['unit']} pull request #{number} {row['url']} {kind}."))
        problems = problem_events(row, now) if state == "open" else []
        found += problems
        asked = {key.split("|")[3].lower() for key, _ in problems if key.split("|")[1] == "changes requested"}
        for item in row.get("items") or []:
            if isinstance(item, dict) and isinstance(item.get("line"), str) and isinstance(item.get("key"), str):
                found.append((f"{number}|summary|{item['key']}", item["line"]))
            elif state == "open" and isinstance(item, dict) and {"key", "class", "reviewer", "why"} <= set(item):
                if item["class"] == CHANGES_ITEM and str(item["reviewer"]).lower() in asked:
                    continue
                found.append((f"{number}|review|{item['key']}", f"Chief news: unit {row['unit']} pull request #{number} {row['url']} has an open review item "
                                                                f"({item['class']} from {item['reviewer']}): {item['why']}."))
    return found


def problem_state(data: dict, rows: list[dict] | None, current: list[str]) -> dict:
    opened = {key for key in data.get("open") or [] if isinstance(key, str) and key.count("|") >= 2}
    cleared = [key for key in data.get("cleared") or [] if isinstance(key, str)]
    if rows is None:
        return {"open": sorted(opened), "cleared": cleared}
    unknown = {str(row["number"]) for row in rows if isinstance(row.get("problems"), dict) and row["problems"].get("unreadable")}
    now_open = set(current) | {key for key in opened if key.split("|")[0] in unknown}
    return {"open": sorted(now_open), "cleared": sorted(set(cleared) | (opened - now_open))[-MAX_CLEARED:]}


def fire(profile: str, since: float) -> str | None:
    try:
        subprocess.run(["hermes", "-p", profile, "cron", "run", JOB], env=gate.child_env(), capture_output=True, text=True,
                       timeout=gate.HERMES_TIMEOUT_SECONDS, check=False)
        done = subprocess.run(["hermes", "-p", profile, "cron", "list", "--all"], env=gate.child_env(), capture_output=True, text=True,
                              timeout=gate.HERMES_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as err:
        return f"hermes did not run ({type(err).__name__})"
    entry = cron_list.cron_jobs(done.stdout).get(JOB) if done.returncode == 0 else None
    if entry is None:
        return f"the {JOB} job is not in this profile"
    last = cron_list.last_run(entry)
    try:
        ran = datetime.fromisoformat(last.at).timestamp() if last else None
    except ValueError:
        ran = None
    if last is None or ran is None or ran < since:
        return "the delivery run left no receipt"
    return None if last.outcome.startswith(HANDED_OVER) else "the delivery receipt has not settled"


def deliver(lines: list[str], now: float) -> str | None:
    report = news_report()
    rows = tracked(report)
    data = read_news()
    sent = set(data.get("sent") or [])
    pending = [entry for entry in data.get("pending") or [] if isinstance(entry, dict) and "key" in entry and "line" in entry]
    known = sent | {entry["key"] for entry in pending}
    found = events(rows, ready_numbers(lines), now) if rows is not None else []
    kept = problem_state(data, rows, [key for key, _ in found if is_problem(key)])
    if rows is not None:
        fresh = [(key, line) for key, line in found if key not in known]
        if not data:
            sent |= {key for key, line in fresh if key.split("|")[1] in ("merged", "closed")}
            fresh = [(key, line) for key, line in fresh if key not in sent]
        fresh += [(key, line) for key, line in [*request_events(report), *session_events(report)] if key not in known]
        pending += [{"key": key, "line": line} for key, line in fresh]
    if not pending:
        if rows is not None and (not data or kept != {"open": data.get("open") or [], "cleared": data.get("cleared") or []}):
            write_news({**kept, "sent": sorted(sent), "pending": [], "failure": data.get("failure")})
        return None
    write_news({**kept, "sent": sorted(sent), "pending": pending, "failure": data.get("failure")})
    failure = fire(gate.profile_name(), int(now))
    if failure is None:
        write_news({**kept, "sent": sorted(sent | {entry["key"] for entry in pending}), "pending": [], "failure": None})
        return None
    write_news({**kept, "sent": sorted(sent), "pending": pending, "failure": failure})
    if failure == data.get("failure"):
        return None
    return f"{len(pending)} chief news note(s) not delivered yet: {failure}; the next event wake retries them"
