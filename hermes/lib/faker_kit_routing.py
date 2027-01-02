from __future__ import annotations

import re
from dataclasses import dataclass

from faker_kit_launch import DEFAULT_BACKEND
from faker_kit_pickup import ACP_BACKEND, T3CODE_BACKEND

MAC_TEST_YES = "Swift, Xcode, macOS or iOS UI, device or screen behaviour, anything verified by running the app"
MAC_TEST_NO = "Python, web, API, tests, docs, CI, scripts"
MAC_TEST_RULE = f"yes means {MAC_TEST_YES}; no means {MAC_TEST_NO}"
NEEDS_MAC_TEST_FORMAT = (
    "the brief needs one line `NEEDS-MAC-TEST: yes <reason>` or `NEEDS-MAC-TEST: no <reason>` (the word yes or no, then a short reason); "
    f"{MAC_TEST_RULE}. yes runs the unit on T3 Code on the owner's Mac, no on Claude Code cloud. "
    'Examples: "NEEDS-MAC-TEST: no docs only" and "NEEDS-MAC-TEST: yes SwiftUI settings screen"'
)
LOCAL_AGENT_LINE = re.compile(r"^LOCAL-AGENT:[ \t]*(.*?)[ \t]*$", re.M)
LOCAL_AGENT = re.compile(r"\A[a-z0-9][a-z0-9-]{0,31}\Z")
LOCAL_AGENT_FORMAT = "a brief for a local agent has one line `LOCAL-AGENT: <name>`, such as `LOCAL-AGENT: codex`, and only when the owner asked for a local agent"
NEEDS_MAC_TEST_LINE = re.compile(r"^NEEDS-MAC-TEST:[ \t]*(.*?)[ \t]*$", re.M)
ANSWER = re.compile(r"(yes|no)\b[ \t]*(.*)\Z", re.I)
DELIVERABLE_REVIEW = re.compile(r"^DELIVERABLE:[ \t]*review\b.*$", re.M | re.I)
CHANGES_LINE = re.compile(r"^CHANGES:[ \t]*(.*?)[ \t]*$", re.M)
REPOSITORY_CHANGE = re.compile(r"(?i:repository)[ \t]*:[ \t]*\S")
OWNER_DECISIONS_LINE = re.compile(r"^OWNER DECISIONS:[ \t]*(\S.*?)[ \t]*$", re.M)
BACKEND_PLACE = {DEFAULT_BACKEND: "Claude Code cloud", T3CODE_BACKEND: "T3 Code on the owner's Mac", ACP_BACKEND: "a local agent on this machine"}
NO_REASON = "no reason given"
REVIEW_REASON = "DELIVERABLE: review runs read-only on T3 Code"


@dataclass(frozen=True)
class Route:
    backend: str
    reason: str
    notices: tuple[str, ...] = ()
    agent: str = ""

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


def is_review_brief(text: str) -> bool:
    return DELIVERABLE_REVIEW.search(text) is not None


def local_agent_problem(text: str) -> str | None:
    found = LOCAL_AGENT_LINE.findall(text)
    return None if not found or (len(found) == 1 and LOCAL_AGENT.match(found[0])) else f"{LOCAL_AGENT_FORMAT} (found {len(found)}); nothing was launched anywhere else"


def route_brief(text: str, forced: str | None) -> Route:
    asked = LOCAL_AGENT_LINE.findall(text)
    kept_off = (f"LOCAL-AGENT: {shown(asked[0])} ignored: this brief runs on {BACKEND_PLACE[T3CODE_BACKEND]}",) if asked else ()
    if is_review_brief(text):
        return Route(T3CODE_BACKEND, REVIEW_REASON, kept_off)
    answer, reason, notes = line_choice(NEEDS_MAC_TEST_LINE.findall(text))
    chosen = T3CODE_BACKEND if answer == "yes" else DEFAULT_BACKEND
    if asked and chosen == T3CODE_BACKEND:
        notes += kept_off
    elif asked:
        chosen, reason, notes = ACP_BACKEND, f"LOCAL-AGENT: {shown(asked[0])}", ()
    if forced is not None and forced != chosen:
        notes += (f"--backend {forced} ignored: {reason} runs the unit on {BACKEND_PLACE[chosen]}; the brief's line decides the backend",)
    return Route(chosen, reason, notes, asked[0] if chosen == ACP_BACKEND else "")
