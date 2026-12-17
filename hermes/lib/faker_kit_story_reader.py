from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

import faker_kit_ci_red as red
from faker_kit_attempts import clean_text
from faker_kit_card_watch import open_card, session_of
from faker_kit_cards import unit_key
from faker_kit_ci_log import job_of
from faker_kit_conflicts import Facts, conflict_line, conflicting, followup_times, story_digest
from faker_kit_gh import Gh, Refused
from faker_kit_kanban import Card
from faker_kit_merge import PASSING_CONCLUSIONS, CiState, Outcome, from_fork, label_state, parse_checks, unit_of
from faker_kit_reconcile import CLOSED_UNIT_STATES
from faker_kit_reports import NONCE_FIELD, SessionReports
from faker_kit_reviews import instant
from faker_kit_session_card import ci_followups, owner_hold
from faker_kit_story import (
    CHIEF_ORIGIN,
    CI_GREEN,
    CI_OTHER,
    CI_RED,
    CI_UNREAD,
    CLOSED,
    CONFLICT_KEY_PREFIX,
    DRAFT_REASON,
    MERGED_STATE,
    MERGED_WINDOW_SECONDS,
    OPEN,
    OWNER_ORIGIN,
    TITLE_CHARS,
    TOLD_ORIGINS,
    Seen,
    ci_words,
)
from faker_kit_text import pull_numbers
from faker_kit_units import unit_index

KIT_OWNED = True

MAX_JOBS = 2
KIT_UNIT_PREFIXES = (red.MAIN_UNIT_PREFIX, red.FIX_UNIT_PREFIX)
NOBODY = "nobody yet"
ORIGIN_CELL, STATE_CELL, PR_CELL = 9, 1, 3


@dataclass(frozen=True)
class Followed:
    unit: str
    number: int
    origin: str
    chat: str = ""


def followed_units(rows: list[list[str]] | None, unit_ok: Callable[[str], bool]) -> list[Followed]:
    """The units of a project bot's store that still have a pull request to follow, whoever asked for them."""
    found = []
    for unit, row in unit_index(rows)[0].items():
        number = row[PR_CELL].strip().lstrip("#") if len(row) > PR_CELL else ""
        if unit_ok(unit) and number.isdecimal() and int(number) > 0 and row[STATE_CELL].strip() not in CLOSED_UNIT_STATES:
            found.append(Followed(unit, int(number), row[ORIGIN_CELL].strip() if len(row) > ORIGIN_CELL else ""))
    return sorted(found, key=lambda item: item.number)


def followed_cards(cards: list[Card], project: str, now: float, unit_ok: Callable[[str], bool]) -> list[Followed]:
    """The same from the unit cards, the record after the Kanban cutover: a card that serves a part came through the chief, one without came from the owner.
    A card that closed as merged stays for a day, because the merge itself is news."""
    found = []
    for card in cards:
        header = card.header
        if header is None or header.fields.get("Kind") != "unit" or header.fields.get("Project") != project or not unit_ok(card.slug):
            continue
        state = header.fields.get("State")
        if state != MERGED_STATE and not open_card(card):
            continue
        if state == MERGED_STATE and now - float(header.fields.get("Updated") or 0) > MERGED_WINDOW_SECONDS:
            continue
        origin = CHIEF_ORIGIN if header.fields.get("Part") else OWNER_ORIGIN
        found += [Followed(card.slug, number, origin, header.fields.get("Origin", "")) for number in pull_numbers(header)]
    return sorted(found, key=lambda item: item.number)


def asks_by_unit(asks: list[dict]) -> dict[str, tuple[str, ...]]:
    found: dict[str, list[str]] = {}
    for row in asks:
        found.setdefault(str(row["unit"]), []).append(str(row["key"]))
    return {unit: tuple(keys) for unit, keys in found.items()}


def state_of(detail: dict) -> str:
    return MERGED_STATE if detail.get("merged_at") else CLOSED if detail.get("state") == "closed" else OPEN


def clock(at: float) -> str:
    return time.strftime("%H:%M", time.gmtime(at)) + " UTC"


