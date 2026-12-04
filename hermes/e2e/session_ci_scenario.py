from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

import dispatch_skill
from ci_classification_scenario import PAYMENTS
from kanban_scenario import BOT, CHIEF, PROJECT, Board, ledger
from session_summary_scenario import claude_calls, writes

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

SESSION = "session_01E2Eabc"
FOOTER = "---- faker-kit machine fields (read by the kit, do not edit) ----"
WORDING = "for a failure the code caused, the kit steers the owning session once per head from the gate with no model turn"
FIXWORDING = "no unit card owns it"
POSTED = "2026-10-01T01:00:00Z"
SUMMARY = "Closing summary:\nDone: the change.\nSkipped: nothing.\nOpen questions: none.\nBlockers: none."


def sha(number: int, version: int = 0) -> str:
    return f"{number:030x}{version:010x}"


def ci_scenario(run: Run, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    author = run.pull(0, "")["author"]

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def stamp(minutes_ago: int) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock - minutes_ago * 60))

    def ago(minutes: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock - minutes * 60))

    def add_text(unit: str, line: str) -> None:
        board.edit_card(key(unit), body=board.body(key(unit)).replace(f"\n\n{FOOTER}", f"\n{line}\n\n{FOOTER}", 1))

    def add_footer(unit: str, line: str) -> None:
        board.edit_card(key(unit), body=board.body(key(unit)).rstrip("\n") + f"\n{line}")

    def sent() -> list[dict]:
        return [json.loads(line) for line in run.claude_log.read_text().splitlines()] if run.claude_log.exists() else []

    def pass_over(*argv: str) -> dict[int, dict]:
        done = project("session", "ci", *argv)
        return {row["pr"]: row for row in json.loads(done[1])["ci"]} if done[0] == 0 else {}

    def suite(number: int) -> int:
        return (200 + number) * 100

    def failing(number: int, name: str = "build") -> dict:
        return {**check_run(name, suite(number), "failure"), "id": number}

    def put(gh: dict, number: int, head: str, runs: list[dict]) -> None:
        gh["check_runs"][head] = runs
        branch = next(p["branch"] for p in gh["pulls"] if p["number"] == number)
        gh["runs"][f"{200 + number}{head[-2:]}"] = workflow_run(head, path=ci_path, pulls=((number, "main"),), run_id=200 + number, branch=branch)

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0

    cases: list[tuple[int, str, dict, str | None]] = [
        (51, "red-code", {}, SESSION), (52, "red-billing", {}, SESSION), (53, "red-never-started", {}, SESSION), (54, "red-queued", {}, SESSION),
        (55, "red-silent", {}, SESSION), (56, "red-third", {}, SESSION), (57, "red-t3", {}, None), (58, "late-2", {}, SESSION),
        (65, "fix-pr-65", {}, SESSION), (59, "red-unlabeled", {"labels": []}, SESSION),
        (60, "red-no-session", {}, None), (61, "red-inside-window", {}, SESSION), (62, "green-code", {}, SESSION), (63, "red-draft", {"draft": True}, SESSION),
        (64, "red-running-over", {}, SESSION),
    ]
    run.update_gh(lambda state: state["pulls"].extend({**run.pull(n, sha(n)), "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"claude/{unit}", **extra}
                                                      for n, unit, extra, _ in cases))
    run.update_gh(lambda state: state.setdefault("pr_comments", {}))
    billing = {**check_run("check", suite(52), "failure"), "id": 8052, "started_at": ago(0.05), "completed_at": ago(0), "output": {"annotations_count": 1}}
    queued = {**check_run("check", suite(54), "", "queued"), "id": 8054, "created_at": ago(31)}
    running = {**check_run("check", suite(64), "", "in_progress"), "id": 8064, "started_at": ago(361)}

    def seed(state: dict) -> None:
        for number in (51, 55, 56, 57, 58, 59, 60, 61, 63, 65):
            put(state, number, sha(number), [failing(number)])
        put(state, 52, sha(52), [billing])
        state["annotations"]["8052"] = [{"message": PAYMENTS}]
        state["check_runs"][sha(53)] = []
        state.setdefault("commit_dates", {})[sha(53)] = ago(31)
        put(state, 54, sha(54), [queued])
        put(state, 64, sha(64), [running])
        put(state, 62, sha(62), [check_run("check", suite(62), "success")])
    run.update_gh(seed)
    for number, unit, _, session in cases:
        assert project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number))[0] == 0
        if session:
            add_footer(unit, f"Session: https://claude.ai/code/{session}")
    add_footer("red-t3", "Backend: t3code")
    add_footer("red-t3", "Thread: thread-7")
    add_text("red-silent", f"CI follow-up: head {sha(55)} {stamp(46)}")
    add_text("red-third", f"CI follow-up: head {sha(56, 8)} {stamp(300)}")
    add_text("red-third", f"CI follow-up: head {sha(56, 9)} {stamp(120)}")
    add_text("late-2", f"CI follow-up: head {sha(58)} {stamp(46)}")
    add_text("fix-pr-65", f"CI follow-up: head {sha(65)} {stamp(46)}")
    add_text("red-inside-window", f"CI follow-up: head {sha(61)} {stamp(5)}")

    named = project("session", "ci", "12")
    chief = run.kit("session", "ci", bot=CHIEF)
    run.step("session ci: only a project bot runs it and it takes no pull request or unit", named[0] == 1 and "takes no unit" in named[2] and chief[0] == 1 and "not one of its commands" in chief[2],
             (named[2] + chief[2]).strip())

    mutations, before_claude, before_writes = board.mutations(), claude_calls(run), len(writes(run))
    rows = pass_over("--dry-run")
    wants = {51: "would steer", 52: "none", 53: "none", 54: "none", 55: "would replace", 56: "tell-owner", 57: "would steer", 58: "would replace", 65: "tell-owner", 59: "none", 60: "tell-owner",
             61: "none", 62: "none", 63: "would steer", 64: "none"}
    got = {n: rows.get(n, {}).get("action") for n in wants}
    run.step("session ci --dry-run: a code failure is followed up (draft or ready, session or T3 thread), a silent one after the window is handed to the bot to replace, "
             "a replacement gets one fix unit of its own, a third failing head, a unit with no session and a fix unit that failed need a person; "
             "billing, never started, queued, green, unlabeled and a follow-up inside the window start nothing",
             got == wants and rows[51]["failing"] == ["build"], json.dumps(got) + json.dumps({n: rows.get(n, {}).get("reason") for n in (51, 55)}))
    run.step("session ci --dry-run: sends no message, starts no session, edits no card and writes nothing to GitHub",
             claude_calls(run) == before_claude and board.mutations() == mutations and len(writes(run)) == before_writes, f"calls={claude_calls(run) - before_claude}")
    reasons = {n: rows[n].get("reason", "") for n in (52, 53, 54, 59, 64)}
    run.step("session ci: billing, a head that never started, a queued run and a run past its time limit are named as what they are and start nothing",
             "billing_blocked" in reasons[52] and "never_started" in reasons[53] and "queued_over_threshold" in reasons[54] and "running_over_limit" in reasons[64]
             and "not labeled" in reasons[59], json.dumps(reasons))

    live = pass_over()
    calls = sent()[before_claude:]
    steers = [c for c in calls if c["argv"][:2] == ["-p", "--cloud"]]
    starts = [c for c in calls if c["argv"][:2] != ["-p", "--cloud"]]
    run.step("session ci: each red code failure gets exactly one claude -p --cloud message to its own unit's session, and the card records the head",
             sorted(n for n, row in live.items() if row.get("action") == "steered") == [51, 63] and len(steers) == 2 and all(c["argv"][2].endswith(SESSION) for c in steers)
             and f"CI follow-up: head {sha(51)} " in board.body(key("red-code")) and f"CI follow-up: head {sha(63)} " in board.body(key("red-draft")), json.dumps(live[51]))
    text, _, order = steers[0]["argv"][3].partition("\n\n")
    run.step("session ci: the message names the pull request and its failing checks, says fix on the existing branch, rerun and push, opens nothing new, and carries no pull request text",
             text == ("PR #51 has failing checks: build. If main is ahead of your branch, merge it first (it may hold the fix). Read the failing logs, fix the cause on your existing branch, "
                      "run the same commands CI runs and push. If you cannot run the checks here, push the fix from the logs anyway and say what was not run. "
                      "Do not open a new pull request or branch.")
             and "Change for" not in text and "new pull request comment that starts `Closing summary:`" in order, text[:200])
    t3 = live[57]
    run.step("session ci: a T3 unit is steered with its thread message path, recorded once, and no claude session is touched for it",
             t3["action"] == "steer-t3" and t3["call"]["tool"] == "mcp__t3code__t3_thread_send" and t3["call"]["args"]["threadId"] == "thread-7"
             and t3["call"]["args"]["message"].startswith("PR #57 has failing checks: build.") and f"CI follow-up: head {sha(57)} " in board.body(key("red-t3")) and "thread-7" in t3["line"],
             json.dumps(t3)[:300])
    second = live[55]
    run.step("session ci: a head still red after the window with no new push starts no session and closes no card: the gate line tells the bot to replace the unit once, with the real close and "
             "unit commands, the branch and the failing checks, and a replacement is followed by the pull request's one fix unit, which is never replaced again",
             second["action"] == "replace" and second["unit"] == "red-silent" and not starts and "claude/red-silent" in second["line"] and "build" in second["line"]
             and "faker-kit loop close red-silent --as superseded" in second["line"] and "faker-kit loop unit red-silent-2" in second["line"]
             and board.by_key()[key("red-silent")]["status"] != "archived" and key("red-silent-2") not in board.by_key() and live[58]["action"] == "replace"
             and "faker-kit loop unit fix-pr-58" in live[58]["line"]
             and live[65]["action"] == "tell-owner",
             json.dumps(second)[:400])
    run.step("session ci: the owner lines are the same as in the dry run and nothing was sent or started for them",
             {n: live[n].get("line") for n in (56, 60, 65)} == {n: rows[n]["line"] for n in (56, 60, 65)} and live[56]["line"] == f"PR #56 has failing checks again after 2 follow-ups, head {sha(56)}"
             and live[60]["line"].endswith(f"no session to ask, head {sha(60)}"), json.dumps(live[56]))

    mutations, before_claude = board.mutations(), claude_calls(run)
    again = pass_over()
    run.step("session ci: a second tick on the same heads sends nothing, starts nothing and edits nothing",
             claude_calls(run) == before_claude and board.mutations() == mutations and again[51]["decision"] == "none" and again[55]["line"] == live[55]["line"],
             json.dumps(again[55])[:200])
    before_claude, mutations = claude_calls(run), board.mutations()
    assert project("loop", "close", "red-silent", "--as", "superseded", "--reason", "failing checks, no push after the follow-up; replaced by red-silent-2")[0] == 0
    assert project("loop", "unit", "red-silent-2", "--title", "Visitors see change 55", "--pr", "55")[0] == 0
    add_footer("red-silent-2", f"Session: https://claude.ai/code/{SESSION}")
    replaced = pass_over()
    run.step("session ci: after the bot replaces the unit with the commands in the line, the replacement is the unit that owns the pull request: it is followed up once and never replaced again",
             replaced[55]["action"] == "steered" and f"CI follow-up: head {sha(55)} " in board.body(key("red-silent-2")) and claude_calls(run) == before_claude + 1,
             json.dumps(replaced[55])[:300])
    before_claude = claude_calls(run)

    run.update_gh(lambda state: (next(p for p in state["pulls"] if p["number"] == 51).update(head=sha(51, 1)),
                                 put(state, 51, sha(51, 1), [check_run("check", suite(51), "", "in_progress")])))
    pending = pass_over()
    run.step("session ci: a new head whose checks are pending starts nothing", pending[51]["action"] == "none" and claude_calls(run) == before_claude, json.dumps(pending[51]))
    run.update_gh(lambda state: put(state, 51, sha(51, 1), [failing(51)]))
    again_red = pass_over()
    run.step("session ci: a new head that is red again gets one more follow-up", again_red[51]["action"] == "steered" and claude_calls(run) == before_claude + 1, json.dumps(again_red[51]))
    run.update_gh(lambda state: (next(p for p in state["pulls"] if p["number"] == 51).update(head=sha(51, 2)),
                                 put(state, 51, sha(51, 2), [failing(51)])))
    third = pass_over()
    run.step("session ci: a third failing head goes to the owner and sends nothing", third[51]["action"] == "tell-owner" and "after 2 follow-ups" in third[51]["line"]
             and claude_calls(run) == before_claude + 1, json.dumps(third[51]))

    before_claude, mutations = claude_calls(run), board.mutations()
    doctor = {**check_run("doctor", suite(90), "failure"), "id": 9001, "completed_at": ago(1)}
    units = [(90, "early-red"), (91, "main-red"), (92, "main-red-too"), (93, "both-red"), (94, "went-idle")]
    run.update_gh(lambda gh: gh["pulls"].extend({**run.pull(n, sha(n)), "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"claude/{unit}"} for n, unit in units))

    def seed_base(gh: dict) -> None:
        gh["check_runs"]["main"] = [doctor, check_run("build", 1, "success")]
        put(gh, 90, sha(90), [{**failing(90), "completed_at": ago(1)}, check_run("slow", suite(90), "", "in_progress")])
        put(gh, 91, sha(91), [doctor])
        put(gh, 92, sha(92), [doctor])
        put(gh, 93, sha(93), [doctor, failing(93)])
        put(gh, 94, sha(94), [failing(94)])
    run.update_gh(seed_base)
    for number, unit in units:
        assert project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number))[0] == 0
        add_footer(unit, f"Session: https://claude.ai/code/{SESSION}")
    add_text("went-idle", f"CI follow-up: head {sha(94)} {stamp(14)}")
    reports = run.team / "reports" / BOT
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "went-idle.json").write_text(json.dumps({
        "version": 1, "unit": "went-idle", "nonce": "0" * 16, "launched": run.clock - 3600, "session": None, "state": "idle", "note": "", "at": run.clock - 13 * 60,
        "explicit_state": None, "explicit_note": "", "explicit_at": None, "answering": None, "answered": None, "pr": None, "head": ""}))
    based = pass_over()
    run.step("session ci: a head whose other checks still run is followed up once they finish, with every failing check in the one message",
             based[90]["action"] == "none" and "other checks" in based[90]["reason"] and f"head {sha(90)}" not in board.body(key("early-red")), json.dumps(based[90]))
    main_unit = based[91].get("unit", "")
    run.step("session ci: pull requests that fail only what main fails too get no follow-up; the bot gets one line, for one unit that fixes main",
             based[91]["action"] == "launch-main-fix" and main_unit.startswith("fix-main-doctor-") and f"faker-kit loop unit {main_unit} --title" in based[91]["line"]
             and "do each one too" in based[91]["line"] and "(repository acme/shop)" in based[91]["line"]
             and based[92]["action"] == "none" and "fixes it there" in based[92]["reason"], json.dumps([based[91], based[92]])[:500])
    said = [c["argv"][3] for c in sent()[before_claude:]]
    run.step("session ci: a pull request that also fails a check of its own is followed up for that one only and told to leave main's",
             based[93]["action"] == "steered" and based[93]["failing"] == ["build"] and len(said) == 1
             and "failing checks: build." in said[0] and "Leave doctor: main fails it too" in said[0], str(said)[:400])
    run.step("session ci: a session that went idle after the follow-up without a push is replaced after 12 minutes instead of 45",
             based[94]["action"] == "replace" and "faker-kit loop unit went-idle-2" in based[94]["line"], json.dumps(based[94])[:300])
    assert project("loop", "unit", main_unit, "--title", "Main passes its doctor check", "--pr", "95")[0] == 0
    add_footer(main_unit, f"Session: https://claude.ai/code/{SESSION}")
    run.update_gh(lambda gh: gh.setdefault("compare_status", {}).update({f"{sha(95)}...{sha(n)}": "diverged" for n in (90, 91, 92, 93)}))
    run.update_gh(lambda gh: (gh["pulls"].append({**run.pull(95, sha(95)), "body": f"Unit: {main_unit}\n\nFix", "branch": "claude/fix-main"}), put(gh, 95, sha(95), [doctor]),
                              put(gh, 90, sha(90), [failing(90), check_run("slow", suite(90), "failure")])))
    fixing = pass_over()
    run.step("session ci: while the unit that fixes main is open no second one is asked for, and its own pull request is followed up for the check it has to fix",
             fixing[91]["action"] == "none" and main_unit in fixing[91]["reason"] and fixing[95]["action"] == "steered" and fixing[95]["failing"] == ["doctor"]
             and fixing[90]["failing"] == ["build", "slow"] and fixing[90]["action"] == "steered", json.dumps([fixing[91], fixing[95], fixing[90]])[:600])

    start = "d" * 40
    run.update_gh(lambda gh: (gh.setdefault("merge_bases", {}).update({sha(n): start for n in (91, 93)}),
                              gh["check_runs"].update({start: [doctor], "main": [{**doctor, "status": "in_progress", "conclusion": None}]})))
    waits = pass_over()
    run.update_gh(lambda gh: gh["check_runs"].update({"main": [{**doctor, "conclusion": "success"}]}))
    before_claude = claude_calls(run)
    fixed = pass_over()
    run.step("session ci: once main passes the check a branch started red with, the kit merges main into that branch itself, waits while main still runs it, "
             "and leaves a pull request with a failure of its own alone",
             waits[91]["action"] == "none" and "still runs" in waits[91]["reason"] and fixed[91]["action"] == "updated" and fixed[93]["decision"] != "update-branch"
             and run.gh_now().get("updated_branches") == [[91, sha(91)]] and claude_calls(run) == before_claude, json.dumps([waits[91], fixed[91], fixed[93]])[:600])

    run.update_gh(lambda gh: (gh.pop("merge_bases"), put(gh, 91, sha(91), [{**doctor, "conclusion": "success"}])))

    extras = [(80, {}), (81, {}), (82, {"labels": []}), (83, {"author": "someone-else"}), (84, {})]
    run.update_gh(lambda gh: gh["pulls"].extend({**run.pull(n, sha(n)), "body": f"Change {n}", "branch": f"claude/fix-{n}", **extra} for n, extra in extras))
    billing_unbound = {**check_run("check", suite(81), "failure"), "id": 8081, "started_at": ago(0.05), "completed_at": ago(0), "output": {"annotations_count": 1}}

    def seed_unbound(gh: dict) -> None:
        for number in (80, 82, 83, 84):
            put(gh, number, sha(number), [failing(number)])
        put(gh, 81, sha(81), [billing_unbound])
        gh["annotations"]["8081"] = [{"message": PAYMENTS}]
    run.update_gh(seed_unbound)
    mutations, before_claude, before_writes = board.mutations(), claude_calls(run), len(writes(run))
    bare = pass_over()
    fix = bare[80]
    unit80 = "fix-pr-80"
    run.step("session ci: a labeled red pull request of this machine's login with no unit and no card gets one fix line naming its own branch, failing checks, the unit to create with --pr, "
             "and the rules never to merge or open a second pull request",
             fix["action"] == "launch-fix" and fix["failing"] == ["build"] and fix["unit"] == unit80 and f"faker-kit loop unit {unit80} --title" in fix["line"] and "--pr 80" in fix["line"]
             and "continue branch claude/fix-80" in fix["line"] and "never merge" in fix["line"] and "never open a second pull request" in fix["line"]
             and "Change 80" not in fix["line"], json.dumps(fix)[:500])
    reasons = {n: bare[n].get("reason", "") for n in (81, 82, 83)}
    run.step("session ci: the same pull request with billing blocked, an unlabeled red pull request and another author's red pull request start nothing",
             bare[81]["action"] == "none" and "billing_blocked" in reasons[81] and bare[82]["action"] == "none" and "not labeled" in reasons[82] and bare[83]["action"] == "none"
             and "machine's GitHub login" in reasons[83], json.dumps(reasons))
    run.step("session ci: an unit-less red pull request sends no message, starts no session and edits no card or GitHub object, and reads the same on the next tick",
             claude_calls(run) == before_claude and board.mutations() == mutations and len(writes(run)) == before_writes
             and pass_over()[80]["line"] == fix["line"], f"calls={claude_calls(run) - before_claude}")
    assert project("loop", "unit", unit80, "--title", "Visitors see change 80", "--pr", "80")[0] == 0
    again_unit = json.loads(project("loop", "unit", unit80, "--title", "Visitors see change 80", "--pr", "80")[1])
    run.step("session ci: the unit id in the fix line is one per pull request, so running its loop unit command again names the same card and creates no second one",
             again_unit["created"] is False and again_unit["prs"] == [80], json.dumps(again_unit)[:300])
    waiting = pass_over()[80]
    run.step("session ci: once the bot created the unit card for the pull request and before its session starts, nothing is asked of the bot again and no session is touched",
             waiting["action"] == "none" and "waits for its launch" in waiting["reason"] and claude_calls(run) == before_claude, json.dumps(waiting))
    add_footer(unit80, f"Session: https://claude.ai/code/{SESSION}")
    followed = pass_over()[80]
    run.step("session ci: after the launch the card owns the pull request, so the red head is a follow-up to that session and never a second launch line",
             followed["action"] == "steered" and claude_calls(run) == before_claude + 1 and "line" not in followed, json.dumps(followed))
    new_head = "9f8e7d6" + sha(84, 1)[7:]
    run.update_gh(lambda gh: (next(p for p in gh["pulls"] if p["number"] == 84).update(head=new_head), put(gh, 84, new_head, [failing(84)])))
    moved = pass_over()[84]
    run.step("session ci: a new red head of a pull request still with no card gets a new fix line for its own head and the same unit id",
             moved["action"] == "launch-fix" and moved["head"] == new_head and moved["unit"] == bare[84]["unit"] == "fix-pr-84" and moved["line"] != bare[84]["line"], json.dumps(moved)[:300])

    def draft(number: int, unit: str, green: bool) -> None:
        head = sha(number, 5)

        def change(gh: dict) -> None:
            gh["pulls"].append({**run.pull(number, head), "draft": True, "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"claude/{unit}"})
            put(gh, number, head, [check_run("check", suite(number), "success" if green else "failure")])
            gh["pr_comments"][str(number)] = [{"user": {"login": author}, "body": SUMMARY, "created_at": POSTED}]
        run.update_gh(change)
        assert project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number))[0] == 0
        add_footer(unit, f"Session: https://claude.ai/code/{SESSION}")

    draft(70, "finished-green", True)
    ready = project("loop", "ready")
    marked = json.loads(ready[1]).get("marked", []) if ready[0] == 0 else []
    run.step("session ci: a finished unit's green draft pull request is marked ready by loop ready with nobody asking, the call the gate makes every tick before session ci",
             [r["pr"] for r in marked] == [70] and run.gh_now()["ready_calls"][-1:] == [70], ready[1].strip()[-700:])
    skill = dispatch_skill.all_text()
    problems = dispatch_skill.reference("pr-problems.md")
    run.step("the dispatch skill says once that the kit reads checks after the conflict state, steers once per head, tells the bot to replace once, and names the gate's line",
             skill.count(WORDING) == 1 and WORDING in problems and "`faker-kit session ci:`" in problems
             and skill.count(FIXWORDING) == 1 and FIXWORDING in problems, f"{skill.count(WORDING)} occurrence(s)")


