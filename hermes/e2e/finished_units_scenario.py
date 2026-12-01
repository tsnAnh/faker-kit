from __future__ import annotations

import json
from typing import TYPE_CHECKING

from cards_follow_sessions_scenario import HOUR, Gates
from kanban_scenario import BOT, CHIEF, DECISIONS, PROJECT, Board, commit_of, head_of, json_of, ledger
from pickup_scenario import card_body, cron
from session_liveness_scenario import liveness_steps
from t3code_scenario import GOOD, dispatch

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

GOAL = "Add a keyboard shortcut for the search box and cover it in the shop tests"
MERGED = "2026-10-10T00:00:00Z"
CAUSES = ("done_not_closed", "stale", "waiting_on_cap", "waiting_on_dependency", "truly_idle")


def finished_units_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    board = Board(run)
    ledger(run)
    gates = Gates(run)
    board.set(no_heartbeat_after=4 * HOUR)
    guard = run.team / "guard.yaml"
    guard.write_text(guard.read_text().replace("max_in_flight_t3code: 4", "max_in_flight_t3code: 20"))

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF, tool=cron)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, tool=cron)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def card(unit: str) -> dict:
        return board.by_key()[key(unit)]

    def field(unit: str, name: str, source: dict | None = None) -> str:
        return next((line.partition(": ")[2] for line in (source or card(unit))["body"].splitlines() if line.startswith(f"{name}: ")), "")

    def part_card(ident: str) -> dict:
        return board.by_key()[f"faker-kit:chief:{ident}"]

    def live_runs(unit: str) -> list[dict]:
        return [r for r in board.state()["runs"] if r["task_id"] == card(unit)["id"] and r["ended_at"] is None]

    def scheduled_reason(unit: str) -> str:
        found = [e for e in board.state()["events"] if e["task_id"] == card(unit)["id"] and e["kind"] == "scheduled"]
        return str(found[-1]["payload"]["reason"]) if found else ""

    def pulls(unit: str, first: int, count: int, merged: int) -> None:
        def change(state: dict) -> None:
            for n in range(first, first + count):
                done = n < first + merged
                extra = {"state": "closed", "merged_at": MERGED, "merge_commit_sha": commit_of(n)} if done else {}
                state["pulls"].append({**run.pull(n, head_of(n)), "body": f"Unit: {unit}\n\nchange {n}", **extra})
        run.update_gh(change)

    def launch(unit: str, t3: bool) -> dict:
        assert project("loop", "unit", unit, "--title", f"Visitors get {unit}")[0] == 0
        text = f"/faker-mode\n\nGOAL: {unit}.\n" + ("NEEDS-MAC-TEST: yes e2e fixture\n" if t3 else "")
        out = json_of(project("launch", "--brief-file", str(run.brief(f"{unit}.md", text))))
        assert out["card"]["claim"] == "claimed", json.dumps(out)
        return out

    def lapse(hours: float = 5) -> None:
        run.clock += int(hours * HOUR)

    assert chief("loop", "migrate", "--apply")[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    dispatch(run, GOOD)

    launched = launch("t3-done", True)
    run.update_gh(lambda state: state["files"].pop(".agents/dispatch.json", None))
    first_run = live_runs("t3-done")[0]["id"]
    run.step("finished units 1: a T3 launch prints the one command that records the thread on the card",
             "faker-kit loop thread t3-done" in json.dumps(launched), json.dumps(launched)[-300:])
    dispatch(run, GOOD)
    for unit in ("t3-gate", "t3-running", "t3-nopr", "t3-failed"):
        launch(unit, True)
    pulls("t3-done", 911, 3, 3)
    pulls("t3-gate", 921, 3, 3)
    lapse()
    assert project("loop", "show")[0] == 0
    run.step("finished units 1: five hours with no heartbeat (Kanban reclaims a run silent for 4 hours) sends the T3 unit cards back to ready, with three merged pull requests on GitHub "
             "and none recorded on the card: the shape of the report",
             all(card(u)["status"] == "ready" and live_runs(u) == [] for u in ("t3-done", "t3-gate", "t3-running", "t3-nopr")) and field("t3-done", "PRs") == "",
             " ".join(card(u)["status"] for u in ("t3-done", "t3-gate", "t3-running")))

    thread = project("loop", "thread", "t3-done", "--state", "completed", "--thread", "thr-1")
    said = json_of(thread)
    run.step("finished units 1: a completed T3 thread with three merged pull requests settles its card to done through the normal completion, never ready, and records the thread id and PRs",
             thread[0] == 0 and said.get("result") == "settled" and card("t3-done")["status"] == "done" and field("t3-done", "Thread") == "thr-1"
             and field("t3-done", "PRs") == "911,912,913" and live_runs("t3-done") == [] and first_run is not None,
             json.dumps(said)[:200] + card("t3-done")["status"] + field("t3-done", "Thread") + "|" + field("t3-done", "PRs") + "|" + str(live_runs("t3-done")))
    again = project("loop", "thread", "t3-done", "--state", "completed")
    run.step("finished units 1: the same call again changes nothing (idempotent)", again[0] == 0 and json_of(again).get("result") == "closed" and card("t3-done")["status"] == "done", again[1][:200])

    running = project("loop", "thread", "t3-running", "--state", "running", "--thread", "thr-2")
    run.step("finished units 1: a running T3 thread whose claim lapsed is claimed again on a new run: the card is running with one live run",
             running[0] == 0 and json_of(running).get("claim") == "claimed" and card("t3-running")["status"] == "running" and len(live_runs("t3-running")) == 1
             and field("t3-running", "Thread-state") == "running" and field("t3-running", "Thread") == "thr-2", running[1][:300])

    ticked = gates.tick("faker-kit-babysit-gate.py", BOT)
    run.step("finished units 2: one babysit gate tick settles a lapsed T3 unit whose three pull requests merged, with no model turn and no thread call, and never re-claims it",
             ticked.returncode == 0 and card("t3-gate")["status"] == "done" and field("t3-gate", "PRs") == "921,922,923" and live_runs("t3-gate") == [],
             (ticked.stdout + ticked.stderr).strip()[-300:] + card("t3-gate")["status"])

    nopr = json_of(project("loop", "thread", "t3-nopr", "--state", "completed"))
    after = gates.tick("faker-kit-babysit-gate.py", BOT)
    run.step("finished units 1: a completed T3 thread with no pull request is scheduled with the status `thread completed, no PR: needs a verdict`, holds no run, is told to the bot, "
             "and the next gate tick does not claim it again",
             nopr.get("result") == "needs_verdict" and card("t3-nopr")["status"] == "scheduled" and
             "thread completed, no PR: needs a verdict; read the thread, then faker-kit loop close" in scheduled_reason("t3-nopr")
             and live_runs("t3-nopr") == [] and "tell" in nopr and after.returncode == 0 and card("t3-nopr")["status"] == "scheduled", json.dumps(nopr)[:300])
    failed = json_of(project("loop", "thread", "t3-failed", "--state", "failed"))
    run.step("finished units 1: a failed thread records the state and parks the card, never ready",
             failed.get("parked") == "scheduled" and card("t3-failed")["status"] == "scheduled" and field("t3-failed", "Thread-state") == "failed", json.dumps(failed)[:300])

    alive = launch("t3-alive", True)
    alive_run = live_runs("t3-alive")[0]["id"]
    for step in (1.5, 1.5, 2):
        run.clock += int(step * HOUR)
        assert project("loop", "reconcile")[0] == 0
    run.step("finished units 1 (cause): a unit live for 5 hours keeps its one run because the kit heartbeats it at least hourly; before the fix the first heartbeat came 6 hours "
             "after the claim, two hours after Kanban reclaimed the silent run",
             card("t3-alive")["status"] == "running" and [r["id"] for r in live_runs("t3-alive")] == [alive_run] and len(board.state().get("heartbeats", [])) >= 3
             and alive["card"]["claim"] == "claimed", json.dumps(board.state().get("heartbeats", []))[:200])

    run.update_gh(lambda state: state["files"].pop(".agents/dispatch.json", None))
    for unit in ("cloud-merged", "cloud-open"):
        launch(unit, False)
    pulls("cloud-merged", 931, 1, 1)
    pulls("cloud-open", 941, 1, 0)
    board.stale_claim(key("cloud-merged"))
    board.stale_claim(key("cloud-open"))
    reconciled = json_of(project("loop", "reconcile"))
    run.step("finished units 3: a cloud unit with a merged pull request and a lapsed claim settles to done, and one with an open pull request is claimed again, in one reconcile",
             card("cloud-merged")["status"] == "done" and card("cloud-open")["status"] == "running" and len(live_runs("cloud-open")) == 1
             and any(c.get("unit") == "cloud-open" and c.get("claim") == "claimed" for c in reconciled.get("claims", [])), json.dumps(reconciled.get("claims"))[:300])
    assert project("loop", "unit", "unlabeled-merged", "--title", "Visitors get an unlabeled change")[0] == 0
    run.update_gh(lambda state: state["pulls"].append({**run.pull(971, head_of(971)), "body": "Unit: unlabeled-merged\n\nchange", "labels": [], "state": "closed",
                                                     "merged_at": MERGED, "merge_commit_sha": commit_of(971)}))
    assert project("loop", "reconcile")[0] == 0
    run.step("finished units 3: a merged pull request that carries no faker-kit label never completes a unit card by its Unit line, and the card stays ready with nothing recorded",
             card("unlabeled-merged")["status"] == "ready" and field("unlabeled-merged", "PRs") == "" and field("unlabeled-merged", "State") != "merged", card("unlabeled-merged")["status"])
    assert chief("pickup", "on")[0] == 0
    picked = gates.tick("faker-kit-babysit-gate.py", BOT)
    run.step("finished units 3: with pickup on, no finished unit is offered for pickup or relaunched",
             "Ready card to pick up" not in picked.stdout and all(card(u)["status"] in ("done", "running", "scheduled") for u in ("t3-done", "t3-gate", "cloud-merged")),
             picked.stdout[-300:])

    eight = [("FK-53", 951, True), ("FK-55", 952, False), ("FK-58", 953, True), ("FK-60", 954, False), ("PAL-288", 955, True), ("PAL-290", 956, False), ("PAL-296", 957, True), ("FK-66", 958, False)]
    parts: list[str] = []
    for index, (name, number, recorded) in enumerate(eight):
        ident = str(json_of(chief("handoff", "--project", PROJECT, "--part", f"Visitors get {name}", "--title", f"Visitors get {name}", "--decisions", DECISIONS))["id"])
        parts.append(ident)
        unit = f"part-unit-{index}"
        assert project("loop", "unit", unit, "--title", f"Unit {name} lands", "--part", ident)[0] == 0
        pulls(unit, number, 1, 1)
        if recorded:
            assert chief("loop", "set", ident, "--state", "in-progress", "--pr", str(number))[0] == 0
    before = [(part_card(p)["status"], field("", "State", part_card(p))) for p in parts]
    unit_pass = project("loop", "reconcile")
    chief_tick = gates.tick("faker-kit-loop-gate.py", CHIEF)
    states = [(part_card(p)["status"], field("", "State", part_card(p))) for p in parts]
    run.step("finished units 4: eight part cards shaped like the report (four with the merged pull request recorded on the part, four with only their unit's pull request on GitHub) "
             "are open before the pass and all done and merged after one project pass and one chief gate tick, with no manual reconcile",
             all(s[0] != "done" for s in before) and unit_pass[0] == 0 and chief_tick.returncode == 0 and all(s == ("done", "merged") for s in states),
             json.dumps(states) + (chief_tick.stdout + chief_tick.stderr).strip()[-200:])

    def add(unit: str, status: str, **fields: str) -> None:
        board.add_card(key(unit), unit, card_body(unit, GOAL, "slash shortcut", 5.0, fields=fields), BOT, status)

    add("cause-idle", "ready")
    add("cause-wait", "todo")
    add("cause-open", "ready", Run="77 session 77")
    run.update_gh(lambda state: state["pulls"].append({**run.pull(961, head_of(961)), "body": "Unit: cause-open\n\nopen change"}))
    done_part = str(json_of(chief("handoff", "--project", PROJECT, "--part", "Visitors get a cause", "--title", "Visitors get a cause", "--decisions", DECISIONS))["id"])
    assert project("loop", "unit", "cause-done", "--title", "Unit cause done", "--part", done_part)[0] == 0
    board.edit_card(key("cause-done"), status="done")
    loose = json.loads(project("loop", "check")[1]).get("causes", {})
    owner_view = json.loads(chief("loop", "check")[1]).get("causes", {})
    guard.write_text(guard.read_text().replace("max_in_flight_per_project: 50", "max_in_flight_per_project: 1"))
    tight = json.loads(project("loop", "check")[1]).get("causes", {})
    counts = json.dumps({c: [loose[c]["count"], tight[c]["count"], owner_view[c]["count"]] for c in loose})
    run.step("finished units 5: loop check prints a count per cause (done not closed, stale, waiting on cap, waiting on dependency, truly idle), each with its card refs and the fix; "
             "the cap shows only while pickup's free slots are 0",
             sorted(loose) == sorted(CAUSES) and all({"count", "cards", "fix"} <= set(loose[c]) for c in CAUSES) and loose["stale"]["count"] == 1 and loose["stale"]["cards"]
             and loose["waiting_on_dependency"]["count"] == 1 and loose["waiting_on_cap"]["count"] == 0 and loose["truly_idle"]["count"] == 3
             and tight["waiting_on_cap"]["count"] == 1 and tight["truly_idle"]["count"] == 2 and owner_view["done_not_closed"]["count"] == 1, counts)
    liveness_steps(run, board)
