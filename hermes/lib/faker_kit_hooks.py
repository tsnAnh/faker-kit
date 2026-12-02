from __future__ import annotations

import json
from typing import NamedTuple

ACCEPTED = 202
FILTERED = "filter"
NOT_LISTED = "the loaded route does not list"
NOT_FILTERED = "the loaded route has no probe filter, so the probe started a run"
NOT_CURRENT = "the loaded route is not the kit's current definition, so no probe was sent"
EVENT_LAYERS = ("github", "gateway", "public")
RESTART_STEP = "the owner runs `faker-kit gateway restart`, then `faker-kit refresh`"


class Answered(int):
    body: str

    def __new__(cls, status: int, body: str = "") -> Answered:
        self = super().__new__(cls, status)
        self.body = body
        return self


class Verdict(NamedTuple):
    accepted: bool
    why: str


def reply_of(answer: int | str) -> dict:
    try:
        reply = json.loads(getattr(answer, "body", "") or "{}")
    except ValueError:
        return {}
    return reply if isinstance(reply, dict) else {}


def verdict(answer: int | str, event: str) -> Verdict:
    if not isinstance(answer, int):
        return Verdict(False, f"no answer ({answer})")
    if answer == ACCEPTED:
        return Verdict(False, NOT_FILTERED)
    if not 200 <= answer < 300:
        return Verdict(False, f"answered {answer}")
    reply = reply_of(answer)
    status, reason = reply.get("status"), reply.get("reason")
    if status == "ignored" and reason == FILTERED:
        return Verdict(True, "the route's filter dropped the probe")
    if status == "ignored" and not reason:
        return Verdict(False, f"{NOT_LISTED} {event}")
    if status == "duplicate":
        return Verdict(False, "the gateway took the probe for a repeated delivery")
    if status == "ignored":
        return Verdict(False, f"the route's {reason} dropped it")
    return Verdict(False, f"answered {answer}, not a filtered probe (the gateway starts no run on it)")


def identity_verdict(answer: int | str, event: str) -> Verdict:
    judged = verdict(answer, event)
    return Verdict(False, NOT_CURRENT) if judged.why.startswith(NOT_LISTED) else judged


def stale_state(state: str) -> bool:
    return state.startswith((f"ignored: {NOT_LISTED}", f"ignored: {NOT_FILTERED}", f"ignored: {NOT_CURRENT}"))


def stale_events(events: dict[str, str]) -> bool:
    return any(stale_state(state) for state in events.values())


def repair_step(line: str) -> str:
    if NOT_LISTED in line or NOT_CURRENT in line:
        return f"step left: {RESTART_STEP}"
    if line.startswith("wake:"):
        return "step left: `faker-kit refresh` registers the job once and re-verifies"
    return "step left: fix the cause above, then `faker-kit refresh` re-verifies"
