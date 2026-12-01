from __future__ import annotations

import json
from typing import NamedTuple

ACCEPTED = 202
FILTERED = "filter"
WAKE_POLLS = 3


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


def verdict(answer: int | str, event: str, filtered: bool) -> Verdict:
    if not isinstance(answer, int):
        return Verdict(False, f"no answer ({answer})")
    if answer == ACCEPTED:
        return Verdict(True, "accepted")
    if not 200 <= answer < 300:
        return Verdict(False, f"answered {answer}")
    reply = reply_of(answer)
    status, reason = reply.get("status"), reply.get("reason")
    if status == "ignored" and reason == FILTERED:
        return Verdict(filtered, "the route's filter did not match the probe" if filtered else "a filter the kit's route does not have dropped it")
    if status == "ignored" and not reason:
        return Verdict(False, f"the loaded route does not list {event}")
    if status == "duplicate":
        return Verdict(False, "the gateway took the probe for a repeated delivery")
    if status == "ignored":
        return Verdict(False, f"the route's {reason} dropped it")
    return Verdict(False, f"answered {answer}, not {ACCEPTED} (the gateway starts no run on it)")


def stale_events(events: dict[str, str]) -> bool:
    return any(state.startswith("ignored: the loaded route does not list") for state in events.values())
