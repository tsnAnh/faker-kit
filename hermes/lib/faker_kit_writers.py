from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from faker_kit_attempts import predecessors, pushed_branch
from faker_kit_card_watch import launch_started, launching, live_unit, open_card, session_of, stale_launch
from faker_kit_kanban import Card
from faker_kit_text import pull_numbers

WRITES_FIELD = "Writes"
FENCED_FIELD = "Fenced"
SECOND_FIELD = "Second-writer"
SUPERSEDED_HISTORY = "closed superseded"


@dataclass(frozen=True)
class DoubleWriter:
    branch: str
    kept: Card
    second: Card


def branches_of(card: Card, heads: Mapping[int, str]) -> set[str]:
    header = card.header
    if header is None:
        return set()
    found = {name for name in header.fields.get(WRITES_FIELD, "").split(",") if name}
    pushed = pushed_branch(header)
    if pushed:
        found.add(pushed.rpartition("@")[0])
    found |= {heads[number] for number in pull_numbers(header) if number in heads}
    return found


def fenced(card: Card) -> bool:
    header = card.header
    return header is not None and (FENCED_FIELD in header.fields or any(name == "History" and value.startswith(SUPERSEDED_HISTORY) for name, value in header.repeated))


def live_writer(card: Card, now: float) -> bool:
    if card.header is None or not open_card(card) or fenced(card):
        return False
    if launching(card):
        return not stale_launch(card, now)
    return live_unit(card, {}) is not None


def link_of(card: Card) -> str | None:
    header = card.header
    if header is None:
        return None
    links = header.lines("Session")
    return links[-1] if links else session_of(header)


def shown_link(card: Card) -> str:
    return link_of(card) or "no session link yet (a launch is in progress)"


def unit_cards(cards: list[Card], project: str) -> list[Card]:
    return [c for c in cards if c.header is not None and c.header.fields.get("Kind") == "unit" and c.header.fields.get("Project") == project]


def writers_of(cards: list[Card], project: str, branches: Collection[str], heads: Mapping[int, str], now: float, skip: Collection[str] = ()) -> list[Card]:
    wanted = set(branches)
    return [c for c in unit_cards(cards, project) if c.slug not in skip and live_writer(c, now) and wanted & branches_of(c, heads)]


def refusal(unit: str, branches: Collection[str], cards: list[Card], project: str, heads: Mapping[int, str], now: float) -> str | None:
    if not branches:
        return None
    mine = {c.slug for c in unit_cards(cards, project)}
    skip = {unit, *predecessors(unit, mine)}
    for card in writers_of(cards, project, branches, heads, now, skip):
        shared = sorted(set(branches) & branches_of(card, heads))
        return (f"branch {', '.join(shared)} already has a live writer: unit {card.slug} (card {card.id}), session {shown_link(card)}; no second session was launched. "
                f"Steer that session with faker-kit session steer {card.slug}, or replace it: faker-kit loop close {card.slug} --as superseded --reason <why>, "
                f"faker-kit loop unit {card.slug}-2 --title <what changes>, then launch it (a replacement fences the old session first)")
    return None


def predecessor_cards(unit: str, cards: list[Card], project: str) -> list[Card]:
    held = {c.slug: c for c in unit_cards(cards, project)}
    return [held[name] for name in predecessors(unit, held)]


def steer_refusal(card: Card, cards: list[Card], project: str, heads: Mapping[int, str], now: float) -> str | None:
    header = card.header
    if header is None:
        return None
    if SECOND_FIELD in header.fields or fenced(card):
        branch = header.fields.get(SECOND_FIELD, "").split(" ")[0] or header.fields.get(WRITES_FIELD, "")
        keeper = writers_of(cards, project, branches_of(card, heads), heads, now, {card.slug})
        why = "is superseded and fenced" if fenced(card) else "is a second writer on its branch"
        link = f"; the live writer is unit {keeper[0].slug}, session {shown_link(keeper[0])}" if keeper else ""
        return f"unit {card.slug} {why} (branch {branch or 'unknown'}), so nothing was sent{link}"
    shared = branches_of(card, heads)
    older = [c for c in writers_of(cards, project, shared, heads, now, {card.slug}) if (launch_started(c) or 0.0) < (launch_started(card) or float("inf"))]
    if older and live_writer(card, now):
        return (f"branch {', '.join(sorted(shared & branches_of(older[0], heads)))} has an older live writer, unit {older[0].slug}, session {shown_link(older[0])}; "
                f"nothing was sent to unit {card.slug}'s session")
    return None


def double_writers(cards: list[Card], project: str, heads: Mapping[int, str], now: float) -> list[DoubleWriter]:
    live = [c for c in unit_cards(cards, project) if live_writer(c, now)]
    by_branch: dict[str, list[Card]] = {}
    for card in live:
        for branch in sorted(branches_of(card, heads)):
            by_branch.setdefault(branch, []).append(card)
    found: list[DoubleWriter] = []
    for branch, group in sorted(by_branch.items()):
        ranked = sorted(group, key=lambda c: (launch_started(c) if launch_started(c) is not None else float("inf"), c.id))
        found.extend(DoubleWriter(branch, ranked[0], second) for second in ranked[1:])
    return found


def second_line(found: DoubleWriter) -> str:
    return f"{found.branch} {found.kept.slug}"


def second_sentence(project: str, found: DoubleWriter) -> str:
    return (f"faker-kit session: two live sessions write branch {found.branch} of {project}: unit {found.second.slug} (session {shown_link(found.second)}) "
            f"and the older unit {found.kept.slug} (session {shown_link(found.kept)}); the older session stays the writer, the pull request is not blocked, "
            f"and unit {found.second.slug} is no longer steered")
