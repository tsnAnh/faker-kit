from __future__ import annotations

import contextlib
import json
import time
from collections import Counter
from typing import TYPE_CHECKING

from faker_kit_gh import run_gh
from faker_kit_kanban import KanbanRunner, hermes_runner
from faker_kit_passes import MIN_CARDS
from kanban_scenario import BOT, CHIEF, PROJECT, Board, commit_of, head_of, ledger
from kanban_visibility_scenario import part_body, unit_body

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

CALL_SECONDS = 0.15
CLOSED_UNITS = 100
PLAIN_UNITS = 150
MERGED_UNITS = 20
OPEN_PR_UNITS = 10
OPEN_PARTS = 30
MERGED_PARTS = 10


class Meter:
    def __init__(self) -> None:
        self.seconds = 0.0
        self.kanban: Counter[str] = Counter()
        self.github = 0

    def now(self) -> float:
        return self.seconds

    def reset(self) -> None:
        self.seconds, self.kanban, self.github = 0.0, Counter(), 0

    @property
    def calls(self) -> int:
        return sum(self.kanban.values())

    def kanban_runner(self, bot: str) -> KanbanRunner:
        inner = hermes_runner(bot)

        def run(args: list[str], stdin: str | None) -> str:
            self.seconds += CALL_SECONDS
            self.kanban[" ".join(args[:2]) if args[:1] == ["evidence"] else args[0]] += 1
            return inner(args, stdin)
        return run

    def gh(self, args: list[str], input: str | None = None) -> str:
        self.seconds += CALL_SECONDS
        self.github += 1
        return run_gh(args, input)

    def wiring(self) -> dict:
        return {"kanban_runner": self.kanban_runner, "run": self.gh, "monotonic": self.now}

    def line(self) -> str:
        return f"{self.calls} Kanban calls {dict(sorted(self.kanban.items()))}, {self.github} GitHub calls, {self.seconds:.2f}s modelled"


def build_board(run: Run) -> Board:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    board = Board(run)
    ledger(run)
    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert run.kit("loop", "migrate", "--apply", bot=BOT)[0] == 0
    pulls: list[dict] = []
    merged = {"state": "closed", "merged_at": "2026-10-10T00:00:00Z"}
    numbers = iter(range(1001, 2000))

    def pull(n: int, unit: str | None, settled: bool) -> None:
        body = f"Unit: {unit}\n\nChange for {unit}" if unit else "A change with no unit line"
        pulls.append({**run.pull(n, head_of(n)), "body": body, **({**merged, "merge_commit_sha": commit_of(n)} if settled else {})})

    def unit(name: str, number: int | None = None, settled: bool = False, status: str = "ready", state: str = "in-progress") -> None:
        body = unit_body(name).replace("State: in-progress", f"State: {state}") + (f"\nPRs: {number}" if number else "")
        if number and state == "in-progress":
            pull(number, name, settled)
        board.add_card(f"faker-kit:{PROJECT}:{name}", name, body, status=status)

    for i in range(CLOSED_UNITS):
        unit(f"old-{i}", next(numbers), status="done", state="merged")
    for i in range(MERGED_UNITS // 2):
        unit(f"landed-{i}", next(numbers), True)
    for i in range(PLAIN_UNITS):
        unit(f"plain-{i}")
    for i in range(MERGED_UNITS // 2, MERGED_UNITS):
        unit(f"landed-{i}", next(numbers), True)
    for i in range(OPEN_PR_UNITS):
        unit(f"live-{i}", next(numbers))
    for i in range(OPEN_PARTS):
        ident, landed = 100 + i, i < MERGED_PARTS
        number = next(numbers)
        if landed:
            pull(number, None, True)
        board.add_card(f"faker-kit:chief:{ident}", f"part-{ident}", part_body(ident, "in-progress", prs=str(number) if landed else ""))
    run.update_gh(lambda state: (state["pulls"].extend(pulls), state.setdefault("commit_dates", {}).update({p["head"]: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock)) for p in pulls})))
    return board


