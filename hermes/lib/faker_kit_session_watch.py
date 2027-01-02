from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from faker_kit_card_watch import ENDED_THREADS, launching, open_card, session_of, unit_card
from faker_kit_cloud import SESSION_ID
from faker_kit_gh import Gh, Refused, scrub
from faker_kit_items import by_unit, quoted
from faker_kit_kanban import Card, Header, Kanban, KanbanError
from faker_kit_liveness import (
    BRANCH_PREFIX,
    CHECKED_REFRESH_SECONDS,
    FACTS,
    FACTS_CHARS,
    NO_OUTPUT,
    STEER_WINDOW_SECONDS,
    TIMEBOX_SECONDS,
    UNATTRIBUTED,
    UNREADABLE,
    launched_at,
    number,
    stamp_of,
    stamp_time,
)
from faker_kit_passes import Checkpoint
from faker_kit_pickup import ACP_BACKEND, T3CODE_BACKEND, on_acp
from faker_kit_reports import (
    BLOCKED,
    DONE,
    FAILED,
    IDLE,
    IDLE_SECONDS,
    LAUNCHED,
    NONCE_FIELD,
    NOTE_FIELD,
    OPS_FIELD,
    SILENT,
    STATE_FIELD,
    STOPPED,
    WORKING,
    SessionReports,
)
from faker_kit_reviews import instant
from faker_kit_session_card import steered, steered_at
from faker_kit_session_summary import closing_comments
from faker_kit_text import SUMMARY_HEAD, refresh
from faker_kit_thread import park, verdict_for

KIT_OWNED = True

TOP_PATHS = 4
ARTIFACTS = 5
ARTIFACT = re.compile(r"(?:\A|/)(?:artifacts|dist|build)/|\.(?:zip|apk|ipa|dmg|tgz|whl|jar|mp4)\Z", re.I)
NO_OUTPUT_HOW = "no push, branch commit, pull request or summary after the timebox and the steer window (inferred from GitHub and the session's own reports)"
SUMMARY_HOW = "closing summary comment (inferred from GitHub)"
STOPPED_NOTE = "the local session ended without a report: its process or this machine was stopped"
REPORTED_HOW = "the session reported {state} and no push, branch commit or pull request exists on GitHub (its own report, not proof)"


@dataclass
class Pass:
    kanban: Kanban
    gh: Gh
    project: str
    bot: str
    repo: str
    now: float
    open_pulls: dict[str, dict]
    taken: set[str]
    login: Callable[[], str]
    locked: Callable[[], contextlib.AbstractContextManager[None]]
    spent: Callable[[], bool]
    verdict: bool
    checkpoint: Checkpoint
    reports: SessionReports | None = None
    steer: Callable[[Card, str], bool] | None = None
    rows: list[dict] = field(default_factory=list)
    local_live: Callable[[], Collection[str]] = frozenset


def commit_time(gh: Gh, sha: str) -> float | None:
    return instant(((gh.commit(sha).get("commit") or {}).get("committer") or {}).get("date"))


def recorded_prs(fields: dict[str, str]) -> list[int]:
    return [int(n) for n in fields.get("PRs", "").split(",") if n.isdigit()]


def watched(card: Card, project: str, bot: str, pulls: dict[str, dict]) -> bool:
    fields = card.header.fields if card.header else {}
    return (card.header is not None and unit_card(card, project) and card.assignee == bot and open_card(card) and (not fields.get("Finished") or bool(recorded_prs(fields) or card.slug in pulls))
            and bool(fields.get("Run") or card.header.lines("Session") or card.slug in pulls))


def attribute(p: Pass, waiting: dict[str, float]) -> tuple[dict[str, list[tuple[float, str, str]]], set[str], bool]:
    mine: dict[str, list[tuple[float, str, str]]] = {}
    ambiguous: set[str] = set()
    if not waiting:
        return mine, ambiguous, True
    try:
        for name, sha, committed in p.gh.branch_tips(BRANCH_PREFIX):
            when = instant(committed) if sha and name not in p.taken else None
            owners = [unit for unit, launched in waiting.items() if when is not None and launched <= when]
            if len(owners) == 1:
                mine.setdefault(owners[0], []).append((float(when or 0), name, sha))
            elif len(owners) > 1:
                ambiguous.update(owners)
    except (Refused, ValueError):
        return {}, set(), False
    return mine, ambiguous, True


def counted(p: Pass, number_: int) -> tuple[int, list[str]]:
    return len(p.gh.pages(f"repos/{p.gh.repo}/pulls/{number_}/commits")), p.gh.pull_files(number_)


