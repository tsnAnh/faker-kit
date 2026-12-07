from __future__ import annotations

import re
from dataclasses import dataclass

from faker_kit_launch import DEFAULT_BACKEND
from faker_kit_pickup import T3CODE_BACKEND

MAC_TEST_YES = "Swift, Xcode, macOS or iOS UI, device or screen behaviour, anything verified by running the app"
MAC_TEST_NO = "Python, web, API, tests, docs, CI, scripts"
MAC_TEST_RULE = f"yes means {MAC_TEST_YES}; no means {MAC_TEST_NO}"
NEEDS_MAC_TEST_FORMAT = (
    "the brief needs one line `NEEDS-MAC-TEST: yes <reason>` or `NEEDS-MAC-TEST: no <reason>` (the word yes or no, then a short reason); "
    f"{MAC_TEST_RULE}. yes runs the unit on T3 Code on the owner's Mac, no on Claude Code cloud. "
    'Examples: "NEEDS-MAC-TEST: no docs only" and "NEEDS-MAC-TEST: yes SwiftUI settings screen"; '
    "a read-only triage brief is named incident-<key>.md and needs no line"
)
NEEDS_MAC_TEST_LINE = re.compile(r"^NEEDS-MAC-TEST:[ \t]*(.*?)[ \t]*$", re.M)
ANSWER = re.compile(r"(yes|no)\b[ \t]*(.*)\Z", re.I)
CHANGES_LINE = re.compile(r"^CHANGES:[ \t]*(.*?)[ \t]*$", re.M)
OPS_CHANGES = re.compile(r"none\b", re.I)
OWNER_DECISIONS_VALUE = re.compile(r"^OWNER DECISIONS:[ \t]*(.*?)[ \t]*$", re.M)
NO_DECISION = re.compile(r"none\b", re.I)
OPS_NEEDS = ("`CHANGES: none: <reason>` and an `OWNER DECISIONS:` line that is not none (the owner approved the ops task in words); "
             "it opens no pull request, runs on the backend the NEEDS-MAC-TEST line picks, and closes verified on its report")
BACKEND_PLACE = {DEFAULT_BACKEND: "Claude Code cloud", T3CODE_BACKEND: "T3 Code on the owner's Mac"}
NO_REASON = "no reason given"


@dataclass(frozen=True)
class Route:
    backend: str
    reason: str
    notices: tuple[str, ...] = ()

    @property
    def line(self) -> str:
        return f"backend: {self.backend} ({self.reason})"


def shown(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", text)[:80]


def line_choice(lines: list[str]) -> tuple[str, str, tuple[str, ...]]:
    notes: list[str] = []
    if len(lines) > 1:
        notes.append(f"the brief has {len(lines)} NEEDS-MAC-TEST: lines; the first decides")
    answer = ANSWER.match(lines[0]) if lines else None
    if answer is None:
        found = f"found: NEEDS-MAC-TEST: {shown(lines[0])}" if lines else "found: no NEEDS-MAC-TEST: line"
        notes.append(f"{found}; launched as no (Claude Code cloud); to run on the Mac, {NEEDS_MAC_TEST_FORMAT}")
        return "no", "NEEDS-MAC-TEST line missing or not yes or no, assumed no", tuple(notes)
    return answer.group(1).lower(), f"NEEDS-MAC-TEST: {answer.group(1).lower()}, {shown(answer.group(2)) or NO_REASON}", tuple(notes)


def ops_gaps(text: str) -> tuple[str, ...]:
    declared = CHANGES_LINE.search(text)
    decided = OWNER_DECISIONS_VALUE.search(text)
    gaps = (
        ("`CHANGES: none: <reason>`", declared is None or not OPS_CHANGES.match(declared.group(1))),
        ("an `OWNER DECISIONS:` line that is not none", decided is None or not decided.group(1) or bool(NO_DECISION.match(decided.group(1)))),
    )
    return tuple(name for name, missing in gaps if missing)


def is_ops_brief(text: str) -> bool:
    return not ops_gaps(text)


def route_brief(text: str, triage: bool, forced: str | None) -> Route:
    if triage:
        return Route(forced or DEFAULT_BACKEND, f"incident brief, {'--backend ' + forced if forced else 'the default'}")
    answer, reason, notes = line_choice(NEEDS_MAC_TEST_LINE.findall(text))
    chosen = T3CODE_BACKEND if answer == "yes" else DEFAULT_BACKEND
    if forced is not None and forced != chosen:
        notes += (f"--backend {forced} ignored: {reason} runs the unit on {BACKEND_PLACE[chosen]}; the brief's line decides the backend",)
    return Route(chosen, reason, notes)
