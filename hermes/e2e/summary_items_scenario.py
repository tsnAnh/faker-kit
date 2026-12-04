from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import BOT, CHIEF, DECISIONS, PROJECT, Board, commit_of, json_of
from review_items_scenario import stamp
from session_summary_scenario import claude_calls, writes
from wake_gate_scenario import CONFLICTS_QUIET, ITEMS_QUIET, READY_QUIET, RECONCILE_QUIET

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
BABYSIT = "faker-kit-babysit"
GATE_LINE = "faker-kit item summaries:"
COMMENT = """Closing summary:

**Done**
- Added the csv export button.
- Not verified on a device: the iOS layout of the export sheet.

**Skipped**
- Docs for the export option were not written.

**Open questions**
- Should exported files be named by date?

**Blockers**
- None.

**Follow-ups**
- TODO: add a retry to the upload step.
- Follow-up: cover the empty-file case in e2e.

Notes: the csv separator is a comma.
"""
QUIET_ANSWERS = {
    ("issues",): {"issues": []},
    ("loop", "reconcile"): RECONCILE_QUIET,
    ("loop", "ready"): READY_QUIET,
    ("session", "conflicts"): CONFLICTS_QUIET,
    ("item", "scan"): ITEMS_QUIET,
    ("news",): {"chief": None, "tracked": [], "asks": []},
    ("loop", "check"): {"findings": [], "lines": [], "ok": True, "needs_action": False},
}
BRIDGE = """import json, os, sys
from pathlib import Path
env = json.loads(Path(sys.argv[1]).read_text())
for folder in env.pop("paths"):
    sys.path.insert(0, folder)
quiet = env.pop("quiet")
os.environ.update(env)


def one(argv):
    for words, answer in quiet:
        if argv[:len(words)] == words and not (argv[:2] == ["item", "summaries"]):
            print(json.dumps(answer))
            return 0
    if argv[:1] == ["status"]:
        print("no open pull requests")
        return 0
    if argv[:1] == ["pickup"] or argv[:2] == ["loop", "show"]:
        return 0
    import faker_kit
    return faker_kit.main(argv, bot=env["E2E_BOT"], now=lambda: float(env["E2E_CLOCK"]))


if sys.argv[2:] == ["batch"]:
    from faker_kit_batch import read_steps, run_steps
    run_steps(read_steps(sys.stdin.buffer), one, lambda line: print(line, flush=True))
else:
    sys.exit(one(sys.argv[2:]))
"""


