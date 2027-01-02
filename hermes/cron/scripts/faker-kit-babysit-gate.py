import json
import re
import time

import faker_kit_gate as gate
import faker_kit_gate_chief as chief

KIT_OWNED = True
JOB = "faker-kit-babysit"
BOARD_UNREAD = "board-unread"
CI_LAUNCHES = ("launch-main-fix", "launch-fix", "replace")
ISSUES = ("issues",)
REQUESTS = ("merge", "--pending")
SUMMARIES = ("item", "summaries")
RECONCILE = ("loop", "reconcile")
READY = ("loop", "ready")
CONFLICTS = ("session", "conflicts")
CI = ("session", "ci")
SCAN = ("item", "scan")
LAND = ("loop", "land")
PICKUP = ("pickup", "status", "--no-job")
STATUS = ("status",)
NEWS = ("news",)
CHECK = ("loop", "check")
TICK = [(ISSUES, True), (REQUESTS, False), (SUMMARIES, False), (RECONCILE, False), (READY, False), (CONFLICTS, False), (CI, False), (SCAN, False), (LAND, False),
        (PICKUP, False), (STATUS, True), (NEWS, False), (CHECK, False)]
SETTLE = [(REQUESTS, False), (RECONCILE, False)]
SKILL_REFERENCES = (
    (re.compile(r"faker-kit (session conflicts|item scan|session ci):|.*\b(CI billing blocked|CI never started|CI queued over threshold|CI running over limit)\b"), "pr-problems.md"),
    (re.compile(r"faker-kit loop land:|Merge request:"), "merge.md"),
    (re.compile(r"Ready card to pick up:|faker-kit pickup:|faker-kit loop reconcile: unit .* was blocked"), "launch-a-unit.md"),
    (re.compile(r"faker-kit session:|faker-kit loop check: .*\bunit \S+: (" + "|".join(gate.LIVENESS_CLASSES) + "):"), "session-health.md"),
)
REASON_PREFIX = "The babysit gate woke this tick because "
READ_FIRST = "Read first: {} (files of the dispatch skill, loaded with skill_view and a file_path)"


def listed_issues(answers: gate.Answers) -> list[object]:
    done = answers.required(*ISSUES)
    report = gate.parse_json(done, "issues")
    issues = report.get("issues") if isinstance(report, dict) else None
    if not isinstance(issues, list):
        gate.fail("faker-kit issues printed an unexpected report shape", done.stderr)
    return issues


def told_keys(finding: dict) -> list[str]:
    keys = finding.get("told_keys")
    return [str(key) for key in keys] if isinstance(keys, list) and keys else [f"{finding.get('card')}|{gate.digest_of(str(finding.get('line')))}"]


def kept_unread(told: set[str], report: dict) -> set[str]:
    unread = report.get("unread")
    skipped = {str(card) for card in report.get("unreached") or []} | {str(row.get("id")) for row in unread or [] if isinstance(row, dict)}
    return {key for key in told if key.partition("|")[0] in skipped}


def card_check(answers: gate.Answers, told: set[str]) -> tuple[str | None, list[object], set[str]]:
    done = answers.of(*CHECK)
    try:
        report = json.loads(done.stdout) if done.returncode in (0, 4) else None
    except ValueError:
        report = None
    findings = report.get("findings") if isinstance(report, dict) else None
    if not isinstance(findings, list):
        unread = "faker-kit loop check could not read the board this tick; run faker-kit loop check"
        return None if BOARD_UNREAD in told else unread, [], told | {BOARD_UNREAD}
    wrong = [f for f in findings if isinstance(f, dict) and f.get("needs_action") and f.get("class") not in gate.LIVENESS_CLASSES]
    kept = kept_unread(told, report) | {key for f in wrong for key in told_keys(f)}
    fresh = [f for f in wrong if not told.issuperset(told_keys(f))]
    if not fresh:
        return None, findings, kept
    unreached = report.get("unreached")
    partial = f" (partial pass, {len(unreached)} card(s) not reached yet)" if report.get("partial") is True and isinstance(unreached, list) else ""
    return f"faker-kit loop check: {len(fresh)} new card(s) need action{partial}, first: {fresh[0].get('line')}; run faker-kit loop check for every fix line", findings, kept