@dataclass
class Reader:
    gh: Gh
    project: str
    bot: str
    now: float
    login: str
    cards: dict[str, Card]
    asks: Mapping[str, tuple[str, ...]]
    ci_state: Callable[[str, list[dict], list[dict]], CiState]
    reports: SessionReports

    def card_of(self, unit: str, number: int) -> Card | None:
        for name in (unit, f"{unit}{red.REPLACEMENT_SUFFIX}"):
            card = self.cards.get(unit_key(self.project, name))
            if card is not None and card.header is not None and open_card(card) and number in pull_numbers(card.header):
                return card
        return None

    def started(self, unit: str, number: int) -> bool:
        card = self.cards.get(unit_key(self.project, red.successor(unit, number) or ""))
        return card is not None and card.header is not None and open_card(card) and bool(session_of(card.header) or card.header.lines("Session") or card.header.fields.get("Thread"))

    def followups(self, unit: str, number: int) -> tuple[Card | None, tuple[tuple[str, float], ...]]:
        card = self.card_of(unit, number)
        return card, followup_times(ci_followups(card.header)) if card is not None and card.header is not None else ()

    def red_facts(self, unit: str, number: int, draft: bool, head: str) -> tuple[bool, str]:
        card, followups = self.followups(unit, number)
        told = [at for sent, at in followups if sent == head]
        if card is None:
            return False, NOBODY
        fact = Facts(number, head, draft, OPEN, False, unit, True, True, None, None, followups, self.now)
        wait = red.window(followups, head, self.reports.rested_at(card.slug))
        decision = red.decide(fact, red.successor(card.slug, number), wait)
        ended = decision == red.TELL_OWNER or (decision == red.REPLACE and card.slug.endswith(red.REPLACEMENT_SUFFIX))
        if told:
            return ended, f"session told at {clock(max(told))}"
        return ended, "replacement session started" if self.started(card.slug, number) else NOBODY

    def finished_ago(self, unit: str, number: int) -> float | None:
        card = self.card_of(unit, number)
        if card is None or card.header is None:
            return None
        report = self.reports.read(card.slug)
        said = report.said_at(card.header.fields.get(NONCE_FIELD, "")) if report is not None else None
        return None if said is None else max(0.0, self.now - said)

    def seen(self, item: Followed, detail: dict) -> Seen | None:
        number, state = item.number, state_of(detail)
        author = str((detail.get("user") or {}).get("login") or "").lower()
        if (item.origin not in TOLD_ORIGINS or item.unit.startswith(KIT_UNIT_PREFIXES) or item.unit not in (named := str(unit_of(detail)), f"{named}{red.REPLACEMENT_SUFFIX}") or from_fork(detail)
                or label_state(detail) != "labeled" or author != self.login.lower()):
            return None
        head = str((detail.get("head") or {}).get("sha") or "")
        merged = instant(detail.get("merged_at"))
        asks = self.asks.get(item.unit, ())
        quiet = Seen(self.project, number, item.unit, item.origin, str(detail.get("html_url") or f"https://github.com/{self.gh.repo}/pull/{number}"), state, bool(detail.get("draft")),
                     CI_OTHER, (), None, None if merged is None else max(0.0, self.now - merged), False, bool(asks), "", NOBODY, (),
                     clean_text(str(detail.get("title") or ""), TITLE_CHARS), CI_UNREAD, self.finished_ago(item.unit, number), asks, item.chat)
        if state != OPEN or not head:
            return quiet
        runs, statuses = self.gh.check_runs(head), self.gh.statuses(head)
        kind = self.ci_state(head, runs, statuses).kind
        pending = any(check.outcome is Outcome.PENDING for check in parse_checks(runs, statuses))
        pushed = instant(((self.gh.commit(head).get("commit") or {}).get("committer") or {}).get("date"))
        quiet = replace(quiet, idle=None if pushed is None else max(0.0, self.now - pushed), ci_note=ci_words(kind, pending))
        if quiet.draft:
            quiet = replace(quiet, owner_reason=DRAFT_REASON)
        if kind == "passed":
            if quiet.draft:
                return replace(quiet, ci=CI_GREEN)
            held = self.cards.get(unit_key(self.project, item.unit))
            return replace(quiet, ci=CI_GREEN, owner_reason=owner_hold(held.header, head) if held is not None and held.header is not None else "")
        if kind != "failed" or pending:
            return quiet
        ended, fixing = self.red_facts(item.unit, number, quiet.draft, head)
        failing = (job for run in runs if run.get("status") == "completed" and str(run.get("conclusion") or "").lower() not in PASSING_CONCLUSIONS and (job := job_of(run)) is not None)
        return replace(quiet, ci=CI_RED, failed=tuple(red.short(red.failed_names(runs, statuses))), followup_ended=ended, fixing=fixing,
                       jobs=tuple(dict.fromkeys(failing))[:MAX_JOBS])


def conflict_rows(project: str, items: list[Followed], details: dict[int, dict]) -> list[dict]:
    """One row for each open, labeled, non-fork unit pull request GitHub reports as conflicting; a pull request it has not computed yet is never one."""
    rows = []
    for item in items:
        detail = details.get(item.number) or {}
        head, base = detail.get("head") or {}, detail.get("base") or {}
        named = str(unit_of(detail))
        if (state_of(detail) != OPEN or from_fork(detail) or label_state(detail) != "labeled" or item.unit not in (named, f"{named}{red.REPLACEMENT_SUFFIX}")
                or not conflicting(detail.get("mergeable") if isinstance(detail.get("mergeable"), bool) else None, str(detail.get("mergeable_state") or ""))):
            continue
        url = str(detail.get("html_url") or "")
        rows.append({"key": f"{CONFLICT_KEY_PREFIX}{project}|{item.number}|{story_digest(str(head.get('sha') or ''), str(base.get('sha') or ''))}", "project": project, "pr": item.number,
                     "unit": item.unit, "branch": str(head.get("ref") or ""), "url": url, "line": conflict_line(url, str(head.get("ref") or ""), str(base.get("ref") or ""))})
    return rows


def read_story(reader: Reader, items: list[Followed], details: dict[int, dict]) -> list[dict]:
    rows = []
    for item in items:
        try:
            seen = reader.seen(item, details[item.number])
        except Refused:
            continue
        if seen is not None:
            rows.append(seen.row())
    return rows
