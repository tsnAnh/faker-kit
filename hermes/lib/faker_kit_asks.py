from __future__ import annotations

from faker_kit_card_watch import open_card, unit_card
from faker_kit_items import OWNER_QUESTION, is_item, open_item
from faker_kit_kanban import Card
from faker_kit_liveness import compact_output
from faker_kit_merge_request import NEEDS_OWNER, request_of

MERGE_REQUEST = "merge_request"
QUESTION = "owner_question"


def pull_url(repo: str, prs: str) -> str:
    return f"https://github.com/{repo}/pull/{prs}" if prs.isdecimal() else ""


def owner_asks(cards: list[Card], repos: dict[str, str], bot: str | None = None) -> list[dict]:
    found = []
    for card in cards:
        fields = card.header.fields if card.header else {}
        project = fields.get("Project", "")
        if project not in repos or (bot is not None and card.assignee != bot):
            continue
        request = request_of(card.header)
        if request is not None and request.state == NEEDS_OWNER and unit_card(card, project):
            found.append({"kind": MERGE_REQUEST, "key": f"ask|{project}|{request.pr}|merge request needs the owner|{request.head}|{request.at}", "project": project,
                          "unit": card.slug, "card": card.id, "url": pull_url(repos[project], str(request.pr))})
        elif is_item(card, project) and open_item(card) and fields.get("Item") == OWNER_QUESTION:
            found.append({"kind": QUESTION, "key": f"ask|{project}|question|{card.key}", "project": project, "unit": fields.get("Unit", ""), "card": card.id,
                          "url": pull_url(repos[project], fields.get("PRs", ""))})
    return sorted(found, key=lambda row: row["key"])


def finished_units(cards: list[Card]) -> list[dict]:
    return [{"unit": card.slug, "project": card.header.fields.get("Project", ""), "what": compact_output(card.header.fields)}
            for card in cards if card.header is not None and unit_card(card, None) and open_card(card) and card.header.fields.get("Finished")]
