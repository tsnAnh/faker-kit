from __future__ import annotations

import re
from dataclasses import dataclass

from faker_kit_routing import CHANGES_LINE, REPOSITORY_CHANGE

REVIEW_KIND = "review"
REVIEW_MODES = {"runtimeMode": "approval-required", "interactionMode": "plan"}
REVIEW_REF_LINE = re.compile(r"^REVIEW-REF:[ \t]*(\S+)[ \t]*$", re.M)
REVIEW_FOOTER = (
    "\nReview rule: this unit is a read-only review. Do not edit files, commit, push, open or comment on a pull request, message another thread, "
    "or run anything that changes state, and never ask for an approval to do so. Never read or print a secret. "
    "End with the findings in your final message, each with its file, line and severity, or `no findings`.\n"
)
REVIEW_WITH_CHANGE = "a review changes nothing and opens no pull request: delete the `CHANGES: repository:` line, or `DELIVERABLE: review` if the unit changes the repository"
REVIEW_HANDOFF = (
    "review unit: run the printed read_back; when the thread's turn ends, read its findings with mcp__t3code__t3_thread_read and return them to whoever asked, "
    "on the surface the request came from, then record them with printf '%s' \"<findings in short>\" | faker-kit loop close <unit> --as verified --evidence -; "
    "they are never a pull request or a pull request comment"
)


@dataclass(frozen=True)
class Review:
    ref: str | None


def review_of(brief: str) -> Review:
    found = REVIEW_REF_LINE.search(brief)
    return Review(found.group(1) if found else None)


def review_problem(brief: str) -> str | None:
    return REVIEW_WITH_CHANGE if any(REPOSITORY_CHANGE.match(line) for line in CHANGES_LINE.findall(brief)) else None
