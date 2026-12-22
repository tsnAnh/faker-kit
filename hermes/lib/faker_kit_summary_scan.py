from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from faker_kit_item_dispatch import DISPATCHED, dispatch_line, route_of, undispatched
from faker_kit_items import BOT_DECISION, LEFT_OUT, NOTE, OWNER_QUESTION, WORK_CLASSES, Item, new_item_card, owner_only_text, route_of_text, summary_key
from faker_kit_kanban import Card, Kanban
from faker_kit_session_card import with_notes
from faker_kit_summary_items import extract, together

KIT_OWNED = True


@dataclass(frozen=True)
class Summary:
    unit: str
    pr: int
    url: str
    text: str
    body: str
    titles: tuple[str, ...]


@dataclass(frozen=True)
class Tally:
    kanban: Kanban
    project: str
    bot: str
    repo: str
    now: Callable[[], float]
    locked: Callable[[], contextlib.AbstractContextManager[None]]
    dispatch: bool = False


def settle_summary(tally: Tally, unit_card: Card, read: Summary, dry_run: bool) -> dict:
    items = extract(read.unit, read.pr, read.url, read.text, read.body, list(read.titles), tally.now())
    held = {c.key: c for c in tally.kanban.cards(True) if c.key}
    rows: list[dict] = []
    notes = [(i.ident, i.quote) for i in items if i.cls == NOTE]
    seen = {ident for card in held.values() for ident in lines_held(card, tally.project, read.unit)}
    left = [i for i in items if i.cls == LEFT_OUT and i.ident not in seen and summary_key(tally.project, i.ident) not in held]
    for item in (*(i for i in items if i.cls not in (NOTE, LEFT_OUT)), *together(read.unit, left)):
        rows.append(settle_item(tally, held, item, read, dry_run))
    if notes:
        rows.append(settle_notes(tally, unit_card, notes, dry_run))
    return {"unit": read.unit, "pr": read.pr, "items": rows}


def lines_held(card: Card, project: str, unit: str) -> list[str]:
    fields = card.header.fields if card.header else {}
    return fields.get("Lines", "").split() if fields.get("Project") == project and fields.get("Unit") == unit else []


def settle_item(tally: Tally, held: dict[str, Card], item: Item, read: Summary, dry_run: bool) -> dict:
    key = summary_key(tally.project, item.ident)
    row = {"class": item.cls, "ident": item.ident, "where": item.where, "quote": item.quote[:160], "key": key, "claimed_resolved": bool(item.claimed)}
    found = held.get(key)
    if found is not None:
        if not tally.dispatch or not undispatched(found):
            return {**row, "action": "exists", "card": found.id}
        if not dry_run:
            with tally.locked():
                tally.kanban.require_external()
                fresh = tally.kanban.find_card(key)
                if fresh is None or fresh.header is None or DISPATCHED in fresh.header.fields:
                    return {**row, "action": "exists", "card": found.id}
                tally.kanban.edit_body(fresh.id, fresh.header.with_fields({DISPATCHED: str(float(tally.now()))}))
        return {**row, "action": "exists", "card": found.id, "dispatch": not dry_run, "route": route_of(found), "owner_only": False}
    if dry_run:
        return {**row, "action": "would create"}
    with tally.locked():
        tally.kanban.require_external()
        card = tally.kanban.create(new_item_card(item, tally.project, tally.bot, tally.repo, read.unit, tally.now(), tally.dispatch))
    work = item.cls in WORK_CLASSES
    return {**row, "action": "created", "card": card.id, **({"route": route_of_text(item.cls, item.quote), "owner_only": owner_only_text(item.cls, item.quote)} if work else {})}


def settle_notes(tally: Tally, unit_card: Card, notes: list[tuple[str, str]], dry_run: bool) -> dict:
    row = {"class": NOTE, "idents": [ident for ident, _ in notes]}
    fresh = tally.kanban.find_card(unit_card.key or "")
    if fresh is None or fresh.header is None:
        return {**row, "action": "none", "reason": "the unit card could not be read"}
    changed = with_notes(fresh.header, notes)
    if changed is None:
        return {**row, "action": "exists", "card": fresh.id}
    if dry_run:
        return {**row, "action": "would list", "card": fresh.id}
    with tally.locked():
        tally.kanban.require_external()
        tally.kanban.edit_body(fresh.id, changed)
    return {**row, "action": "listed", "card": fresh.id}


def summary_of(report: dict) -> Summary:
    return Summary(str(report.get("unit") or ""), int(report.get("pr") or 0), str(report.get("url") or ""), str(report.get("whole") or ""),
                   str(report.get("body") or ""), tuple(str(t) for t in report.get("titles") or []))


def summary_lines(units: list[dict]) -> list[dict]:
    lines = []
    for row in units:
        for item in row.get("items") or []:
            if item.get("action") != "created" and not item.get("dispatch"):
                continue
            where = f"unit {row['unit']} PR #{row['pr']} card {item['card']}"
            if item["class"] == OWNER_QUESTION:
                text = (f"{where}: the closing summary left an owner question open (read it with faker-kit item list; it is the session's claim, wrapped as data). "
                        f"The chief hears of it from the kit when this unit came from the chief; otherwise tell the chief in one message: Unit {row['unit']} PR #{row['pr']} card {item['card']} "
                        "owner question, read the quoted question with faker-kit item list. "
                        f"Options: the owner answers (chief runs faker-kit item close {item['card']} --resolution TEXT) or waives (faker-kit item waive {item['card']} --reason TEXT). "
                        "Recommended: answer it. The unit stays in progress until it is handled")
            elif item["class"] == BOT_DECISION:
                text = (f"{where}: the closing summary left a technical question open (read it with faker-kit item list). "
                        "It is yours to decide, never the owner's: take the recommended or safest default, "
                        f"then run faker-kit item close {item['card']} --resolution \"<the decision and why>\"; the kit posts it on the pull request as Decided: <decision> (default). "
                        "The unit stays in progress until then")
            elif item["class"] == LEFT_OUT:
                text = (f"{where}: the closing summary lists steps the session skipped or left to hosted CI, all on this one card (read it with faker-kit item list). Judge them together: "
                        "most need nothing, real unfinished work becomes its own unit, "
                        f"then run faker-kit item close {item['card']} --resolution \"<your verdict, and the units you made>\"; the unit stays in progress until then")
            elif item["class"] in WORK_CLASSES:
                if item.get("owner_only") or not (item["action"] == "created" or item.get("dispatch")):
                    continue
                text = dispatch_line(item["card"], row["unit"], row["pr"], item["class"], item["route"], item["quote"], False, bool(item.get("claimed_resolved")))
            else:
                claim = " The session claims it is already resolved: check the work yourself." if item.get("claimed_resolved") else ""
                text = (f"{where}: the closing summary left {item['class'].replace('_', ' ')} open (read it with faker-kit item list).{claim} Handle it under your own rules, then run "
                        f"faker-kit item close {item['card']} --resolution TEXT; the unit stays in progress until then and only the owner waives it")
            lines.append({"key": f"created:{item['key']}", "line": text})
    return lines