def output_of(p: Pass, fields: dict[str, str], unit: str, cards: list[Card], pr: int | None, said: dict | None) -> str:
    parts: list[str] = []
    compact: list[str] = []
    files: list[str] = []
    if pr is not None:
        detail = p.gh.pull(pr)
        state = "merged" if detail.get("merged_at") else "draft" if detail.get("draft") and detail.get("state") == "open" else str(detail.get("state") or "open")
        commits, files = counted(p, pr)
        compact.append(f"PR #{pr} {state}, {commits} commit(s)")
    elif fields.get("Branch") and fields["Branch"] not in (UNATTRIBUTED, UNREADABLE):
        compact.append(f"branch {fields['Branch']}")
    if not compact:
        return f"{NO_OUTPUT} (no push, branch commit or pull request readable on GitHub)"
    if said:
        parts.append(f"summary: {quoted(SUMMARY_HEAD.sub('', str(said['text']), count=1).strip())[:120]} (PR #{pr} comment {said['id']})")
    if fields.get("Branch") and fields["Branch"] not in (UNATTRIBUTED, UNREADABLE):
        parts.append(f"branch: {fields['Branch']}")
    if files:
        tops = sorted({f.split("/", 1)[0] + ("/" if "/" in f else "") for f in files})
        parts.append(f"files: {len(files)} ({', '.join(tops[:TOP_PATHS])}{', ...' if len(tops) > TOP_PATHS else ''})")
        built = sorted({f.rsplit("/", 1)[-1] for f in files if ARTIFACT.search(f)})
        if built:
            parts.append(f"artifacts: {', '.join(built[:ARTIFACTS])}")
    held = by_unit(cards).get((p.project, unit), [])
    if held:
        parts.append(f"items: {len(held)} ({', '.join(c.ref or c.id for c in held[:ARTIFACTS])})")
    return " | ".join([", ".join(compact), *parts])[:FACTS_CHARS]


def session_id(header: Header) -> str | None:
    return next((s for s in (session_of(header), *header.lines("Session")) if s and SESSION_ID.fullmatch(s)), None)


def write(p: Pass, card: Card, changes: dict[str, str | None]) -> bool:
    header = card.header
    assert header is not None
    fields = header.fields
    diff = {k: v for k, v in changes.items() if fields.get(k) != v}
    checked = number(fields, "Checked")
    if not diff and (checked is not None and p.now - checked < CHECKED_REFRESH_SECONDS):
        return False
    diff["Checked"] = str(float(p.now))
    with p.locked():
        return p.kanban.edit_body_if_changed(card.id, refresh(header.with_fields(diff), card.title, p.repo), header)


def reported_changes(p: Pass, fields: dict[str, str], unit: str) -> tuple[dict[str, str | None], str | None, float | None]:
    nonce = fields.get(NONCE_FIELD)
    report = p.reports.read(unit) if p.reports is not None and nonce else None
    effective = report.effective if report is not None and report.nonce == nonce else None
    if effective is None:
        return {STATE_FIELD: None, NOTE_FIELD: None}, None, None
    state, note, at = effective
    return {STATE_FIELD: f"{state} {stamp_of(at)}", NOTE_FIELD: quoted(note) if state in (BLOCKED, FAILED) and note else None}, state, at


def local_changes(p: Pass, card: Card) -> tuple[dict[str, str | None], str | None, float | None]:
    fields = card.header.fields if card.header else {}
    nonce = fields.get(NONCE_FIELD)
    live = nonce in p.local_live()
    report = p.reports.read(card.slug) if p.reports is not None else None
    if report is None or report.nonce != nonce or report.state not in (LAUNCHED, WORKING) or launching(card):
        return reported_changes(p, fields, card.slug)
    quiet = report.quiet_since(p.now)
    if live and quiet is None:
        return reported_changes(p, fields, card.slug)
    state, at = (SILENT, quiet) if live and quiet is not None else (STOPPED, report.heard_at)
    return {STATE_FIELD: f"{state} {stamp_of(at)}", NOTE_FIELD: STOPPED_NOTE if state == STOPPED else None}, state, at


