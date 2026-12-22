from __future__ import annotations

import re

from faker_kit_card_watch import ENDED_THREADS
from faker_kit_gh import scrub
from faker_kit_kanban import Card, Kanban, KanbanError
from faker_kit_reports import OPS_FIELD
from faker_kit_review import REVIEW_KIND
from faker_kit_text import refresh

THREAD_STATES = ("running", *ENDED_THREADS)
THREAD_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,99}\Z")
USAGE = "faker-kit loop thread <unit-id> --state running|completed|failed|interrupted [--thread <threadId>]"
NEEDS_VERDICT = ("thread completed, no PR: needs a verdict; read the thread, then faker-kit loop close <unit> --reason \"<what it delivered>\" --as folded, "
                 "or launch a follow-up unit with faker-kit loop unit <new-id> --title \"<phrase>\"")
NEEDS_REPORT = ("session finished, no PR (an ops unit closes on its report, a mockup unit on its final message with the HTML): read what it reported, "
                "then printf '%s' \"<what changed and the evidence it verified with: logs, a check result; a mockup's final message>\" | "
                "faker-kit loop close <unit> --as verified --evidence -")
NEEDS_DECISION = ("thread {state}: needs a decision; replace it once yourself with faker-kit loop close <unit> --as superseded --reason \"thread {state}\" and a new unit, "
                  "or tell the owner when it was already a replacement")


def verdict_for(card: Card) -> str:
    return NEEDS_REPORT if card.header is not None and card.header.fields.get(OPS_FIELD) else NEEDS_VERDICT


def record(kanban: Kanban, card: Card, state: str, thread: str | None, repo: str, now: float) -> Card:
    header = card.header
    assert header is not None
    changes: dict[str, str | None] = {"Thread-state": state, **({"Thread": thread} if thread else {})}
    if header.fields.get(OPS_FIELD) == REVIEW_KIND:
        changes["Updated"] = str(float(now))
    kanban.edit_body_if_changed(card.id, refresh(header.with_fields(changes), card.title, repo), header)
    fresh = kanban.find_card(card.key or "")
    return fresh if fresh is not None and fresh.header is not None else card


def park(kanban: Kanban, card: Card, reason: str) -> dict[str, str]:
    try:
        kanban.schedule(card.id, f"Status: {reason}")
    except KanbanError as err:
        kanban.block(card.id, reason)
        return {"parked": "blocked", "schedule_unavailable": scrub(str(err))[:100]}
    return {"parked": "scheduled"}
