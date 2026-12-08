from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from faker_kit_card_watch import session_of
from faker_kit_cloud import SESSION_ID, CloudError, SessionArchived, SessionFenced
from faker_kit_gh import Gh, Refused
from faker_kit_items import (
    CHANGES_REQUESTED,
    CLASS_WORDS,
    COMMENT_OPEN,
    SOURCE_REVIEW,
    THREAD_UNRESOLVED,
    WAIVED,
    Item,
    card_twin,
    is_item,
    item_key,
    item_twin,
    new_item_card,
    open_item,
    outlives_merge,
    steer_message,
    steer_record,
    with_close,
    with_steer,
)
from faker_kit_kanban import Card, Header, Kanban
from faker_kit_merge import from_fork, label_state, unit_of
from faker_kit_reviews import read_items

KIT_OWNED = True

MAX_SEEN = 20
CLOSE_REASONS = {CHANGES_REQUESTED: "the reviewer approved again, the review was dismissed, or it is no longer the reviewer's latest",
                 COMMENT_OPEN: "the author replied or a later commit changed its line",
                 THREAD_UNRESOLVED: "the thread is resolved or gone"}


@dataclass(frozen=True)
class Scan:
    kanban: Kanban
    gh: Gh
    bot: str
    project: str
    login: str
    now: Callable[[], float]
    stamp: Callable[[], str]
    steer: Callable[[str, str], None]
    locked: Callable[[], contextlib.AbstractContextManager[None]]
    bound: Callable[[Card, dict], bool]


def unit_session(header: Header | None) -> str | None:
    if header is None:
        return None
    return next((s for s in (session_of(header), *header.lines("Session")) if s and SESSION_ID.fullmatch(s)), None)


def label_of(item: Item, card_id: str) -> str:
    return f"PR #{item.pr} {CLASS_WORDS[item.cls]} from {item.reviewer} ({item.kind}), card {card_id}"


def ours(scan: Scan, pull: dict, units: dict[str, Card]) -> tuple[str | None, str | None]:
    unit = unit_of(pull)
    if from_fork(pull):
        return None, "pull request comes from a fork"
    if not unit:
        return None, "no `Unit: <id>` first line in the body"
    if label_state(pull) != "labeled":
        return None, "not labeled faker-kit"
    card = units.get(f"faker-kit:{scan.project}:{unit}")
    if card is None or not scan.bound(card, pull):
        return None, "no unit card of this project bot is bound to this pull request"
    return unit, None


def close_reason(card: Card) -> str:
    assert card.header is not None
    return CLOSE_REASONS[card.header.fields["Item"]]


def source_of(card: Card) -> str:
    return card.header.fields.get("Source", "") if card.header else ""


def pr_of(card: Card) -> int:
    return int(card.header.fields.get("PRs", "0") or 0) if card.header else 0


def close_card(scan: Scan, card: Card, reason: str) -> bool:
    fresh = scan.kanban.find_card(card.key or "")
    if fresh is None or fresh.header is None or not open_item(fresh):
        return False
    scan.kanban.edit_body(fresh.id, with_close(fresh.header, "closed", reason, scan.now()))
    scan.kanban.archive(fresh.id)
    return True


def send(scan: Scan, card: Card, item: Item, unit: str, session: str, row: dict) -> dict:
    fresh = scan.kanban.find_card(card.key or "")
    if fresh is None or fresh.header is None or steer_record(fresh.header) is not None:
        return {**row, "action": "none", "reason": "already steered"}
    scan.kanban.edit_body(fresh.id, with_steer(fresh.header, session, scan.stamp(), scan.now()))
    try:
        scan.steer(session, steer_message(item, unit))
    except SessionArchived:
        return {**row, "action": "steer-failed", "line": f"{label_of(item, card.id)}: session {session} is archived and takes no follow-up, so the item waits on {scan.bot} as a ready card"}
    except SessionFenced as err:
        scan.kanban.edit_body(fresh.id, fresh.header)
        return {**row, "action": "steer-failed", "line": f"{label_of(item, card.id)}: {err}"}
    except CloudError:
        scan.kanban.edit_body(fresh.id, fresh.header)
        return {**row, "action": "steer-failed", "line": f"{label_of(item, card.id)}: the follow-up to session {session} was not delivered; the next tick tries again"}
    return {**row, "action": "steered", "session": session}