def read_told(kind: str = "settle") -> set[str]:
    return gate.read_told(JOB, kind)


def write_told(keys: set[str], kind: str = "settle") -> None:
    gate.write_told(JOB, keys, kind)


def settle_cards(answers: gate.Answers) -> tuple[dict[str, str], dict[str, str], bool]:
    report = gate.report_of(answers.of(*RECONCILE))
    entries = report.get("entries") if isinstance(report, dict) else None
    if not isinstance(entries, dict):
        return {"could-not-run": "faker-kit loop reconcile could not settle the unit cards this tick; run faker-kit loop reconcile"}, {}, False
    found: dict[str, str] = {}
    notices: dict[str, str] = {}
    for row in report.get("blocked") or []:
        if isinstance(row, dict) and row.get("blocked") is True:
            unit = str(row.get("unit"))
            key = f"blocked:{row.get('card')}"
            head = f"faker-kit loop reconcile: unit {unit} (card {row.get('card')}) was blocked: its session left no pull request after the one steer."
            if unit.endswith("-2"):
                found[key] = (f"{head} {unit} is already a replacement, so this is replace: the owner decides whether to start a second one. "
                              "Tell the owner once and launch nothing until their decision is recorded.")
            else:
                reason = f"no pull request after the steer; replaced by {unit}-2"
                found[key] = (f"{head} The kit never relaunches it (a second paid session); you replace it once, logged on the card, never while the first session can still push. "
                              f"Run faker-kit loop close {unit} --as superseded --reason \"{reason}\", "
                              f"then faker-kit loop unit {unit}-2 --title \"<the unit's title>\", write its brief again and launch it "
                              "(the launch claims the card and allows one session per unit); a second replacement needs the owner")
        elif isinstance(row, dict):
            found[f"block-refused:{row.get('card')}:{row.get('detail', '')}"] = f"faker-kit loop reconcile: could not block unit {row.get('unit')} ({row.get('detail', '')}); the next pass retries"
    for row in [*(report.get("asked") or []), *(report.get("said") or [])]:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("line"), str):
            found[row["key"]] = row["line"]
    for row in entries.get("refused") or []:
        if isinstance(row, dict):
            card = row.get("card") or row.get("id")
            found[f"refused:{card}:{row.get('head', '')}:{row.get('classification', 'unknown')}"] = (
                f"faker-kit loop reconcile: card {card} was refused ({row.get('classification', 'unknown')}: {row.get('detail', '')}); "
                "its claim is released and the kit tries again only after a growing hold or when the head moves")
    for row in entries.get("completion_pending") or []:
        if isinstance(row, dict):
            card = row.get("card") or row.get("id")
            notices[f"pending:{card}:{row.get('head', '')}"] = (
                f"Notice, not a blocker: unit {row.get('id')} (card {card}) is merged on GitHub and closed in the kit, and its slot is free; Kanban has not completed the card yet "
                f"({row.get('classification', 'unknown')}: {row.get('detail', '')}); the kit retries on its own and needs nothing from you")
    for row in entries.get("unreadable") or []:
        if isinstance(row, dict):
            found[f"unreadable:{row.get('id')}:{row.get('reason', '')}"] = f"faker-kit loop reconcile: could not read GitHub for unit {row.get('id')} ({row.get('reason', '')}); the next tick retries"
    for row in report.get("unread") or []:
        if isinstance(row, dict):
            found[f"unread:{row.get('id')}:{row.get('reason', '')}"] = f"faker-kit loop reconcile: could not read card {row.get('id')} ({row.get('reason', '')}); the next pass retries"
    return found, notices, report.get("partial") is True


def request_notices(answers: gate.Answers) -> dict[str, str]:
    report = gate.report_of(answers.of(*REQUESTS))
    rows = report.get("notices") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        return {"could-not-run": "faker-kit merge --pending could not run this tick; run faker-kit merge --pending"}
    return {str(row["key"]): str(row["line"]) for row in rows if isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("line"), str)}


