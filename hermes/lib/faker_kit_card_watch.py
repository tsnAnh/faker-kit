from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from faker_kit_cards import CHIEF_KEY, completion_pending, hold, part_entry, refresh_work, unit_key
from faker_kit_gh import Refused, scrub
from faker_kit_item_dispatch import owner_only
from faker_kit_items import CLASS_WORDS, OWNER_QUESTION, SOURCE_SUMMARY
from faker_kit_items import by_unit as items_by_unit
from faker_kit_kanban import EXTERNAL, Card, EvidenceRow, Header, Kanban, KanbanError
from faker_kit_launch_retry import FAILED_FIELD, WAITS_FIELD, failed_launch, waits_after
from faker_kit_liveness import compact_output, fix_text, flag_of, last_message_at, saw_text, stamp_time
from faker_kit_loop import CLOSED, Loop
from faker_kit_passes import Budget, Checkpoint, Reach, out_of_time
from faker_kit_pickup import needs_brief
from faker_kit_reports import OPS_FIELD, Report
from faker_kit_session_card import owner_hold, steered, steered_at
from faker_kit_text import refresh

EXPIRY_WINDOW = 30 * 60
EXTEND_BELOW = 2 * 3600
HEARTBEAT_EVERY = 3600
ENDED_THREADS = ("completed", "failed", "interrupted")
CAUSE_LIST = 5
DRAFT_AFTER_SESSION_MINUTES = 30
READY = "faker-kit loop ready"
LIVE_PARTS = ("in-progress", "ready-to-merge")
RECONCILE = "faker-kit loop reconcile"
PENDING_RUN = "pending"
LAUNCH_RUN = f"{PENDING_RUN} launch"
LAUNCH_CLAIM_STALE_SECONDS = 30 * 60
STALE_LAUNCH_REASON = f"faker-kit: a launch claim older than {LAUNCH_CLAIM_STALE_SECONDS // 60} minutes with no session recorded counts as a failed launch"


def review_summary(waiting: list[Card]) -> str:
    rows = [c.header.fields for c in waiting if c.header]
    return "; ".join(f"card {c.id} {CLASS_WORDS.get(f.get('Item', ''), 'item')} from {f.get('Reviewer', '?')} on PR #{f.get('PRs', '?')}" for c, f in zip(waiting, rows, strict=False))


def summary_items_summary(waiting: list[Card]) -> str:
    rows = [c.header.fields for c in waiting if c.header]
    return "; ".join(f"card {c.id} {CLASS_WORDS.get(f.get('Item', ''), 'item')} on PR #{f.get('PRs', '?')}" for c, f in zip(waiting, rows, strict=False))


def is_summary_item(card: Card) -> bool:
    return card.header is not None and card.header.fields.get("Source") == SOURCE_SUMMARY


def owner_item(card: Card) -> bool:
    return card.header is not None and (card.header.fields.get("Item") == OWNER_QUESTION or owner_only(card))


def open_card(card: Card) -> bool:
    fields = card.header.fields if card.header else {}
    return not card.archived and card.status != "done" and fields.get("State") not in CLOSED


def chief_part(card: Card) -> bool:
    return card.header is not None and card.header.fields.get("Kind") == "part" and (card.key or "").startswith(f"faker-kit:{CHIEF_KEY}:")


def unit_card(card: Card, project: str | None) -> bool:
    fields = card.header.fields if card.header else {}
    return fields.get("Kind") == "unit" and (project is None or fields.get("Project") == project)


def session_of(header: Header) -> str | None:
    run = header.fields.get("Run", "")
    return run.split(" session ", 1)[1] if " session " in run else None


def launching(card: Card) -> bool:
    return card.header is not None and card.header.fields.get("Run", "").startswith(f"{LAUNCH_RUN} ")


def launch_started(card: Card) -> float | None:
    try:
        return float(card.header.fields["Launch-at"]) if card.header is not None else None
    except (KeyError, ValueError):
        return None


def stale_launch(card: Card, now: float) -> bool:
    started = launch_started(card)
    return launching(card) and card.header is not None and not card.header.lines("Session") and (started is None or now - started >= LAUNCH_CLAIM_STALE_SECONDS)


def when(seconds: float | None) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if seconds is not None else "an unknown time"


