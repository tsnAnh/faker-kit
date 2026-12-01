from __future__ import annotations

import copy
import importlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

from kanban_scenario import CHIEF, PROJECT, Board, json_of, readable

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

SOURCE = {"surface": "desktop", "message_id": "m42", "who": "owner"}
CHANGE = {
    "version": 1, "kind": "change", "goal": "Admins can export the catalog as CSV", "done_means": "The catalog page has an Export button that downloads a CSV",
    "summary": "CSV export on the catalog page for admins",
    "decisions": [{"id": "d1", "text": "Only admins see the Export button", "source": SOURCE, "date": "2027-01-01"}],
    "assumptions": ["The CSV uses the catalog's current filters"], "open_questions": [], "platforms": "web", "users": "admins", "failure_behaviour": "an error toast and no file",
}
BUG = {
    "version": 1, "kind": "bug-fix", "goal": "Sign in works after a password reset", "done_means": "A reset user signs in with the new password",
    "summary": "Fix sign in after a password reset", "reproduction": "Reset the password, then sign in with the new one: it says wrong password",
    "expected_behaviour": "The new password signs the user in", "decisions": [], "assumptions": [], "open_questions": [],
}
QUESTION = {"id": "q1", "text": "Should the export include archived items?", "options": ["yes", "no"], "recommended": "no"}
ANSWER_SOURCE = ("--surface", "desktop", "--form-id", "f7", "--who", "owner")


def variant(base: dict, **changes: object) -> dict:
    made = copy.deepcopy(base)
    for key, value in changes.items():
        if value is None:
            made.pop(key, None)
        else:
            made[key] = value
    return made


