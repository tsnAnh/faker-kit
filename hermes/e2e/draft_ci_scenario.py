from __future__ import annotations

import json
import shlex
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import PROJECT, Board
from session_ci_scenario import SESSION, SUMMARY, sha
from session_summary_scenario import writes
from wake_gate_scenario import BABYSIT, Gates

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

SLACK = "slack:C0CN11X9UBT:1733830000.000100"
POST = "post to slack C0CN11X9UBT 1733830000.000100: "


def draft_ci_scenario(run: Run, hermes: Path, bot: str, chief: str, env: dict[str, str], work: Path, check_run: Callable[..., dict], workflow_run: Callable[..., dict],
                      ci_path: str) -> None:
    gates = Gates(run, hermes, bot, chief, env, work)
    board = Board(run)
    board.path = hermes / "kanban-state.json"
    board.path.write_text(json.dumps({"dispatch_mode": "external", "tasks": [], "links": [], "evidence": [], "runs": [], "mutations": 0, "fail_at": None, "next": 1, "creates": [],
                                      "events": [], "completions": []}))
    author = run.pull(0, "")["author"]
    state = Path(env["FAKER_KIT_HOME"])
    shim = work / "gate-bin" / "claude"
    shim.write_text(f"#!/bin/sh\nexport E2E_CLAUDE_LOG={shlex.quote(str(run.claude_log))}\nexec {shlex.quote(str(run.bin / 'claude'))} \"$@\"\n")
    shim.chmod(0o755)

    def kit(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(gates.wrapper), *argv], env={**env, "HERMES_HOME": str(gates.profile)}, capture_output=True, text=True, timeout=120, check=False)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def ago(minutes: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes * 60))

    def add_footer(unit: str, line: str) -> None:
        board.edit_card(key(unit), body=board.body(key(unit)).rstrip("\n") + f"\n{line}")

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in board.body(key(unit)).splitlines() if line.startswith(f"{name}: ")), "")

    def sent() -> list[list[str]]:
        return [json.loads(line)["argv"] for line in run.claude_log.read_text().splitlines()] if run.claude_log.exists() else []

    def posts(done: subprocess.CompletedProcess[str]) -> list[str]:
        return [line for line in done.stdout.splitlines() if line.startswith("post to ")]

    def news_rows() -> dict[int, dict]:
        done = kit("news")
        return {row["pr"]: row for row in json.loads(done.stdout)["story"]} if done.returncode == 0 else {}

    def failing(number: int, name: str) -> dict:
        return {**check_run(name, (200 + number) * 100, "failure"), "id": number, "completed_at": ago(5)}

    def put(gh: dict, number: int, head: str, runs: list[dict]) -> None:
        gh["check_runs"][head] = runs
        gh.setdefault("commit_dates", {})[head] = ago(20)
        branch = next(p["branch"] for p in gh["pulls"] if p["number"] == number)
        gh["runs"][f"{200 + number}{head[-2:]}"] = workflow_run(head, path=ci_path, pulls=((number, "main"),), run_id=200 + number, branch=branch)

    def finish(unit: str, number: int) -> None:
        nonce = (unit.encode().hex() + "0123456789abcdef")[:16]
        board.edit_card(key(unit), body=board.body(key(unit)).replace("Kind: unit", f"Kind: unit\nLaunch-nonce: {nonce}", 1))
        said = time.time() - 600
        folder = state / "reports" / bot
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{unit}.json").write_text(json.dumps({"version": 1, "unit": unit, "nonce": nonce, "launched": said - 600, "session": None, "state": "idle", "note": "", "at": said,
                                                         "explicit_state": None, "explicit_note": "", "explicit_at": None, "answering": None, "answered": None, "pr": None, "head": "",
                                                         "summary": SUMMARY, "summary_at": said}))
        run.update_gh(lambda gh: gh["pr_comments"].__setitem__(str(number), [{"user": {"login": author}, "body": SUMMARY, "created_at": ago(10)}]))

    chiefed = subprocess.run([str(gates.wrapper), "loop", "migrate", "--apply"], env={**env, "HERMES_HOME": str(gates.chief_profile)}, capture_output=True, text=True, timeout=120, check=False)
    assert chiefed.returncode == 0, chiefed.stderr
    migrated = kit("loop", "migrate", "--apply")
    assert migrated.returncode == 0, migrated.stderr + migrated.stdout
    cases = [(91, "red-finished-draft", True), (92, "red-open-draft", True), (93, "red-untracked-draft", True), (94, "pending-draft", True), (95, "green-draft", True)]
    run.update_gh(lambda gh: (gh.setdefault("pr_comments", {}), gh["pulls"].extend({**run.pull(n, sha(n)), "draft": draft, "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"claude/{unit}"}
                                                                                   for n, unit, draft in cases)))

    def seed(gh: dict) -> None:
        for number in (91, 92, 93):
            put(gh, number, sha(number), [failing(number, "build")])
        put(gh, 94, sha(94), [failing(94, "build"), check_run("e2e", 9400, "", "in_progress")])
        put(gh, 95, sha(95), [check_run("build", 9500, "success")])
    run.update_gh(seed)
    for number, unit, _ in cases:
        if number != 93:
            made = kit("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number), "--origin", SLACK)
            assert made.returncode == 0, made.stderr
            add_footer(unit, f"Session: https://claude.ai/code/{SESSION}")
    finish("red-finished-draft", 91)
    reconcile = kit("loop", "reconcile")
    card = {name: field("red-finished-draft", name) for name in ("Finished", "Head", "Checks", "PRs")}
    run.step("draft ci: loop reconcile refreshes a draft whose session finished to its current head with settled checks, and it stays a draft",
             reconcile.returncode == 0 and "closing summary comment" in card["Finished"] and card["Head"] == sha(91) and card["Checks"] == "settled"
             and card["PRs"] == "91", json.dumps(card) + reconcile.stderr[-200:])

    before_claude, before_writes = len(sent()), len(writes(run))
    first = gates.tick(BABYSIT)
    steers = sent()[before_claude:]
    out = posts(first)
    run.step("draft ci: the babysit gate tick steers the session of each tracked draft with settled red checks once, finished or not, naming the failing check, "
             "and records the head on the card",
             first.returncode == 0 and len(steers) == 2 and all(c[2].endswith(SESSION) for c in steers)
             and sorted(c[3].partition(" has failing")[0] for c in steers) == ["PR #91", "PR #92"] and all("failing checks: build." in c[3] for c in steers)
             and f"CI follow-up: head {sha(91)} " in board.body(key("red-finished-draft")), gates.say(first))
    run.step("draft ci: the same tick prints one origin-thread post line per red tracked draft, with the link and no ids, none for the pending or green draft, "
             "and the untracked draft keeps its one existing fix line",
             sorted(out) == [f"{POST}Checks failed on https://github.com/acme/shop/pull/{n}." for n in (91, 92)]
             and sum("PR #93 fails build" in line and "no unit card owns it" in line for line in first.stdout.splitlines()) == 1, gates.say(first))
    mutations = board.mutations()
    again = gates.tick(BABYSIT)
    run.step("draft ci: the next tick on the same heads prints no post line, sends no message, starts no session and edits no card",
             again.returncode == 0 and posts(again) == [] and len(sent()) == before_claude + 2 and board.mutations() == mutations, gates.say(again))
    rows = news_rows()
    run.step("draft ci: news reads each tracked draft's own checks and keeps it a draft waiting for review: red for the settled failures, not red for the pending and the green one, "
             "and nothing for the untracked one",
             rows[91]["ci"] == "red" and rows[91]["failed"] == ["build"] and rows[91]["draft"] is True and rows[91]["owner_reason"] == "it is a draft waiting for the owner's review"
             and rows[92]["ci"] == "red" and 93 not in rows and rows[94]["ci"] == "other" and rows[95]["ci"] == "green", json.dumps({n: rows[n]["ci"] for n in rows}))

    run.update_gh(lambda gh: (next(p for p in gh["pulls"] if p["number"] == 91).update(head=sha(91, 1)), put(gh, 91, sha(91, 1), [failing(91, "lint")])))
    kit("loop", "reconcile")
    moved = {name: field("red-finished-draft", name) for name in ("Head", "Checks")}
    claude = len(sent())
    second = gates.tick(BABYSIT)
    new_steer = sent()[claude:]
    run.step("draft ci: a new head of the finished draft has its own checks: the card records the new head, the story names only its failure and the session is asked once more "
             "for that head with that check, never the old one",
             moved == {"Head": sha(91, 1), "Checks": "settled"} and news_rows()[91]["failed"] == ["lint"] and len(new_steer) == 1 and new_steer[0][3].startswith("PR #91 has failing checks: lint.")
             and "build" not in new_steer[0][3].partition("\n\n")[0] and f"CI follow-up: head {sha(91, 1)} " in board.body(key("red-finished-draft")), gates.say(second))
    run.step("draft ci: the repair path marks no draft ready and writes nothing to GitHub",
             not run.gh_now().get("ready_calls") and len(writes(run)) == before_writes, json.dumps(run.gh_now().get("ready_calls")))

    def summary_age(number: int, minutes: float) -> None:
        run.update_gh(lambda gh: gh["pr_comments"].__setitem__(str(number), [{"user": {"login": author}, "body": SUMMARY, "created_at": ago(minutes)}]))

    def card_lines() -> list[str]:
        done = gates.tick(BABYSIT)
        assert done.returncode == 0, done.stderr
        return [line for line in done.stdout.splitlines() if line.startswith("faker-kit loop check:") and "new card(s)" in line]

    def one_draft(lines: list[str], number: int) -> bool:
        return len(lines) == 1 and "1 new card(s)" in lines[0] and f"PR #{number} is still a draft" in lines[0]

    card_lines()
    summary_age(91, 35)
    first_told = card_lines()
    aged = []
    for minutes in (36, 1500):
        summary_age(91, minutes)
        aged += card_lines()
    run.step("card findings: a draft still open after its session finished wakes the gate once, and the same draft stays quiet however long it ages",
             one_draft(first_told, 91) and aged == [], json.dumps([first_told, aged])[:600])
    finish("red-open-draft", 92)
    kit("loop", "reconcile")
    summary_age(92, 45)
    second_card = card_lines()
    run.step("card findings: a second card with the same finding wakes the gate with that card only", one_draft(second_card, 92) and card_lines() == [], json.dumps(second_card)[:600])
    run.update_gh(lambda gh: (next(p for p in gh["pulls"] if p["number"] == 92).update(head=sha(92, 1)), put(gh, 92, sha(92, 1), [failing(92, "build")])))
    new_head = card_lines()
    run.step("card findings: a changed head wakes the gate again, once", one_draft(new_head, 92) and card_lines() == [], json.dumps(new_head)[:600])
    run.update_gh(lambda gh: gh.update(unreadable_comments=[91]))
    unread = card_lines()
    run.update_gh(lambda gh: gh.update(unreadable_comments=[]))
    restored = card_lines()
    run.step("card findings: a tick that cannot read one card forgets nothing it told about that card, so the next full read stays quiet",
             unread == [] and restored == [], json.dumps([unread, restored])[:600])
    summary_age(91, 5)
    cleared = card_lines()
    summary_age(91, 40)
    returned = card_lines()
    run.step("card findings: a finding that cleared on a full read and returns wakes the gate again", cleared == [] and one_draft(returned, 91), json.dumps([cleared, returned])[:600])