def ready_lines(answers: gate.Answers) -> dict[str, str]:
    report = gate.report_of(answers.of(*READY))
    if not isinstance(report, dict) or not isinstance(report.get("lines"), list):
        return {"could-not-run": "faker-kit loop ready could not check the draft unit pull requests this tick; run faker-kit loop ready --dry-run"}
    found = {f"marked:{line}": str(line) for line in report["lines"]}
    for row in report.get("failed") or []:
        if isinstance(row, dict):
            found[f"failed:{row.get('pr')}:{row.get('head')}:{row.get('reason')}"] = (
                f"faker-kit loop ready: could not mark #{row.get('pr')} ready for review ({row.get('reason')}); the next tick retries")
    return found


SUFFIXED_CONFLICTS = ("steer-t3", "replace")
CONFLICT_SUFFIX = ":conflict"


def conflict_lines(answers: gate.Answers) -> tuple[dict[str, str], set[str] | None, set[str]]:
    report = gate.report_of(answers.of(*CONFLICTS))
    rows = report.get("conflicts") if isinstance(report, dict) else None
    open_keys = report.get("open") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not isinstance(open_keys, list):
        return {"could-not-run": "faker-kit session conflicts could not run this tick; run faker-kit session conflicts"}, None, set()
    found: dict[str, str] = {}
    unsettled: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("pr"), int) or not isinstance(row.get("head"), str):
            continue
        if row.get("decision") == "repoll":
            unsettled.add(f"{row['pr']}:{row['head']}")
        action = row.get("action")
        if action in ("tell-owner", *SUFFIXED_CONFLICTS) and isinstance(row.get("line"), str):
            found[f"{row['pr']}:{row['head']}" + (f":{action}" if action in SUFFIXED_CONFLICTS else "")] = f"faker-kit session conflicts: {row['line']}"
        seen = row.get("conflict")
        if isinstance(seen, dict) and isinstance(seen.get("base"), str) and isinstance(seen.get("line"), str):
            found[f"{row['pr']}:{row['head']}:{seen['base'][:12]}{CONFLICT_SUFFIX}"] = f"faker-kit session conflicts: {seen['line']}"
    return found, {key for key in open_keys if isinstance(key, str)}, unsettled


def open_pull_of(key: str) -> str:
    return ":".join(key.split(":")[:2])


def ci_key(row: dict, day: str) -> str:
    if isinstance(row.get("cause"), str):
        return f"main:{row['cause']}:{row['action']}"
    return f"{row['pr']}:{row['head']}:{row['action']}" + (f"|{day}" if row["action"] in CI_LAUNCHES else "")


def ci_lines(answers: gate.Answers) -> tuple[dict[str, str], set[str] | None]:
    report = gate.report_of(answers.of(*CI))
    rows = report.get("ci") if isinstance(report, dict) else None
    open_keys = report.get("open") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not isinstance(open_keys, list):
        return {"could-not-run": "faker-kit session ci could not run this tick; run faker-kit session ci"}, None
    day = time.strftime("%Y-%m-%d", time.gmtime())
    found = {ci_key(row, day): f"faker-kit session ci: {row['line']}" for row in rows
             if isinstance(row, dict) and isinstance(row.get("line"), str) and isinstance(row.get("pr"), int) and isinstance(row.get("head"), str) and isinstance(row.get("action"), str)}
    return found, {key for key in open_keys if isinstance(key, str)}


def land_lines(answers: gate.Answers) -> tuple[dict[str, str], set[str] | None, tuple[str, ...]]:
    report = gate.report_of(answers.of(*LAND))
    rows = report.get("lines") if isinstance(report, dict) else None
    open_keys = report.get("open") if isinstance(report, dict) else None
    landed = report.get("landed") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not isinstance(open_keys, list) or not isinstance(landed, list):
        return {"could-not-run": "faker-kit loop land could not decide the ready pull requests this tick; run faker-kit loop land --dry-run"}, None, ()
    found = {str(row["key"]): str(row["line"]) for row in rows if isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("line"), str)}
    for row in report.get("failed") or []:
        if isinstance(row, dict):
            found[f"failed:{row.get('pr')}:{row.get('reason', '')}"] = f"faker-kit loop land: could not decide #{row.get('pr')} ({row.get('reason', '')}); the next tick retries"
    return found, {key for key in open_keys if isinstance(key, str)}, tuple(str(number) for number in landed if isinstance(number, str))


