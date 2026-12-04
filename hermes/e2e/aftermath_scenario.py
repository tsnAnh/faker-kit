from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, PROJECT, Board, ledger

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

APP = {"id": 15368, "slug": "github-actions"}
PATCH = "@@ -10,3 +10,3 @@ def f():\n context a\n-old line\n+new line\n context b"
HOUR = 3600
TIP = "e" * 40
DEPLOY_PATH = ".github/workflows/deploy.yml"
MIGRATION = "db/migrations/0042_add_index.sql"
LATER = "docs/later.md"


def merge_commit(number: int) -> str:
    return f"{number:040x}"


def parent_of(number: int) -> str:
    return f"{number + 5000:040x}"


def aftermath_scenario(run: Run, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    run.update_gh(lambda gh: gh.update(pulls=[], login="kit-machine", pr_comments={}, main_head=TIP, commit_parents={}, compare={TIP: [{"filename": LATER, "status": "modified"}]}))

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def pass_over(*argv: str) -> dict[int, dict]:
        done = project("session", "ci", *argv)
        assert done[0] == 0, done[2]
        return {row["pr"]: row for row in json.loads(done[1])["ci"]}

    def gh() -> dict:
        return run.gh_now()

    def records() -> dict[int, dict]:
        path = run.team / "aftermath" / f"{BOT}.json"
        return {row["pr"]: row for row in json.loads(path.read_text())["landings"]} if path.exists() else {}

    def files_of(*names: str) -> list[dict]:
        return [{"filename": name, "status": "modified", "patch": PATCH, "changes": 2} for name in names]

    def ship(number: int, unit: str, names: tuple[str, ...] = ("src/part0.py",), approved: bool = False) -> None:
        head = f"{number:030x}{0:010x}"
        suite = (200 + number) * 100

        def change(state: dict) -> None:
            state["pulls"].append({**run.pull(number, head), "author": "alice", "title": f"Change for {unit}", "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"dispatch/unit-{number}"})
            state["pull_files"][str(number)] = files_of(*names)
            state["check_runs"][head] = [check_run("check", suite, "success")]
            state["runs"][str(200 + number)] = workflow_run(head, path=ci_path, pulls=((number, "main"),), run_id=200 + number, branch=f"dispatch/unit-{number}")
            state["commit_parents"][merge_commit(number)] = [parent_of(number)]
            if approved:
                state["reviews"][str(number)] = [{"user": {"login": "carol", "type": "User"}, "state": "APPROVED", "commit_id": head, "body": ""}]
        run.update_gh(change)
        assert project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number))[0] == 0

    def checks(state: dict, sha: str, rows: list[tuple[str, int, str, str, int]], path: str = ci_path) -> None:
        state["check_runs"][sha] = [{**check_run(name, rid * 100, conclusion, status), "app": APP, "id": rid} for name, rid, conclusion, status, _ in rows]
        for _, rid, _, _, attempt in rows:
            state["runs"][f"push-{rid}"] = {**workflow_run(sha, path=path, event="push", run_id=rid, branch="main"), "run_attempt": attempt}

    def test_rows(number: int, merged: str, before: str) -> Callable[[dict], None]:
        def change(state: dict) -> None:
            checks(state, merge_commit(number), [(f"test-{number}", 2000 + number, merged, "completed" if merged else "in_progress", 1)])
            checks(state, parent_of(number), [(f"test-{number}", 1000 + number, before, "completed" if before else "in_progress", 1)])
        return change

    def rerun(number: int, outcome: str) -> Callable[[dict], None]:
        return lambda state: checks(state, merge_commit(number), [(f"test-{number}", 2000 + number, outcome, "completed", 2)])

    def tip_failing(*numbers: int) -> Callable[[dict], None]:
        return lambda state: checks(state, TIP, [(f"test-{number}", 3000 + number, "failure", "completed", 1) for number in numbers])

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0

    cases = {11: "breaks-main", 12: "flaky-test", 13: "parent-red", 14: "owner-merged", 15: "migration", 16: "overtaken", 17: "conflicting", 18: "lost-answer", 19: "still-running", 20: "deploy-red"}
    for number, unit in cases.items():
        names = (MIGRATION,) if number == 15 else (LATER,) if number == 16 else ("src/part0.py",)
        ship(number, unit, names, approved=number == 15)
    run.update_gh(lambda state: state.update(revert_conflicts=[17], revert_lost=[18]))

    landed = {number: project("merge", "--pr", str(number)) for number in cases if number != 14}
    owner = run.kit("merge", "--pr", "14", "--owner-approved", bot=BOT)
    held = records()
    run.step("aftermath: every pull request the kit merged by its own gate is recorded with its merge commit and the commit before it, and the owner's own merge is not",
             all(code == 0 for code, _, _ in landed.values()) and owner[0] == 0 and sorted(held) == [n for n in cases if n != 14]
             and all(held[n]["merge_commit"] == merge_commit(n) and held[n]["phase"] == "watching" for n in held),
             json.dumps({n: v[2][-200:] for n, v in landed.items() if v[0]})[:400] + owner[2][-200:])

    quiet = pass_over()
    run.step("aftermath: while no check has reported on a merge commit the kit only waits, resolves the commit before it, and starts nothing",
             all(quiet[n]["action"] == "none" for n in held) and all(records()[n]["parent"] == parent_of(n) for n in held) and not gh().get("reruns") and not gh().get("reverts"),
             json.dumps(quiet.get(11))[:300])

    def seed(state: dict) -> None:
        for number in (11, 15, 16, 17, 18):
            test_rows(number, "failure", "success")(state)
        test_rows(12, "failure", "success")(state)
        test_rows(13, "failure", "failure")(state)
        test_rows(19, "", "success")(state)
        checks(state, merge_commit(20), [("test-20", 2020, "success", "completed", 1), ("deploy-staging", 2120, "failure", "completed", 1)])
        state["runs"]["push-2120"] = {**workflow_run(merge_commit(20), path=DEPLOY_PATH, event="push", run_id=2120, branch="main"), "run_attempt": 1}
        checks(state, parent_of(20), [("test-20", 1020, "success", "completed", 1)])
        tip_failing(11, 15, 16, 17, 18)(state)
        state["check_runs"]["main"] = [{**check_run("test-11", 1, "failure"), "app": APP}]
    run.update_gh(seed)

    before_file = (run.team / "aftermath" / f"{BOT}.json").read_text()
    dry = pass_over("--dry-run")
    run.step("aftermath: a dry run names what it would do (run the proven failures again, drop the rest) and writes, reruns and opens nothing",
             {n: dry[n]["action"] for n in (11, 12, 15, 16, 17, 18)} == dict.fromkeys((11, 12, 15, 16, 17, 18), "would rerun")
             and dry[13]["action"] == "dropped" and dry[20]["action"] == "dropped" and dry[19]["action"] == "none"
             and (run.team / "aftermath" / f"{BOT}.json").read_text() == before_file and not gh().get("reruns") and not gh().get("reverts"),
             json.dumps({n: dry[n]["action"] for n in dry}))

    first = pass_over()
    reruns = sorted(gh().get("reruns", []))
    run.step("aftermath: a check that failed on the merge commit and passed on the commit before it has its failed run run again once; a parent that is already red, a failure of a deploy job, "
             "a pull request still running its tests and the owner's merge start nothing",
             reruns == [2011, 2012, 2015, 2016, 2017, 2018] and first[13]["action"] == "dropped" and "first parent does not pass" in first[13]["reason"]
             and first[20]["action"] == "dropped" and 14 not in first and first[19]["reason"] == "its checks still run" and records()[11]["phase"] == "rerunning",
             json.dumps({"reruns": reruns, "13": first[13], "20": first[20]})[:500])
    again = pass_over()
    run.step("aftermath: a second tick before the rerun starts runs nothing again and opens nothing",
             sorted(gh().get("reruns", [])) == reruns and not gh().get("reverts") and again[11]["reason"] == "the rerun has not started", json.dumps(again[11]))

    def rerun_results(state: dict) -> None:
        rerun(11, "failure")(state)
        rerun(12, "success")(state)
        for number in (15, 16, 17, 18):
            rerun(number, "failure")(state)
    run.update_gh(rerun_results)
    second = pass_over()
    reverts = {r["of"]: r["number"] for r in gh().get("reverts", [])}
    pulls = {p["number"]: p for p in gh()["pulls"]}
    revert = reverts.get(11, 0)
    run.step("aftermath: a failure that came back on the rerun, passes on the commit before and still fails on the newest commit gets one revert pull request from GitHub, with the kit's label, "
             "a unit line and its own unit card, and the bot gets one line for the chief; a failure that did not come back is dropped as flaky",
             sorted(reverts) == [11, 18], json.dumps({"reverts": reverts, "rows": {n: second[n]["action"] for n in (11, 12, 15, 16, 17, 18)}}))
    row = second[11]
    run.step("aftermath: the revert pull request is labeled, starts with the unit line, is owned by a unit card and the line names the pull request, the check and the link",
             row["action"] == "revert-opened" and row["revert"] == revert and {"name": "faker-kit"} in pulls[revert]["labels"] and pulls[revert]["body"].startswith("Unit: revert-11\n")
             and key("revert-11") in board.by_key() and f"PRs: {revert}" in board.body(key("revert-11"))
             and "PR #11 (unit breaks-main)" in row["line"] and "test-11" in row["line"] and f"https://github.com/acme/shop/pull/{revert}" in row["line"]
             and "Tell the chief once" in row["line"] and "tell the owner nothing" in row["line"],
             json.dumps([pulls[revert]["labels"], pulls[revert]["body"][:60], key("revert-11") in board.by_key(), row["line"]])[:700])
    settled = project("loop", "reconcile")
    checked = project("loop", "check")
    flagged = [f for f in json.loads(checked[1]).get("findings", []) if f.get("subject") == "unit revert-11" and f.get("needs_action")] if checked[0] in (0, 4) else ["unreadable"]
    run.step("aftermath: the revert's unit card, which has no session on purpose, is claimed by the gate's own reconcile and raises no finding for the bot while the pull request waits for the gate",
             settled[0] == 0 and not flagged and board.by_key()[key("revert-11")]["status"] == "running", json.dumps([settled[2][-100:], flagged])[:300])
    run.step("aftermath: a failure that did not come back on the rerun is dropped as flaky and opens nothing",
             second[12]["action"] == "dropped" and "flaky" in second[12]["reason"] and 12 not in reverts, json.dumps(second[12]))
    run.step("aftermath: a migration, a later landing over the same files and a revert GitHub cannot make cleanly are never reverted: the bot gets one fix line for the existing fix-main unit",
             15 not in reverts and 16 not in reverts and 17 not in reverts and second[15]["action"] == "launch-main-fix" and second[15]["unit"].startswith("fix-main-test-15-")
             and "migration, release, store or CI files" in second[15]["line"] and "(repository acme/shop)" in second[15]["line"]
             and second[16]["action"] == "none" and "fixes it on main" in second[16]["reason"] and records()[16]["phase"] == "handover" and records()[17]["phase"] == "handover"
             and "a later landing changed the same files" in records()[16]["note"] and "could not revert the pull request cleanly" in records()[17]["note"],
             json.dumps([second[15], second[16], second[17]])[:700])
    lost = second[18]
    third = pass_over()
    run.step("aftermath: a revert whose answer was lost is found again on the next tick and never made twice",
             lost["action"] == "unreadable" and [r["of"] for r in gh()["reverts"]].count(18) == 1 and third[18]["action"] == "revert-opened" and third[18]["revert"] == reverts[18]
             and records()[18]["prepared"] is True, json.dumps([lost, third[18]])[:400])
    run.step("aftermath: the revert opened once keeps its pull request and sends the same line on later ticks, so the gate's own once-per-key rule is what keeps the bot quiet",
             len([r for r in gh()["reverts"] if r["of"] == 11]) == 1 and third[11]["line"] == row["line"], json.dumps(third[11])[:300])

    red_head = f"{40:030x}{0:010x}"

    def red_pull(state: dict) -> None:
        state["pulls"].append({**run.pull(40, red_head), "author": "kit-machine", "body": "Unit: later-work\n\nChange", "branch": "claude/later-work"})
        state["check_runs"][red_head] = [{**check_run("test-11", 4000, "failure"), "id": 4001}]
        state["runs"]["4000"] = workflow_run(red_head, path=ci_path, pulls=((40, "main"),), run_id=40, branch="claude/later-work")
    run.update_gh(red_pull)
    assert project("loop", "unit", "later-work", "--title", "Visitors see change 40", "--pr", "40")[0] == 0
    board.edit_card(key("later-work"), body=board.body(key("later-work")).rstrip("\n") + "\nSession: https://claude.ai/code/session_01E2Eabc")
    during = pass_over()
    run.step("aftermath: while the revert is open, a pull request red only with the failure being reverted waits for it, and no fix-main unit is asked for it",
             during[40]["action"] == "none" and "revert-11" in during[40]["reason"] and "line" not in during[40], json.dumps(during[40]))

    refused = project("merge", "--pr", str(revert))
    run.update_gh(lambda state: state["pull_files"].__setitem__(str(revert), files_of("src/part0.py")))
    run.step("aftermath: the revert pull request lands only through the normal gate: with no passing CI on its head faker-kit merge refuses it",
             refused[0] != 0 and "CI" in refused[2] and merge_commit(revert) not in json.dumps(gh().get("merges")), refused[2].strip()[:300])
    revert_head = pulls[revert]["head"]

    def green(state: dict) -> None:
        state["check_runs"][revert_head] = [check_run("check", (300 + revert) * 100, "success")]
        state["runs"][str(300 + revert)] = workflow_run(revert_head, path=ci_path, pulls=((revert, "main"),), run_id=300 + revert, branch=pulls[revert]["branch"])
    run.update_gh(green)
    merged = project("merge", "--pr", str(revert))
    traced = pass_over()
    run.step("aftermath: once CI passes the revert lands by the same gate, and the original unit carries a trace of it while its record is dropped",
             merged[0] == 0 and f"Reverted-by: {revert}" in board.body(key("breaks-main")) and 11 not in records() and traced[11]["action"] == "dropped",
             json.dumps([merged[0], f"Reverted-by: {revert}" in board.body(key("breaks-main")), sorted(records()), traced[11]["action"], merged[2][-100:]]))

    run.clock += 25 * HOUR
    late = pass_over()
    run.step("aftermath: a landing whose checks never finish is dropped after 24 hours with no action",
             late[19]["action"] == "dropped" and "24 hour" in late[19]["reason"] and 19 not in records() and len(gh()["reverts"]) == 2, json.dumps(late.get(19)))
