from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import BOT, PROJECT, Board, head_of, json_of
from t3code_scenario import claude_calls

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
OLD_LINK = "https://claude.ai/code/session_01OLDwriter"
NEW_LINK = "https://claude.ai/code/session_01NEWwriter"


def one_writer_steps(run: Run, board: Board, unit_body: Callable[..., str]) -> None:
    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def card(unit: str) -> dict:
        return board.by_key()[key(unit)]

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in card(unit)["body"].splitlines() if line.startswith(f"{name}: ")), "")

    def brief(unit: str, extra: str = "") -> Path:
        return run.brief(f"{unit}.md", f"/faker-mode\n\nGOAL: {unit}.\n{extra}")

    def pr(number: int, unit: str, branch: str) -> None:
        run.update_gh(lambda state: state["pulls"].append({**run.pull(number, head_of(number)), "body": f"Unit: {unit}\n\nchange {number}", "draft": False, "branch": branch,
                                                           "title": f"Change {number}"}))

    def open_unit(unit: str, *extra: str) -> None:
        assert project("loop", "unit", unit, "--title", f"Visitors see {unit}", *extra)[0] == 0

    def launch(unit: str, extra: str = "") -> tuple[int, str, str]:
        return run.kit("launch", "--brief-file", str(brief(unit, extra)), bot=BOT, env={"E2E_CLAUDE_UNIQUE": "1"})

    def spawn(unit: str) -> subprocess.Popen[str]:
        wanted = {**run.env(), "HERMES_HOME": str(run.hermes / "profiles" / BOT), "PYTHONPATH": str(HERMES / "lib"), "E2E_CLAUDE_SLEEP": "1.5", "E2E_CLAUDE_UNIQUE": "1"}
        return subprocess.Popen([sys.executable, str(HERMES / "bin" / "faker_kit.py"), "launch", "--brief-file", str(brief(unit))], env=wanted, cwd=str(run.home),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def session_of(unit: str) -> str:
        return next((line.partition(": ")[2] for line in card(unit)["body"].splitlines() if line.startswith("Session: ")), "")

    pr(901, "owner-a", "claude/owner-a")
    open_unit("owner-a")
    assert launch("owner-a")[0] == 0
    first = session_of("owner-a")
    open_unit("owner-a", "--pr", "901")
    before = claude_calls(run)

    open_unit("second-b")
    second = launch("second-b", "FOLLOW-UP-TO: #901\n")
    run.step("one writer: a second launch that follows the open pull request of a unit whose session still runs on its branch is refused, names the branch, the unit and the first "
             "session's exact link, and starts nothing",
             second[0] != 0 and "branch claude/owner-a already has a live writer: unit owner-a" in second[2] and f"session {first}" in second[2] and first.startswith("https://claude.ai/code/session_")
             and "no second session was launched" in second[2] and claude_calls(run) == before and card("second-b")["status"] == "ready", second[2])

    open_unit("prose-d")
    prose = launch("prose-d", "Continue pull request #901 on branch claude/owner-a, same pull request.\n")
    run.step("one writer: a brief that only names the branch in its text is held to the same rule, with no pull request on its card and no FOLLOW-UP-TO line",
             prose[0] != 0 and "branch claude/owner-a already has a live writer: unit owner-a" in prose[2] and claude_calls(run) == before, prose[2])

    open_unit("fix-pr-901", "--pr", "901")
    fix = launch("fix-pr-901")
    checked = json_of(project("launch", "--check", "--brief-file", str(brief("fix-pr-901"))))
    run.step("one writer: a CI-red fix launch on the pull request branch of a unit whose own session is live is refused with that session's link, --check reports the same, and no session starts",
             fix[0] != 0 and f"session {first}" in fix[2] and claude_calls(run) == before and any("already has a live writer" in p for p in checked.get("problems", [])), fix[2])

    pr(902, "free-c", "claude/free-c")
    open_unit("free-c", "--pr", "902")
    free = launch("free-c")
    run.step("one writer: a launch on a pull request branch that no live session writes starts normally and records the branch on its card",
             free[0] == 0 and claude_calls(run) == before + 1 and field("free-c", "Writes") == "claude/free-c" and card("free-c")["status"] == "running", free[2])
    before = claude_calls(run)

    pr(903, "nobody-pq", "claude/race-pq")
    open_unit("race-p", "--pr", "903")
    open_unit("race-q", "--pr", "903")
    results = []
    for proc in (spawn("race-p"), spawn("race-q")):
        out, err = proc.communicate(timeout=120)
        results.append((proc.returncode, out, err.strip()))
    won = [r for r in results if r[0] == 0]
    lost = [r for r in results if r[0] != 0]
    run.step("one writer: two real launch processes of different cards on one branch, started together, start exactly one session; the second is refused naming the branch and "
             "the first one",
             len(won) == 1 and len(lost) == 1 and claude_calls(run) == before + 1 and "branch claude/race-pq already has a live writer" in lost[0][2]
             and ("a launch is in progress" in lost[0][2] or "session https://claude.ai/code/session_" in lost[0][2]), json.dumps([r[0] for r in results]))
    raced = []
    for unit in ("race-p", "race-q"):
        raced.append(card(unit)["status"] == "running")
    run.step("one writer: after that race exactly one of the two cards is running", sum(raced) == 1, json.dumps(raced))
    before = claude_calls(run)

    open_unit("old-r")
    assert launch("old-r")[0] == 0
    old_link = session_of("old-r")
    board.edit_card(key("old-r"), body=card("old-r")["body"] + "\nBranch: claude/old-r@abc1234")
    open_unit("old-r-2")
    before = claude_calls(run)
    replaced = launch("old-r-2")
    sent = json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][1] if claude_calls(run) else ""
    run.step("one writer: launching <unit>-2 while <unit>'s session still runs fences the old session first (Fenced on its card; the CLI has no stop for a cloud session), starts one "
             "session, records the branch on the new card and tells the new session to check git log origin/<branch> before each push",
             replaced[0] == 0 and claude_calls(run) == before + 1 and field("old-r", "Fenced").startswith("old-r-2 20") and field("old-r-2", "Writes") == "claude/old-r"
             and "git log origin/claude/old-r" in sent and "may still be running and pushing" in sent, replaced[2])
    before = claude_calls(run)
    steered = project("session", "steer", "old-r", "--session", old_link)
    run.step("one writer: the fenced old session is never steered: the steer is refused, names the unit as superseded and fenced and its replacement's session link, and sends nothing",
             steered[0] != 0 and "unit old-r is superseded and fenced" in steered[2] and f"session {session_of('old-r-2')}" in steered[2] and claude_calls(run) == before, steered[2])

    now = time.time()
    open_unit("dbl-old")
    open_unit("dbl-new")
    board.edit_card(key("dbl-old"), body=unit_body("dbl-old", f"Session: {OLD_LINK}", f"Launch-at: {now - 7200}", "Writes: claude/dbl"))
    board.edit_card(key("dbl-new"), body=unit_body("dbl-new", f"Session: {NEW_LINK}", f"Launch-at: {now - 3600}", "Writes: claude/dbl"))
    swept = json_of(project("loop", "reconcile"))
    recorded = swept.get("second_writers", [])
    again = json_of(project("loop", "reconcile")).get("second_writers", [])
    news = json_of(project("news"))
    rows = [row for row in news.get("writers", []) if row.get("branch") == "claude/dbl"]
    run.step("one writer: two live sessions found on one branch get one line on the newer unit's card naming the older one as the writer, once, and one chief-news row; nothing is blocked "
             "or stopped",
             [(r["unit"], r["kept"]) for r in recorded] == [("dbl-new", "dbl-old")] and again == [] and field("dbl-new", "Second-writer") == "claude/dbl dbl-old"
             and field("dbl-old", "Second-writer") == "" and field("dbl-old", "Fenced") == "" and field("dbl-new", "Fenced") == ""
             and [(r["key"], r["kept"], r["second"]) for r in rows] == [(f"writers|{PROJECT}|claude/dbl|dbl-new", "dbl-old", "dbl-new")] and OLD_LINK in rows[0]["line"],
             json.dumps(swept.get("second_writers")) + json.dumps(rows))
    before = claude_calls(run)
    second_steer = project("session", "steer", "dbl-new", "--session", NEW_LINK)
    older_steer = project("session", "steer", "dbl-old", "--session", OLD_LINK)
    run.step("one writer: steering the second writer is refused with the older writer's link, while the older writer, which the kit keeps, is steered",
             second_steer[0] != 0 and "is a second writer on its branch" in second_steer[2] and f"session {OLD_LINK}" in second_steer[2] and older_steer[0] == 0
             and json_of(older_steer)["steered"] is True and claude_calls(run) == before + 1, second_steer[2] + older_steer[2])
