from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, PROJECT, Board, ledger
from pickup_scenario import card_body

if TYPE_CHECKING:
    from run_dispatch_e2e import Run


def quiet_work_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    hours = 3600.0
    folder = run.team / "reports" / BOT
    folder.mkdir(parents=True, exist_ok=True)
    head = "a" * 40

    def unit(name: str, ago: float = 5, **fields: str) -> None:
        nonce = (name.encode().hex() + "0123456789abcdef")[:16]
        extra = {"Run": f"9 session session_{name}", "Launch-at": str(run.clock - ago * hours), "Launch-nonce": nonce, **fields}
        board.add_card(f"faker-kit:{PROJECT}:{name}", f"FK-9 {name}", card_body(name, "Search", "none", run.clock - ago * hours, fields=extra), BOT, "running")
        said = run.clock - ago * hours
        (folder / f"{name}.json").write_text(json.dumps({"version": 1, "unit": name, "nonce": nonce, "launched": said, "session": None, "state": "working", "note": "", "at": said,
                                                         "alive": said, "beats": True}))

    def heard(name: str, **changes: object) -> None:
        path = folder / f"{name}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def story(told: list[str]) -> dict:
        done = run.kit("loop", "story", "--told-stdin", bot=CHIEF, stdin=json.dumps({"told": told}).encode())
        return json.loads(done[1]) if done[0] == 0 else {"story": [], "error": done[2]}

    def silent(told: list[str] | None = None) -> dict[str, dict]:
        return {row["unit"]: row for row in story(told or [])["story"] if "silent" in row["events"]}

    unit("gone", PRs="71", Pushed=str(run.clock - 2.5 * hours), Checks="settled")
    unit("beating")
    unit("pushed", PRs="72", Pushed=str(run.clock - 1 * hours), Checks="settled")
    unit("in-ci", PRs="73", Pushed=str(run.clock - 3 * hours), Checks="pending")
    unit("finished", PRs="74", Finished="2026-12-03T00:00:00Z closing summary")
    unit("needs-owner", PRs="75", Head=head, **{"Owner-hold": f"{head} it is over 1500 lines"})
    unit("fix-pr-9-abc")
    unit("asks")
    heard("asks", state="blocked", explicit_state="blocked", explicit_note="needs a credential", explicit_at=run.clock - 5 * hours)
    run.clock += 2 * hours + 60
    heard("beating", alive=run.clock)
    pushed = board.by_key()[f"faker-kit:{PROJECT}:pushed"]["body"]
    board.edit_card(f"faker-kit:{PROJECT}:pushed", body=re.sub(r"(?m)^Pushed: .*$", f"Pushed: {run.clock - 60}", pushed))
    heard("gone", at=run.clock)
    rows = silent()
    row = rows.get("gone", {})
    run.step("quiet work: an open unit with no report, sign of life or push for two hours is one row with its project, link, how long and what its bot did; a session that still beats, a fresh push, "
             "running CI, a finished unit, the kit's own fix unit and a unit that waits on the owner give none",
             sorted(rows) == ["gone"] and row["project"] == PROJECT and row["url"].endswith("/pull/71") and row["silent_for"] == "4.5 h"
             and row["bot_did"].startswith("sent the session a message it has not answered at "), json.dumps(rows)[:600])
    once = silent(row.get("keys", []))
    heard("gone", alive=run.clock)
    back = story(row.get("keys", []))
    run.clock += 2 * hours + 60
    later = silent(row.get("keys", []))
    run.step("quiet work: a told silence is told once; a session that comes back forgets it, and its next two silent hours are a new row",
             once == {} and back.get("forget") == row.get("keys") and "gone" in later and later["gone"]["keys"] != row.get("keys"), json.dumps([back.get("forget"), sorted(later)]))

    def parked(told: list[str] | None = None) -> dict[str, dict]:
        return {row["unit"]: row for row in story(told or [])["story"] if "parked" in row["events"]}

    over = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock))
    unit("over", 1, PRs="81", Head=head, Checks="settled", Finished=f"{over} closing summary")
    unit("over-in-ci", 1, PRs="82", Head=head, Checks="pending", Finished=f"{over} closing summary")
    unit("over-owner", 1, PRs="83", Head=head, Checks="settled", Finished=f"{over} closing summary", **{"Owner-hold": f"{head} it changes a price"})
    unit("over-asked", 1, PRs="84", Head=head, Checks="settled", Finished=f"{over} closing summary")
    unit("over-again", 1, PRs="85", Head=head, Checks="settled", Finished=f"{over} closing summary")
    unit("over-empty", 1, Finished=f"{over} nothing", Output="GitHub facts: no output (no push)")
    run.clock += 110 * 60
    before = set(parked()) & {"over", "over-in-ci", "over-owner", "over-asked", "over-again", "over-empty"}
    heard("over-again", alive=run.clock)
    run.clock += 11 * 60
    asked_owner = [f"{PROJECT}#84|owner-decides|0123456789ab"]
    held_up = {name: found for name, found in parked(asked_owner).items() if name.startswith("over")}
    told_once = parked([*asked_owner, *held_up.get("over", {}).get("keys", [])])
    board.edit_card(f"faker-kit:{PROJECT}:over", body=re.sub(r"(?m)^Checks: .*$", f"Checks: settled\nPushed: {run.clock - 60}", board.by_key()[f"faker-kit:{PROJECT}:over"]["body"]))
    after_push = story([*asked_owner, *held_up.get("over", {}).get("keys", [])])
    run.step("quiet work: a pull request nothing has moved for two hours after its session finished is told once with its link, not while its checks run, it waits on the owner, the owner was already "
             "asked about it or its session is heard from again, and a new push forgets it",
             before == set() and sorted(held_up) == ["over"] and held_up["over"]["url"].endswith("/pull/81") and "over" not in told_once
             and held_up["over"]["keys"][0] in after_push["forget"], json.dumps([sorted(before), held_up, after_push.get("forget")])[:600])

    def part(ident: int, **fields: str) -> None:
        body = card_body(str(ident), "Let visitors sort", "none", run.clock, kind="part", fields={"Key": f"faker-kit:chief:{ident}", **fields})
        board.add_card(f"faker-kit:chief:{ident}", f"part {ident}", body, CHIEF)

    part(41)
    part(42, PRs="80")
    part(43)
    part(44, State="in-progress")
    board.add_card(f"faker-kit:{PROJECT}:taken", "FK-9 taken", card_body("taken", "Sort", "none", run.clock, fields={"Part": "43"}), BOT)

    def parts(told: list[str]) -> dict[int, dict]:
        return {found["part"]: found for found in story(told)["story"] if found.get("part") in (41, 42, 43, 44)}

    early = parts([])
    run.clock += 31 * 60
    first = parts([])
    run.clock += 90 * 60
    second = parts(first.get(41, {}).get("keys", []))
    both = [*first.get(41, {}).get("keys", []), *second.get(41, {}).get("keys", [])]
    run.step("quiet work: a part still handed out after 30 minutes with no unit and no pull request is listed once for its bot, then once for the owner after two hours, and nothing more; "
             "a part with a unit, a pull request or another state is not",
             early == {} and {n: r["events"] for n, r in first.items()} == {41: ["not-picked-up"]} and {n: r["events"] for n, r in second.items()} == {41: ["not-picked-up-2h"]}
             and parts(both) == {} and BOT in first[41]["line"], json.dumps([first, second])[:500])
    shown = bool(silent()) and bool(parts([]))
    canary = run.team / "machine.yaml"
    canary.write_text(f"version: 1\nbootstrap_bot: ong-xay\nchief:\n  bot: {CHIEF}\nguard:\n  trusted_authors:\n    - octo\nprojects:\n  - bot: {BOT}\n    project: {PROJECT}\n    repo: acme/shop\n"
                      f"canary:\n  bot: {BOT}\n  at: \"09:00\"\n")
    run.step("quiet work: the daily test's project never reaches the chief, neither its silent sessions nor its parts", shown and silent() == {} and parts([]) == {}, json.dumps(story([]))[:300])
