from __future__ import annotations

import math
from dataclasses import dataclass

from faker_kit_kanban import Card
from faker_kit_liveness import stamp_of, stamp_time
from faker_kit_sign_ins import needs_first_run_setup, needs_sign_in

KIT_OWNED = True

FAILED_FIELD, WAITS_FIELD = "Launch-failed", "Launch-waits"
AGAIN_SECONDS = (15 * 60, 30 * 60, 3600, 2 * 3600, 4 * 3600)
OWNER_HEARS_SECONDS = 30 * 60


@dataclass(frozen=True)
class FailedLaunch:
    at: float
    since: float
    tries: int
    reason: str

    @property
    def again_at(self) -> float:
        if self.paused:
            return math.inf
        return self.at + AGAIN_SECONDS[min(self.tries, len(AGAIN_SECONDS)) - 1]

    @property
    def paused(self) -> bool:
        return needs_first_run_setup(self.reason)

    @property
    def needs_sign_in(self) -> bool:
        return needs_sign_in(self.reason)

    def owner_hears(self, now: float) -> bool:
        return self.paused or self.needs_sign_in or now - self.since >= OWNER_HEARS_SECONDS


def waits_after(fields: dict[str, str], now: float) -> str:
    since, _, tries = fields.get(WAITS_FIELD, "").partition(" ")
    return f"{since} {int(tries) + 1}" if stamp_time(since) is not None and tries.isdecimal() else f"{stamp_of(now)} 1"


def failed_launch(card: Card) -> FailedLaunch | None:
    fields = card.header.fields if card.header else {}
    failed, _, reason = fields.get(FAILED_FIELD, "").partition(" ")
    at = stamp_time(failed)
    if at is None or card.archived or card.status != "ready" or fields.get("Run"):
        return None
    since, _, tries = fields.get(WAITS_FIELD, "").partition(" ")
    return FailedLaunch(at, stamp_time(since) or at, max(int(tries), 1) if tries.isdecimal() else 1, reason)
