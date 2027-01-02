#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from pathlib import Path

from faker_kit import Kit
from faker_kit_acp import Job, read_job
from faker_kit_acp_session import Session
from faker_kit_andon import LABEL
from faker_kit_card_watch import open_card
from faker_kit_gh import Gh, Refused
from faker_kit_kanban import KanbanError
from faker_kit_reports import NONCE_FIELD, SessionReports


def reason_to_stop(kit: Kit, job: Job, gh: Gh) -> str | None:
    cord = kit.cord(job.bot)
    if cord is not None:
        return cord.describe()
    try:
        bot = kit.policy().bot(job.bot)
        kit.kanban(bot).refresh()
        card = kit.unit_card(bot, job.unit)[1]
    except KanbanError as err:
        raise Refused(f"the unit card could not be read: {err}") from err
    if card is None or card.header is None or not open_card(card) or card.header.fields.get(NONCE_FIELD) != job.nonce:
        return "the unit card was closed or holds another launch"
    raised = gh.pages(f"repos/{job.repo}/issues", {"labels": LABEL, "state": "open"})
    return f"an open {LABEL} issue stops the line" if raised else None


def main(argv: list[str]) -> int:
    job = read_job(Path(argv[0]))
    os.set_inheritable(int(argv[1]), False)
    kit = Kit()
    gh = Gh(kit.home, job.bot, job.repo, kit.run)
    return Session(job, SessionReports(kit.home, job.bot, kit.now), gh, lambda: reason_to_stop(kit, job, gh)).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