def existing_session(card: Card, unit: str) -> str:
    header = card.header
    started = when(launch_started(card))
    links = header.lines("Session") if header else []
    link = links[-1] if links else (session_of(header) if header and not launching(card) else None)
    if link is None:
        return (f"the unit card {card.id} for {unit} has no session link yet: a launch is in progress (started {started}), so no second session was launched; "
                f"wait for it, then faker-kit session summary {unit}")
    run = (header.fields.get("Run", "") if header else "").split(" ", 1)[0]
    return (f"the unit card {card.id} for {unit} already has a session: {link} (started {started}, run {run if run.isdigit() else 'unknown'}), "
            f"so no second session was launched; read it with faker-kit session summary {unit}, steer it with faker-kit session steer {unit}")


def release_launch(kanban: Kanban, card: Card, reason: str, now: float, repo: str | None, extra: dict[str, str | None] | None = None) -> None:
    if kanban.live_run(card.id) is not None:
        kanban.release(card.id, reason)
    fresh = kanban.find_card(card.key or "")
    if fresh is not None and fresh.header is not None:
        changes: dict[str, str | None] = {"Run": None, "Launch-at": None, FAILED_FIELD: f"{when(now)} {scrub(reason)}"[:300].replace("\n", " "),
                                              WAITS_FIELD: waits_after(fresh.header.fields, now), **dict.fromkeys(extra or {})}
        kanban.edit_body_if_changed(fresh.id, refresh(fresh.header.with_fields(changes), fresh.title, repo), fresh.header)


def session_label(header: Header) -> str:
    return session_of(header) or (header.lines("Session") or ["launched"])[-1]


def live_unit(card: Card, open_units: dict[tuple[str, str], dict]) -> dict | None:
    fields = card.header.fields if card.header else {}
    pull = open_units.get((fields.get("Project", ""), card.slug))
    if pull is not None:
        return {"pr": pull}
    if card.header and card.header.fields.get("Thread-state") in ENDED_THREADS:
        return None
    if card.header and ((card.header.fields.get("Run") and not launching(card)) or card.header.lines("Session")):
        return {"session": session_of(card.header) or "launched"}
    return None


def as_bot(card: Card, command: str, role: str) -> str:
    return f"{command} (in {card.assignee}'s chat)" if role == "chief" and card.assignee else command


def last_acceptance(kanban: Kanban, card: Card) -> dict | None:
    events = kanban.shown(card.id).get("events")
    found = [e for e in events if isinstance(e, dict) and e.get("kind") == "pr_acceptance" and isinstance(e.get("payload"), dict)] if isinstance(events, list) else []
    return found[-1]["payload"] if found else None


