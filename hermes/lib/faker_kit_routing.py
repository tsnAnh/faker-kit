from __future__ import annotations

import re
from dataclasses import dataclass

from faker_kit_gh import Refused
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
ANSWER = re.compile(r"(yes|no)(?:[ \t]+(\S.*))?\Z", re.I)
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


def corrected(found: str) -> str:
    return (f"{NEEDS_MAC_TEST_FORMAT}; {found}; add exactly one of these lines to the brief: `NEEDS-MAC-TEST: no <short reason>` to run on Claude Code cloud, "
            "or `NEEDS-MAC-TEST: yes <short reason>` to run on the Mac")


def line_choice(lines: list[str]) -> tuple[str, str, tuple[str, ...]]:
    if not lines:
        raise Refused(corrected("found: no NEEDS-MAC-TEST: line"))
    answers = [ANSWER.match(line) for line in lines]
    if any(answer is None for answer in answers):
        bad = next(line for line, answer in zip(lines, answers, strict=True) if answer is None)
        raise Refused(corrected(f"found: NEEDS-MAC-TEST: {shown(bad)}"))
    first = answers[0]
    assert first is not None
    kinds = {answer.group(1).lower() for answer in answers if answer is not None}
    if len(kinds) > 1:
        raise Refused(f"{NEEDS_MAC_TEST_FORMAT}; found {len(lines)} NEEDS-MAC-TEST: lines that disagree, keep one")
    kind = first.group(1).lower()
    notes = (f"the brief has {len(lines)} NEEDS-MAC-TEST: lines that agree; the first is used",) if len(lines) > 1 else ()
    return kind, f"NEEDS-MAC-TEST: {kind}, {shown(first.group(2) or '') or NO_REASON}", notes


def route_brief(text: str, triage: bool, forced: str | None) -> Route:
    if triage:
        return Route(forced or DEFAULT_BACKEND, f"incident brief, {'--backend ' + forced if forced else 'the default'}")
    answer, reason, notes = line_choice(NEEDS_MAC_TEST_LINE.findall(text))
    chosen = T3CODE_BACKEND if answer == "yes" else DEFAULT_BACKEND
    if forced is not None and forced != chosen:
        notes += (f"--backend {forced} ignored: {reason} runs the unit on {BACKEND_PLACE[chosen]}; the brief's line decides the backend",)
    return Route(chosen, reason, notes)
