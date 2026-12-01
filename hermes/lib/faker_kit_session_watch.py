from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from faker_kit_card_watch import ENDED_THREADS, open_card, session_of, unit_card
from faker_kit_cloud import SESSION_ID, CloudError
from faker_kit_gh import Gh, Refused, scrub
from faker_kit_items import FOLLOW_UP_WORK, OWNER_QUESTION, SOURCE_SUMMARY, Item, by_unit, quoted
from faker_kit_kanban import Card, Header, Kanban, KanbanError
from faker_kit_liveness import (
    ACCOUNT,
    ACCOUNT_CHARS,
    BRANCH_PREFIX,
    CHECKED_REFRESH_SECONDS,
    FACTS,
    FACTS_CHARS,
    MAX_QUESTIONS,
    NO_OUTPUT,
    OUTPUT_SEP,
    STEER_WINDOW_SECONDS,
    TIMEBOX_SECONDS,
    UNATTRIBUTED,
    UNREADABLE,
    Excerpt,
    excerpt_of,
    number,
    stamp_of,
    stamp_time,
)
from faker_kit_reviews import instant
from faker_kit_session_card import steered_at
from faker_kit_session_summary import MARKER, closing_comments
from faker_kit_summary_items import ident_of, scan_text
from faker_kit_summary_scan import Summary, Tally, settle_item
from faker_kit_text import refresh
from faker_kit_thread import NEEDS_VERDICT, park

KIT_OWNED = True

TOP_PATHS = 4
ARTIFACTS = 5
ARTIFACT = re.compile(r"(?:\A|/)(?:artifacts|dist|build)/|\.(?:zip|apk|ipa|dmg|tgz|whl|jar|mp4)\Z", re.I)
NO_OUTPUT_HOW = "no push, branch commit, pull request or summary after the timebox and the steer window (inferred from GitHub only; a cloud session's own state cannot be read)"
SUMMARY_HOW = "closing summary comment (inferred; a cloud session's own state cannot be read)"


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
    tally: Tally
    probe: Callable[[str], str]
    rows: list[dict] = field(default_factory=list)
    probed: int = 0


def commit_time(gh: Gh, sha: str) -> float | None:
    return instant(((gh.commit(sha).get("commit") or {}).get("committer") or {}).get("date"))


def watched(card: Card, project: str, bot: str, pulls: dict[str, dict]) -> bool:
    fields = card.header.fields if card.header else {}
    return (card.header is not None and unit_card(card, project) and card.assignee == bot and open_card(card) and not fields.get("Finished")
            and bool(fields.get("Run") or card.header.lines("Session") or card.slug in pulls))


def attribute(p: Pass, waiting: dict[str, float]) -> tuple[dict[str, list[tuple[float, str, str]]], set[str], bool]:
    mine: dict[str, list[tuple[float, str, str]]] = {}
    ambiguous: set[str] = set()
    if not waiting:
        return mine, ambiguous, True
    try:
        refs = p.gh.pages(f"repos/{p.gh.repo}/git/matching-refs/heads/{BRANCH_PREFIX}")
        for ref in refs:
            name, sha = str(ref.get("ref") or "").removeprefix("refs/heads/"), str((ref.get("object") or {}).get("sha") or "")
            when = commit_time(p.gh, sha) if sha and name not in p.taken else None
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
        parts.append(f"summary: {quoted(str(said['text']).removeprefix(MARKER).strip())[:120]} (PR #{pr} comment {said['id']})")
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


def make_items(tally: Tally, held: dict[str, Card], unit: str, found: Excerpt, now: float) -> list[dict]:
    made: list[dict] = []
    seen: set[str] = set()
    raws = [*scan_text("**Open questions**\n" + found.questions, "session probe"), *scan_text("**Skipped**\n" + found.skipped, "session probe")]
    for raw in raws:
        if raw.cls not in (OWNER_QUESTION, FOLLOW_UP_WORK) or len(seen) >= MAX_QUESTIONS:
            continue
        ident = ident_of(unit, raw.line)
        if ident in seen:
            continue
        seen.add(ident)
        item = Item(SOURCE_SUMMARY, raw.cls, ident, 0, "", False, "session probe", quoted(raw.line), "", now)
        row = settle_item(tally, held, item, Summary(unit, 0, "", "", "", ()), False)
        made.append({"ident": ident, "class": raw.cls, "action": row["action"], "card": row.get("card")})
    return made