def loop_budget_scenario(run: Run) -> None:
    board = build_board(run)
    meter = Meter()
    cards = len(board.state()["tasks"])
    ids = {key.rsplit(":", 1)[-1]: task["id"] for key, task in board.by_key().items()}

    def one_pass(bot: str, *argv: str, env: dict[str, str] | None = None) -> dict:
        meter.reset()
        mark = len(board.calls())
        code, out, err = run.kit("loop", *argv, bot=bot, wiring=meter.wiring(), env=env)
        return {"code": code, "out": json.loads(out) if out.strip() else {}, "err": err, "seconds": meter.seconds, "calls": meter.calls, "line": meter.line(),
                "made": [(verb, call) for verb, call in ((call[2:][0] if call[:1] == ["--board"] else call[0], call) for _, call in board.calls()[mark:])]}

    def drain(bot: str, *argv: str, limit: int = 6) -> list[dict]:
        passes: list[dict] = []
        while len(passes) < limit:
            passes.append(one_pass(bot, *argv))
            if not passes[-1]["out"].get("partial"):
                break
        return passes

    def evidence_of(done: dict) -> list[str]:
        return [call[call.index("list") + 1] for verb, call in done["made"] if verb == "evidence" and "list" in call]

    landed = {ids[f"landed-{i}"] for i in range(MERGED_UNITS)}
    first_wave = {ids[f"landed-{i}"] for i in range(MERGED_UNITS // 2)}

    def settled() -> set[str]:
        return {t["id"] for t in board.state()["tasks"] if t["id"] in landed and t["status"] == "done"}

    one = one_pass(BOT, "reconcile")
    first = one["out"]
    run.step(f"reconcile on {cards} cards at {CALL_SECONDS}s a call: the first pass settles every unit whose pull request merged even past its wall budget, then stops at the budget with exit 0, "
             f"says partial and lists the cards it did not reach ({one['line']})",
             one["code"] == 0 and first["partial"] is True and 0 < first["reached"] < first["candidates"] and first["unreached"] and one["seconds"] <= 35
             and first["set_merged"] == len(settled()) == MERGED_UNITS and settled() == landed, one["line"])
    first_wave = settled()
    checkpoint = run.team / "passes" / BOT / "reconcile.json"
    marks = json.loads(checkpoint.read_text())
    run.step("the resume marker is a small private file in the kit's own store holding only card ids and the pass that last reached them, and every card the pass reached is in it",
             (checkpoint.stat().st_mode & 0o777) == 0o600 and len(marks) == first["reached"] and not set(marks) & set(first["unreached"])
             and not any(".tmp" in p.name for p in checkpoint.parent.iterdir()),
             json.dumps(first["unreached"][:3]))
    second = one_pass(BOT, "reconcile")
    reached_first = set(marks)
    listed = list(dict.fromkeys(evidence_of(second)))
    head = listed[: len(first["unreached"])]
    touched = [verb for verb, call in second["made"] if first_wave & set(call)]
    run.step("the next pass resumes from the resume marker: the cards the first pass did not reach are read first, in order, before any card it already reached",
             second["code"] == 0 and head == [i for i in first["unreached"] if i in listed][: len(head)] and not reached_first & set(head),
             f"{len(head)} cards read first, {len(reached_first & set(head))} of them reached by the first pass")
    run.step("the next pass never touches a card the first pass merged, and reads more of the board inside its own budget",
             not touched and second["out"]["set_merged"] == 0 and second["out"]["reached"] > 0 and second["seconds"] <= 30, f"{touched} {second['line']}")
    rest: list[dict] = []
    while len(rest) < 4:
        rest.append(one_pass(BOT, "reconcile"))
        if len(json.loads(checkpoint.read_text())) >= rest[-1]["out"]["candidates"]:
            break
    done_runs = [c["task"] for c in board.state()["completions"]]
    run.step("the remaining passes reach every card: each pass stays under 30 s, no card is completed twice, every merged pull request's card is done, and the resume marker holds every open card",
             all(p["code"] == 0 and p["seconds"] <= 30 for p in rest) and sorted(done_runs) == sorted(landed) and settled() == landed
             and len(json.loads(checkpoint.read_text())) >= rest[-1]["out"]["candidates"] and len(rest) <= 3,
             f"{len(rest)} passes, {len(done_runs)}/{len(landed)} done " + " | ".join(f"r{p['out']['reached']}/c{p['out']['candidates']} {p['seconds']:.1f}s" for p in rest))

    def cover(bot: str, kind: str, *argv: str, limit: int = 4, env: dict[str, str] | None = None) -> list[dict]:
        found: list[dict] = []
        path = run.team / "passes" / bot / f"{kind}.json"
        while len(found) < limit:
            found.append(one_pass(bot, *argv, env=env))
            if len(json.loads(path.read_text())) >= found[-1]["out"]["candidates"]:
                break
        return found

    for who, bot, seconds in (("project", BOT, "1"), ("chief", CHIEF, "4")):
        passes = cover(bot, "check", "check", env={"FAKER_KIT_PASS_BUDGET_SECONDS": seconds})
        shows = sum(p["calls"] for p in passes)
        run.step(f"{who} check on {cards} cards with a {seconds} s budget: the first pass stops at it and says partial, every pass stays under 30 s, and the passes together reach every card",
                 passes[0]["out"]["partial"] is True and passes[0]["out"]["ok"] is False and passes[0]["out"]["unreached"] and all(p["code"] in (0, 4) and p["seconds"] <= 30 for p in passes)
                 and len(passes) <= 3, f"{len(passes)} passes, {shows} Kanban calls " + " | ".join(f"r{p['out']['reached']}/c{p['out']['candidates']} {p['seconds']:.1f}s" for p in passes))

    tiny = {"FAKER_KIT_PASS_BUDGET_SECONDS": "0.1"}
    nothing = one_pass(BOT, "check", env=tiny)
    run.step("loop check with a budget spent before the first card still reads the minimum number of cards, then says partial, not ok, and lists every card it did not reach",
             nothing["code"] in (0, 4) and nothing["out"]["partial"] is True and nothing["out"]["ok"] is False and nothing["out"]["reached"] == MIN_CARDS
             and len(nothing["out"]["unreached"]) == nothing["out"]["candidates"] - MIN_CARDS, nothing["line"])
    starved = one_pass(BOT, "reconcile", env=tiny)
    run.step("loop reconcile with a budget spent before the first card still reads the minimum number of cards and records them in the resume marker",
             starved["code"] == 0 and starved["out"]["reached"] == MIN_CARDS and starved["out"]["partial"] is True
             and len(json.loads(checkpoint.read_text())) >= MIN_CARDS, starved["line"])

    cut = one_pass(CHIEF, "digest", env=tiny)
    full = one_pass(CHIEF, "digest", env={"FAKER_KIT_PASS_BUDGET_SECONDS": "1000"})
    run.step("loop digest labels itself partial when its reconcile or its check ran out of budget, and not partial when both finished",
             cut["code"] == 0 and cut["out"]["partial"] is True and cut["out"]["reconcile"]["partial"] is True and cut["out"]["check_unreached"] and "closed" in cut["out"]
             and full["code"] == 0 and full["out"]["partial"] is False and full["out"]["check_unreached"] == [], f"cut: {cut['line']}; full: {full['line']}")

    chief = cover(CHIEF, "reconcile", "reconcile")
    digest = one_pass(CHIEF, "digest")
    run.step(f"chief reconcile and digest on {cards} cards stay under 30 s and the digest says whether it is partial",
             all(p["code"] == 0 and p["seconds"] <= 30 for p in chief) and digest["code"] == 0 and digest["seconds"] <= 30 and isinstance(digest["out"]["partial"], bool), digest["line"])


    rest_of_board = 450 - len(board.state()["tasks"])
    reach = [f"reach-{i}" for i in range(rest_of_board)]
    opened = [{**run.pull(n, head_of(n)), "body": f"Unit: {name}\n\nChange for {name}"} for name, n in zip(reach, range(3001, 4000), strict=False)]
    for name, pull in zip(reach, opened, strict=True):
        board.add_card(f"faker-kit:{PROJECT}:{name}", name, unit_body(name) + f"\nPRs: {pull['number']}", status="running")
    run.update_gh(lambda state: state["pulls"].extend(opened))
    everything = len(board.state()["tasks"])
    window = {"FAKER_KIT_PASS_BUDGET_SECONDS": "5"}
    marks = run.team / "passes" / BOT / "check.json"
    marks.unlink(missing_ok=True)
    sweeps = [one_pass(BOT, "check", env=window)]
    first_view = sweeps[0]["out"]
    while len(sweeps) < 14 and len(json.loads(marks.read_text())) < first_view["candidates"]:
        sweeps.append(one_pass(BOT, "check", env=window))
    slowest = min(p["out"]["reached"] for p in sweeps)
    run.step(f"check reach on {everything} cards at {CALL_SECONDS}s a call with a 5 s budget: the first pass stops at the budget and says so (partial, not ok, the unreached cards, "
             "the reason, and how many passes cover the board at its pace), and no pass says ok while a card is unreached",
             first_view["partial"] is True and first_view["ok"] is False and first_view["unreached"] and "budget ran out" in first_view["unreached_reason"]
             and isinstance(first_view["passes_to_cover"], int)
             and all(not (p["out"]["ok"] and p["out"]["unreached"]) and p["out"]["ok"] is False for p in sweeps if p["out"]["partial"]),
             f"{first_view['reached']}/{first_view['candidates']} reached, {first_view['passes_to_cover']} passes at that pace: {first_view['unreached_reason']}")
    run.step("check reach: successive passes resume with the oldest-unseen card first, so the resume marker holds every card within "
             "ceil(cards / the fewest cards any pass read) passes, and every pass exits 0",
             len(json.loads(marks.read_text())) >= first_view["candidates"] and len(sweeps) <= -(-first_view["candidates"] // slowest) and all(p["code"] == 0 for p in sweeps)
             and len(sweeps) >= first_view["passes_to_cover"],
             f"{len(sweeps)} passes, fewest read {slowest}: " + " | ".join(f"r{p['out']['reached']}/c{p['out']['candidates']} {p['seconds']:.1f}s" for p in sweeps))
    stuck = board.by_key()[f"faker-kit:{PROJECT}:{reach[0]}"]["id"]
    board.set(show_fail=[stuck])
    marks.unlink(missing_ok=True)
    skipped = [one_pass(BOT, "check", env={"FAKER_KIT_PASS_BUDGET_SECONDS": "1000"})]
    seen = skipped[0]["out"]
    run.step("check reach: a card Kanban cannot show is listed as unread with the reason, the rest of the board is still read in the same pass, and the pass is never ok",
             skipped[0]["code"] == 0 and seen["unread"] == [{"id": stuck, "reason": "could not read Kanban (database is locked); nothing was changed"}] and seen["ok"] is False
             and seen["partial"] is False and seen["reached"] == seen["candidates"] - 1 and any(f["class"] == "unread" and f["card"] == stuck for f in seen["findings"]),
             json.dumps(seen["unread"]))
    board.set(show_fail=[])
    healed = one_pass(BOT, "check", env={"FAKER_KIT_PASS_BUDGET_SECONDS": "1000"})
    run.step("check reach: once the card can be shown again the next pass reads it and says ok", healed["out"]["ok"] is True and healed["out"]["unread"] == []
             and healed["out"]["reached"] > 0, healed["line"])

    shipped = ("webhook-reaches-bot", "session-liveness", "chief-news-events", "no-needless-stops-a", "no-needless-stops-b", "launch-claims-first")
    made = []
    for index, name in enumerate(shipped):
        number = 8000 + index
        made.append({**run.pull(number, head_of(number)), "body": f"Unit: {name}\n\nChange for {name}", "state": "closed", "merged_at": "2026-10-10T00:00:00Z", "merge_commit_sha": commit_of(number)})
        board.add_card(f"faker-kit:{PROJECT}:{name}", name, unit_body(name), status="running")
    run.update_gh(lambda state: (state["pulls"].extend(made), state.setdefault("commit_dates", {}).update({p["head"]: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock)) for p in made})))
    ids = {key.rsplit(":", 1)[-1]: task["id"] for key, task in board.by_key().items()}
    sweeps: list[dict] = []
    while len(sweeps) < 4:
        sweeps.append(one_pass(BOT, "reconcile"))
        tasks = {t["id"]: t for t in board.state()["tasks"]}
        if all("State: merged" in str(tasks[ids[name]].get("body") or "") for name in shipped):
            break
    left = [name for name in shipped if "State: merged" not in str(tasks[ids[name]].get("body") or "")]
    run.step("a running unit card whose Unit-line pull request merged and carries no recorded PRs leaves in-progress within three bounded reconcile passes: six shipped units, none left in progress",
             all(p["code"] == 0 and p["seconds"] <= 30 for p in sweeps) and not left and len(sweeps) <= 3, f"left in progress: {left}; {len(sweeps)} passes; {sweeps[-1]['line']}")

    watchers = [f"watch-{i}" for i in range(13)]
    late = [f"late-{i}" for i in range(5)]
    landing = []
    for name in watchers:
        board.add_card(f"faker-kit:{PROJECT}:{name}", name, unit_body(name) + "\nRun: 90 session session_01E2Ewatch", status="running")
    for index, name in enumerate(late):
        number = 9000 + index
        landing.append({**run.pull(number, head_of(number)), "body": f"Unit: {name}\n\nChange for {name}", "state": "closed", "merged_at": "2026-10-10T00:00:00Z",
                        "merge_commit_sha": commit_of(number)})
        board.add_card(f"faker-kit:{PROJECT}:{name}", name, unit_body(name) + "\nRun: 90 session session_01E2Ewatch", status="running")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock))
    run.update_gh(lambda state: (state["pulls"].extend(landing), state.setdefault("commit_dates", {}).update({p["head"]: stamp for p in landing})))

    def gate_kill(args: list[str], input: str | None = None) -> str:
        if any("matching-refs" in a for a in args):
            raise TimeoutError("the gate's timeout killed the pass while it watched sessions")
        return meter.gh(args, input)

    meter.reset()
    result: tuple[int, str, str] = (0, "", "")
    with contextlib.suppress(TimeoutError):
        result = run.kit("loop", "reconcile", bot=BOT, wiring={**meter.wiring(), "run": gate_kill}, env=tiny)
    done_late = {name for name in late if "State: merged" in str(board.by_key()[f"faker-kit:{PROJECT}:{name}"]["body"])}
    run.step(f"reconcile on {len(board.state()['tasks'])} cards with {len(watchers)} watched sessions, a session watch that never returns and a spent budget still settles "
             f"all {len(late)} units whose pull request merged (more than the {MIN_CARDS} cards a spent budget reads), because the merged ones settle before the watch starts",
             done_late == set(late) and len(late) > MIN_CARDS, f"{sorted(done_late)} {result[0]} {result[1][:200]} {result[2][:300]}")
