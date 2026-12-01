from __future__ import annotations

import re

from faker_kit_card_watch import ENDED_THREADS
from faker_kit_gh import scrub
from faker_kit_kanban import Card, Kanban, KanbanError
from faker_kit_text import refresh

THREAD_STATES = ("running", *ENDED_THREADS)
THREAD_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,99}\Z")
USAGE = "faker-kit loop thread <unit-id> --state running|completed|failed|interrupted [--thread <threadId>]"
NEEDS_VERDICT = ("thread completed, no PR: needs a verdict; read the thread, then faker-kit loop close <unit> --reason \"<what it delivered>\" --as folded; "
                 "whether a follow-up unit is started is the owner's decision")
NEEDS_DECISION = ("thread {state}: needs a decision; the owner decides whether to replace it (a second paid session): record the decision, then "
                  "faker-kit loop close <unit> --as superseded (replace) or --as abandoned (drop) --reason \"<the owner's decision>\"")


def record(kanban: Kanban, card: Card, state: str, thread: str | None, repo: str) -> Card:
    header = card.header
    assert header is not None
    changes: dict[str, str | None] = {"Thread-state": state, **({"Thread": thread} if thread else {})}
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
