from __future__ import annotations

from faker_kit_item_scan import Scan, close_card, ended_pulls, pr_of
from faker_kit_items import card_twin, is_item, open_item, outlives_merge
from faker_kit_kanban import Card

KIT_OWNED = True

MAX_CLOSES = 200
MAX_ROWS = 50


def added_of(card: Card) -> tuple[float, str]:
    fields = card.header.fields if card.header else {}
    try:
        return float(fields.get("Added", "0")), card.id
    except ValueError:
        return 0.0, card.id


def plan_closes(held: list[Card], ended: dict[int, str]) -> tuple[list[tuple[Card, str]], list[tuple[Card, str]]]:
    gone = [(c, f"PR #{pr_of(c)} {ended[pr_of(c)]}") for c in sorted(held, key=added_of) if pr_of(c) in ended and not outlives_merge(c, ended[pr_of(c)])]
    gone_ids = {c.id for c, _ in gone}
    kept: dict[str, Card] = {}
    duplicates: list[tuple[Card, str]] = []
    for card in sorted((c for c in held if c.id not in gone_ids), key=added_of):
        group = card_twin(card) or card.key or card.id
        first = kept.setdefault(group, card)
        if first is not card:
            duplicates.append((card, f"duplicate of {first.id}"))
    return gone, duplicates


def run_dedupe(scan: Scan, dry_run: bool) -> dict:
    held = [c for c in scan.kanban.cards(True) if is_item(c, scan.project) and open_item(c)]
    listed = {int(p["number"]) for p in scan.gh.open_pulls()}
    ended, unreadable = ended_pulls(scan, {pr_of(c) for c in held if pr_of(c) and pr_of(c) not in listed})
    skipped = {r["pr"] for r in unreadable}
    gone, duplicates = plan_closes([c for c in held if pr_of(c) not in skipped], ended)
    planned = [*gone, *duplicates]
    batch = planned[:MAX_CLOSES]
    if batch and not dry_run:
        with scan.locked():
            scan.kanban.require_external()
            for card, reason in batch:
                close_card(scan, card, reason)
    return {"dry_run": dry_run, "examined": len(held), "pr_ended": len(gone), "duplicates": len(duplicates), "kept": len(held) - len(planned),
            "closed": 0 if dry_run else len(batch), "remaining": len(planned) - len(batch), "unreadable_prs": sorted(skipped),
            "rows": [{"card": c.id, "pr": pr_of(c), "reason": why} for c, why in batch[:MAX_ROWS]]}
