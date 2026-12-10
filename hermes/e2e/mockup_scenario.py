from __future__ import annotations

import json
from typing import TYPE_CHECKING

import dispatch_skill
from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of
from requirements_packet_scenario import CHANGE, variant
from t3code_scenario import LAUNCH, claude_calls

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HTML = "<!doctype html>\n<html><body><style>.menu{color:#333}</style><div class=menu>@ menu</div><script>const t = `a ${1}`; const fence = '```';</script></body></html>"
FINAL = f"Here is the mockup.\n\n```text\nnotes\n```\n\n```html\n{HTML}\n```\n\nIt shows the @ menu."
PR_RULES = ("Label rule:", "Closing summary rule:", "CI rule:", "Faker-mode rule:", "Reuse before build:", "Ops rule:")
HANDOFF = "copy its one ```html block to a file <unit>.html in your working directory; send the chief that file's path and the brief's SURFACE line with message_agent"


def mockup_steps(run: Run, board: Board) -> None:
    def project(*argv: str, stdin: bytes | None = None) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, **({"stdin": stdin} if stdin is not None else {}))

    folder = run.team / "packets"
    folder.mkdir(exist_ok=True)
    packet = folder / "mockup-part.json"
    packet.write_text(json.dumps(CHANGE))
    made = json_of(run.kit("handoff", "--project", PROJECT, "--part", "The @ menu mockup", "--title", "The @ menu mockup", "--packet", str(packet), "--outcome", "verified", bot=CHIEF))
    serves = str(int(made["id"]))

    bot_part = folder / "mockup-bot-part.json"
    bot_part.write_text(json.dumps(variant(CHANGE, decisions=[{**CHANGE["decisions"][0], "source": {"surface": "desktop", "message_id": "m9", "who": "meo-beo"}}])))
    bot_made = json_of(run.kit("handoff", "--project", PROJECT, "--part", "The @ menu mockup by the bot", "--title", "The @ menu mockup by the bot", "--packet", str(bot_part),
                               "--outcome", "verified", bot=CHIEF))

    def unit(name: str, part: str | None = serves) -> None:
        assert project("loop", "unit", name, "--title", f"The @ menu {name}", *(["--part", part] if part else []))[0] == 0

    def status(name: str) -> str:
        return board.by_key()[f"faker-kit:{PROJECT}:{name}"]["status"]

    def field(name: str, label: str) -> str:
        return next((ln.partition(": ")[2] for ln in board.by_key()[f"faker-kit:{PROJECT}:{name}"]["body"].splitlines() if ln.startswith(f"{label}: ")), "")

    def launch(name: str, lines: str, *flags: str, mac: str = "no x") -> tuple[int, str, str]:
        text = f"/faker-mode\n\nGOAL: a mockup of the @ menu.\nOWNER DECISIONS: none: a mockup\n{lines}NEEDS-MAC-TEST: {mac}\n"
        return run.kit("launch", *flags, "--brief-file", str(run.brief(f"{name}.md", text, decided=False, routed=False)), bot=BOT)

    def last_prompt() -> str:
        return json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][1]

    mockup = "DELIVERABLE: mockup\nCHANGES: none: a mockup returned as one HTML file\n"
    placed = f"{mockup}SURFACE: Slack thread C123/1700000000.1\n"
    for name in ("mockup-cloud", "mockup-t3", "mockup-with-pr", "code-unit"):
        unit(name)
    unit("mockup-bot-part", str(int(bot_made["id"])))
    unit("mockup-no-part", None)
    unit("mockup-no-changes")
    before = claude_calls(run)
    cloud = launch("mockup-cloud", mockup)
    sent = last_prompt() if claude_calls(run) == before + 1 else ""
    run.step("mockup launch: a DELIVERABLE: mockup brief with CHANGES: none and no owner decision on a part launches on Claude Code cloud "
             "with the no-pull-request footer: one self-contained HTML file, "
             "no pull request, no pushed branch for review, the full HTML in one ```html block of the final message, and none of the pull request rules",
             cloud[0] == 0 and claude_calls(run) == before + 1
             and sent.count("Mockup rule: this unit's deliverable is one mockup, not a pull request") == 1
             and "single self-contained HTML file: inline CSS and JS, no network, no build step" in sent and "Do NOT open a pull request, push a branch for review" in sent
             and "full HTML in your final message inside one fenced ```html block" in sent and "agent:andon" in sent and not any(rule in sent for rule in PR_RULES),
             cloud[2] or sent[-300:].replace("\n", " "))
    run.step("mockup launch: the launch prints the one hand-off instruction for the bot (extract the HTML to a file under its scratch, message the chief to display it inline, never ask the owner "
             "to open a pull request), records Ops: mockup on the card and claims it",
             HANDOFF in json_of(cloud)["handoff"] and "never ask the owner to open a pull request for a mockup" in json_of(cloud)["handoff"] and field("mockup-cloud", "Ops") == "mockup"
             and status("mockup-cloud") == "running", json.dumps(json_of(cloud))[:300])
    notice = json_of(cloud).get("notice", "")
    run.step("mockup launch: a mockup brief with no SURFACE: line gets one added by the kit and logged in notice, never refused, and the footer repeats it",
             "had no SURFACE: line" in notice and "SURFACE: the surface the owner asked on" in notice and "\nSurface: the surface the owner asked on (Slack thread, Desktop chat or other). "
             "The project bot returns your mockup there" in sent and sent.count("SURFACE:") == 1, notice[:200])
    t3 = launch("mockup-t3", placed, mac="yes needs the device")
    message = json.loads(t3[1]).get("call", {}).get("args", {}).get("message", "") if t3[0] == 0 else ""
    run.step("mockup launch: the same brief with NEEDS-MAC-TEST: yes prints the T3 Code call with the same footer and starts no cloud session",
             t3[0] == 0 and json.loads(t3[1])["call"]["tool"] == LAUNCH and message.count("Mockup rule:") == 1 and not any(rule in message for rule in PR_RULES) and claude_calls(run) == before + 1,
             t3[2] or message[-200:])
    run.step("mockup launch: a mockup brief that names its SURFACE: line launches with no notice about it and the footer repeats exactly that surface",
             "SURFACE:" not in json_of(t3).get("notice", "") and "\nSurface: Slack thread C123/1700000000.1. The project bot returns your mockup there" in message and message.count("SURFACE:") == 1,
             json_of(t3).get("notice", "")[:200])
    skill = dispatch_skill.reference("launch-a-unit.md")
    run.step("mockup launch: the dispatch skill says once that a project bot returns a mockup on the surface the owner asked on "
             "(Slack: HTML file and rendered image; Desktop chat: inline preview or the chief), "
             "never as only a pull request link, and closes a mockup's pull request unmerged",
             skill.count("A mockup is never answered with a pull request.") == 1 and "upload the HTML file and a rendered image of it (a browser screenshot) to the thread" in skill
             and "show the HTML inline as a preview or hand it to the chief, who renders HTML previews" in skill
             and "never answer a mockup request with only a pull request link" in skill.lower()
             and "close that pull request unmerged" in skill, "")

    sessions = claude_calls(run)
    asks_pr = launch("mockup-with-pr", "DELIVERABLE: mockup\nCHANGES: repository: the @ menu mockup page\n")
    checked = json_of(launch("mockup-with-pr", "DELIVERABLE: mockup\nCHANGES: repository: the @ menu mockup page\n", "--check"))
    run.step("mockup launch: a mockup brief that asks for a pull request (CHANGES: repository) is refused with one plain sentence naming the fix, --check reports the same, nothing starts, "
             "and the unit stays ready",
             asks_pr[0] == 1 and "a mockup unit opens no pull request and is returned as one HTML file, so change the brief's line to `CHANGES: none: a mockup returned as one HTML file`" in asks_pr[2]
             and asks_pr[2].count("\n") <= 2 and any("opens no pull request" in p for p in checked.get("problems", [])) and claude_calls(run) == sessions and status("mockup-with-pr") == "ready",
             asks_pr[2].strip()[:300])

    sessions = claude_calls(run)
    bare = launch("mockup-no-changes", "DELIVERABLE: mockup\n")
    run.step("mockup launch: a mockup brief with no CHANGES: line is fixed and logged, not refused: it launches as a mockup with the no-pull-request footer and a notice naming the line to use",
             bare[0] == 0 and claude_calls(run) == sessions + 1 and "Mockup rule:" in last_prompt() and "Closing summary rule:" not in last_prompt()
             and "found: no CHANGES: line; launched as a mockup, which opens no pull request; the line to use: `CHANGES: none: a mockup returned as one HTML file`" in json_of(bare).get("notice", ""),
             bare[2] or json_of(bare).get("notice", "")[:200])
    before_refusals = claude_calls(run)
    ungated = {name: launch(name, placed) for name in ("mockup-bot-part", "mockup-no-part")}
    shell_text = f"/faker-mode\n\nGOAL: a mockup.\nOWNER DECISIONS: none: a mockup\n{placed}NEEDS-MAC-TEST: no x\n"
    shell = run.kit("launch", "--project", PROJECT, "--brief-file", str(run.brief_for("default", "mockup-shell.md", shell_text, decided=False, routed=False)), bot=None)
    run.step("mockup launch: a mockup unit whose part holds only a decision the bot is the source of, a unit with no part, and a launch from the owner's shell are refused like an ops unit: "
             "no owner decision recorded by the chief, so nothing starts and the cards stay ready",
             all(r[0] == 1 and "recorded by the chief of staff on its part" in r[2] for r in (*ungated.values(), shell)) and claude_calls(run) == before_refusals
             and all(status(n) == "ready" for n in ungated), " | ".join(f"{k}: {v[2].strip()[:80]}" for k, v in ungated.items()))
    code = launch("code-unit", "CHANGES: repository: a visible change\n")
    code_sent = last_prompt()
    run.step("mockup launch: a normal code unit is unchanged: it gets the pull request rules, no mockup footer and no Ops field",
             code[0] == 0 and "Closing summary rule:" in code_sent and "Label rule:" in code_sent and "Mockup rule:" not in code_sent
             and "handoff" not in json_of(code) and field("code-unit", "Ops") == "",
             code[2] or code_sent[-200:])

    run.clock += 4 * 3600
    assert project("loop", "reconcile")[0] == 0
    findings = [f for f in json.loads(project("loop", "check")[1])["findings"] if f.get("unit") == "mockup-cloud"]
    run.step("mockup close: four hours in, the mockup unit is never flagged for lacking a pull request (no_push), as a code unit is",
             all(f["class"] != "no_push" for f in findings), json.dumps([f["class"] for f in findings]))

    assert project("loop", "thread", "mockup-cloud", "--state", "completed")[0] == 0

    def piped_close(name: str, text: str, *more: str) -> tuple[int, str, str]:
        return project("loop", "close", name, "--as", "verified", "--evidence", "-", *more, stdin=text.encode())

    refusals = {
        "a message with no html": piped_close("mockup-cloud", "The mockup is done and looks great."),
        "an html block that never closes": piped_close("mockup-cloud", f"```html\n{HTML}\n"),
        "an empty html block": piped_close("mockup-cloud", "```html\n\n```"),
        "a one-line ops report": piped_close("mockup-cloud", "set the flag; rollout ready 2/2"),
        "a raw url the closer typed": piped_close("mockup-cloud", "done: https://raw.githubusercontent.com/acme/shop/claude/x/mockup.html"),
    }
    run.step("mockup close: a final message with no html block, an unclosed or empty block, an ops-style report, or a typed raw URL is refused with the one fix and changes nothing",
             all(r[0] != 0 and "holds no complete ```html block" in r[2] for r in refusals.values()) and status("mockup-cloud") not in ("done", "archived"),
             " | ".join(f"{k}: {v[2].strip()[:60]}" for k, v in refusals.items()))
    long = piped_close("mockup-cloud", f"```html\n<p>{'a' * 40_001}</p>\n```")
    run.step("mockup close: an html block over 40,000 characters is refused with its size and the way out, and changes nothing",
             long[0] != 0 and "over the 40,000 the mockup may take" in long[2] and "ask the session to trim it" in long[2]
             and status("mockup-cloud") not in ("done", "archived"), long[2].strip()[:200])
    closed = piped_close("mockup-cloud", FINAL)
    card = board.by_key()[f"faker-kit:{PROJECT}:mockup-cloud"]
    rows = [e for e in board.state()["evidence"] if e["task_id"] == card["id"] and e["kind"] == "other_result"]
    answer = json_of(closed) if closed[0] == 0 else {}
    run.step("mockup close: a final message holding an html block closes the unit verified with one evidence row naming the delivery, no pull request, and prints the hand-off again",
             closed[0] == 0 and answer["closed"] is True and card["status"] == "done" and len(rows) == 1 and f"mockup-delivered: {len(HTML)} characters of HTML" in json.dumps(rows[0]["payload"])
             and "<html>" not in card["body"] and "PRs:" not in card["body"] and HANDOFF in answer["handoff"], closed[2] or json.dumps(answer)[:300])
    again = piped_close("mockup-cloud", FINAL)
    run.step("mockup close: closing it again is refused as already closed", again[0] != 0 and "already closed" in again[2], again[2].strip()[:120])
    other = piped_close("code-unit", FINAL)
    run.step("mockup close: a code unit never closes on a message with HTML", other[0] != 0 and status("code-unit") not in ("done", "archived"), other[2].strip()[:160])
