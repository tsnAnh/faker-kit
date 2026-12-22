from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of, ledger
from owner_story_scenario import sha

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

SLACK = "slack:C0CN11X9UBT:1733830000.000100"


def origin_thread_scenario(run: Run, check_run: Callable[..., dict]) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    news_file = run.team / "chief-news" / f"{BOT}.json"

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def ago(minutes: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock - minutes * 60))

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    malformed = ("slack:C0CN11X9UBT", "slack:C0 1:T1", "desktop:C1:T1", "#p-mai-tai", "", "telegram:C0CN11X9UBT:1733830000.000100",
                 "slack:#p-mai-tai:1733830000.000100", "slack:C0CN11X9UBT:thread")
    refused = {origin: project("loop", "unit", "bad-origin", "--title", "Visitors see change", "--origin", origin) for origin in malformed}
    stray = project("loop", "show", "--origin", SLACK)
    run.step("loop unit --origin: a malformed origin (no thread, a space, a desktop thread, a channel name, another surface, a bad id) is refused with one plain sentence, creates no card "
             "and a stray --origin on another loop action is refused",
             all(code == 1 and err.count("\n") <= 1 and "--origin takes <surface>:<channel>:<thread>" in err and "slack:C0123456789:1733830000.000100" in err for code, _, err in refused.values())
             and key("bad-origin") not in board.by_key() and stray[0] == 1 and "--origin belongs to loop unit" in stray[2],
             json.dumps([refused[origin][2] for origin in refused])[:400] + stray[2])

    cases = [(101, "slack-ready", SLACK, {}), (102, "slack-red", SLACK, {}), (103, "slack-merged", SLACK, {"state": "closed", "merged_at": ago(10)}),
             (104, "desk-ready", "desktop", {}), (105, "plain-ready", None, {})]
    run.update_gh(lambda state: state["pulls"].extend({**run.pull(n, sha(n)), "body": f"Unit: {unit}\n\nChange for {unit}", "branch": f"claude/{unit}", **extra} for n, unit, _, extra in cases))

    def seed(state: dict) -> None:
        dates = state.setdefault("commit_dates", {})
        for number in (101, 102, 104, 105):
            dates[sha(number)] = ago(10)
            state["check_runs"][sha(number)] = [check_run("build", 9000 + number)]
        state["check_runs"][sha(102)] = [{**check_run("build", 9102, "failure"), "id": 9102, "details_url": "https://github.com/acme/shop/actions/runs/102/job/9102"}]
    run.update_gh(seed)
    made = {}
    for number, unit, origin, _ in cases:
        made[unit] = json_of(project("loop", "unit", unit, "--title", f"Visitors see change {number}", "--pr", str(number), *(["--origin", origin] if origin else [])))
    body = re.sub(r"(?m)^State: .*$", "State: merged", board.body(key("slack-merged")))
    board.edit_card(key("slack-merged"), body=body, status="done")
    again = json_of(project("loop", "unit", "slack-ready", "--title", "Visitors see change 101", "--origin", SLACK))
    clash = project("loop", "unit", "slack-ready", "--title", "Visitors see change 101", "--origin", "slack:C0CN11X9UBT:1733839999.000200")
    run.step("loop unit --origin: the unit card records the origin it was made with, asking again with the same one changes nothing, a different one is refused and a unit made without one has none",
             made["slack-ready"]["origin"] == SLACK and f"Origin: {SLACK}" in board.body(key("slack-ready")) and again["origin"] == SLACK and clash[0] == 1 and "already records the origin" in clash[2]
             and made["plain-ready"]["origin"] is None and "Origin:" not in board.body(key("plain-ready")) and made["desk-ready"]["origin"] == "desktop", json.dumps(made)[:300] + clash[2])

    for unit in ("slack-ready", "desk-ready", "plain-ready"):
        nonce = (unit.encode().hex() + "0123456789abcdef")[:16]
        board.edit_card(key(unit), body=board.body(key(unit)).replace("Kind: unit", f"Kind: unit\nLaunch-nonce: {nonce}", 1))
        folder = run.team / "reports" / BOT
        folder.mkdir(parents=True, exist_ok=True)
        said = run.clock - 300
        (folder / f"{unit}.json").write_text(json.dumps({"version": 1, "unit": unit, "nonce": nonce, "launched": said - 600, "session": None, "state": "idle", "note": "", "at": said,
                                                         "explicit_state": None, "explicit_note": "", "explicit_at": None, "answering": None, "answered": None, "pr": None, "head": "",
                                                         "summary": "Closing summary:\nDone: the change.", "summary_at": said}))
    done = project("news")
    rows = {row["pr"]: row for row in json.loads(done[1])["story"]} if done[0] == 0 else {}
    run.step("news: each story row carries the origin of its unit exactly as recorded, and a unit made without one carries none",
             rows.get(101, {}).get("chat") == SLACK and rows.get(103, {}).get("chat") == SLACK and rows.get(104, {}).get("chat") == "desktop" and rows.get(105, {}).get("chat") == "",
             json.dumps(sorted(rows)) + done[2][-200:])

    def chief_story(told: list[str]) -> dict[int, dict]:
        news_file.parent.mkdir(parents=True, exist_ok=True)
        news_file.write_text(json.dumps({"sent": [], "story": {"at": run.clock, "rows": list(rows.values())}}))
        said = run.kit("loop", "story", "--told-stdin", bot=CHIEF, stdin=json.dumps({"told": told}).encode())
        return {row["pr"]: row for row in json.loads(said[1])["story"] if "pr" in row} if said[0] == 0 else {}

    chief = chief_story([])
    run.step("story to origin: the chief still gets its own line for a unit that has a chat origin (done, red, merged), exactly as for a desktop unit and a unit with none, "
             "so the thread post is additional",
             {number: row["events"] for number, row in chief.items()} == {101: ["done"], 102: ["red"], 103: ["merged"], 104: ["done"], 105: ["done"]}
             and all(row["url"] == rows[number]["url"] for number, row in chief.items()) and chief_story([key for row in chief.values() for key in row["keys"]]) == {},
             json.dumps({number: row["events"] for number, row in chief.items()}))

    part = json_of(run.kit("handoff", "--project", PROJECT, "--part", "Let the owner sort the shop", "--decisions", "none: obvious", "--title", "Shop sorts", "--origin", SLACK, bot=CHIEF))
    plain = json_of(run.kit("handoff", "--project", PROJECT, "--part", "Let the owner filter the shop", "--decisions", "none: obvious", "--title", "Shop filters", bot=CHIEF))
    bad = run.kit("handoff", "--project", PROJECT, "--part", "Let the owner zoom the shop", "--decisions", "none: obvious", "--title", "Shop zooms", "--origin", "slack:C1", bot=CHIEF)
    inherited = json_of(project("loop", "unit", "from-part", "--title", "Visitors sort the shop", "--part", str(part["id"])))
    own = json_of(project("loop", "unit", "from-plain", "--title", "Visitors filter the shop", "--part", str(plain["id"])))
    run.step("handoff --origin: the part records the origin, a unit of that part takes it without being told, a part without one gives none, and a malformed origin hands out nothing",
             part["origin"] == SLACK and inherited["origin"] == SLACK and f"Origin: {SLACK}" in board.body(key("from-part")) and own["origin"] is None and bad[0] == 1
             and "--origin takes <surface>:<channel>:<thread>" in bad[2], json.dumps([part, inherited, own])[:400] + bad[2])
    elsewhere = "slack:C9ZZZZZZZ:1733900000.000900"
    other = json_of(run.kit("handoff", "--project", PROJECT, "--part", "Let the owner pan the shop", "--decisions", "none: obvious", "--title", "Shop pans", "--origin", elsewhere, bot=CHIEF))
    kept = project("loop", "unit", "slack-ready", "--title", "Visitors see change 101", "--part", str(other["id"]))
    filled = project("loop", "unit", "plain-ready", "--title", "Visitors see change 105", "--part", str(part["id"]))
    run.step("handoff --origin: linking an existing unit to a part with another origin keeps the unit's own origin and links it, and the part's origin only fills an empty one",
             kept[0] == 0 and json_of(kept)["origin"] == SLACK and json_of(kept)["part"] == other["id"] and f"Origin: {SLACK}" in board.body(key("slack-ready"))
             and filled[0] == 0 and json_of(filled)["origin"] == SLACK and f"Origin: {SLACK}" in board.body(key("plain-ready")), kept[2] + filled[2] + kept[1][:200])