def watch_card(p: Pass, card: Card, cards: list[Card], branches: tuple[dict, set[str], bool]) -> dict:
    assert card.header is not None
    fields = card.header.fields
    unit = card.slug
    row: dict = {"unit": unit, "card": card.id}
    recorded = recorded_prs(fields)
    finished = bool(fields.get("Finished"))
    pull = p.open_pulls.get(unit)
    pr = int(pull["number"]) if pull else max(recorded) if recorded else None
    detail: dict = {}
    if pull is None and pr is not None:
        detail = p.gh.pull(pr)
        if not detail.get("merged_at") and (detail.get("state") or "open") == "open":
            pull = detail
    changes: dict[str, str | None] = {}
    reported, report_state, report_at = local_changes(p, card) if on_acp(card) else reported_changes(p, fields, unit)
    pushed = number(fields, "Pushed")
    said: dict | None = None
    state = None
    if pull is not None:
        head = str((pull.get("head") or {}).get("sha") or "")
        moved = commit_time(p.gh, head) if head else None
        pending = any(not run.get("conclusion") for run in p.gh.check_runs(head)) if head else False
        pushed = moved if moved is not None else pushed
        changes.update({"PRs": ",".join(str(n) for n in sorted({*recorded, int(pull["number"])})), "Head": head or None, "Pushed": str(float(pushed)) if pushed is not None else None,
                        "Checks": "pending" if pending else "settled", "Branch": None})
        state = "open"
    elif pr is not None:
        state = "merged" if detail.get("merged_at") else str(detail.get("state") or "open")
    elif fields.get("Backend") not in (T3CODE_BACKEND, ACP_BACKEND) and launched_at(fields) is not None:
        mine, ambiguous, readable = branches
        if not readable:
            changes["Branch"] = UNREADABLE
        elif unit in mine:
            when, name, sha = max(mine[unit])
            pushed = when
            changes.update({"Pushed": str(float(when)), "Branch": f"{name}@{sha[:7]}", "Head": sha})
        else:
            changes["Branch"] = UNATTRIBUTED if unit in ambiguous else None
    if finished:
        if pull is not None:
            row["wrote"] = write(p, card, {k: v for k, v in changes.items() if k in ("PRs", "Head", "Pushed", "Checks")})
        row.update({"pr": pr, "refreshed": pull is not None, "head": changes.get("Head")})
        return row
    if pr is not None:
        comments = p.gh.pages(f"repos/{p.gh.repo}/issues/{pr}/comments")
        basis = pull or p.gh.pull(pr)
        since = number(fields, "Launch-at") or 0.0
        done = [c for c in closing_comments(basis, comments, p.login()) if (instant(c.get("created_at")) or p.now) >= since]
        said = {"text": str(done[-1].get("body") or ""), "id": done[-1].get("id")} if done else None
    steer_at = stamp_time(steered_at(card.header))
    launched = launched_at(fields)
    moved_branch = pushed is not None or bool(changes.get("Branch") and changes["Branch"] not in (UNATTRIBUTED, UNREADABLE))
    how = None
    if fields.get("Thread-state") in ENDED_THREADS:
        how = f"thread {fields['Thread-state']}, reported by the owning bot through loop thread"
    elif said is not None:
        how = SUMMARY_HOW
    elif state in ("merged", "closed"):
        how = f"pull request {state}"
    elif report_state in (DONE, FAILED, STOPPED) and pr is None and not moved_branch and changes.get("Branch") not in (UNATTRIBUTED, UNREADABLE):
        how = REPORTED_HOW.format(state=report_state)
    elif (pr is None and not moved_branch and changes.get("Branch") not in (UNATTRIBUTED, UNREADABLE) and steer_at is not None and launched is not None
          and p.now - steer_at >= STEER_WINDOW_SECONDS and p.now - launched >= TIMEBOX_SECONDS + STEER_WINDOW_SECONDS):
        how = NO_OUTPUT_HOW
    if how:
        shown = {**fields, **{k: v for k, v in changes.items() if v is not None}}
        facts = output_of(p, shown, unit, cards, pr, said)
        if facts.startswith(NO_OUTPUT) and p.verdict and card.status in ("ready", "running"):
            park(p.kanban, card, verdict_for(card))
        changes.update({"Finished": f"{stamp_of(p.now)} {how}"[:300], "Output": f"{FACTS}{facts}"})
        row["finished"] = how
    changes.update(reported)
    row["wrote"] = write(p, card, changes)
    row.update({"pr": pr, "pushed": changes.get("Pushed"), "head": changes.get("Head"), })
    if (not how and report_state == IDLE and report_at is not None and pr is None and not moved_branch and p.now - report_at >= IDLE_SECONDS and p.steer is not None
            and fields.get("Backend") != "t3code" and not fields.get(OPS_FIELD) and not steered(card.header) and not p.spent()):
        session = session_id(card.header)
        if session is not None:
            row["steered"] = p.steer(card, session)
    return row


def watch_sessions(p: Pass, cards: list[Card]) -> list[dict]:
    todo = [c for c in cards if watched(c, p.project, p.bot, p.open_pulls)]
    waiting = {c.slug: float(launched_at(c.header.fields) or 0) for c in todo if c.header and c.slug not in p.open_pulls and not c.header.fields.get("PRs")
               and c.header.fields.get("Backend") not in (T3CODE_BACKEND, ACP_BACKEND) and launched_at(c.header.fields) is not None}
    branches = attribute(p, waiting)
    order = p.checkpoint.order(todo)
    p.checkpoint.keep_only(todo)
    for index, card in enumerate(order):
        if p.spent():
            p.rows.append({"unreached": [c.slug for c in order[index:]]})
            break
        p.checkpoint.mark(card)
        try:
            p.rows.append(watch_card(p, card, cards, branches))
        except (Refused, KanbanError, ValueError) as err:
            p.rows.append({"unit": card.slug, "card": card.id, "unreadable": scrub(str(err))[:160]})
    return p.rows

