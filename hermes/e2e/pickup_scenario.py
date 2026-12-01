from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ci_classification_scenario import CI_BYPASSED, CI_CASES, CI_TEXT, ci_case
from kanban_scenario import BOT, CHIEF, FOOTER, PROJECT, Board, head_of, json_of
from kanban_visibility_scenario import part_body

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
HOUR = 3600
SESSION_URL = "https://claude.ai/code/session_01ABCDEFGHJKMNPQRSTUVWXYZ"
STEER_SESSION = "session_01ABCDEFGHJKMNPQRSTUVWXYZ"
CRON_LIST = "  job-7 [active]\n    Name:      faker-kit-babysit\n    Schedule:  every 60m\n    Next run:  2026-11-17T10:00:00+00:00\n"


def stamp(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def card_body(unit: str, goal: str | None, decisions: str | None, added: float, project: str = PROJECT, kind: str = "unit", fields: dict[str, str] | None = None,
              repeated: tuple[tuple[str, str], ...] = (), tail: tuple[str, ...] = ()) -> str:
    text = [f"**Goal:** {goal if goal is not None else unit}", "", "**Done means:** One pull request is merged after every CI check passes on its head.", "",
            "**Current status:** Handed out", "", f"**Owner decisions:** {decisions or 'none'}", *tail]
    head = {"Key": f"faker-kit:{project}:{unit}", "Kind": kind, "Project": project, "Bot": BOT, "Outcome": "merged-pr", "State": "handed-out",
            "Added": str(added), "Updated": str(added), **(fields or {})}
    rows = [f"{name}: {value}" for name, value in head.items()] + [f"{name}: {value}" for name, value in repeated]
    return "\n".join([*text, "", FOOTER, *rows])


def cron(_argv: list[str], _seconds: int) -> tuple[int, str]:
    return 0, CRON_LIST


def pickup_scenario(run: Run, shop_and_crm: Callable[..., None], ready_head: Callable[[int], str], check_run: Callable[..., dict]) -> None:
    guard = run.team / "guard.yaml"
    guard.write_text(guard.read_text().replace("max_in_flight_total: 500", "max_in_flight_total: 20").replace("max_in_flight_per_project: 50", "max_in_flight_per_project: 5"))
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    board = Board(run)
    (run.team / "kanban-cutover.json").write_text(json.dumps({"at": run.clock, "board": "default", "parts": [], "units": {}}))

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF, tool=cron)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, tool=cron)

    def owner(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=None, tool=cron)

    def key(unit: str, project_name: str = PROJECT) -> str:
        return f"faker-kit:{project_name}:{unit}"

    def add(unit: str, body: str, assignee: str = BOT, status: str = "ready", project_name: str = PROJECT) -> str:
        return board.add_card(key(unit, project_name), unit, body, assignee, status)

    def listed() -> list[str]:
        return [row["card"] for row in json_of(project("pickup", "status")).get("pickup", [])]

    def live_runs(unit: str) -> list[dict]:
        ident = board.by_key()[key(unit)]["id"]
        return [r for r in board.state()["runs"] if r["task_id"] == ident and r["ended_at"] is None]

    def status_of(unit: str, project_name: str = PROJECT) -> str:
        return str(board.by_key()[key(unit, project_name)]["status"])

    goal = "Add a keyboard shortcut for the search box and cover it in the shop tests"
    decisions = "shortcut is slash; no settings page"
    old, mid, new = (add(unit, card_body(unit, goal, decisions, added)) for unit, added in (("w-old", 5.0), ("w-mid", 10.0), ("w-new", 20.0)))
    part_record = board.add_card("faker-kit:chief:101", "part 101", part_body(101, "in-progress"), CHIEF)
    chief_old = add("chief-old", card_body("chief-old", goal, decisions, 1.0), CHIEF)
    chief_new = add("chief-new", card_body("chief-new", goal, decisions, 99999.0), CHIEF)
    chief_ids = {part_record, chief_old, chief_new}
    excluded = {
        "part card of the project": add("some-part", card_body("some-part", goal, decisions, 2.0, kind="part")),
        "card of another project": add("blog-card", card_body("blog-card", goal, decisions, 2.0, "blog"), project_name="blog"),
        "card with a pull request recorded": add("has-pr", card_body("has-pr", goal, decisions, 2.0, fields={"PRs": "7"})),
        "card with a Session line": add("has-session", card_body("has-session", goal, decisions, 2.0, repeated=(("Session", SESSION_URL),))),
        "card with a live run": add("has-run", card_body("has-run", goal, decisions, 2.0, fields={"Run": f"9 session {SESSION_URL}"})),
        "card with only a title": add("only-title", card_body("only-title", None, decisions, 2.0)),
        "card with no owner decisions": add("no-decisions", card_body("no-decisions", goal, None, 2.0)),
        "card already steered": add("was-steered", card_body("was-steered", goal, decisions, 2.0, tail=(
                         f"Session steer: asked session {STEER_SESSION} at {stamp(run.clock - 60)} for a closing summary.",))),
        "archived card": add("archived", card_body("archived", goal, decisions, 2.0), status="archived"),
    }

    naive = [t for t in board.state()["tasks"] if t["status"] == "ready"]
    naive_chief = {t["id"] for t in naive if t["assignee"] == CHIEF}
    run.step("pickup selection, failing run: a naive selector that takes every ready card on the fixture board "
             "picks all 3 chief-assigned cards (a part record, an old unit-like card, a new one) and the project's excluded cards",
             naive_chief == chief_ids and {excluded["part card of the project"], excluded["card with a pull request recorded"], excluded["card with a live run"]} <= {t["id"] for t in naive},
             f"naive selects {len(naive)} ready cards, {len(naive_chief)} of them the chief's")

    fresh = project("pickup", "status")
    state_file = run.team / "pickup.json"
    run.step("pickup stop switch: on a fresh kit home the default is off, nothing is written, and status "
             "prints enabled false, the babysit job id and its next run, and the candidate count per project",
             json_of(fresh).get("enabled") is False and not state_file.exists() and json_of(fresh).get("jobs") == {PROJECT: {"id": "job-7", "enabled": True, "next_run": "2026-11-17T10:00:00+00:00"}}
             and json_of(fresh).get("candidates") == {PROJECT: 3} and json_of(fresh).get("pickup") == [], fresh[1].strip())
    denied = project("pickup", "on")
    run.step("pickup stop switch: a project bot is refused pickup on and pickup off, and the switch stays off", denied[0] != 0 and "owner and the chief" in denied[2]
             and project("pickup", "off")[0] != 0 and not state_file.exists(), denied[2].strip())
    chief_view = chief("pickup", "status")
    run.step("pickup selection: the chief and the owner see a candidate count per project and the chief's own cards never count (3 workable project cards, 0 chief cards)",
             json_of(chief_view).get("candidates") == {PROJECT: 3} and json_of(owner("pickup", "status")).get("candidates") == {PROJECT: 3}, chief_view[1].strip())

    off_gate = listed()
    on = chief("pickup", "on")
    persisted = json.loads(state_file.read_text()) if state_file.exists() else {}
    run.step("pickup stop switch: the chief turns it on; one small file in the kit home records enabled, since and by", on[0] == 0 and json_of(on).get("enabled") is True
             and persisted.get("enabled") is True and persisted.get("by") == CHIEF and (state_file.stat().st_mode & 0o044) == 0o044, json.dumps(persisted))
    run.update_gh(lambda st: st["files"].__setitem__(".agents/dispatch.json", json.dumps({"max_in_flight": 5})))
    everything = listed()
    run.step("pickup selection, passing run: on the same fixture with room for all of them, the project bot is "
             "offered exactly its 3 workable unit cards, oldest first, and no chief card, part card, other project's card, "
             "card with a pull request, Session line, live run, title only, no decisions, steered or archived one",
             off_gate == [] and everything == [old, mid, new] and not set(everything) & chief_ids and not set(everything) & set(excluded.values()), json.dumps(everything))
    run.step("pickup selection: every excluded class has a case and none is selected", all(card not in everything for card in excluded.values()) and len(excluded) == 9, ", ".join(sorted(excluded)))
    run.update_gh(lambda st: st["files"].__setitem__(".agents/dispatch.json", json.dumps({"max_in_flight": 5, "forbidden_paths": ["infra/"]})))

    fresh_process = subprocess.run([sys.executable, str(HERMES / "bin" / "faker_kit.py"), "pickup", "status"], capture_output=True, text=True, check=False,
                                   env={**run.env(), "HERMES_HOME": str(run.profile), "FAKER_KIT_HOME": str(run.team)})
    seen = json.loads(fresh_process.stdout) if fresh_process.returncode == 0 and fresh_process.stdout.strip() else {}
    run.step(
             "pickup stop switch: a fresh process (a restart) reads the switch as enabled and offers the same cards",
             seen.get("enabled") is True and [row["card"] for row in seen.get("pickup", [])] == [old, mid, new],
             json.dumps(seen)[:200])

    status_now = json_of(project("pickup", "status"))
    chief_now = json_of(chief("pickup", "status"))
    run.step("pickup limits: a machine that says 5 per project prints 5 (source machine) and the machine's 20 in total in pickup status",
             status_now.get("total") == 20 and status_now.get("per_project") == 5 and status_now.get("per_project_source") == "machine" and chief_now.get("total") == 20
             and chief_now.get("per_project") == {PROJECT: 5} and chief_now.get("per_project_source") == {PROJECT: "machine"},
             json.dumps({"project": [status_now.get("per_project"), status_now.get("per_project_source"), status_now.get("total")], "chief": [chief_now.get("per_project"), chief_now.get("total")]}))

    [add(f"busy-{i}", card_body(f"busy-{i}", goal, decisions, 3.0), status="running") for i in range(4)]
    owner("pickup", "off")
    launched = project("launch", "--brief-file", str(run.brief("w-new.md", "/faker-mode\nbuild it\n")))
    run.step(
             "pickup limits: with pickup off a launch is exactly what it was, even with 4 unit cards of the project running and this one the fifth",
             launched[0] == 0 and json_of(launched).get("card", {}).get("claim") == "claimed"
             and status_of("w-new") == "running" and len(live_runs("w-new")) == 1, launched[2].strip() or launched[1][:160])
    run.step(
             "pickup stop switch: pickup off stopped the candidate lines at once and the state file says so",
             listed() == [] and json.loads(state_file.read_text()).get("enabled") is False, state_file.read_text())
    owner("pickup", "on")
    sixth = project("launch", "--brief-file", str(run.brief("w-old.md", "/faker-mode\nbuild the old one\n")))
    busy_named = all(f"{board.by_key()[key(f'busy-{i}')]['id']} busy-{i}" in sixth[2] for i in range(4))
    run.step("pickup limits: with 5 unit cards of the project running, a sixth launch is refused, names the running cards and the free slots, claims nothing and starts nothing",
             sixth[0] != 0 and "5 of 5 unit cards" in sixth[2] and busy_named and "free slots: 0" in sixth[2] and status_of("w-old") == "ready" and live_runs("w-old") == [], sixth[2].strip())
    run.step("pickup limits: with no free slot the gate has no candidate to list", listed() == [], json.dumps(listed()))
    board.edit_card(key("w-new"), status="done")
    add("w-fifth", card_body("w-fifth", goal, decisions, 30.0))
    fifth = project("launch", "--brief-file", str(run.brief("w-fifth.md", "/faker-mode\nbuild the fifth one\n")))
    run.step("pickup limits: with 4 unit cards of the project running, the fifth launch is allowed and claims its card",
             fifth[0] == 0 and json_of(fifth).get("card", {}).get("claim") == "claimed" and status_of("w-fifth") == "running", fifth[2].strip() or fifth[1][:160])
    for unit in ("busy-0", "busy-1", "busy-2", "busy-3", "w-fifth"):
        board.edit_card(key(unit), status="done")

    blog = [add(f"other-{i}", card_body(f"other-{i}", goal, decisions, 3.0, "blog"), status="running", project_name="blog") for i in range(20)]
    at_twenty = project("launch", "--brief-file", str(run.brief("w-old.md", "/faker-mode\nbuild the old one\n")))
    status_full = json_of(project("pickup", "status"))
    printed = (re.search(r"of (\d+) unit cards", at_twenty[2]), re.search(r"of (\d+) in total", at_twenty[2]))
    refused_per, refused_total = (int(m.group(1)) if m else -1 for m in printed)
    run.step("pickup limits: with 20 running unit cards in total (another project's) a launch is refused naming them, and the project's own count is 0 of 5",
             at_twenty[0] != 0 and "20 of 20 in total" in at_twenty[2] and "0 of 5 unit cards" in at_twenty[2] and all(ident in at_twenty[2] for ident in blog)
             and listed() == [], at_twenty[2].strip())
    run.step("pickup limits: the numbers a refusal prints are the numbers pickup status prints and the launch checked",
             (refused_per, refused_total) == (status_full.get("per_project"), status_full.get("total")) == (5, 20),
             json.dumps([refused_per, refused_total, status_full.get("per_project"), status_full.get("total")]))
    board.edit_card(key("other-19", "blog"), status="done")
    add("w-last", card_body("w-last", goal, decisions, 31.0))
    at_nineteen = project("launch", "--brief-file", str(run.brief("w-last.md", "/faker-mode\nbuild the last one\n")))
    run.step("pickup limits: with 19 running unit cards in total a launch is allowed and claims its card",
             at_nineteen[0] == 0 and json_of(at_nineteen).get("card", {}).get("claim") == "claimed" and status_of("w-last") == "running", at_nineteen[2].strip() or at_nineteen[1][:160])
    board.edit_card(key("w-last"), status="done")
    for i in range(3, 19):
        board.edit_card(key(f"other-{i}", "blog"), status="done")
    guard.write_text(guard.read_text().replace("max_in_flight_total: 20", "max_in_flight_total: 3"))
    explicit = json_of(project("pickup", "status"))
    total = project("launch", "--brief-file", str(run.brief("w-old.md", "/faker-mode\nbuild the old one\n")))
    run.step("pickup limits: a guard.yaml that says 3 explicitly is enforced and printed as 3, and the project's own count is 0 of 5",
             explicit.get("total") == 3 and explicit.get("per_project") == 5 and total[0] != 0 and "3 of 3 in total" in total[2] and "0 of 5 unit cards" in total[2]
             and listed() == [], total[2].strip())
    board.edit_card(key("other-0", "blog"), status="done")
    run.step("pickup limits: one free slot caps the candidate lines at one, the oldest", listed() == [old], json.dumps(listed()))
    board.edit_card(key("other-1", "blog"), status="done")
    run.step("pickup limits: two free slots list two candidates, oldest first", listed() == [old, mid], json.dumps(listed()))
    guard.write_text(guard.read_text().replace("max_in_flight_per_project: 5", "max_in_flight_per_project: 1"))
    board.edit_card(key("busy-0"), status="running")
    capped = json_of(project("pickup", "status"))
    run.step("pickup limits: the machine's max_in_flight_per_project of 1 (1 running of 1 leaves no slot) is the number printed",
             listed() == [] and capped.get("per_project") == 1 and capped.get("total") == 3, json.dumps([capped.get("per_project"), capped.get("total")]))
    board.edit_card(key("busy-0"), status="done")
    guard.write_text(guard.read_text().replace("max_in_flight_total: 3", "max_in_flight_total: 20").replace("max_in_flight_per_project: 1", "max_in_flight_per_project: 5"))

    stuck_unit, pr_unit = "stuck-unit", "pr-unit"
    long_ago = stamp(run.clock - 2 * HOUR)
    recent = stamp(run.clock - 10 * 60)

    def running_steered(unit: str, at: str) -> str:
        ident = add(unit, card_body(unit, goal, decisions, run.clock - 30 * 60, fields={"Run": f"4 session {SESSION_URL}"}, repeated=(("Session", SESSION_URL),),
                                    tail=(f"Session steer: asked session {STEER_SESSION} at {at} for a closing summary.",)), status="ready")
        board.leave_claim(key(unit), url="https://github.com/acme/shop/pull/1", head=head_of(1), commit=head_of(2))
        return ident

    stuck = running_steered(stuck_unit, long_ago)
    running_steered("fresh-steer", recent)
    running_steered(pr_unit, long_ago)
    run.update_gh(lambda st: st["pulls"].append({**run.pull(31, head_of(31)), "body": f"Unit: {pr_unit}\n\nthe fix"}))
    before = board.verbs()
    owner("pickup", "off")
    quiet_reconcile = project("loop", "reconcile")
    run.step(
             "pickup failure rule: with pickup off a steered unit with no pull request is left as it is (nothing is blocked)",
             quiet_reconcile[0] == 0 and status_of(stuck_unit) == "running" and "block" not in [v[0] for v in board.verbs()[len(before):]],
             quiet_reconcile[2].strip()[:160])
    owner("pickup", "on")
    first_pass = project("loop", "reconcile")
    out = json_of(first_pass)
    calls = [v[0] for v in board.verbs()[len(before):]]
    events = [e for e in board.state()["events"] if e["task_id"] == stuck and e["kind"] == "blocked"]
    run.step("pickup failure rule: a unit steered once an hour ago with still no pull request is blocked through "
             "the supported path: its claim is released first (reclaim), then block, with a reason naming the unit; never forced, completed or unblocked",
             first_pass[0] == 0 and status_of(stuck_unit) == "blocked" and live_runs(stuck_unit) == [] and calls.index("reclaim") < calls.index("block")
             and not {"complete", "unblock"} & set(calls) and out.get("blocked", [{}])[0].get("unit") == stuck_unit
             and len(events) == 1 and stuck_unit in events[0]["payload"]["reason"] and events[0]["payload"]["kind"] == "needs_input", json.dumps(out.get("blocked"))[:240])
    run.step("pickup failure rule: a unit steered ten minutes ago is given the grace period, and a unit that opened a pull request is never blocked",
             status_of("fresh-steer") == "running" and status_of(pr_unit) == "running" and [b["unit"] for b in out.get("blocked", [])] == [stuck_unit], json.dumps(out.get("blocked")))
    again = json_of(project("loop", "reconcile"))
    run.step("pickup failure rule: the next pass blocks nothing again, and the blocked card is not a candidate and a launch of it is refused, so it never gets a second session",
             again.get("blocked") == [] and stuck not in listed()
             and project("launch", "--brief-file", str(run.brief(f"{stuck_unit}.md", "/faker-mode\nretry\n")))[2].count("is blocked, not ready") == 1
             and len(board.state()["runs"]) == len({r["id"] for r in board.state()["runs"]}) and status_of(stuck_unit) == "blocked", json.dumps(again.get("blocked")))

    check = project("loop", "check")
    found = json.loads(check[1])["findings"] if check[1].strip() else []
    flagged = {f["card"]: f for f in found if f["class"] == "needs_brief"}
    wanted = {excluded["card with only a title"], excluded["card with no owner decisions"]}
    run.step("pickup loop check: a ready unit card that is only a title, or has no decisions, is listed with the "
             "fix ask the chief for a brief or owner decisions, and does not need action; part cards, chief cards, workable cards and other projects' cards produce no finding",
             set(flagged) == wanted and all(f["fix"] == "ask the chief for a brief or owner decisions" and f["needs_action"] is False for f in flagged.values())
             and not ({part_record, chief_old, chief_new, excluded["part card of the project"], excluded["card of another project"], old, mid, new} & set(flagged)),
             json.dumps(sorted(flagged)))
    chief_check = chief("loop", "check")
    run.step(
             "pickup loop check: the chief sees no needs_brief finding for the project's cards",
             all(f["class"] != "needs_brief" for f in (json.loads(chief_check[1])["findings"] if chief_check[1].strip() else [])), chief_check[1].strip()[:120])
    run.step("pickup never touches a chief card: no claim, block, edit or archive ever named a chief-assigned card",
             all(t["status"] == "ready" and t["body"] == body for t, body in (
                 (next(x for x in board.state()["tasks"] if x["id"] == i), next(x for x in naive if x["id"] == i)["body"]) for i in chief_ids)),
             ", ".join(sorted(chief_ids)))

    for unit in ("w-old", "w-mid"):
        board.edit_card(key(unit), status="done")

    def ci_never_blocks(number: int, kind: str) -> None:
        slug = kind.replace("_", "-")
        stuck_unit, free_unit, waiting_unit = f"ci-{slug}", f"free-{slug}", f"after-{slug}"
        head = ready_head(number)
        runs, notes, pushed = ci_case(run, check_run, kind, number)

        def seed(state: dict) -> None:
            state["pulls"][0]["body"] = f"Unit: {stuck_unit}\n\nthe change"
            state["check_runs"][head] = runs
            state["annotations"].update(notes)
            if pushed:
                state.setdefault("commit_dates", {})[head] = pushed

        shop_and_crm(run, [(number, f"Change for {kind}", f"dispatch/{stuck_unit}", "ready")])
        run.update_gh(seed)
        bound = project("loop", "unit", stuck_unit, "--title", "Visitors see the fixture change", "--pr", str(number))
        free = add(free_unit, card_body(free_unit, goal, decisions, 40.0))
        waiting = add(waiting_unit, card_body(waiting_unit, goal, decisions, 41.0))
        board.set(links=[*board.state()["links"], [board.by_key()[key(stuck_unit)]["id"], waiting]])
        line = next((row for row in project("status")[1].splitlines() if row.startswith(f"#{number} ")), "")
        run.step(f"ci never blocks work, {kind}: the open pull request's head reads as that CI state in status, and its unit card is bound to it",
                 bound[0] == 0 and CI_TEXT[kind] in line, line or bound[2])
        offered = listed()
        run.step(f"ci never blocks work, {kind}: pickup status lists the independent ready unit card and not the one that waits on the blocked unit's card",
                 offered == [free], json.dumps(offered))
        started = project("launch", "--brief-file", str(run.brief(f"{free_unit}.md", "/faker-mode\nbuild the independent change\n")))
        run.step(f"ci never blocks work, {kind}: launch of the independent unit's brief starts a session and claims its card",
                 started[0] == 0 and json_of(started).get("card", {}).get("claim") == "claimed" and status_of(free_unit) == "running" and len(live_runs(free_unit)) == 1,
                 started[2].strip() or started[1][:160])
        held = project("launch", "--brief-file", str(run.brief(f"{waiting_unit}.md", "/faker-mode\nbuild the dependent change\n")))
        run.step(f"ci never blocks work, {kind}: a unit whose card has the blocked unit's card as a prerequisite still waits, because that is a dependency and not CI",
                 held[0] != 0 and "todo, not ready" in held[2] and live_runs(waiting_unit) == [] and CI_TEXT[kind] not in held[2], held[2].strip())
        refused = project("merge", "--pr", str(number))
        approved = project("merge", "--pr", str(number), "--owner-approved")
        merged_now = [m["pr"] for m in run.merged()]
        run.step(f"ci never blocks work, {kind}: merge without owner approval still refuses with the CI class, and --owner-approved still merges and prints it",
                 refused[0] == 1 and CI_TEXT[kind] in refused[2] and approved[0] == 0 and merged_now == [number] and CI_BYPASSED[kind] in approved[1], refused[2].strip() + approved[1].strip())
        for unit in (free_unit, waiting_unit, stuck_unit):
            board.edit_card(key(unit), status="done")
    for number, kind in enumerate(CI_CASES, 51):
        ci_never_blocks(number, kind)
