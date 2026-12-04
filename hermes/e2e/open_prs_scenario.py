from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, FOOTER, PROJECT, Board, json_of, ledger
from pickup_scenario import cron

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

AUTHOR = "alice"
SESSION = "session_01E2Eopen"
MINUTE = 60


def head_of(number: int) -> str:
    return f"{number:040x}"


def open_prs_scenario(run: Run, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    run.update_gh(lambda gh: gh.update(pulls=[], login=AUTHOR, pr_comments={}))
    run.clock = time.time()
    board = Board(run)
    ledger(run)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, tool=cron)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def stamp(minutes_ago: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock - minutes_ago * MINUTE))

    def card(unit: str, prs: str, *, status: str = "ready", state: str = "in-progress", extra: tuple[str, ...] = (), notes: tuple[str, ...] = (), session: bool = True) -> None:
        rows = [f"Key: {key(unit)}", "Kind: unit", f"Project: {PROJECT}", f"Bot: {BOT}", "Outcome: merged-pr", f"State: {state}", *([f"PRs: {prs}"] if prs else []), "Added: 1.0", "Updated: 1.0",
                *([f"Run: 90 session {SESSION}"] if session else []), *extra]
        board.add_card(key(unit), unit, "\n".join(["**Goal:** Add a keyboard shortcut for the search box", "", "**Done means:** the shortcut works.", *notes, "", FOOTER, *rows]), status=status)

    def pull(number: int, unit: str, *, green: bool = True, labeled: bool = True, mergeable: bool = True, parents: int = 1, behind: bool = False, attempt: int = 1) -> None:
        head = head_of(number)

        def change(gh: dict) -> None:
            gh["pulls"].append({**run.pull(number, head), "author": AUTHOR, "body": f"Unit: {unit}\n\nChange", "additions": 10, "deletions": 5, "mergeable": mergeable,
                                **({} if labeled else {"labels": []})})
            gh["pull_files"][str(number)] = [{"filename": "src/part.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b", "changes": 2}]
            gh["check_runs"][head] = [{**check_run("check", (200 + number) * 100, "success" if green else "failure"), "completed_at": stamp(60)}]
            gh["runs"][str(200 + number)] = {**workflow_run(head, path=ci_path, pulls=((number, "main"),), run_id=200 + number, branch=f"dispatch/unit-{number}"),
                                             "status": "completed", "conclusion": "success" if green else "failure", "run_attempt": attempt}
            gh.setdefault("commit_parents", {})[head] = [f"{number}{n}".rjust(40, "0") for n in range(parents)]
            gh.setdefault("compare_status", {})[f"main...{head}"] = "diverged" if behind else "ahead"
            gh["pr_comments"][str(number)] = []
        run.update_gh(change)

    def land() -> dict:
        done = project("loop", "land")
        return json_of(done) if done[0] == 0 else {"error": done[2], "lines": []}

    def merged() -> list[int]:
        return sorted(m["pr"] for m in run.merged())

    assert run.kit("pickup", "off", bot=CHIEF, tool=cron)[0] == 0
    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0

    card("first-try", "", status="archived", state="folded")
    card("second-try", "71")
    pull(71, "first-try")
    card("named-unbound", "")
    pull(72, "named-unbound")
    pull(73, "no-card-at-all")
    pull(74, "not-a-kit-pull", labeled=False)

    status = {line.split(" | ", 1)[0]: line for line in project("status")[1].splitlines()}
    run.step("open pull requests: status never says ready to merge for a pull request that no pass can land, and says why",
             status["#71"].endswith("ready to merge") and "is not bound to this pull request" in status["#72"] and "no unit card for no-card-at-all" in status["#73"],
             "\n".join(line.split(" | ")[-1] for line in status.values())[:900])

    first = land()
    told = {row["key"]: row["line"] for row in first["lines"]}
    run.step("open pull requests: one whose body names a closed card lands through the open card that records it",
             71 in merged(), json.dumps({"merged": merged(), "holds": first.get("holds"), "waiting": first.get("waiting")})[:600])
    run.step("open pull requests: a labeled green one that no open card owns is never skipped in silence: one line for each head names the reason and the command; an unlabeled one gets none",
             set(told) == {f"72:{head_of(72)}:unowned", f"73:{head_of(73)}:unowned"} and "loop unit" in told[f"73:{head_of(73)}:unowned"]
             and {f"72:{head_of(72)}", f"73:{head_of(73)}"} <= set(first["open"]), json.dumps(first["lines"])[:700])

    bound = json_of(project("loop", "reconcile"))
    run.step("open pull requests: loop reconcile records a pull request on the open card its body names before any other work, and the next landing pass merges it",
             [row["pr"] for row in bound["bound"]] == [72] and land()["merged"][0]["pr"] == 72 and merged() == [71, 72], json.dumps(bound.get("bound")))

    run.update_gh(lambda gh: gh.update(branches=[{"name": f"claude/old-{i}", "sha": f"{i + 900:040x}"} for i in range(40)]))
    card("silent-cloud", "", extra=(f"Launch-at: {run.clock - 7200}",), status="running")
    before = len(run.gh_log.read_text().splitlines())
    json_of(project("loop", "reconcile"))
    calls = [json.loads(line) for line in run.gh_log.read_text().splitlines()[before:]]
    single = [c for c in calls if any("/commits/" + f"{i + 900:040x}" in a for a in c for i in range(40))]
    run.step("open pull requests: one unit with no pull request does not make loop reconcile read every session branch one by one",
             not single and len(calls) < 30, f"{len(single)} branch reads, {len(calls)} calls")

    card("t3-conflict", "75", extra=("Backend: t3code", "Thread: thread-75"), session=False)
    pull(75, "t3-conflict", mergeable=False)
    conflicts = {row["pr"]: row for row in json_of(project("session", "conflicts"))["conflicts"]}
    run.step("open pull requests: a conflict on a T3 Code unit is sent to its thread, not reported as a unit with no session",
             conflicts[75]["action"] == "steer-t3" and conflicts[75]["call"]["args"]["threadId"] == "thread-75" and "thread-75" in conflicts[75]["line"], json.dumps(conflicts[75])[:500])

    asked = tuple(f"CI follow-up: head {head_of(8000 + n)} {stamp(300 + n)}" for n in range(2))
    for number, unit, options in ((81, "red-behind", {"behind": True}), (82, "red-flaky", {}), (83, "red-twice", {"attempt": 2}), (84, "red-merged-main", {"behind": True, "parents": 2})):
        card(unit, str(number), notes=asked)
        pull(number, unit, green=False, **options)
    rows = {row["pr"]: row for row in json_of(project("session", "ci"))["ci"]}
    state = run.gh_now()
    run.step("open pull requests: a red one past its follow-ups gets main merged in when it is behind, else its failed jobs run once more, and only a failure that came back goes to a person",
             {n: rows[n]["action"] for n in (81, 82, 83, 84)} == {81: "updated", 82: "rerun", 83: "tell-owner", 84: "rerun"}
             and state.get("updated_branches") == [[81, head_of(81)]] and sorted(state.get("reruns", [])) == [282, 284], json.dumps({n: rows[n] for n in (81, 82, 83, 84)})[:900])

    update = "Closing summary (update, after the paste fix):\nDone: pasting an image works.\nSkipped: none.\nOpen questions: none.\nBlockers: none."
    run.update_gh(lambda gh: gh["pr_comments"].update({"82": [
        {"id": 1, "user": {"login": AUTHOR}, "body": "Closing summary:\nDone: the first change.", "created_at": stamp(90)},
        {"id": 2, "user": {"login": AUTHOR}, "body": update, "created_at": stamp(5)}]}))
    said = json_of(project("session", "summary", "red-flaky"))
    run.step("open pull requests: a later `Closing summary (update, ...):` comment is the unit's summary, not the first one", "pasting an image works" in said["summary"], json.dumps(said)[:400])
