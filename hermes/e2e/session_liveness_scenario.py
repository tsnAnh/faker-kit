from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, PROJECT, json_of
from pickup_scenario import card_body, cron
from session_summary_scenario import claude_calls

if TYPE_CHECKING:
    from kanban_scenario import Board
    from run_dispatch_e2e import Run

HOUR = 3600
STAMP = "%Y-%m-%dT%H:%M:%SZ"
GOAL = "Add a keyboard shortcut for the search box and cover it in the shop tests"


def liveness_steps(run: Run, board: Board) -> None:
    def project(*argv: str, env: dict[str, str] | None = None, wiring: dict | None = None) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, tool=cron, env=env, wiring=wiring)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in board.by_key()[key(unit)]["body"].splitlines() if line.startswith(f"{name}: ")), "")

    def iso(ago: float) -> str:
        return time.strftime(STAMP, time.gmtime(run.clock - ago))

    def add(unit: str, hours: float, session: str, status: str = "running", **fields: str) -> None:
        board.add_card(key(unit), unit, card_body(unit, GOAL, "slash shortcut", run.clock - hours * HOUR, fields={"Run": f"90 session {session}", **fields}), BOT, status)

    def pull(number: int, unit: str, version: int, pushed_ago: float, pending: bool = False) -> None:
        head = f"{number:030x}{version:010x}"

        def change(state: dict) -> None:
            state["pulls"] = [p for p in state["pulls"] if p["number"] != number]
            state["pulls"].append({**run.pull(number, head), "body": f"Unit: {unit}\n\nchange", "branch": f"claude/{unit}"})
            state.setdefault("commit_dates", {})[head] = iso(pushed_ago)
            state["check_runs"][head] = [{"name": "ci", "conclusion": None if pending else "success"}]
        run.update_gh(change)

    def findings(unit: str) -> list[dict]:
        out = json.loads(project("loop", "check")[1] or "{}")
        return [f for f in out.get("findings", []) if f.get("unit") == unit]

    def classes(unit: str) -> list[str]:
        return [f["class"] for f in findings(unit)]

    def digest() -> dict:
        return json_of(run.kit("loop", "digest", bot=CHIEF, tool=cron))

    def items() -> list[dict]:
        return [t for t in board.state()["tasks"] if "Kind: item" in t["body"].splitlines()]

    first, second = "session_01E2Elive1", "session_01E2Elive2"
    assert run.kit("pickup", "off", bot=CHIEF, tool=cron)[0] == 0
    add("lv-nopush", 4, first)
    assert project("loop", "reconcile")[0] == 0
    seen = findings("lv-nopush")
    run.step("session liveness 1: a unit with a session, no PR and no branch past the 3 hour timebox is listed by loop check as no_push with age, last push none, the session and the steer command",
             [f["class"] for f in seen] == ["no_push"] and "4.0 h" in seen[0]["line"] and "last push none" in seen[0]["line"] and first in seen[0]["line"]
             and f"faker-kit session steer lv-nopush --session {first}" in seen[0]["line"], json.dumps(seen)[:300])
    add("lv-relaunched", 27, "session_01E2Eagain1", **{"Launch-at": str(run.clock - HOUR)})
    fresh = classes("lv-relaunched")
    add("lv-relaunched-old", 27, "session_01E2Eagain2", **{"Launch-at": str(run.clock - 4 * HOUR)})
    late = findings("lv-relaunched-old")
    run.step("session liveness 1: a unit launched again is timed from its newest launch, not from its card: one hour in it is not listed, four hours in it is no_push for 4.0 h",
             fresh == [] and [f["class"] for f in late] == ["no_push"] and "4.0 h" in late[0]["line"], json.dumps([fresh, late])[:300])
    data = board.state()
    data["tasks"] = [t for t in data["tasks"] if t["title"] not in ("lv-relaunched", "lv-relaunched-old")]
    board.path.write_text(json.dumps(data))
    steered = project("session", "steer", "lv-nopush", "--session", first)
    run.clock += HOUR + 300
    assert project("loop", "reconcile", env=None)[0] == 0
    seen = findings("lv-nopush")
    run.step("session liveness 1: after the steer and an hour with nothing on GitHub the unit is recorded as finished with no output (inferred), parked as needs a verdict, never forced done",
             steered[0] == 0 and field("lv-nopush", "Finished").endswith("(inferred from GitHub and the session's own reports)")
             and field("lv-nopush", "Output").startswith("GitHub facts: no output")
             and field("lv-nopush", "Output").startswith("GitHub facts: no output") and " || " not in field("lv-nopush", "Output")
             and board.by_key()[key("lv-nopush")]["status"] == "scheduled" and [f["class"] for f in seen] == ["finished_no_output"] and "replace with a fresh brief" in seen[0]["line"],
             board.by_key()[key("lv-nopush")]["status"] + "|" + json.dumps(seen)[:250] + str(steered[:2]) + field("lv-nopush", "Output")[-40:])
    mutations = board.mutations()
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 1: a second pass changes nothing on the finished card", board.mutations() == mutations, str(board.mutations() - mutations))

    add("lv-pr", 1, first)
    pull(801, "lv-pr", 0, 600, pending=True)
    calls = claude_calls(run)
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 2: a unit whose PR opens shows PR, Head, Pushed and Checked on the card on the next pass with no bot call and no bot message",
             field("lv-pr", "PRs") == "801" and field("lv-pr", "Head") == f"{801:030x}{0:010x}" and float(field("lv-pr", "Pushed")) == run.clock - 600
             and field("lv-pr", "Checked") == str(float(run.clock))
             and claude_calls(run) == calls and classes("lv-pr") == [], f"{field('lv-pr', 'PRs')} {field('lv-pr', 'Head')}")
    pull(801, "lv-pr", 1, 60, pending=True)
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 2: a push delivery wakes the babysit job, whose first call is loop reconcile; that pass moves Head and Pushed at once, nothing polls",
             field("lv-pr", "Head") == f"{801:030x}{1:010x}" and float(field("lv-pr", "Pushed")) == run.clock - 60, f"{field('lv-pr', 'Head')} {field('lv-pr', 'Pushed')}")

    run.clock += 3 * HOUR
    assert project("loop", "reconcile")[0] == 0
    quiet = classes("lv-pr")
    run.update_gh(lambda state: state["check_runs"].update({f"{801:030x}{1:010x}": [{"name": "ci", "conclusion": "success"}]}))
    assert project("loop", "reconcile")[0] == 0
    flagged = findings("lv-pr")
    run.step("session liveness 3: an open PR with no push for more than 2 hours is silent_session once its checks are not pending, and pending checks suppress it",
             quiet == [] and [f["class"] for f in flagged] == ["silent_session"] and "last push 20" in flagged[0]["line"], f"{quiet} {json.dumps(flagged)[:300]}")
    pull(801, "lv-pr", 2, 0)
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 3: a new push clears the class on the next pass", classes("lv-pr") == [], json.dumps(findings("lv-pr")))

    add("lv-amb-a", 5, first)
    add("lv-amb-b", 4, second)
    run.update_gh(lambda state: state.update(branches=[{"name": "claude/shared", "sha": "a" * 40}], commit_dates={**state.get("commit_dates", {}), "a" * 40: iso(3600)}))
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 4: two in-flight units of one repository with one candidate branch are left unattributed: no guess, no false no_push",
             field("lv-amb-a", "Branch") == "unattributed" and field("lv-amb-b", "Branch") == "unattributed" and classes("lv-amb-a") == [] and classes("lv-amb-b") == [],
             f"{field('lv-amb-a', 'Branch')} {field('lv-amb-b', 'Branch')}")
    run.update_gh(lambda state: state.update(branches=[{"name": "claude/solo", "sha": "b" * 40}], commit_dates={**state["commit_dates"], "b" * 40: iso(4.5 * HOUR)}))
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 4: a branch that only one in-flight unit can own is attributed to it and read as a push, while the other unit is still no_push",
             field("lv-amb-a", "Branch") == f"claude/solo@{'b' * 7}" and float(field("lv-amb-a", "Pushed")) == run.clock - 4.5 * HOUR and classes("lv-amb-a") == ["silent_session"]
             and classes("lv-amb-b") == ["no_push"], f"{field('lv-amb-a', 'Branch')} {classes('lv-amb-a')} {classes('lv-amb-b')}")
    assert project("session", "steer", "lv-amb-a", "--session", first)[0] == 0
    run.clock += HOUR + 300
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 3: a branch that moved but stayed silent an hour after the steer is reported as replace, never as finished, and nothing is relaunched",
             classes("lv-amb-a") == ["replace"] and field("lv-amb-a", "Finished") == "" and "replace with a fresh brief" in findings("lv-amb-a")[0]["line"]
             and board.by_key()[key("lv-amb-a")]["status"] == "running", json.dumps(findings("lv-amb-a"))[:300])

    add("lv-fin", 1, first)
    pull(803, "lv-fin", 0, 20)
    run.update_gh(lambda state: state.update(
        pr_comments={"803": [{"id": 7, "user": {"login": run.pull(0, "")["author"]}, "body": "Closing summary:\nDone: the shortcut.\nOpen questions: none", "created_at": iso(60)}]},
        pull_commits={"803": [{"sha": "1"}, {"sha": "2"}, {"sha": "3"}], "804": [{"sha": "4"}]},
        pull_files={"803": [{"filename": "hermes/lib/x.py"}, {"filename": "docs/a.md"}, {"filename": "artifacts/e2e.json"}]}))

    add("lv-t3-pr", 4, "t3code launch x", Backend="t3code")
    add("lv-t3-no", 4, "t3code launch y", Backend="t3code")
    pull(804, "lv-t3-pr", 0, 30)
    calls = claude_calls(run)
    assert project("loop", "reconcile")[0] == 0
    ran_fin = claude_calls(run) - calls
    thread_pr = project("loop", "thread", "lv-t3-pr", "--state", "completed", "--thread", "thr-9")
    thread_no = project("loop", "thread", "lv-t3-no", "--state", "completed")
    assert project("loop", "reconcile")[0] == 0
    report = digest()
    out = field("lv-fin", "Output")
    run.step("session liveness 5: a cloud unit that posts a closing summary and opens a PR is finished (inferred), and its card records the summary pointer, PR, commits, files and artifacts",
             field("lv-fin", "Finished").endswith("closing summary comment (inferred from GitHub)")
             and out.startswith("GitHub facts: PR #803 open, 3 commit(s) | summary: Done: the shortcut.")
             and "files: 3 (artifacts/, docs/, hermes/)" in out and "artifacts: e2e.json" in out, out)
    run.step("session liveness 5: a finished unit's Output is the GitHub facts alone, written by one pass that runs no claude (no session account is read), under the header limit",
             ran_fin == 0 and "||" not in out and "Session account" not in out and len(out) <= 400 and "\x00" not in out, f"{ran_fin} {len(out)} {out}")
    again_mutations = board.mutations()
    calls = claude_calls(run)
    assert project("loop", "reconcile")[0] == 0
    run.step("session liveness 5: a second tick calls no claude, creates nothing and changes no card",
             claude_calls(run) == calls and board.mutations() == again_mutations and not run.merged() and field("lv-fin", "State") != "merged", str(board.mutations() - again_mutations))

    run.step("session liveness 5: a T3 unit whose thread the bot recorded as completed is finished with its PR, and one completed with no PR is finished with no output and stays parked for a verdict",
             "thread completed, reported by the owning bot" in field("lv-t3-pr", "Finished") and field("lv-t3-pr", "Output").startswith("GitHub facts: PR #804 open")
             and thread_pr[0] == 0 and thread_no[0] == 0 and field("lv-t3-no", "Output").startswith("GitHub facts: no output")
             and "Session account" not in field("lv-t3-no", "Output") and board.by_key()[key("lv-t3-no")]["status"] == "scheduled",
             f"{field('lv-t3-pr', 'Output')} | {field('lv-t3-no', 'Output')} | {board.by_key()[key('lv-t3-no')]['status']}")
    units = ("lv-nopush", "lv-fin", "lv-t3-pr", "lv-t3-no")
    finished = [row for row in report["finished"] if row["unit"] in units]
    run.step("session liveness 5: the chief's digest lists each finished unit once with what it left behind, from the cards, and the kit sends no notice line",
             sorted((row["unit"], row["what"]) for row in finished) == sorted([("lv-nopush", "no output"), ("lv-fin", "PR #803 open, 3 commit(s)"), ("lv-t3-pr", "PR #804 open, 1 commit(s)"),
                                                                              ("lv-t3-no", "no output")])
             and all(row["project"] == PROJECT for row in finished) and "faker-kit notice" not in json.dumps(report), json.dumps(finished))
    run.step("session liveness 5: a unit that reached replace is in the chief's digest check lines",
             any("unit lv-amb-a" in line and "replace:" in line for line in report["check"]), json.dumps(report["check"])[:300])
    run.clock += 24 * HOUR
    again = digest()
    run.step("session liveness 5: a unit silent for over 24 hours is in the digest check lines with its age, and every finished unit is still listed once",
             any("unit lv-amb-b" in line and ("no_push:" in line or "silent_session:" in line) and " for 2" in line for line in again["check"])
             and sorted(row["unit"] for row in again["finished"] if row["unit"] in units) == sorted(units), json.dumps(again["check"])[:300])

    parked = findings("lv-fin")
    pull(803, "lv-fin", 1, 60)
    assert project("loop", "reconcile")[0] == 0
    moved = classes("lv-fin")
    run.clock += 31 * 60
    assert project("loop", "reconcile")[0] == 0
    still = classes("lv-fin")
    run.step("session liveness 6: a finished unit whose open pull request nothing has moved for 30 minutes is parked_pr with the commands that say what holds it, a new push clears it, "
             "and 30 more quiet minutes list it again",
             [f["class"] for f in parked] == ["parked_pr"] and "faker-kit loop land --dry-run" in parked[0]["line"] and parked[0]["daily"] is True and moved == [] and still == ["parked_pr"],
             json.dumps([parked, moved, still])[:600])
    pull(803, "lv-fin", 2, 40 * 60, pending=True)
    assert project("loop", "reconcile")[0] == 0
    in_ci = classes("lv-fin")
    pull(803, "lv-fin", 2, 40 * 60)
    assert project("loop", "reconcile")[0] == 0
    settled = classes("lv-fin")
    body = board.by_key()[key("lv-fin")]["body"]
    board.edit_card(key("lv-fin"), body=body.replace("Finished: ", f"Owner-hold: {803:030x}{2:010x} it changes a price\nFinished: ", 1))
    run.step("session liveness 7: a finished unit whose checks still run, or whose pull request waits on the owner, is never parked_pr",
             in_ci == [] and settled == ["parked_pr"] and classes("lv-fin") == [], json.dumps([in_ci, settled, findings("lv-fin")])[:400])
