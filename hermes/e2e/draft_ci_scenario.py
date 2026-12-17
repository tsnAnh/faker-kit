from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from faker_kit_story import seen_of, thread_post
from kanban_scenario import BOT, CHIEF, PROJECT, Board, ledger
from session_ci_scenario import SESSION, SUMMARY, sha
from session_summary_scenario import writes

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

SLACK = "slack:C0CN11X9UBT:1733830000.000100"
POSTED = "2026-10-01T01:00:00Z"


def draft_ci_scenario(run: Run, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    author = run.pull(0, "")["author"]
    news_file = run.team / "chief-news" / f"{BOT}.json"

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def ago(minutes: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock - minutes * 60))

    def add_footer(unit: str, line: str) -> None:
        board.edit_card(key(unit), body=board.body(key(unit)).rstrip("\n") + f"\n{line}")

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in board.body(key(unit)).splitlines() if line.startswith(f"{name}: ")), "")

    def sent() -> list[list[str]]:
        return [json.loads(line)["argv"] for line in run.claude_log.read_text().splitlines()] if run.claude_log.exists() else []

    def ci_rows() -> dict[int, dict]:
        done = project("session", "ci")
        return {row["pr"]: row for row in json.loads(done[1])["ci"]} if done[0] == 0 else {}

    def news_rows() -> dict[int, dict]:
        done = project("news")
        return {row["pr"]: row for row in json.loads(done[1])["story"]} if done[0] == 0 else {}

    def story(rows: dict[int, dict], told: list[str]) -> dict[int, dict]:
        news_file.parent.mkdir(parents=True, exist_ok=True)
        news_file.write_text(json.dumps({"sent": [], "story": {"at": run.clock, "rows": list(rows.values())}}))
        said = run.kit("loop", "story", "--told-stdin", bot=CHIEF, stdin=json.dumps({"told": told}).encode())
        return {row["pr"]: row for row in json.loads(said[1])["story"]} if said[0] == 0 else {}

    def posted(row: dict, told: list[str]) -> str:
        seen = seen_of(row)
        found = thread_post(seen, told) if seen is not None else None
        return found[0] if found else ""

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
        said = run.clock - 600
        folder = run.team / "reports" / BOT
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{unit}.json").write_text(json.dumps({"version": 1, "unit": unit, "nonce": nonce, "launched": said - 600, "session": None, "state": "idle", "note": "", "at": said,
                                                         "explicit_state": None, "explicit_note": "", "explicit_at": None, "answering": None, "answered": None, "pr": None, "head": "",
                                                         "summary": SUMMARY, "summary_at": said}))
        run.update_gh(lambda gh: gh["pr_comments"].__setitem__(str(number), [{"user": {"login": author}, "body": SUMMARY, "created_at": POSTED}]))

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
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
            assert project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number), "--origin", SLACK)[0] == 0
            add_footer(unit, f"Session: https://claude.ai/code/{SESSION}")
    finish("red-finished-draft", 91)
    reconcile = project("loop", "reconcile")
    card = {name: field("red-finished-draft", name) for name in ("Finished", "Head", "Checks", "PRs")}
    run.step("loop reconcile: a draft whose session finished is refreshed to its current head with settled checks and stays a draft",
             reconcile[0] == 0 and "closing summary comment" in card["Finished"] and card["Head"] == sha(91) and card["Checks"] == "settled"
             and card["PRs"] == "91", json.dumps(card) + reconcile[2][-200:])

    before_claude, before_writes = len(sent()), len(writes(run))
    first = ci_rows()
    steers = sent()[before_claude:]
    run.step("session ci: a tracked draft with settled red checks, finished session or not, gets one claude -p --cloud message to its own session naming the failing checks, "
             "and the card records the head once",
             first[91]["action"] == "steered" and first[92]["action"] == "steered" and len(steers) == 2 and all(c[2].endswith(SESSION) for c in steers)
             and all(c[3].startswith(f"PR #{n} has failing checks: build.") for c, n in zip(steers, (91, 92), strict=True))
             and f"CI follow-up: head {sha(91)} " in board.body(key("red-finished-draft")), json.dumps(first[91]))
    run.step("session ci: an untracked draft keeps its one fix line for the bot, a draft whose checks still run and a green draft start nothing, and nothing is written to GitHub",
             first[93]["action"] == "launch-fix" and first[94]["action"] == "none" and first[95]["action"] == "none" and len(writes(run)) == before_writes
             and not run.gh_now().get("ready_calls"), json.dumps([first[93], first[94], first[95]])[:500])
    mutations = board.mutations()
    again = ci_rows()
    run.step("session ci: the same heads on the next tick send nothing, start nothing and edit nothing",
             again[91]["decision"] == "none" and again[92]["decision"] == "none" and len(sent()) == before_claude + 2 and board.mutations() == mutations, json.dumps(again[91]))

    rows = news_rows()
    run.step("news: a tracked draft with settled red checks is read for its checks like any head and stays a draft waiting for review; an untracked draft, a pending one and a green one "
             "carry no red",
             rows[91]["ci"] == "red" and rows[91]["failed"] == ["build"] and rows[91]["draft"] is True and rows[91]["owner_reason"] == "it is a draft waiting for the owner's review"
             and rows[92]["ci"] == "red" and 93 not in rows and rows[94]["ci"] == "other" and rows[95]["ci"] == "green", json.dumps({n: rows[n]["ci"] for n in rows}))
    told = story(rows, [])
    run.step("loop story: the red draft is one row for the chief with the failed checks, the finished one also done and the owner question; "
             "a draft with a check still running or green gives no red",
             "red" in told[91]["events"] and told[91]["failed"] == ["build"] and told[92]["events"] == ["red"] and 94 not in told and "red" not in told.get(95, {}).get("events", []),
             json.dumps({n: told[n]["events"] for n in told}))
    line = posted(rows[92], [])
    run.step("thread story: the Slack thread of the unit gets one line with the link that its checks failed, and the same draft on the next delivery gets none",
             line == f"post to slack C0CN11X9UBT 1733830000.000100: Checks failed on {rows[92]['url']}." and posted(rows[92], told[92]["keys"]) == ""
             and story(rows, [k for row in told.values() for k in row["keys"]]) == {}, line)

    run.update_gh(lambda gh: (next(p for p in gh["pulls"] if p["number"] == 91).update(head=sha(91, 1)), put(gh, 91, sha(91, 1), [failing(91, "lint")])))
    project("loop", "reconcile")
    moved = {name: field("red-finished-draft", name) for name in ("Head", "Checks")}
    fresh = news_rows()
    claude = len(sent())
    next_tick = ci_rows()
    new_steer = sent()[claude:]
    run.step("a new head of the finished draft has its own checks: the card records the new head, the story names only its failure and the session is asked once more for that head, "
             "never with the old head's check",
             moved == {"Head": sha(91, 1), "Checks": "settled"} and fresh[91]["failed"] == ["lint"] and next_tick[91]["action"] == "steered" and len(new_steer) == 1
             and new_steer[0][3].startswith("PR #91 has failing checks: lint.") and "build" not in new_steer[0][3].partition("\n\n")[0]
             and f"CI follow-up: head {sha(91, 1)} " in board.body(key("red-finished-draft")),
             json.dumps([moved, fresh[91]["failed"], new_steer]))
    run.step("drafts stay drafts and the pull requests untouched: nothing was marked ready or written to GitHub by the repair path",
             not run.gh_now().get("ready_calls") and len(writes(run)) == before_writes, json.dumps(run.gh_now().get("ready_calls")))