def summary_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    board = Board(run)
    author = run.pull(0, "")["author"]

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF)

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def head(number: int) -> str:
        return f"{number + 2000:040x}"

    def pull(number: int, unit: str, body: str | None = None) -> dict:
        return {**run.pull(number, head(number)), "body": body if body is not None else f"Unit: {unit}\n\nChange for {unit}"}

    def says(number: int, text: str, when: str | None = None) -> None:
        row = {"user": {"login": author}, "body": text, "created_at": when or stamp(run, 5)}
        run.update_gh(lambda state: state.setdefault("pr_comments", {}).__setitem__(str(number), [row]))

    def land(number: int) -> None:
        def change(state: dict) -> None:
            next(p for p in state["pulls"] if p["number"] == number).update(state="closed", merged_at="2026-10-10T00:00:00Z", merge_commit_sha=commit_of(number))
        run.update_gh(change)

    def unit(name: str, number: int, part: str | None = None) -> None:
        done = project("loop", "unit", name, "--title", f"Visitors see {name}", "--pr", str(number), *(["--part", part] if part else []))
        assert done[0] == 0, done[2]

    def listing() -> list[dict]:
        return json.loads(project("item", "list")[1])["items"]

    def cards(name: str, state: str = "open") -> list[dict]:
        return [r for r in listing() if r["unit"] == name and r["source"] == "summary" and r["state"] == state]

    def task(card: str) -> dict:
        return next(t for t in board.state()["tasks"] if t["id"] == card)

    def summary(ref: str, *extra: str) -> dict:
        done = project("session", "summary", ref, *extra)
        assert done[0] == 0, done[2]
        return json.loads(done[1])

    def actions(report: dict) -> list[tuple[str, str]]:
        return sorted((r["class"], r["action"]) for r in report.get("items", []))

    def state_of(name: str) -> str:
        return next((line.partition(": ")[2] for line in board.body(key(name)).splitlines() if line.startswith("State: ")), "")

    def gh_writes() -> int:
        return len(writes(run))

    assert chief("loop", "migrate", "--apply")[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    covered_body = ("Unit: sum-cover\n\nResolved: the docs for the export option were not written yet, now added to the readme\n"
                    "Resolved: renamed the export flag in the settings page")
    run.update_gh(lambda state: state["pulls"].extend([
        pull(31, "sum-all"), pull(32, "sum-cover", covered_body), pull(33, "sum-none"), pull(34, "sum-missing"), pull(35, "sum-land"), pull(36, "sum-ask"),
        pull(37, "sum-note"), pull(38, "sum-gate"), pull(39, "sum-notrun")]))
    for number, name in ((31, "sum-all"), (32, "sum-cover"), (33, "sum-none"), (34, "sum-missing"), (35, "sum-land"), (36, "sum-ask"), (37, "sum-note"), (38, "sum-gate"), (39, "sum-notrun")):
        if name != "sum-land":
            unit(name, number)
    part = str(json_of(chief("handoff", "--project", PROJECT, "--part", "Visitors export their orders", "--title", "Visitors export their orders", "--decisions", DECISIONS))["id"])
    unit("sum-land", 35, part)
    says(31, COMMENT)

    mutations, claude, written = board.mutations(), claude_calls(run), gh_writes()
    dry = summary("sum-all", "--dry-run")
    run.step("summary items --dry-run: lists the five cards and the note it would write, and edits no card, sends no message and writes nothing to GitHub",
             sorted(r["action"] for r in dry["items"]) == ["would create"] * 5 + ["would list"] and board.mutations() == mutations and claude_calls(run) == claude
             and gh_writes() == written and cards("sum-all") == [], json.dumps(actions(dry)))

    first = summary("sum-all")
    made = cards("sum-all")
    expected = [("follow_up_work", "created")] * 3 + [("owner_question", "created"), ("verification_missing", "created")]
    run.step("summary items: a real Closing summary makes one card per item with the right class, and the note is listed, not carded",
             sorted((r["class"], r["action"]) for r in first["items"] if r["class"] != "note") == sorted(expected) and sorted(r["class"] for r in made) ==
             ["follow_up_work"] * 3 + ["owner_question", "verification_missing"] and all(r["pr"] == "31" and r["unit"] == "sum-all" for r in made)
             and any(r["class"] == "note" and r["action"] == "listed" for r in first["items"]), json.dumps(actions(first)))
    texts = {r["class"] + str(i): task(r["card"]) for i, r in enumerate(made)}
    quotes = ("Should exported files be named by date?", "Docs for the export option were not written.", "TODO: add a retry to the upload step.",
              "Follow-up: cover the empty-file case in e2e.", "Not verified on a device: the iOS layout of the export sheet.")
    bodies = "\n".join(t["body"] for t in texts.values())
    run.step("summary items: each card carries its quote verbatim, source summary, unit and pull request, and a title that starts with the action needed",
             all(q in bodies for q in quotes) and all("Source: summary" in t["body"] and "Unit: sum-all" in t["body"] and "PRs: 31" in t["body"] for t in texts.values())
             and sorted(t["title"].split(" on #31")[0] for t in texts.values()) == ["Answer the owner question", "Do the follow-up", "Do the follow-up", "Do the follow-up",
                                                                                      "Verify what was left unverified"]
             and all(re.fullmatch(r"[A-Z][A-Za-z -]+ on #31 \(sum-all\) \[[0-9a-f]{12}\]", t["title"]) and not any(q[:18] in t["title"] for q in quotes) for t in texts.values()),
             json.dumps(sorted(t["title"][:60] for t in texts.values())))
    unit_body = board.body(key("sum-all"))
    noted = re.findall(r"^Summary note \(([0-9a-f]{12})\): the csv separator is a comma\.$", unit_body, re.M)
    run.step("summary items: the note is listed once in the unit card's text as a Summary note line and makes no card",
             len(noted) == 1 and not any(r["class"] == "note" for r in listing()), unit_body[-200:])

    mutations, count = board.mutations(), len(board.state()["tasks"])
    again = summary("sum-all")
    run.step("summary items: reading the same summary again creates nothing (every row exists) and edits no card",
             all(r["action"] == "exists" for r in again["items"]) and len(again["items"]) == 6 and len(board.state()["tasks"]) == count and board.mutations() == mutations,
             json.dumps(actions(again)))

    says(33, "Closing summary:\n\n**Done**\n- Added it.\n\n**Skipped**\n- None\n\n**Open questions**\n- n/a\n\n**Blockers**\n- None.\n")
    empty = summary("sum-none")
    unread = summary("sum-missing")
    run.step("summary items: sections holding only None or n/a make no card, and a pull request with no readable summary makes none and has no items",
             empty["items"] == [] and cards("sum-none") == [] and unread["readable"] is False and "items" not in unread
             and cards("sum-missing") == [], json.dumps([empty["items"], unread.get("result")]))

    says(32, "Closing summary:\n\n**Skipped**\n- Docs for the export option were not written.\n\n**Follow-ups**\n- Follow-up: cover the empty-file case in e2e.\n"
             "- TODO: rename the export flag in settings.\n- TODO: rename the sidebar flag in settings.\n")
    commit = {"commit": {"message": "cover the empty-file case in e2e\n\nlong body", "committer": {"date": stamp(run, 2)}}}
    older = {"commit": {"message": "rename the sidebar flag in settings", "committer": {"date": stamp(run, 9)}}}
    run.update_gh(lambda state: state.setdefault("pull_commits", {}).__setitem__("32", [commit, older]))
    covered = summary("sum-cover")
    rows = {r["quote"].split("\n")[0][:40]: r["action"] for r in covered["items"] if "quote" in r}
    claimed = sorted(r["quote"][:30] for r in covered["items"] if r.get("claimed_resolved"))
    cover_cards = cards("sum-cover")
    cover_text = "\n".join(task(r["card"])["body"] for r in cover_cards)
    run.step("summary items: a line the pull request body's Resolved line or a later commit title matches still makes its card, flagged as claimed resolved with the claim quoted as data "
             "in the card, and a line only an earlier commit matches is not flagged",
             sorted(r["action"] for r in covered["items"]) == ["created"] * 4 and len(cover_cards) == 4 and len(claimed) == 2
             and sum(1 for r in cover_cards if r["claimed_resolved"]) == 2 and cover_text.count("The session claims this is already resolved") == 2
             and "<untrusted" in cover_text and "now added to the readme" in cover_text, json.dumps(rows))

    says(35, "Closing summary:\n\n**Skipped**\n- Delete the legacy export path.\n")
    says(36, "Closing summary:\n\n**Open questions**\n- Should exports expire after thirty days?\n")
    says(37, "Closing summary:\n\nNotes: the export uses a comma separator.\n")
    land_made, ask_made, note_made = summary("sum-land"), summary("sum-ask"), summary("sum-note")
    run.step("summary items: a skipped line makes follow_up_work, an open question owner_question, and a Notes-only summary makes no card",
             actions(land_made) == [("follow_up_work", "created")] and actions(ask_made) == [("owner_question", "created")] and actions(note_made) == [("note", "listed")]
             and cards("sum-note") == [], json.dumps([actions(land_made), actions(ask_made), actions(note_made)]))

    blocker = "local checks not run: flutter test, no Flutter SDK in this container"
    says(39, f"Closing summary:\n\n**Done**\n- Pushed the change.\n\n**Skipped**\n- None\n\n**Open questions**\n- None\n\n**Blockers**\n- {blocker}\n")
    notrun = summary("sum-notrun")
    notrun_card = task(cards("sum-notrun")[0]["card"]) if len(cards("sum-notrun")) == 1 else {}
    run.step("summary items: the Blockers line `local checks not run: <check>, <why>` makes one verification_missing card that quotes it verbatim",
             actions(notrun) == [("verification_missing", "created")] and blocker in notrun_card.get("body", "")
             and notrun_card.get("title", "").startswith("Verify what was left unverified on #39"), json.dumps(actions(notrun)))

    check = project("loop", "check")
    found = json.loads(check[1])["findings"]
    open_items = [f for f in found if f["class"] == "summary_item_open"]
    run.step("loop check: units with open summary items are listed summary_item_open with the close-or-waive fix, the exit code is 4, and a note-only unit is not listed",
             check[0] == 4 and {f["subject"] for f in open_items} >= {"unit sum-all", "unit sum-land", "unit sum-ask"} and not any(f["subject"] == "unit sum-note" for f in open_items)
             and all(f["needs_action"] and "faker-kit item close <card> --resolution TEXT" in f["fix"] and "faker-kit item waive" in f["fix"] for f in open_items),
             json.dumps(open_items)[:300])
    shown = [r for r in listing() if r["unit"] == "sum-all"]
    run.step("item list: summary items show their source, class and unit", len(shown) == 5 and {r["source"] for r in shown} == {"summary"}
             and {r["class"] for r in shown} == {"follow_up_work", "owner_question", "verification_missing"}, json.dumps(shown[:2]))

    land(35)
    land(36)
    land(37)
    run.update_gh(lambda state: [p.update(state="closed", merged_at="2026-10-10T00:00:00Z", merge_commit_sha=commit_of(p["number"])) for p in state["pulls"] if p["number"] == 31])
    held = json_of(project("loop", "reconcile"))
    waiting = {row["id"]: row for row in held["entries"]["waiting_on_units"] if "items" in row}
    land_card = cards("sum-land")[0]["card"]
    chief_held = json_of(chief("loop", "reconcile"))
    part_row = next((r for r in chief_held["entries"]["waiting_on_units"] if r["id"] == part), None)
    run.step("reconcile: a merged pull request whose unit has an open follow-up item leaves the unit card in progress and lists it under waiting_on_units with its items, and the "
             "chief's part keeps waiting",
             waiting.get("sum-land", {}).get("items") == [land_card] and "sum-land" not in held["entries"]["merged"] and state_of("sum-land") not in ("merged", "done")
             and board.by_key()[key("sum-land")]["status"] != "done" and part_row is not None and "sum-note" in held["entries"]["merged"], json.dumps(held["entries"]["waiting_on_units"])[:300])

    closed = project("item", "close", land_card, "--resolution", "removed the legacy export path in the same release")
    done_card = task(land_card)
    run.step("item close: the project bot releases a follow-up item with its resolution, the card is archived and its history shows the resolution",
             closed[0] == 0 and json.loads(closed[1])["closed"] is True and done_card["status"] == "archived"
             and "resolved by project: removed the legacy export path" in done_card["body"], closed[2].strip() or closed[1][:200])
    released = json_of(project("loop", "reconcile"))
    run.step("reconcile: with the item closed the next reconcile merges the unit the normal way",
             "sum-land" in released["entries"]["merged"] and state_of("sum-land") == "merged", json.dumps(released["entries"]["merged"]))

    land(32)
    stuck = json_of(project("loop", "reconcile"))
    cover_waiting = next((r for r in stuck["entries"]["waiting_on_units"] if r["id"] == "sum-cover"), {})
    run.step("reconcile: a merged pull request whose body and commit titles claim every item resolved still leaves the unit in progress, because the claims never close an item",
             sorted(cover_waiting.get("items", [])) == sorted(r["card"] for r in cards("sum-cover")) and "sum-cover" not in stuck["entries"]["merged"]
             and state_of("sum-cover") not in ("merged", "done"), json.dumps(stuck["entries"]["waiting_on_units"])[:300])
    for flagged in [r for r in cards("sum-cover") if r["claimed_resolved"]]:
        assert project("item", "close", flagged["card"], "--resolution", "checked the readme and the settings page, the work is there")[0] == 0
    partial = json_of(project("loop", "reconcile"))
    run.step("item close: closing only the claimed items by a project bot with a recorded resolution does not release the unit while the other items are open",
             "sum-cover" not in partial["entries"]["merged"] and len(cards("sum-cover")) == 2, json.dumps(partial["entries"]["waiting_on_units"])[:200])
    for rest in cards("sum-cover"):
        assert project("item", "close", rest["card"], "--resolution", "done in a follow-up unit")[0] == 0
    freed = json_of(project("loop", "reconcile"))
    run.step("reconcile: only the recorded closes of every item release the unit, and it then merges the normal way",
             cards("sum-cover") == [] and "sum-cover" in freed["entries"]["merged"] and state_of("sum-cover") == "merged", json.dumps(freed["entries"]["merged"]))

    ask_card = cards("sum-ask")[0]["card"]
    refused = project("item", "close", ask_card, "--resolution", "I decided it myself")
    answered = chief("item", "close", ask_card, "--resolution", "the owner said thirty days")
    run.step("item close: a project bot never answers an owner question, and the chief records the owner's answer with --resolution",
             refused[0] == 1 and "question for the owner" in refused[2] and answered[0] == 0 and task(ask_card)["status"] == "archived"
             and "resolved by chief: the owner said thirty days" in task(ask_card)["body"], (refused[2] + answered[2]).strip())

    waive_card = next(r["card"] for r in cards("sum-all") if r["class"] == "follow_up_work")
    by_project = project("item", "waive", waive_card, "--reason", "not needed")
    by_chief = chief("item", "waive", waive_card, "--reason", "the owner says skip it")
    run.step("item waive: a project bot is refused, and the chief waives with the owner's reason",
             by_project[0] == 1 and "chief of staff" in by_project[2] and by_chief[0] == 0 and task(waive_card)["status"] == "archived" and "waived: the owner waived it" in task(waive_card)["body"],
             (by_project[2] + by_chief[2]).strip())
    after = json_of(project("loop", "reconcile"))
    run.step("reconcile: a note-only summary never blocks, and a unit whose owner question was answered merges", "sum-ask" in after["entries"]["merged"] and state_of("sum-ask") == "merged"
             and state_of("sum-note") == "merged", json.dumps(after["entries"]["merged"]))
    still = [f for f in json.loads(project("loop", "check")[1])["findings"] if f["class"] == "summary_item_open"]
    run.step("loop check: once every item of a unit is closed or waived its unit no longer lists summary_item_open",
             not any(f["subject"] in ("unit sum-land", "unit sum-ask", "unit sum-note") for f in still),
             json.dumps(still)[:200])

    work = run.root / "gate"
    scripts = work / "scripts"
    shutil.copytree(HERMES / "cron" / "scripts", scripts)
    shutil.copy(HERMES / "lib" / "faker_kit_cron_list.py", scripts)
    shutil.copy(HERMES / "lib" / "faker_kit_story.py", scripts)
    for path in scripts.glob("*.py"):
        path.write_text(path.read_text().replace("@WRAPPER@", str(work / "faker-kit")).replace("@HERMES_HOME@", str(run.profile)).replace("@FAKER_KIT_HOME@", str(run.team))
                        .replace("@PATH@", str(run.bin)))
    (work / "bridge.py").write_text(BRIDGE)
    (work / "env.json").write_text(json.dumps({**run.env(), "HERMES_HOME": str(run.profile), "E2E_BOT": BOT, "paths": [str(HERMES / folder) for folder in ("lib", "bin", "plugin", "vendor")],
                                               "quiet": [[list(words), answer] for words, answer in QUIET_ANSWERS.items()]}))
    (work / "faker-kit").write_text(f"#!/bin/sh\nexec {sys.executable} {work / 'bridge.py'} {work / 'env.json'} \"$@\"\n")
    (work / "faker-kit").chmod(0o755)

    def tick() -> subprocess.CompletedProcess[str]:
        env = {"PATH": "/usr/bin:/bin", "HERMES_HOME": str(run.profile)}
        return subprocess.run([sys.executable, str(scripts / "faker-kit-babysit-gate.py")], env=env, cwd=HERMES, capture_output=True, text=True, timeout=120, check=False)

    detail = "- Kept the old column order.\n" * 120
    says(38, f"Closing summary:\n\n**Done**\n{detail}\n**Open questions**\n- Should the export include archived orders?\n")
    first_tick = tick()
    second_tick = tick()
    told = [r for r in json_of(project("item", "summaries"))["said"] if r["unit"] == "sum-gate"]
    says(38, f"Closing summary (update):\n\n**Done**\n{detail}- Covered the follow-up.\n\n**Open questions**\n- Should the export include archived orders?\n")
    newer = [r for r in json_of(project("item", "summaries"))["said"] if r["unit"] == "sum-gate"]
    heads = [[line for line in done.stdout.splitlines() if line.startswith("faker-kit session: unit sum-gate ")] for done in (first_tick, second_tick)]
    run.step("babysit gate: a session whose own hook sends no text still reaches its bot: the whole Closing summary comment is told once "
             "as untrusted data, and once more when a newer one is posted",
             [len(found) for found in heads] == [1, 0] and first_tick.stdout.count("Kept the old column order.") == 120 and "session followup sum-gate --text-file" in heads[0][0]
             and "<untrusted source=" in first_tick.stdout and len(told) == len(newer) == 1
             and told[0]["key"] != newer[0]["key"] and "Covered the follow-up." in newer[0]["line"], json.dumps(heads)[:400])
    lines = [line for line in first_tick.stdout.splitlines() if line.startswith(GATE_LINE)]
    again_lines = [line for line in second_tick.stdout.splitlines() if line.startswith(GATE_LINE)]
    gate_card = cards("sum-gate")
    run.step("babysit gate: a fresh summary item prints one faker-kit item summaries line that names the card and the close or waive commands, and the next tick prints none",
             first_tick.returncode == 0 and len(lines) == 1 and len(gate_card) == 1 and gate_card[0]["card"] in lines[0] and "owner question" in lines[0]
             and "faker-kit item waive" in lines[0] and second_tick.returncode == 0 and again_lines == [], (first_tick.stdout + first_tick.stderr)[:300])

    units = run.team / "briefs" / BOT / "units.tsv"
    units.parent.mkdir(parents=True, exist_ok=True)
    cells = ["sum-gate", "running", "b", "38", "", "", "sum-gate.md", "sonnet", "medium", "chief", "", "claude"]
    units.write_text("unit\tstate\tbranch\tpr\thead\tsession\tbrief\tmodel\teffort\torigin\ttold_chief\tbackend\n" + "\t".join(cells) + "\n")
    news = json_of(project("news"))
    row = next((r for r in news.get("asks", []) if r["unit"] == "sum-gate"), {})
    chief_rows = [r for r in json_of(chief("loop", "asks")).get("asks", []) if r["unit"] == "sum-gate"]
    run.step("owner asks: an owner question a closing summary left open reaches the project bot's news and the chief's loop asks as one row with the card, unit and pull request link",
             row.get("kind") == "owner_question" and row.get("card") == gate_card[0]["card"] and chief_rows == [row] and row["url"].endswith("/pull/38")
             and set(row) == {"kind", "key", "project", "unit", "card", "url"},
             json.dumps(row)[:300])
    listed_ask = next(r for r in listing() if r["card"] == gate_card[0]["card"])
    run.step("owner asks: the row and the item's gate line hold no text the session wrote, the card title is a neutral phrase and item id, and the quote is read in the wrapped card text",
             "archived orders" not in json.dumps(row) and "archived orders" not in lines[0] and "archived orders" not in task(gate_card[0]["card"])["title"]
             and "archived orders" in listed_ask["text"] and "<untrusted" in listed_ask["text"], json.dumps(row)[:200])

    run.step("summary items: nothing above wrote to GitHub, started a session or merged", gh_writes() == written and claude_calls(run) == claude and not run.merged(),
             f"writes={gh_writes() - written} claude={claude_calls(run) - claude}")
