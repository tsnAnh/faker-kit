from __future__ import annotations

import re
from dataclasses import dataclass

from faker_kit_gh import Refused
from faker_kit_launch import DEFAULT_BACKEND
from faker_kit_t3code import BACKEND as T3CODE_BACKEND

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
ANSWER = re.compile(r"(yes|no)[ \t]+(\S.*)\Z", re.I)
BACKEND_PLACE = {DEFAULT_BACKEND: "Claude Code cloud", T3CODE_BACKEND: "T3 Code on the owner's Mac"}


@dataclass(frozen=True)
class Route:
    backend: str
    reason: str

    @property
    def line(self) -> str:
        return f"backend: {self.backend} ({self.reason})"


def shown(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", text)[:80]


def route_brief(text: str, triage: bool, forced: str | None) -> Route:
    if triage:
        return Route(forced or DEFAULT_BACKEND, f"incident brief, {'--backend ' + forced if forced else 'the default'}")
    lines = NEEDS_MAC_TEST_LINE.findall(text)
    if len(lines) > 1:
        raise Refused(f"{NEEDS_MAC_TEST_FORMAT}; found {len(lines)} NEEDS-MAC-TEST: lines, keep one")
    if not lines:
        raise Refused(f"{NEEDS_MAC_TEST_FORMAT}; found: no NEEDS-MAC-TEST: line")
    answer = ANSWER.match(lines[0])
    if answer is None:
        raise Refused(f"{NEEDS_MAC_TEST_FORMAT}; found: NEEDS-MAC-TEST: {shown(lines[0])}")
    wants_mac = answer.group(1).lower() == "yes"
    chosen = T3CODE_BACKEND if wants_mac else DEFAULT_BACKEND
    reason = f"NEEDS-MAC-TEST: {answer.group(1).lower()}, {shown(answer.group(2))}"
    if forced is not None and forced != chosen:
        raise Refused(f"the brief says {reason}, which runs the unit on {BACKEND_PLACE[chosen]}, but --backend {forced} asks for {BACKEND_PLACE[forced]}; "
                      f"nothing started, because the brief's line decides the backend: drop --backend {forced}, "
                      f"or if this unit needs {'no ' if wants_mac else 'a '}Mac test, change the line to `NEEDS-MAC-TEST: {'no' if wants_mac else 'yes'} <reason>`")
    return Route(chosen, reason)