def owner_merges(landing: dict[str, str]) -> frozenset[int]:
    return frozenset(int(number) for key in landing if key.endswith(":owner") and (number := key.split(":", 1)[0]).isdecimal())


def item_lines(answers: gate.Answers) -> dict[str, str]:
    report = gate.report_of(answers.of(*SCAN))
    rows = report.get("lines") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        return {"could-not-run": "faker-kit item scan could not read the review feedback on your pull requests this tick; run faker-kit item scan"}
    found = {str(row["key"]): f"faker-kit item scan: {row['line']}" for row in rows if isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("line"), str)}
    for row in report.get("items") or []:
        if isinstance(row, dict) and row.get("action") == "unreadable":
            found[f"unreadable:{row.get('pr')}:{row.get('reason', '')}"] = f"faker-kit item scan: could not read the reviews of #{row.get('pr')} ({row.get('reason', '')}); the next tick retries"
    return found


def summary_item_lines(answers: gate.Answers) -> dict[str, str]:
    report = gate.report_of(answers.of(*SUMMARIES))
    rows = report.get("lines") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        return {"could-not-run": "faker-kit item summaries could not read the closing summaries this tick; run faker-kit item summaries"}
    found = {str(row["key"]): f"faker-kit item summaries: {row['line']}" for row in rows if isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("line"), str)}
    found.update({row["key"]: row["line"] for row in report.get("said") or [] if isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("line"), str)})
    for row in report.get("units") or []:
        if isinstance(row, dict) and row.get("unreadable"):
            found[f"unreadable:{row.get('unit')}:{row['unreadable']}"] = f"faker-kit item summaries: could not read the summary of unit {row.get('unit')} ({row['unreadable']}); the next tick retries"
    return found


def pickup_lines(answers: gate.Answers) -> dict[str, str]:
    report = gate.report_of(answers.of(*PICKUP))
    rows = report.get("pickup") if isinstance(report, dict) and report.get("enabled") is True else None
    return {str(row["card"]): f"Ready card to pick up: {row['unit']} (card {row['card']})" for row in rows or []
            if isinstance(row, dict) and isinstance(row.get("unit"), str) and isinstance(row.get("card"), str)}


def references_to_read(lines: list[str], issues: list[object]) -> list[str]:
    found = {"bug-reports.md"} if issues else set()
    for line in lines:
        text = line.removeprefix(REASON_PREFIX)
        found.update(name for pattern, name in SKILL_REFERENCES if pattern.match(text))
    return sorted(found)


def settle_in_silence() -> None:
    answers = gate.run_batch(SETTLE)
    requests = request_notices(answers)
    settled, _, _ = settle_cards(answers)
    once = {line for key, line in requests.items() if key != "could-not-run"} | {line for key, line in settled.items() if key.startswith(("blocked:", "asked:", "said:"))}
    if once:
        write_told(read_told("held") | once, "held")


