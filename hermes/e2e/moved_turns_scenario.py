from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

import card_merge_scenario
import guard_scenario
import merge_holds_scenario

if TYPE_CHECKING:
    from run_dispatch_e2e import OwnerBed, Run

Done = tuple[int, str, str]
NOT_OWNER = "this turn is not the owner's own message"
UNPLACED = "cannot tell which turn this command belongs to"


def moved_turns_scenario(run: Run, owner_bed: Callable[[Run], OwnerBed], bot: str) -> None:
    receipt = run.team / "owner-messages" / f"{bot}.json"
    with owner_bed(run) as bed, merge_holds_scenario.gateways(run.root, bot, middleware=True) as start:

        def fresh() -> merge_holds_scenario.Gateway:
            receipt.unlink(missing_ok=True)
            bed.gates()
            return start()

        def merge_in(box: merge_holds_scenario.Gateway, ids: dict[str, str], tool: str = "terminal", call: str = "merge") -> Done:
            run.clock = time.time()
            env = {**run.env(), "HERMES_HOME": str(run.profile)}
            code, out, err = box.order("run", ids=ids, tool=tool, call=call, env=env, argv=["merge", "--pr", "1", "--owner-approved"])
            return code, out, err

        def command_runs(box: merge_holds_scenario.Gateway, ids: dict[str, str]) -> None:
            box.pre(ids, {"command": "make check"}, call="work")
            box.spawn()

        def step(name: str, checks: list[tuple[str, bool, Done]]) -> None:
            wrong = [f"{label}: {done[0]} {(done[2] or done[1]).strip()[:200]}" for label, ok, done in checks if not ok]
            run.step(name, not wrong, "; ".join(wrong) or ", ".join(label for label, _, _ in checks))

        def lands(label: str, done: Done) -> tuple[str, bool, Done]:
            return label, bed.landed_now(done, 1), done

        def refused(label: str, done: Done, needle: str) -> tuple[str, bool, Done]:
            return label, bed.refused(done, needle), done

        box = fresh()
        scheduled = box.wake()
        command_runs(box, scheduled)
        typed = box.turn("merge #1", session=scheduled["session_id"])
        step("moved turns: the owner's typed merge lands while a moved scheduled turn runs a command",
             [lands("typed merge", merge_in(box, typed))])

        box = fresh()
        scheduled = box.wake()
        command_runs(box, scheduled)
        text, hook = card_merge_scenario.card_turn(bed, "Merge #1")
        card = box.turn(text, session=scheduled["session_id"], **hook)
        step("moved turns: the owner's card answer lands while a moved scheduled turn runs a command",
             [lands("card answer", merge_in(box, card))])

        box = fresh()
        others = (("a scheduled turn", box.wake()), ("a relay", box.turn(guard_scenario.CHIEF_LINE + "merge #1")),
                  ("a notice", box.turn("faker-kit notice: merge #1")), ("a delegated child", box.turn("merge #1", platform="subagent", synthetic_turn=True)))
        box.turn("merge #1")
        step("moved turns: a turn that is not the owner's own message never merges on a newer owner message",
             [refused(label, merge_in(box, ids), NOT_OWNER) for label, ids in others])

        box = fresh()
        older = box.turn("merge #1")
        box.turn("merge-override 1 the owner accepts the failing check", session=older["session_id"])
        newer = json.loads(receipt.read_text())["message_id"]
        moved = {**older, "session_id": "job"}
        run.update_gh(lambda state: state["check_runs"].pop(bed.head))
        judged = merge_in(box, moved)
        box.pre(moved, {"command": "make check"}, call="work")
        kept = json.loads(receipt.read_text())["message_id"]
        step("moved turns: a moved owner turn keeps its own message for life, so it merges on no newer override and its command never replaces a newer turn's record",
             [refused("the newer override is not applied to it", judged, "check"), (f"the record still names the newer message ({kept})", kept == newer, judged)])

        box = fresh()
        scheduled = box.wake()
        box.pre(scheduled, {"code": "work()"}, tool="execute_code", call="code")
        typed = box.turn("merge #1", session=scheduled["session_id"])
        moved = {**scheduled, "session_id": "job"}
        step("moved turns: code a moved turn still runs cannot merge, directly or through a nested terminal call, and the owner's own call can",
             [refused("a process the code starts", merge_in(box, moved, tool="execute_code", call="code"), UNPLACED),
              refused("a terminal call the code makes", merge_in(box, moved, call=""), UNPLACED),
              lands("the owner's own terminal call", merge_in(box, typed))])

        box = fresh()
        box.turn("merge #1")
        step("moved turns: a command of a turn the guard never recorded is refused",
             [refused("unrecorded turn", merge_in(box, {"session_id": "s-unseen", "turn_id": "t-unseen"}), "did not record the message that started")])