def base_excuse_scenario(run: Run, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    run.clock = time.time()
    board = Board(run)
    ledger(run)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def ago(minutes: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock - minutes * 60))

    def add_footer(unit: str, line: str) -> None:
        board.edit_card(key(unit), body=board.body(key(unit)).rstrip("\n") + f"\n{line}")

    def sent() -> list[str]:
        return [json.loads(line)["argv"][3] for line in run.claude_log.read_text().splitlines()] if run.claude_log.exists() else []

    def pass_over() -> dict[int, dict]:
        done = project("session", "ci")
        return {row["pr"]: row for row in json.loads(done[1])["ci"]} if done[0] == 0 else {}

    def red(number: int, minutes: float, name: str = "doctor") -> dict:
        return {**check_run(name, (200 + number) * 100, "failure"), "id": number, "completed_at": ago(minutes)}

    def put(gh: dict, number: int, head: str, runs: list[dict]) -> None:
        gh["check_runs"][head] = runs
        branch = next(p["branch"] for p in gh["pulls"] if p["number"] == number)
        gh["runs"][f"{200 + number}{head[-2:]}"] = workflow_run(head, path=ci_path, pulls=((number, "main"),), run_id=200 + number, branch=branch)

    def reaches(number: int, status: str) -> None:
        run.update_gh(lambda gh: gh.setdefault("compare_status", {}).__setitem__(f"{fixer}...{sha(number)}", status))

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    main_unit, fixer = "fix-main-doctor-abc1234", sha(95)
    units = {95: main_unit, 101: "waits", 102: "has-fix", 103: "old", 104: "refused"}
    run.update_gh(lambda gh: gh["pulls"].extend({**run.pull(n, sha(n)), "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"claude/{unit}"} for n, unit in units.items()))

    def seed(gh: dict) -> None:
        gh["check_runs"]["main"] = [red(1, 3)]
        for number, minutes in ((95, 5), (101, 5), (102, 5), (103, 70), (104, 5)):
            put(gh, number, sha(number), [red(number, minutes)])
    run.update_gh(seed)
    for number, unit in units.items():
        assert project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number))[0] == 0
        add_footer(unit, f"Session: https://claude.ai/code/{SESSION}")
    reaches(101, "diverged")
    reaches(102, "ahead")
    reaches(103, "diverged")

    rows = pass_over()
    said = sent()
    own = {n: next((m for m in said if m.startswith(f"PR #{n} ")), "") for n in units}
    run.step("session ci base: a red pull request that lacks the main fix while its unit works on it waits, and the bot is not asked for a second main-fix unit",
             rows[101]["action"] == "none" and "fixes it there" in rows[101]["reason"] and not own[101] and all(r["action"] != "launch-main-fix" for r in rows.values()), json.dumps(rows[101]))
    expired = "but this branch must become green by itself: fix doctor here and do not wait for main."
    run.step("session ci base: a head holding the fix pull request's head, one red over an hour and one the compare API refuses are each steered once, with the note to go green by itself",
             all(rows[n]["action"] == "steered" and expired in own[n] and "another unit fixes it there" not in own[n] for n in (102, 103, 104)), json.dumps([rows[102], rows[103], rows[104]])[:500])
    run.step("session ci base: the main-fix unit's own pull request never waits for main and its follow-up carries no base note",
             rows[95]["action"] == "steered" and own[95] and "too" not in own[95] and len(said) == 4, json.dumps(rows[95]))

    before = len(sent())
    again = pass_over()
    run.step("session ci base: a second tick on the same heads sends nothing and 101 still waits",
             len(sent()) == before and again[101]["action"] == "none" and "fixes it there" in again[101]["reason"], json.dumps(again[101]))

    def push(number: int, version: int) -> None:
        run.update_gh(lambda gh: (next(p for p in gh["pulls"] if p["number"] == number).update(head=sha(number, version)), put(gh, number, sha(number, version), [red(number, 5)])))
        reaches_head = sha(number, version)
        run.update_gh(lambda gh: gh["compare_status"].__setitem__(f"{fixer}...{reaches_head}", "ahead"))

    push(102, 1)
    second = pass_over()
    push(102, 2)
    third = pass_over()
    run.step("session ci base: one steer per head and no more than the cap even while main stays red: a second head is steered, a third goes to the owner",
             second[102]["action"] == "steered" and third[102]["action"] == "tell-owner" and "after 2 follow-ups" in third[102]["line"] and len(sent()) == before + 1,
             json.dumps([second[102], third[102]])[:400])

    extras = [(110, {}), (111, {})]
    run.update_gh(lambda gh: gh["pulls"].extend({**run.pull(n, sha(n)), "body": f"Change {n}", "branch": f"claude/fix-{n}", **extra} for n, extra in extras))
    run.update_gh(lambda gh: [put(gh, n, sha(n), [red(n, 5)]) for n in (110, 111)])
    reaches(110, "diverged")
    reaches(111, "identical")
    bare = pass_over()
    run.step("session ci base: a labeled red pull request with no unit waits while the main fix can still reach it, and gets its own fix line once it holds the fix or the wait ends",
             bare[110]["action"] == "none" and "fixes it there" in bare[110]["reason"] and bare[111]["action"] == "launch-fix" and expired in bare[111]["line"],
             json.dumps([bare[110], bare[111]])[:500])

    run.update_gh(lambda gh: gh["pulls"].__setitem__(slice(None), [p for p in gh["pulls"] if p["number"] != 95]))
    board.edit_card(key(main_unit), body=board.body(key(main_unit)).replace(f"\nSession: https://claude.ai/code/{SESSION}", ""))
    before = len(sent())
    dead = pass_over()
    run.step("session ci base: once the main-fix unit has no session and no open pull request the wait ends, the owning sessions are steered, nobody is asked for a new main-fix unit",
             dead[101]["action"] == "steered" and expired in sent()[-1] and len(sent()) == before + 1 and dead[110]["action"] == "launch-fix" and expired in dead[110]["line"]
             and all(r["action"] != "launch-main-fix" for r in dead.values()), json.dumps([dead[101], dead[110]])[:500])

    main_red_steps(run, board, check_run, workflow_run, ci_path, main_unit)


def main_red_steps(run: Run, board: Board, check_run: Callable[..., dict], workflow_run: Callable[..., dict], ci_path: str, spent_unit: str) -> None:
    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def ago(minutes: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock - minutes * 60))

    def sent() -> int:
        return len(run.claude_log.read_text().splitlines()) if run.claude_log.exists() else 0

    def broken(name: str, number: int) -> dict:
        return {**check_run(name, 9000 + number, "failure"), "id": 9000 + number, "completed_at": ago(30), "html_url": f"https://github.com/acme/shop/actions/runs/{number}/job/{number + 1}"}

    def head_is(version: int, runs: list[dict]) -> str:
        head = sha(900, version)
        run.update_gh(lambda gh: (gh.__setitem__("main_head", head), gh["check_runs"].__setitem__(head, runs), gh["check_runs"].__setitem__("main", runs)))
        return head

    def main_pass() -> tuple[list[dict], list[str], dict]:
        done = project("session", "ci")
        report = json.loads(done[1]) if done[0] == 0 else {"ci": [], "open": []}
        return [row for row in report["ci"] if row["pr"] == 0], [key for key in report["open"] if key.startswith("main:")], report

    def fix_cards() -> list[str]:
        return [task["title"] for task in board.state()["tasks"] if task["status"] != "archived" and f"Key: faker-kit:{PROJECT}:fix-main-" in task["body"]]

    run.update_gh(lambda gh: gh["pulls"].__setitem__(slice(None), []))
    closed = project("loop", "close", spent_unit, "--reason", "e2e: its pull request merged", "--as", "superseded")
    assert closed[0] == 0, closed
    messages = sent()

    first = head_is(1, [broken("build", 1)])
    rows, opened, _ = main_pass()
    row = rows[0] if rows else {}
    run.step("main red: a default branch head classified failed gives one fix-main row with a line naming the repository, short head, failing check and run link, and an open cause key",
             len(rows) == 1 and row.get("action") == "launch-main-fix" and str(row.get("unit", "")).startswith("fix-main-build-") and first[:7] in row.get("line", "")
             and "build failed (https://github.com/acme/shop/actions/runs/1/job/2)" in row.get("line", "") and opened == [f"main:{row.get('cause')}"] and sent() == messages, json.dumps(row)[:400])
    cause_build = row.get("cause")
    assert project("loop", "unit", str(row["unit"]), "--title", "Make the build check pass on main")[0] == 0
    again, still, _ = main_pass()
    run.step("main red: once the bot made the fix unit, the same pass gives no second line and no second unit, and the cause stays open",
             len(again) == 1 and again[0]["action"] == "none" and "fixes it on main" in again[0]["reason"] and "line" not in again[0] and still == opened and len(fix_cards()) == 1,
             json.dumps(again)[:300])

    head_is(2, [broken("build", 2)])
    later, kept, _ = main_pass()
    run.step("main red: a later head with the same failing checks is the same cause, so the key stays and nothing new is asked for", len(later) == 1 and later[0]["cause"] == cause_build
             and "line" not in later[0] and kept == opened and len(fix_cards()) == 1, json.dumps(later)[:300])

    assert project("loop", "close", str(row["unit"]), "--reason", "e2e: its fix is done", "--as", "junk")[0] == 0
    head_is(3, [broken("lint", 3)])
    other, moved, _ = main_pass()
    run.step("main red: a different failing set is a new cause with its own line and unit", len(other) == 1 and other[0]["cause"] != cause_build and other[0].get("action") == "launch-main-fix"
             and "lint failed" in other[0]["line"] and moved == [f"main:{other[0]['cause']}"], json.dumps(other)[:300])

    billing = {**check_run("check", 9100, "failure"), "id": 9100, "started_at": ago(0.05), "completed_at": ago(0), "output": {"annotations_count": 1}}
    run.update_gh(lambda gh: gh["annotations"].__setitem__("9100", [{"message": PAYMENTS}]))
    head_is(4, [billing])
    blocked = main_pass()
    head = head_is(5, [])
    run.update_gh(lambda gh: gh.setdefault("commit_dates", {}).__setitem__(head, ago(31)))
    unstarted = main_pass()
    head_is(6, [{**check_run("check", 9101, "", "queued"), "id": 9101, "created_at": ago(31)}])
    queued = main_pass()
    head_is(7, [{**check_run("check", 9102, "", "in_progress"), "id": 9102, "started_at": ago(361)}])
    over = main_pass()
    run.step("main red: billing, a head that never started, a queued run and a run over its time limit are not red, so they give no row and no open key",
             all(not rows_ and not keys for rows_, keys, _ in (blocked, unstarted, queued, over)), json.dumps([blocked[:2], unstarted[:2], queued[:2], over[:2]]))

    assert project("loop", "unit", str(other[0]["unit"]), "--title", "Make the lint check pass on main")[0] == 0
    assert project("loop", "close", str(other[0]["unit"]), "--reason", "e2e: tidy", "--as", "junk")[0] == 0
    head_is(8, [check_run("check", 9103, "success")])
    green = main_pass()
    head_is(9, [broken("build", 9)])
    back, reopened, _ = main_pass()
    run.step("main red: green clears the open key, and the same failing set red again is a line again (the gate forgets a told cause once its key left the open list)",
             not green[0] and not green[1] and len(back) == 1 and back[0]["cause"] == cause_build and back[0].get("action") == "launch-main-fix" and reopened == [f"main:{cause_build}"],
             json.dumps([green[:2], back])[:300])
    assert project("loop", "unit", str(back[0]["unit"]), "--title", "Make the build check pass on main")[0] == 0
    assert project("loop", "close", str(back[0]["unit"]), "--reason", "e2e: done", "--as", "junk")[0] == 0

    run.update_gh(lambda gh: gh["pulls"].append({**run.pull(120, sha(120)), "body": "Unit: pr-120\n\nChange for pr-120", "branch": "claude/pr-120"}))
    run.update_gh(lambda gh: (gh["check_runs"].__setitem__(sha(120), [broken("build", 20)]),
                              gh["runs"].__setitem__("320", workflow_run(sha(120), path=ci_path, pulls=((120, "main"),), run_id=320, branch="claude/pr-120"))))
    assert project("loop", "unit", "pr-120", "--title", "Visitors see change 120", "--pr", "120")[0] == 0
    board.edit_card(f"faker-kit:{PROJECT}:pr-120", body=board.body(f"faker-kit:{PROJECT}:pr-120").rstrip("\n") + f"\nSession: https://claude.ai/code/{SESSION}")
    _, _, report = main_pass()
    by_pr = {row["pr"]: row for row in report["ci"]}
    units = {row.get("unit") for row in report["ci"] if row.get("action") == "launch-main-fix"}
    run.step("main red: a red pull request that fails what the default branch fails keeps its own line and unit, and the default branch row adds no second unit",
             by_pr[120].get("action") == "launch-main-fix" and by_pr[0]["action"] == "none" and "line" not in by_pr[0] and len(units) == 1 and "pr-120" not in str(by_pr[0].get("unit")),
             json.dumps([by_pr[120], by_pr[0]])[:400])