def main() -> None:
    if gate.cord_pulled():
        settle_in_silence()
        gate.quiet()
        return
    held = read_told("held")
    answers = gate.run_batch(TICK)
    issues = listed_issues(answers)
    requests = request_notices(answers)
    told_requests = read_told("requests")
    fresh_requests = [line for key, line in requests.items() if key not in told_requests]
    if told_requests != set(requests):
        write_told(set(requests), "requests")
    summarized = summary_item_lines(answers)
    told_summaries = read_told("summaries")
    fresh_summaries = [line for key, line in summarized.items() if key not in told_summaries]
    if told_summaries != set(summarized):
        write_told(set(summarized), "summaries")
    settled, pending, partial = settle_cards(answers)
    told = read_told()
    refusals = [line for key, line in settled.items() if key not in told]
    kept_settled = told | set(settled) if partial else set(settled)
    if told != kept_settled:
        write_told(kept_settled)
    flipped = ready_lines(answers)
    told_ready = read_told("ready")
    fresh_ready = [line for key, line in flipped.items() if key not in told_ready]
    if told_ready != set(flipped):
        write_told(set(flipped), "ready")
    flagged, still_open, unsettled = conflict_lines(answers)
    told_conflicts = read_told("conflicts")
    conflicts = [line for key, line in flagged.items() if key not in told_conflicts]
    kept = {key for key in told_conflicts if still_open is None or (open_pull_of(key) in still_open and (not key.endswith(CONFLICT_SUFFIX) or key in flagged or open_pull_of(key) in unsettled))}
    kept |= set(flagged)
    if kept != told_conflicts:
        write_told(kept, "conflicts")
    red, ci_open = ci_lines(answers)
    told_ci = read_told("ci")
    ci = [line for key, line in red.items() if key not in told_ci]
    kept_ci = {key for key in told_ci if ci_open is None or key.rsplit(":", 1)[0] in ci_open} | set(red)
    if kept_ci != told_ci:
        write_told(kept_ci, "ci")
    reviewed = item_lines(answers)
    told_items = read_told("items")
    fresh_items = [line for key, line in reviewed.items() if key not in told_items]
    if told_items != set(reviewed):
        write_told(set(reviewed), "items")
    landing, land_open, landed = land_lines(answers)
    told_land = read_told("land")
    land = [line for key, line in landing.items() if key not in told_land]
    kept_land = {key for key in told_land if land_open is None or key.rsplit(":", 1)[0] in land_open} | set(landing)
    if kept_land != told_land:
        write_told(kept_land, "land")
    picked = pickup_lines(answers)
    told_picks = read_told("pickup")
    fresh_picks = [line for key, line in picked.items() if key not in told_picks]
    if told_picks != set(picked):
        write_told(set(picked), "pickup")
    lines = gate.untold_notices(JOB, gate.labeled_lines(gate.collapse(gate.status_lines(answers.required(*STATUS)))), time.time())
    news = f"faker-kit issues lists {len(issues)} issue(s) to handle" if issues else None
    chief.wake_chief(answers.of(*NEWS), owner_merges(landing))
    posts, posted = chief.thread_posts(answers.of(*NEWS), read_told("thread"))
    told_cards = read_told("cards")
    cards, findings, kept_cards = card_check(answers, told_cards)
    if kept_cards != told_cards:
        write_told(kept_cards, "cards")
    ready = f"faker-kit pickup: {len(fresh_picks)} ready unit card(s) to pick up" if fresh_picks else None
    news = (news or (min(held) if held else None) or cards or ("the owner's chat thread has news to post" if posts else None)
            or (fresh_requests[0] if fresh_requests else None) or (refusals[0] if refusals else None) or (fresh_ready[0] if fresh_ready else None)
            or (conflicts[0] if conflicts else None) or (ci[0] if ci else None) or (land[0] if land else None) or (fresh_items[0] if fresh_items else None)
            or (fresh_summaries[0] if fresh_summaries else None) or ready)
    told_pending = read_told("pending")
    notices = [line for key, line in pending.items() if key not in told_pending]
    wake = gate.tick(JOB, lines, time.time(), news, summaries=True, stuck=gate.stuck_units(time.time(), findings), landed=landed)
    kept_pending = {key for key in told_pending if partial or key in pending} | (set(pending) if wake is not None else set())
    if kept_pending != told_pending:
        write_told(kept_pending, "pending")
    if held:
        write_told(set(), "held")
    if posts and wake is not None:
        write_told(posted, "thread")
    if wake is None:
        gate.quiet()
        return
    body = [
        *wake.lines,
        *([cards] if cards else []),
        *posts,
        *sorted(held),
        *(line for line in [*fresh_requests, *refusals] if line not in held),
        *notices,
        *fresh_ready,
        *conflicts,
        *ci,
        *land,
        *fresh_items,
        *fresh_summaries,
        *fresh_picks,
        *([wake.summary] if wake.summary else []),
        *wake.stuck,
    ]
    reason = f"{REASON_PREFIX}{wake.reason.partition(chr(10))[0]}."
    reads = references_to_read([reason, *body], issues)
    gate.say(
        reason,
        "faker-kit issues:",
        json.dumps({"issues": issues}, sort_keys=True),
        *([READ_FIRST.format(", ".join(f"references/{name}" for name in reads))] if reads else []),
        "faker-kit status:",
        *body,
    )


main()