def minutes(seconds: float) -> int:
    return int(seconds // 60)


def session_ended(kanban: Kanban, card: Card, pull: dict, summary_time: Callable[[dict], float | None]) -> float | None:
    posted = summary_time(pull)
    if posted is not None:
        return posted
    if kanban.live_run(card.id) is not None:
        return None
    runs = kanban.shown(card.id).get("runs")
    ends = [r["ended_at"] for r in runs if isinstance(r, dict) and isinstance(r.get("ended_at"), (int, float)) and not isinstance(r["ended_at"], bool)] if isinstance(runs, list) else []
    return float(max(ends)) if ends else None


def heartbeat_due(run: dict[str, object], now: float) -> bool:
    seen = [v for v in (run.get("last_heartbeat_at"), run.get("started_at")) if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return bool(seen) and now - max(seen) >= HEARTBEAT_EVERY


def sweep(kanban: Kanban, card: Card, now: float) -> tuple[str, bool] | None:
    run = kanban.live_run(card.id)
    expires = run.get("claim_expires") if run else None
    if run is None or not isinstance(expires, (int, float)) or (expires - now >= EXTEND_BELOW and not heartbeat_due(run, now)):
        return None
    left = minutes(expires - now)
    try:
        kanban.heartbeat(card.id, int(str(run["id"])), "faker-kit: session or pull request still live")
    except KanbanError as err:
        return f"claim of run {run['id']} expires in {left}m and could not be extended ({scrub(str(err))[:120]})", True
    after = (kanban.live_run(card.id) or {}).get("claim_expires")
    if not isinstance(after, (int, float)) or after - now < EXPIRY_WINDOW:
        return f"claim of run {run['id']} expires in {left}m; the heartbeat did not extend it past {minutes(EXPIRY_WINDOW)}m", True
    if expires - now < EXPIRY_WINDOW:
        return f"claim of run {run['id']} was {left}m from expiry; extended to {minutes(after - now)}m", False
    return None


def payload_ref(payload: dict[str, object]) -> str:
    head = payload.get("head_sha")
    return f"head {head[:12]}" if isinstance(head, str) and head else scrub(json.dumps(payload, sort_keys=True))[:80]


def duplicate_groups(rows: list[EvidenceRow]) -> list[dict]:
    groups: dict[tuple[str, str], list[EvidenceRow]] = {}
    for row in rows:
        groups.setdefault((row.kind, json.dumps(row.payload, sort_keys=True)), []).append(row)
    return [{"kind": kind, "payload": payload_ref(found[0].payload), "count": len(found), "runs": sorted({r.run_id for r in found if r.run_id is not None}), "rows": [r.id for r in found]}
            for (kind, _), found in groups.items() if len(found) > 1]


CAUSES = {
    "done_not_closed": "faker-kit loop reconcile (a merged pull request closes its card; a card Kanban refused retries on its own hold)",
    "stale": "faker-kit loop reconcile (re-claims a live unit and heartbeats it); faker-kit loop thread <unit> --state running|completed|failed|interrupted for a T3 unit",
    "waiting_on_cap": "none: the unit launches when a running unit's pull request merges (faker-kit pickup status shows the free slots)",
    "waiting_on_dependency": "none: the unit follows the cards it waits on; finish or close those",
    "truly_idle": "pickup launches it when it is on; otherwise write its brief and run faker-kit launch, or close it with faker-kit loop close",
}
STALE_CLASSES = ("claim_expiring", "stale_blocked", "live_not_running")
DONE_CLASSES = ("merged_not_done",)


def cause_view(found: dict[str, list[str]]) -> dict[str, dict]:
    return {name: {"count": len(found.get(name, [])), "cards": found.get(name, [])[:CAUSE_LIST], "more": max(0, len(found.get(name, [])) - CAUSE_LIST), "fix": fix}
            for name, fix in CAUSES.items()}


def check(kanban: Kanban, role: str, project: str | None, open_units: dict[tuple[str, str], dict], now: float, bot: str | None = None, evidence: bool = False,
          summary_time: Callable[[dict], float | None] | None = None, budget: Budget | None = None, checkpoint: Checkpoint | None = None,
          free_slots: Callable[[list[Card], str], int | None] | None = None, report_of: Callable[[Card], Report | None] | None = None) -> dict:
    scope = None if role == "chief" else project
    cards = kanban.cards(False)
    by_id = {c.id: c for c in cards}
    reviewing = items_by_unit(cards)
    known = {(c.header.fields.get("Project", ""), c.slug) for c in cards if c.header and unit_card(c, None)}
    findings: list[dict] = []
    causes: dict[str, list[str]] = {}
    sweeps = role != "chief" and kanban.board().dispatch_mode == EXTERNAL

    def tally(cause: str, card: Card) -> None:
        causes.setdefault(cause, []).append(card.ref or card.id)

    def report(kind: str, card: Card | None, subject: str, saw: str, fix: str, action: bool = True, extra: dict | None = None, pull: dict | None = None,
               about: Sequence[str] = ("",)) -> None:
        if card is not None and (kind in DONE_CLASSES or kind in STALE_CLASSES):
            tally("done_not_closed" if kind in DONE_CLASSES else "stale", card)
        fields = card.header.fields if card is not None and card.header else {}
        number = str(pull["number"]) if pull else fields.get("PRs", "")
        head = str((pull.get("head") or {}).get("sha") or "") if pull else fields.get("Head", "")
        findings.append({"class": kind, "card": card.id if card else None, "subject": subject, "saw": saw, "fix": fix, "needs_action": action,
                         "told_keys": ["|".join((card.id if card else subject, kind, number, head, item)) for item in about],
                         "line": f"{card.id if card else 'no card'} {subject}: {saw}; fix: {fix}", **(extra or {})})

    def examine(card: Card) -> None:
        assert card.header is not None
        fields = card.header.fields
        ident = (card.key or "").rsplit(":", 1)[-1]
        subject = f"unit {card.slug}" if fields.get("Kind") == "unit" else f"part {ident}"
        if evidence:
            groups = duplicate_groups(kanban.evidence_list(card.id))
            if groups:
                shown = "; ".join(f"{g['kind']} x{g['count']} ({g['payload']}) on runs {','.join(str(r) for r in g['runs'])}" for g in groups)
                report("duplicate_evidence", card, subject, f"duplicate evidence rows: {shown}",
                       "none to run: hermes kanban evidence takes add and list only, so the kit lists the rows and never removes one; no pass adds further copies", False)
                findings[-1]["duplicates"] = groups
        if completion_pending(card):
            payload = last_acceptance(kanban, card)
            failed = payload is not None and payload.get("classification") != "success"
            noted = fields.get("Acceptance", "")
            said = (f"acceptance {payload.get('classification')}: {scrub(str(payload.get('detail') or ''))[:120]}" if payload is not None and failed
                    else (f"acceptance {scrub(noted)[:160]}" if noted else "no acceptance receipt yet"))
            fix = ("the pull request is in another repository than the card's contract names: the owner closes the card with faker-kit loop close --as folded, or recreates it"
                   if noted.startswith("mismatch") or (failed and payload is not None and payload.get("classification") == "mismatch") else "none: loop reconcile retries completion on its own hold")
            if card.status == "blocked" and kanban.given_up_on_stale_claim(card):
                said, fix = f"{said}; Kanban gave the card up after two stale claims", f"hermes kanban unblock {card.id} (the owner or the chief runs it; the kit never does), then reconcile completes"
            report("merged_not_done", card, subject, f"merged and closed in the kit, Kanban has not completed it ({said})", fix, False)
            return
        if card.status == "blocked" and kanban.given_up_on_stale_claim(card):
            report("stale_blocked", card, subject, "Kanban gave the card up after two stale claims", f"hermes kanban unblock {card.id} (the owner or the chief runs it; the kit never does)")
            return
        if not open_card(card):
            return
        payload = last_acceptance(kanban, card) if fields.get("PRs") else None
        if payload is not None and payload.get("classification") != "success":
            report("merged_not_done", card, subject, f"merged pull request not done: acceptance {payload.get('classification')}: {scrub(str(payload.get('detail') or ''))[:120]}",
                   as_bot(card, RECONCILE, role), about=(f"{payload.get('classification')}: {payload.get('detail') or ''}",))
            return
        if fields.get("Kind") == "unit":
            held = reviewing.get((fields.get("Project", ""), card.slug)) or []
            summaries = [c for c in held if is_summary_item(c)]
            waiting = [c for c in held if not is_summary_item(c)]
            if summaries:
                report("summary_item_open", card, subject, f"{len(summaries)} item(s) the closing summary left open: {summary_items_summary(summaries)}; the unit stays in progress",
                       "handle each, then faker-kit item close <card> --resolution TEXT (the project bot for follow-up work and missing verification; the chief records the owner's answer "
                       "to an owner question); only the owner waives one, through the chief: faker-kit item waive <card> --reason TEXT", pull=open_units.get((fields.get("Project", ""), card.slug)),
                       about=[c.id for c in summaries])
            if waiting:
                report("review_open", card, subject, f"{len(waiting)} review item(s) open: {review_summary(waiting)}",
                       "the owning session addresses each item and the reviewer approves or resolves the thread (the kit closes the item on its next faker-kit item scan); "
                       "only the owner waives one, through the chief: faker-kit item waive <card> --reason TEXT", pull=open_units.get((fields.get("Project", ""), card.slug)),
                       about=[c.id for c in waiting])
            failed = failed_launch(card) if role == "project" and not live_unit(card, open_units) else None
            if failed is not None:
                if now >= failed.again_at:
                    report("launch_again", card, subject, f"the launch failed {failed.tries} time(s), last at {when(failed.at)}: {failed.reason}",
                           f"it waited long enough, so launch it again: faker-kit launch --brief-file ~/.hermes/faker-kit/briefs/{card.assignee}/{card.slug}.md; when it fails again the kit "
                           "waits longer and wakes you, and the kit itself tells the owner", about=(when(failed.at),))
                return
            if role == "project" and bot and project and needs_brief(card, bot, project) and not live_unit(card, open_units):
                tally("truly_idle", card)
                report("needs_brief", card, subject, "ready, but only a title and no owner decisions, so pickup never launches it", "ask the chief for a brief or owner decisions", False)
                return
            live = live_unit(card, open_units)
            if not live and card.status in ("ready", "todo"):
                free = free_slots(cards, fields.get("Project", "")) if free_slots is not None else None
                tally("waiting_on_dependency" if card.status == "todo" or fields.get("Waits-on") else "waiting_on_cap" if free == 0 else "truly_idle", card)
            owner_waits = bool(owner_hold(card.header, fields.get("Head", ""))) or any(owner_item(c) for c in summaries)
            flag = flag_of(fields, stamp_time(steered_at(card.header)), now, bool(live and live.get("pr")), report_of(card) if report_of is not None else None, last_message_at(card.header),
                           owner_waits) if live else None
            if flag is not None:
                session = session_label(card.header)
                said = f"{saw_text(flag, str(session))}; finished: {fields['Finished']}; output: {compact_output(fields)}" if fields.get("Finished") else saw_text(flag, str(session))
                report(flag.cls, card, subject, said, as_bot(card, fix_text(flag, card.slug, str(session), steered(card.header), bool(fields.get("PRs")) or bool(live and live.get("pr")),
                                                                                fields.get("Backend") == "t3code", bool(fields.get(OPS_FIELD))), role),
                       extra={"unit": card.slug, "session": str(session), "wake_key": f"{card.slug}|{session}|{flag.cls}" + (f"|{int(flag.quiet_since)}" if flag.quiet_since is not None else ""),
                              "daily": flag.cls != "finished_no_output" and flag.quiet_since is None})
            draft = live.get("pr") if live else None
            if summary_time is not None and draft is not None and draft.get("draft"):
                try:
                    ended = session_ended(kanban, card, draft, summary_time)
                except Refused as err:
                    ended, reach.unread[card.id] = None, scrub(str(err))[:160]
                if ended is not None and now - ended >= DRAFT_AFTER_SESSION_MINUTES * 60:
                    report("draft_after_session", card, subject, f"PR #{draft['number']} is still a draft {minutes(now - ended)}m after its session finished",
                           as_bot(card, f"{READY} (marks it when the checks passed; --dry-run says why not), or the owner reads the closing summary and marks it ready", role), pull=draft)
            if card.status != "running" and live:
                pull = live.get("pr")
                what = f"PR #{pull['number']} {'draft ' if pull.get('draft') else ''}open" if pull else f"session {live['session']} live"
                report("live_not_running", card, subject, f"{what}, card {card.status}, no run", as_bot(card, RECONCILE, role), pull=pull, about=("" if pull else str(live["session"]),))
            elif card.status == "running" and sweeps:
                swept = sweep(kanban, card, now)
                if swept:
                    report("claim_expiring", card, subject, swept[0], RECONCILE, swept[1], pull=live.get("pr") if live else None)
            return
        state = part_entry(card)["state"]
        units = [by_id[p] for p in kanban.parents(card.id) if p in by_id]
        owner_bot = fields.get("Bot", "the project bot")
        if state in LIVE_PARTS and not units:
            report("part_inconsistent", card, subject, f"ledger {state}, no unit card linked", f"faker-kit loop unit <unit-id> --part {ident} (in {owner_bot}'s chat)", about=("no unit card",))
        elif state in LIVE_PARTS and not any(u.status in ("running", "done") for u in units):
            report("part_inconsistent", card, subject, f"ledger {state}, no unit card running ({', '.join(f'{u.id} {u.status}' for u in units)})",
                   f"{RECONCILE} (in {owner_bot}'s chat), or faker-kit loop set {ident} --state waiting --waits-on <project>#<n>", about=("no unit running: " + ",".join(sorted(u.id for u in units)),))
        elif units and all(u.status == "done" for u in units) and card.status in ("ready", "todo"):
            tally("done_not_closed", card)
            report("part_inconsistent", card, subject, f"every unit card done, part card {card.status}", f"{RECONCILE}, or faker-kit loop set {ident} --state <merged|abandoned>",
                   about=("every unit done",))

    todo = [c for c in cards if c.header is not None and not c.archived and (unit_card(c, scope) or (role == "chief" and chief_part(c)))]
    if checkpoint is not None:
        todo = checkpoint.order(todo)
        checkpoint.keep_only(todo)
    reach = Reach(candidates=len(todo))
    for index, card in enumerate(todo):
        if out_of_time(budget, reach.reached + len(reach.unread)):
            reach.unreached = tuple(c.id for c in todo[index:])
            break
        try:
            examine(card)
        except KanbanError as err:
            reach.unread[card.id] = scrub(str(err))[:160]
            report("unread", card, f"card {card.slug}", f"could not be read ({reach.unread[card.id]})", "none to run: the next pass reads it again", False)
        else:
            reach.reached += 1
        if checkpoint is not None:
            checkpoint.mark(card)
    archived_keys: set[str | None] | None = None
    for (proj, unit), pull in sorted(open_units.items()):
        if (proj, unit) not in known:
            archived_keys = {c.key for c in kanban.cards(True)} if archived_keys is None else archived_keys
            if unit_key(proj, unit) in archived_keys:
                continue
            report("live_not_running", None, f"unit {unit} in {proj}", f"PR #{pull['number']} open, no unit card", f"faker-kit loop unit {unit} --pr {pull['number']}", pull=pull)
    action = [f for f in findings if f["needs_action"]]
    return {"findings": findings, "lines": [f["line"] for f in findings], "ok": not action and reach.complete, "needs_action": bool(action), "causes": cause_view(causes), **reach.view()}


def claimable(card: Card, project: str, bot: str, open_units: dict[tuple[str, str], dict]) -> bool:
    return unit_card(card, project) and card.assignee == bot and open_card(card) and card.status == "ready" and bool(live_unit(card, open_units))


def extendable(card: Card, project: str, bot: str) -> bool:
    return unit_card(card, project) and card.assignee == bot and open_card(card) and card.status == "running"


def settle_run_line(kanban: Kanban, card: Card, run_id: object, label: str, repo: str | None) -> None:
    if card.header is not None and card.header.fields.get("Run", "").startswith(f"{PENDING_RUN} "):
        kanban.edit_body_if_changed(card.id, refresh(card.header.with_fields({"Run": f"{run_id} session {label}"}), card.title, repo), card.header)


def extend(kanban: Kanban, card: Card, now: float) -> dict[str, str] | None:
    before = (kanban.live_run(card.id) or {}).get("claim_expires")
    swept = sweep(kanban, card, now)
    after = (kanban.live_run(card.id) or {}).get("claim_expires")
    if swept is not None:
        return {"claim": "extend_failed" if swept[1] else "extended", "detail": swept[0]}
    return {"claim": "extended", "detail": "claim extended"} if after != before else None


def hold_live_units(kanban: Kanban, project: str, bot: str, open_units: dict[tuple[str, str], dict], now: float, repo: str | None,
                    budget: Budget | None = None) -> tuple[list[dict], list[str]]:
    done: list[dict] = []
    skipped: list[str] = []
    for card in kanban.cards(False):
        if unit_card(card, project) and card.assignee == bot and open_card(card) and stale_launch(card, now):
            try:
                release_launch(kanban, card, STALE_LAUNCH_REASON, now, repo)
                done.append({"unit": card.slug, "card": card.id, "claim": "released", "detail": STALE_LAUNCH_REASON})
            except KanbanError as err:
                done.append({"unit": card.slug, "card": card.id, "claim": "refused", "detail": scrub(str(err))[:160]})
            continue
        claiming = claimable(card, project, bot, open_units)
        if not claiming and not extendable(card, project, bot):
            continue
        if budget is not None and budget.spent():
            skipped.append(card.slug)
            continue
        label = (session_of(card.header) if card.header else None) or f"unit {card.slug} reconcile"
        try:
            if claiming:
                held = hold(kanban, card, label)
                done.append({"unit": card.slug, **held})
                if held["claim"] == "claimed":
                    settle_run_line(kanban, card, held["run_id"], label, repo)
            else:
                extended = extend(kanban, card, now)
                if extended is not None:
                    done.append({"unit": card.slug, "card": card.id, **extended})
        except KanbanError as err:
            done.append({"unit": card.slug, "card": card.id, "claim": "refused", "detail": scrub(str(err))[:160]})
    return done, skipped


def align(kanban: Kanban, home: Path, bot: str, repos: dict[str, str], apply: bool) -> dict:
    plan: list[dict] = []
    with Loop(home, bot).locked():
        if apply:
            kanban.require_external()
        cards = kanban.cards(False)
        by_id = {c.id: c for c in cards}
        for card in cards:
            if chief_part(card) and open_card(card) and card.header is not None:
                row = refresh_work(kanban, card, by_id, repos.get(card.header.fields.get("Project", "")), apply)
                if row:
                    plan.append(row)
    return {"dry_run": not apply, "changes": plan, "count": len(plan)}