def seen_again(scan: Scan, holder: Card, item: Item, unit: str, dry_run: bool) -> dict | None:
    row = {"pr": item.pr, "unit": unit, "class": item.cls, "reviewer": item.reviewer, "card": holder.id, "action": "would record" if dry_run else "recorded"}
    line = f"seen again as {item.ident}"
    if holder.header is None or not open_item(holder) or line in holder.header.lines("History") or len(holder.header.lines("History")) >= MAX_SEEN:
        return None
    if dry_run:
        return row
    with scan.locked():
        scan.kanban.require_external()
        fresh = scan.kanban.find_card(holder.key or "")
        if fresh is None or fresh.header is None or not open_item(fresh) or line in fresh.header.lines("History"):
            return None
        scan.kanban.edit_body(fresh.id, fresh.header.with_fields({"Updated": str(float(scan.now()))}, (*fresh.header.repeated, ("History", line))))
    return row


def scan_pull(scan: Scan, pull: dict, unit: str, cards: dict[str, Card], reviews: list[Card], units: dict[str, Card], dry_run: bool) -> list[dict]:
    number, rows = int(pull["number"]), []
    try:
        found = read_items(number, str((pull.get("user") or {}).get("login") or ""), scan.gh.reviews(number), scan.gh.review_comments(number), scan.gh.review_threads(number), scan.now())
    except Refused as err:
        return [{"pr": number, "unit": unit, "action": "unreadable", "reason": str(err)[:160]}]
    wanted = {item_key(scan.project, i.source, i.pr, i.ident): i for i in found}
    unit_card = units[f"faker-kit:{scan.project}:{unit}"]
    session = unit_session(unit_card.header)
    mine = [c for c in reviews if pr_of(c) == number]
    wanted_twins = {t for i in wanted.values() if (t := item_twin(i, scan.project, unit))}
    held_twins = {t: c for c in sorted(mine, key=open_item) if (t := card_twin(c)) and (open_item(c) or (c.header and c.header.fields.get("State") == WAIVED))}
    for old in mine:
        if open_item(old) and old.key not in wanted and card_twin(old) not in wanted_twins:
            row = {"pr": number, "unit": unit, "card": old.id, "class": old.header.fields.get("Item") if old.header else None}
            if dry_run:
                rows.append({**row, "action": "would close"})
                continue
            with scan.locked():
                scan.kanban.require_external()
                close_card(scan, old, close_reason(old))
            rows.append({**row, "action": "closed"})
    for key, item in sorted(wanted.items(), key=lambda pair: pair[1].opened):
        found_card = cards.get(key)
        row = {"pr": number, "unit": unit, "class": item.cls, "reviewer": item.reviewer, "kind": item.kind, "where": item.where}
        if found_card is not None and not open_item(found_card):
            continue
        twin = item_twin(item, scan.project, unit)
        holder = held_twins.get(twin) if found_card is None and twin else None
        if holder is not None:
            seen = seen_again(scan, holder, item, unit, dry_run)
            rows += [seen] if seen else []
            continue
        created = found_card is None
        card = found_card
        if created and dry_run:
            rows.append({**row, "action": "would create", "session": session})
            continue
        if created:
            with scan.locked():
                scan.kanban.require_external()
                card = scan.kanban.create(new_item_card(item, scan.project, scan.bot, scan.gh.repo, unit, scan.now()))
        assert card is not None
        if twin:
            held_twins[twin] = card
        row = {**row, "card": card.id, "key": key}
        held_steer = card.header is not None and steer_record(card.header) is not None
        if held_steer:
            continue
        if session is None:
            rows.append({**row, "action": "no-session", "created": created,
                         "line": f"{label_of(item, card.id)}: the unit has no live session to steer, so the item waits on {scan.bot} as a ready card"})
        elif dry_run:
            rows.append({**row, "action": "would steer", "session": session})
        else:
            with scan.locked():
                scan.kanban.require_external()
                rows.append({**send(scan, card, item, unit, session, row), "created": created})
    return rows