def requirements_packet_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    folder = run.team / "packets"
    folder.mkdir(exist_ok=True)
    count = [0]

    def packet_file(packet: dict | str) -> str:
        count[0] += 1
        path = folder / f"packet-{count[0]}.json"
        path.write_text(packet if isinstance(packet, str) else json.dumps(packet))
        return str(path)

    def hand(part: str, packet: dict | str, *more: str) -> tuple[int, str, str]:
        return run.kit("handoff", "--project", PROJECT, "--part", part, "--packet", packet_file(packet), *more, bot=CHIEF)

    def open_parts() -> list[dict]:
        return json_of(run.kit("loop", "--all", bot=CHIEF))["open"]

    stored = hand("Let admins export the catalog as CSV", CHANGE)
    part = json_of(stored)
    shown = part.get("owner_decisions", "")
    run.step("requirements packet: a valid change packet is stored whole with its one-line summary as the decisions line, and handoff prints the OWNER DECISIONS line with each source and no notice",
             stored[0] == 0 and part["packet"] == CHANGE and part["decisions"] == CHANGE["summary"] and "notice" not in part
             and shown == "d1: Only admins see the Export button (desktop:m42 by owner, 2027-01-01)" and open_parts()[0]["packet"] == CHANGE, stored[2] or stored[1])

    held_before = len(open_parts())
    refusals = {
        "no decisions": (hand("Refuse one", variant(CHANGE, decisions=[])), ("decisions:", "a change needs the owner's decisions")),
        "an open question": (hand("Refuse two", variant(CHANGE, open_questions=[QUESTION])),
                             ("open_questions[0] (id q1)", "ask the owner through the clarify form", "recommended: no", "yes | no")),
        "a missing source": (hand("Refuse three", variant(CHANGE, decisions=[{"id": "d1", "text": "x", "date": "2027-01-01"}])), ("decisions[0].source: missing", '"surface"')),
        "a source with no message or form id": (hand("Refuse four", variant(CHANGE, decisions=[{**CHANGE["decisions"][0], "source": {"surface": "desktop", "who": "owner"}}])),
                                                ("decisions[0].source.message_id", "exactly one of message_id and form_id")),
        "a source with both ids": (hand("Refuse five", variant(CHANGE, decisions=[{**CHANGE["decisions"][0], "source": {**SOURCE, "form_id": "f1"}}])), ("found both",)),
        "a source with no who": (hand("Refuse six", variant(CHANGE, decisions=[{**CHANGE["decisions"][0], "source": {"surface": "desktop", "message_id": "m1"}}])),
                                 ("decisions[0].source.who: missing", '"who"')),
        "a bad date": (hand("Refuse seven", variant(CHANGE, decisions=[{**CHANGE["decisions"][0], "date": "01/01/2027"}])), ("decisions[0].date", "YYYY-MM-DD")),
        "a repeated decision id": (hand("Refuse eight", variant(CHANGE, decisions=[CHANGE["decisions"][0], CHANGE["decisions"][0]])), ("id d1 is used twice",)),
        "a missing goal": (hand("Refuse nine", variant(CHANGE, goal=None)), ("goal: missing", '"goal"')),
        "a missing platforms line": (hand("Refuse ten", variant(CHANGE, platforms=None)), ("platforms: missing", "n/a: <why>")),
        "an unknown kind": (hand("Refuse eleven", variant(CHANGE, kind="feature")), ('kind: is not a known kind', '"change" or "bug-fix"')),
        "an unsupported version": (hand("Refuse twelve", variant(CHANGE, version=2)), ("version: is not the supported version 1",)),
        "an unknown field": (hand("Refuse thirteen", variant(CHANGE, colour="red")), ("colour: is not a known field",)),
        "a token in a decision": (hand("Refuse fourteen", variant(CHANGE, goal="Use ghp_" + "Q" * 24 + " to export")), ("goal:", "no token or key")),
        "a bug fix with no reproduction": (hand("Refuse fifteen", variant(BUG, reproduction=None)), ("reproduction: missing", '"reproduction"')),
        "a bug fix with no expected behaviour": (hand("Refuse sixteen", variant(BUG, expected_behaviour=None)), ("expected_behaviour: missing", '"expected_behaviour"')),
        "a bug fix with an open question": (hand("Refuse seventeen", variant(BUG, open_questions=[QUESTION])), ("open_questions[0] (id q1)",)),
        "text that is not JSON": (hand("Refuse eighteen", "not json"), ("not valid JSON", "accepted: one JSON object")),
    }
    failed = {name: result[2] for name, (result, needles) in refusals.items() if result[0] != 1 or not all(n in result[2] for n in needles)}
    run.step("requirements packet: a packet with no decisions, an open question, a missing source, a bad date, a repeated id, a missing field, an unknown field or version, a secret, "
             "a bug fix without reproduction or expected behaviour, or text that is not JSON is refused naming the field and the accepted form, and records nothing",
             not failed and len(open_parts()) == held_before, json.dumps({name: why.strip()[:160] for name, why in failed.items()}))

    many = hand("Refuse several at once", variant(CHANGE, decisions=[], open_questions=[QUESTION, {**QUESTION, "id": "q2", "text": "Which delimiter?"}], goal=None))
    run.step("requirements packet: a packet with several problems names every one of them in one refusal",
             many[0] == 1 and all(n in many[2] for n in ("goal: missing", "a change needs the owner's decisions", "open_questions[0] (id q1)", "open_questions[1] (id q2)")), many[2])

    bug = hand("Fix sign in after a password reset", BUG)
    bug_part = json_of(bug)
    run.step("requirements packet: a bug-fix packet with a reproduction and an expected behaviour needs no decision, and its OWNER DECISIONS line starts with none",
             bug[0] == 0 and bug_part["packet"] == BUG and bug_part["owner_decisions"].startswith("none: bug fix, expected behaviour: The new password signs the user in"), bug[2] or bug[1])

    line = "x" * 600
    old = run.kit("handoff", "--project", PROJECT, "--part", "Old flag part", "--decisions", line, bot=CHIEF)
    old_part = json_of(old)
    too_long = run.kit("handoff", "--project", PROJECT, "--part", "Old flag too long", "--decisions", "y" * 601, bot=CHIEF)
    both = run.kit("handoff", "--project", PROJECT, "--part", "Both flags", "--decisions", "z", "--packet", packet_file(CHANGE), bot=CHIEF)
    neither = run.kit("handoff", "--project", PROJECT, "--part", "Neither flag", bot=CHIEF)
    run.step("requirements packet: the old --decisions line still works with the 600 cap and prints one notice that the packet replaces it; 601 characters, both flags and neither flag are refused",
             old[0] == 0 and old_part["decisions"] == line and old_part["notice"].count("--packet") == 1 and "replaced by --packet" in old_part["notice"] and "packet" not in old_part
             and too_long[0] == 1 and "600 characters" in too_long[2] and both[0] == 1 and "exactly one of --packet" in both[2] and neither[0] == 1 and "exactly one of --packet" in neither[2],
             " | ".join(x[2].strip()[:90] for x in (old, too_long, both, neither)))

    chief_read = json_of(run.kit("packet", "--part", str(part["id"]), bot=CHIEF))
    bot_read = json_of(run.kit("packet", "--part", str(part["id"])))
    by_id = json_of(run.kit("packet", "--part", str(part["id"]), "--id", "d1", bot=CHIEF))
    by_text = json_of(run.kit("packet", "--part", str(part["id"]), "--question", "  only ADMINS see the export button?  "))
    open_check = json_of(run.kit("packet", "--part", str(part["id"]), "--question", "Which delimiter?", "--id", "q9"))
    no_packet = run.kit("packet", "--part", str(old_part["id"]), bot=CHIEF)
    run.step("requirements packet: the chief and the project bot read the stored packet; a question is answered when its id or normalised text matches a decision; the old line holds no packet",
             chief_read["packet"] == CHANGE and bot_read["packet"] == CHANGE and by_id["answered"] is True and by_id["decision"]["id"] == "d1"
             and by_text["answered"] is True and open_check["answered"] is False and no_packet[0] == 1 and "holds no requirements packet" in no_packet[2], json.dumps(by_text))

    answer = ("packet", "--part", str(part["id"]), "--id", "q1", "--question", QUESTION["text"], "--answer", "No, leave archived items out", *ANSWER_SOURCE)
    refused_bot = run.kit(*answer)
    stored_answer = run.kit(*answer, bot=CHIEF)
    after = json_of(stored_answer)
    asked_again = json_of(run.kit("packet", "--part", str(part["id"]), "--question", "should the export include archived items", bot=CHIEF))
    repeat = run.kit(*answer, bot=CHIEF)
    new = after.get("packet", {})
    run.step("requirements packet: only the chief stores the owner's answer, as a decision with the question's id and source; asking again finds it, and a second store is refused",
             refused_bot[0] == 1 and "only the chief of staff stores" in refused_bot[2] and stored_answer[0] == 0 and new["decisions"][1]["id"] == "q1"
             and new["decisions"][1]["source"] == {"surface": "desktop", "form_id": "f7", "who": "owner"} and new["decisions"][1]["question"] == QUESTION["text"]
             and new["decisions"][0] == CHANGE["decisions"][0] and "desktop:form:f7 by owner" in after["owner_decisions"] and asked_again["answered"] is True
             and repeat[0] == 1 and "do not ask the owner again" in repeat[2] and open_parts()[0]["packet"] == new, stored_answer[2] or repeat[2])

    (run.team / "kanban-cutover.json").write_text(json.dumps({"at": 1, "board": "default", "parts": [], "units": {}}))
    board = Board(run)

    def card_part(argv: tuple[str, ...]) -> dict:
        return json_of(run.kit(*argv, bot=CHIEF))

    made = card_part(("handoff", "--project", PROJECT, "--part", "Let admins export the catalog as CSV", "--packet", packet_file(CHANGE), "--title", "Admins can export the catalog as CSV"))
    card = board.by_key()[f"faker-kit:chief:{made.get('id')}"] if made else {}
    text = readable(card) if card else ""
    run.step("requirements packet: after the cutover the part card holds the packet in its text, the summary as the Owner decisions paragraph and the Decisions field",
             made.get("packet") == CHANGE and "Requirements packet:\n" + json.dumps(CHANGE, ensure_ascii=False, separators=(",", ":")) + "\nEnd of requirements packet." in text
             and f"**Owner decisions:** {CHANGE['summary']}" in text and f"Decisions: {CHANGE['summary']}" in card.get("body", "") and made["owner_decisions"].startswith("d1:"), text[:400])

    refused = run.kit("handoff", "--project", PROJECT, "--part", "Card refusal", "--packet", packet_file(variant(CHANGE, open_questions=[QUESTION])), bot=CHIEF)
    creates = len(board.state()["creates"])
    before = board.mutations()
    after_set = card_part(("loop", "set", str(made["id"]), "--state", "in-progress"))
    refreshed = board.by_key()[f"faker-kit:chief:{made['id']}"]
    run.step("requirements packet: a refused packet creates no card, and a later state change keeps the packet on the card",
             refused[0] == 1 and "open_questions[0]" in refused[2] and creates == len(board.state()["creates"]) and after_set["packet"] == CHANGE and board.mutations() > before
             and "Requirements packet:" in refreshed["body"] and json.dumps(CHANGE, ensure_ascii=False, separators=(",", ":")) in refreshed["body"], refused[2])

    bot_card = json_of(run.kit("packet", "--part", str(made["id"])))
    card_answer = json_of(run.kit("packet", "--part", str(made["id"]), "--id", "q1", "--question", QUESTION["text"], "--answer", "No", *ANSWER_SOURCE, bot=CHIEF))
    stored_card = board.by_key()[f"faker-kit:chief:{made['id']}"]["body"]
    again = json_of(run.kit("packet", "--part", str(made["id"]), "--question", QUESTION["text"]))
    run.step("requirements packet: after the cutover the project bot reads the packet from the card, the chief's answer is written into the card's packet section, and the bot finds it answered",
             bot_card["packet"] == CHANGE and card_answer["packet"]["decisions"][1]["id"] == "q1" and '"id":"q1"' in stored_card and again["answered"] is True
             and stored_card.count("Requirements packet:") == 1, json.dumps(again))


