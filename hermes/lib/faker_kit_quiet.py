from __future__ import annotations

import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from faker_kit_asks import owner_asks, pull_url
from faker_kit_card_watch import chief_part, live_unit, open_card, unit_card
from faker_kit_kanban import Card
from faker_kit_launch_retry import failed_launch
from faker_kit_liveness import FACTS, NO_OUTPUT, SILENCE_SECONDS, last_message_at, number, span, stamp_time, still_since
from faker_kit_reports import BLOCKED, DONE, FAILED, IDLE, Report
from faker_kit_session_card import ci_followups, conflict_followups, owner_hold, steered_at
from faker_kit_story import LAUNCH_WAITS, OWNER_DECIDES, PARKED, SILENT, SILENT_KEY_PREFIX, UNPICKED, UNPICKED_KEY_PREFIX, UNPICKED_LATE
from faker_kit_story_reader import KIT_UNIT_PREFIXES
from faker_kit_text import pull_numbers, summary_of

UNPICKED_STEPS = ((UNPICKED, 30 * 60), (UNPICKED_LATE, 2 * 3600))
HANDED_OUT = "handed-out"
NOTHING_KNOWN = "nothing the kit knows of"

ReportOf = Callable[[Card], Report | None]


@dataclass
class QuietWork:
    rows: list[dict] = field(default_factory=list)
    held: set[str] = field(default_factory=set)

    def untold(self, told: Collection[str]) -> list[dict]:
        found = []
        for row in self.rows:
            if PARKED in row["events"] and any(key.startswith(f"{row['project']}#{row['pr']}|{OWNER_DECIDES}|") for key in told):
                continue
            fresh = [(event, key) for event, key in zip(row["events"], row["keys"], strict=True) if key not in told]
            if fresh:
                found.append({**row, "events": [event for event, _ in fresh], "keys": [key for _, key in fresh]})
        return found

    def gone(self, told: Collection[str]) -> list[str]:
        return sorted(key for key in told if key.startswith((SILENT_KEY_PREFIX, UNPICKED_KEY_PREFIX)) and key not in self.held)


def last_sign(card: Card, report: Report | None) -> float | None:
    fields = card.header.fields if card.header else {}
    seen = [number(fields, name) for name in ("Pushed", "Updated", "Launch-at")]
    known = [at for at in (*seen, report.heard_at if report is not None else None) if at is not None]
    return max(known) if known else None


def finished(card: Card, report: Report | None) -> bool:
    fields = card.header.fields if card.header else {}
    effective = report.effective if report is not None else None
    if fields.get("Finished") or (effective is not None and effective[0] in (DONE, FAILED)):
        return True
    return report is not None and effective is not None and effective[0] == IDLE and bool(report.summary) and bool(fields.get("PRs"))


def waits_on_owner(card: Card, report: Report | None, asked: Collection[tuple[str, str]]) -> bool:
    if card.header is None or card.status == "blocked":
        return True
    fields = card.header.fields
    effective = report.effective if report is not None else None
    unanswered = report is not None and effective is not None and effective[0] == BLOCKED and report.answered is None
    return unanswered or (fields.get("Project", ""), card.slug) in asked or bool(owner_hold(card.header, fields.get("Head", "")))


def bot_action(card: Card, report: Report | None) -> str:
    if card.header is None:
        return NOTHING_KNOWN
    acts = [(stamp_time(steered_at(card.header)), "asked the session for a closing summary")]
    acts += [(stamp_time(at), "told the session about its failed checks") for _, at in ci_followups(card.header)]
    acts += [(stamp_time(at), "told the session about a merge conflict") for _, at in conflict_followups(card.header)]
    acts += [(report.at, "sent the session a message it has not answered")] if report is not None and report.unanswered else []
    known = [(at, what) for at, what in acts if at is not None]
    if not known:
        return NOTHING_KNOWN
    at, what = max(known)
    return f"{what} at {time.strftime('%Y-%m-%d %H:%M', time.gmtime(at))} UTC"


def silent_units(cards: list[Card], repos: dict[str, str], report_of: ReportOf, now: float) -> QuietWork:
    work = QuietWork()
    asked = {(row["project"], row["unit"]) for row in owner_asks([card for card in cards if not card.archived], repos)}
    for card in cards:
        if card.header is None or not unit_card(card, None) or not open_card(card) or card.slug.startswith(KIT_UNIT_PREFIXES):
            continue
        project = card.header.fields.get("Project", "")
        report = report_of(card) if project in repos else None
        since = last_sign(card, report)
        if project not in repos or since is None:
            continue
        key = f"{SILENT_KEY_PREFIX}{project}|{card.slug}|{int(since)}"
        work.held.add(key)
        if (now - since < SILENCE_SECONDS or live_unit(card, {}) is None or finished(card, report) or card.header.fields.get("Checks") == "pending"
                or waits_on_owner(card, report, asked)):
            continue
        pulls = pull_numbers(card.header)
        url = pull_url(repos[project], str(pulls[-1])) if pulls else ""
        quiet, did = span(now - since), bot_action(card, report)
        work.rows.append({"project": project, "unit": card.slug, "title": card.title, "pr": pulls[-1] if pulls else None, "url": url, "silent_for": quiet, "bot_did": did,
                          "line": f"{card.title} of {project} gave no sign of life for {quiet}{f' ({url})' if url else ', no pull request yet'}; its bot: {did}",
                          "events": [SILENT], "keys": [key]})
    return work