def ended_pulls(scan: Scan, numbers: set[int]) -> tuple[dict[int, str], list[dict]]:
    ended: dict[int, str] = {}
    unreadable: list[dict] = []
    for number in sorted(numbers):
        try:
            pull = scan.gh.pull(number)
        except Refused as err:
            unreadable.append({"pr": number, "action": "unreadable", "reason": str(err)[:160]})
            continue
        if pull.get("merged_at"):
            ended[number] = "merged"
        elif pull.get("state") == "closed":
            ended[number] = "closed"
    return ended, unreadable


def run_scan(scan: Scan, dry_run: bool, only_pr: int | None = None) -> dict:
    cards = {c.key: c for c in scan.kanban.cards(True) if c.key}
    units = {k: c for k, c in cards.items() if c.header and c.header.fields.get("Kind") == "unit" and not c.archived}
    held = [c for c in cards.values() if is_item(c, scan.project)]
    reviews = [c for c in held if source_of(c) == SOURCE_REVIEW]
    pulls = scan.gh.open_pulls()
    rows: list[dict] = []
    skipped: list[dict] = []
    for pull in pulls:
        number = int(pull["number"])
        if only_pr is not None and number != only_pr:
            continue
        if str((pull.get("user") or {}).get("login") or "").lower() != scan.login.lower():
            continue
        unit, why = ours(scan, pull, units)
        if unit is None:
            skipped.append({"pr": number, "reason": why})
            continue
        rows += scan_pull(scan, pull, unit, cards, reviews, units, dry_run)
    listed = {int(p["number"]) for p in pulls}
    unlisted = [c for c in held if open_item(c) and pr_of(c) and pr_of(c) not in listed and (only_pr is None or pr_of(c) == only_pr)]
    ended, unreadable = ended_pulls(scan, {pr_of(c) for c in unlisted})
    rows += unreadable
    for card in unlisted:
        number = pr_of(card)
        if number not in ended or outlives_merge(card, ended[number]):
            continue
        reason = f"PR #{number} {ended[number]}"
        rows.append({"pr": number, "card": card.id, "action": "would close" if dry_run else "closed", "reason": reason})
        if not dry_run:
            with scan.locked():
                scan.kanban.require_external()
                close_card(scan, card, reason)
    lines = [{"key": f"new:{r['key']}", "line": f"{label_of_row(r)}: new, steered session {r['session']}"} for r in rows if r.get("action") == "steered" and r.get("created")]
    lines += [{"key": f"{r['action']}:{r['key']}", "line": str(r["line"])} for r in rows if r.get("action") in ("no-session", "steer-failed")]
    return {"dry_run": dry_run, "items": rows, "skipped": skipped, "lines": lines}


def label_of_row(row: dict) -> str:
    return f"PR #{row['pr']} {CLASS_WORDS[row['class']]} from {row['reviewer']} ({row['kind']}), card {row['card']}"


def item_listing(cards: list[Card], project: str | None) -> list[dict]:
    rows = []
    for card in cards:
        if not is_item(card, project) or card.header is None:
            continue
        fields = card.header.fields
        rows.append({"card": card.id, "key": card.key, "state": "archived" if card.archived else fields.get("State"), "class": fields.get("Item"), "pr": fields.get("PRs"),
                     "unit": fields.get("Unit"), "source": fields.get("Source"), "reviewer": fields.get("Reviewer"), "kind": fields.get("Reviewer-kind"), "where": fields.get("Where", ""),
                     "steered": steer_record(card.header) is not None,
                     **({"text": card.header.text, "claimed_resolved": fields.get("Claimed") == "resolved"} if fields.get("Source") == "summary" else {})})
    return sorted(rows, key=lambda r: (str(r["pr"]), str(r["key"])))


def find_item(cards: list[Card], target: str, project: str | None) -> Card:
    found = [c for c in cards if is_item(c, project) and (c.id == target or c.key == target or c.slug == target)]
    if len(found) != 1:
        raise Refused(f"no item {target}; faker-kit item list shows them")
    return found[0]