def account_of(p: Pass, card: Card, cards: list[Card]) -> tuple[str, list[dict]] | None:
    assert card.header is not None
    session = session_id(card.header)
    if session is None:
        return f"{ACCOUNT}unavailable (the unit card records no session)", []
    if p.probed:
        return None
    p.probed += 1
    try:
        text = p.probe(session)
    except CloudError as err:
        return f"{ACCOUNT}unavailable ({scrub(str(err))[:120]})", []
    found = excerpt_of(text)
    if not (found.state or found.action or found.questions or found.skipped):
        return f"{ACCOUNT}unavailable (the session's account had no readable section)", []
    held = {c.key: c for c in cards if c.key}
    items = make_items(p.tally, held, card.slug, found, p.now)
    asked = f" | open questions: {len([i for i in items if i['class'] == OWNER_QUESTION])} | skipped: {len([i for i in items if i['class'] == FOLLOW_UP_WORK])}" if items else ""
    return f"{ACCOUNT}state: {quoted(found.state)} | last action: {quoted(found.action)}{asked}"[:ACCOUNT_CHARS], items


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


def watch_card(p: Pass, card: Card, cards: list[Card], branches: tuple[dict, set[str], bool]) -> dict:
    assert card.header is not None
    fields = card.header.fields
    unit = card.slug
    row: dict = {"unit": unit, "card": card.id}
    recorded = [int(n) for n in fields.get("PRs", "").split(",") if n.isdigit()]
    pull = p.open_pulls.get(unit)
    pr = int(pull["number"]) if pull else max(recorded) if recorded else None
    changes: dict[str, str | None] = {}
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
        detail = p.gh.pull(pr)
        state = "merged" if detail.get("merged_at") else str(detail.get("state") or "open")
    elif fields.get("Backend") != "t3code" and number(fields, "Added") is not None:
        mine, ambiguous, readable = branches
        if not readable:
            changes["Branch"] = UNREADABLE
        elif unit in mine:
            when, name, sha = max(mine[unit])
            pushed = when
            changes.update({"Pushed": str(float(when)), "Branch": f"{name}@{sha[:7]}", "Head": sha})
        else:
            changes["Branch"] = UNATTRIBUTED if unit in ambiguous else None
    if pr is not None:
        comments = p.gh.pages(f"repos/{p.gh.repo}/issues/{pr}/comments")
        basis = pull or p.gh.pull(pr)
        done = closing_comments(basis, comments, p.login())
        said = {"text": str(done[-1].get("body") or ""), "id": done[-1].get("id")} if done else None
    steer_at = stamp_time(steered_at(card.header))
    launched = number(fields, "Added")
    moved_branch = pushed is not None or bool(changes.get("Branch") and changes["Branch"] not in (UNATTRIBUTED, UNREADABLE))
    how = None
    if fields.get("Thread-state") in ENDED_THREADS:
        how = f"thread {fields['Thread-state']}, reported by the owning bot through loop thread"
    elif said is not None:
        how = SUMMARY_HOW
    elif state in ("merged", "closed"):
        how = f"pull request {state}"
    elif (pr is None and not moved_branch and changes.get("Branch") not in (UNATTRIBUTED, UNREADABLE) and steer_at is not None and launched is not None
          and p.now - steer_at >= STEER_WINDOW_SECONDS and p.now - launched >= TIMEBOX_SECONDS + STEER_WINDOW_SECONDS):
        how = NO_OUTPUT_HOW
    if how:
        shown = {**fields, **{k: v for k, v in changes.items() if v is not None}}
        facts = output_of(p, shown, unit, cards, pr, said)
        account = account_of(p, card, cards)
        if account is None:
            row["deferred"] = "one session probe per pass"
        else:
            if facts.startswith(NO_OUTPUT) and p.verdict and card.status in ("ready", "running"):
                park(p.kanban, card, NEEDS_VERDICT)
            changes.update({"Finished": f"{stamp_of(p.now)} {how}"[:300], "Output": f"{FACTS}{facts}{OUTPUT_SEP}{account[0]}"})
            row.update({"finished": how, "items": account[1]})
    row["wrote"] = write(p, card, changes)
    row.update({"pr": pr, "pushed": changes.get("Pushed"), "head": changes.get("Head"), })
    return row


def watch_sessions(p: Pass, cards: list[Card]) -> list[dict]:
    todo = [c for c in cards if watched(c, p.project, p.bot, p.open_pulls)]
    waiting = {c.slug: float(number(c.header.fields, "Added") or 0) for c in todo if c.header and c.slug not in p.open_pulls and not c.header.fields.get("PRs")
               and c.header.fields.get("Backend") != "t3code" and number(c.header.fields, "Added") is not None}
    branches = attribute(p, waiting)
    for index, card in enumerate(todo):
        if p.spent():
            p.rows.append({"unreached": [c.slug for c in todo[index:]]})
            break
        try:
            p.rows.append(watch_card(p, card, cards, branches))
        except (Refused, KanbanError, ValueError) as err:
            p.rows.append({"unit": card.slug, "card": card.id, "unreadable": scrub(str(err))[:160]})
    return p.rows