def unpicked_parts(cards: list[Card], repos: dict[str, str], held_back: Callable[[str], bool], now: float) -> QuietWork:
    work = QuietWork()
    taken = {(card.header.fields.get("Project", ""), card.header.fields.get("Part", "")) for card in cards if card.header is not None and unit_card(card, None)}
    for card in cards:
        if card.header is None or not chief_part(card) or not card.slug.isdecimal() or not open_card(card) or card.header.fields.get("State") != HANDED_OUT:
            continue
        fields = card.header.fields
        project, since = fields.get("Project", ""), number(fields, "Updated")
        if project not in repos or since is None or (project, card.slug) in taken or pull_numbers(card.header):
            continue
        keys = {event: f"{UNPICKED_KEY_PREFIX}{project}|{card.slug}|{int(since)}|{limit // 60}" for event, limit in UNPICKED_STEPS}
        work.held |= set(keys.values())
        due = [event for event, limit in UNPICKED_STEPS if now - since >= limit]
        bot = fields.get("Bot", "")
        if not due or held_back(bot):
            continue
        waited, part = span(now - since), summary_of(card.header, card.title)
        work.rows.append({"project": project, "part": int(card.slug), "bot": bot, "title": part, "waited": waited,
                          "line": f"part {card.slug} of {project} was handed to {bot} {waited} ago and has no unit and no pull request", "events": due, "keys": [keys[event] for event in due]})
    return work


def parked_units(cards: list[Card], repos: dict[str, str], report_of: ReportOf, now: float) -> QuietWork:
    work = QuietWork()
    asked = {(row["project"], row["unit"]) for row in owner_asks([card for card in cards if not card.archived], repos)}
    for card in cards:
        if card.header is None or not unit_card(card, None) or not open_card(card) or card.slug.startswith(KIT_UNIT_PREFIXES):
            continue
        project, pulls = card.header.fields.get("Project", ""), pull_numbers(card.header)
        if project not in repos or not pulls or card.header.fields.get("Output", "").startswith(FACTS + NO_OUTPUT):
            continue
        report = report_of(card)
        since = still_since(card.header.fields, last_message_at(card.header), report)
        if since is None:
            continue
        key = f"{SILENT_KEY_PREFIX}{project}|{card.slug}|{int(since)}"
        work.held.add(key)
        if now - since < SILENCE_SECONDS or waits_on_owner(card, report, asked):
            continue
        url, still, did = pull_url(repos[project], str(pulls[-1])), span(now - since), bot_action(card, report)
        work.rows.append({"project": project, "unit": card.slug, "title": card.title, "pr": pulls[-1], "url": url, "still_for": still, "bot_did": did,
                          "line": f"{card.title} of {project}: the session finished and nothing has moved its open pull request for {still} ({url}); its bot: {did}",
                          "events": [PARKED], "keys": [key]})
    return work


def waiting_launches(cards: list[Card], repos: dict[str, str], held_back: Callable[[str], bool], now: float) -> QuietWork:
    work = QuietWork()
    for card in cards:
        failed = failed_launch(card) if unit_card(card, None) and open_card(card) else None
        project = card.header.fields.get("Project", "") if card.header else ""
        if failed is None or project not in repos:
            continue
        key = f"{SILENT_KEY_PREFIX}{project}|{card.slug}|{int(failed.since)}"
        work.held.add(key)
        if not failed.owner_hears(now) or held_back(card.assignee or ""):
            continue
        so_far = "cannot start" if failed.paused or failed.needs_sign_in else f"has waited {span(now - failed.since)} to start"
        then = ("the kit does not retry until a person asks for it" if failed.paused
                else "it starts by itself once that is signed in again" if failed.needs_sign_in else "the kit keeps trying and it starts by itself")
        work.rows.append({"project": project, "unit": card.slug, "title": card.title, "waited": span(now - failed.since), "tries": failed.tries, "needs_sign_in": failed.needs_sign_in,
                          "line": f"{card.title} of {project} {so_far}: {failed.reason}; {then}", "events": [LAUNCH_WAITS], "keys": [key]})
    return work


def quiet_work(cards: list[Card], repos: dict[str, str], report_of: ReportOf, held_back: Callable[[str], bool], now: float) -> QuietWork:
    found = (silent_units(cards, repos, report_of, now), parked_units(cards, repos, report_of, now), unpicked_parts(cards, repos, held_back, now), waiting_launches(cards, repos, held_back, now))
    return QuietWork([row for work in found for row in work.rows], {key for work in found for key in work.held})