def requirements_packet_rules_scenario(run: Run) -> None:
    faker_kit_packet = importlib.import_module("faker_kit_packet")
    root = Path(__file__).resolve().parents[2]
    chief = (root / "hermes" / "skills" / "chief" / "SKILL.md").read_text()
    dispatch = (root / "hermes" / "skills" / "dispatch" / "SKILL.md").read_text()
    page = (root / "docs" / "reference" / "requirements-packet.md").read_text()
    chief_rules = (
        "hand the part out with `--packet`",
        "a decision with the same id or the same words (ignoring case and punctuation) means never ask the owner again; when unsure whether it is the same question, ask",
        "Ask the owner through the `clarify` form only, never as free text in chat, with options and a recommended answer, and one batched question per piece of work",
        "restate your understanding of what the owner wants, business reasons included, with the `in-your-own-words` skill",
        "then a line `Requirements packet: <the packet, as one line of JSON>` (the whole packet travels in this one message)",
        "It refuses a change packet with no decisions, with a non-empty `open_questions`, or with a decision that has no source",
    )
    dispatch_rules = (
        "copy the packet's decisions with their sources into each brief's `OWNER DECISIONS:` line",
        "a match on the question id or its normalised text means it is answered and is never asked again, and when unsure, ask",
        "An open owner question is never posted to the owner as free text: send the chief one message with the packet's `open_questions` entry",
        "post at most a one-line pointer in the owner's chat",
    )
    missing = [rule[:60] for rule in chief_rules if chief.count(rule) != 1] + [rule[:60] for rule in dispatch_rules if dispatch.count(rule) != 1]
    run.step("requirements packet: the chief and dispatch skills each carry the rule once (never re-ask, clarify form only, restate, open questions go to the chief in one message, "
             "the packet's decisions become the brief's OWNER DECISIONS line) and the chief skill names the handoff refusals", not missing, "; ".join(missing))
    uncovered = [key for key in faker_kit_packet.TOP_KEYS if f"`{key}`" not in page] + ([] if json.dumps(faker_kit_packet.EXAMPLE, indent=2, ensure_ascii=False) in page else ["the example"])
    run.step("requirements packet: the published page holds the example packet and names every field of the schema", not uncovered, ", ".join(uncovered))
