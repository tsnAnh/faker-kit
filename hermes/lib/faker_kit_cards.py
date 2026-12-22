from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from faker_kit_attempts import MergedCheck, predecessors
from faker_kit_gh import scrub
from faker_kit_guard.t3code import SECRET_SHAPES
from faker_kit_kanban import ACCEPTANCE_CLASSIFICATIONS, CLAIM_TTL, AlreadyDone, Card, EvidenceRow, FailedCheck, Header, Kanban, KanbanError, NewCard, Receipt
from faker_kit_loop import (
    CLOSED,
    DEFAULT_OUTCOME,
    OUTCOMES,
    PAL_OUTCOME,
    STAGES,
    STATES,
    Loop,
    LoopError,
    apply_update,
    check_new,
    check_update,
    digest_view,
    held_part,
    new_entry,
    parse_evidence,
    part_row,
    show_view,
)
from faker_kit_merge import unit_of
from faker_kit_packet import packet_of, with_packet
from faker_kit_refs import belongs_elsewhere, clean_phrase, ensure_prefix, find_ref, foreign, known_ref, next_ref, numbered, owner_of, with_ref
from faker_kit_reports import OPS_FIELD, reserved_refusal
from faker_kit_session_card import steered
from faker_kit_story import check_origin
from faker_kit_text import WAITING_FOR_ACCEPTANCE, WAITING_NOTE, one_line, pull_numbers, refresh, summary_of, work_sentence
from faker_kit_units import brief_source, read_units, unit_index

CHIEF_KEY = "chief"
STAGE_KIND = {"built": "artifact_built", "installed": "app_installed", "verified": "other_result"}
STAGE_FIELDS = {"built": ("name", "sha256"), "installed": ("app_id", "artifact_sha256", "host", "readback_sha256")}
VERIFIED_NAME = "faker-kit-verified"
MAX_CARD_REF = 600
UNIT_ID = re.compile(r"\A[a-z0-9][a-z0-9-]{0,63}\Z")
DIGEST_FILE = "kanban-digest.json"
PR_EVIDENCE = ("pr_published", "pr_merged")
DEFERRED_EVIDENCE = "saved on the part card; its unit cards are not done, so Kanban takes no claim yet and completion adds the evidence to Kanban"
CLOSE_KINDS = ("abandoned", "folded", "superseded", "duplicate", "junk")
MAX_REASON = 300
LINE_BREAKS = frozenset("\u0085\u2028\u2029")
SHA256 = re.compile(r"\b[0-9a-f]{64}\b")
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.]+)?)(?![\w.])")
DEVICE = re.compile(r"\b(emulator-\d+)\b|\bdevice[ =:]+([A-Za-z0-9_.:-]+)")
HEX64 = re.compile(r"[0-9a-f]{64}")
HASH_FIELDS = frozenset({"sha256", "artifact_sha256", "readback_sha256"})
MAX_BUILT_NAME = 500
MAX_DETAIL = 400
MAX_LINE_CHECKS = 3
MAX_WAITING = 300
NO_RECEIPT = "receipt: none for this run"
REFUSAL_CLASS = re.compile(r"PR acceptance (" + "|".join(ACCEPTANCE_CLASSIFICATIONS) + r")\b")


def completion_pending(card: Card) -> bool:
    fields = card.header.fields if card.header else {}
    return not card.archived and card.status != "done" and fields.get("State") == "merged"


def part_key(part_id: int) -> str:
    return f"faker-kit:{CHIEF_KEY}:{part_id}"


def unit_key(project: str, unit_id: str) -> str:
    return f"faker-kit:{project}:{unit_id}"


def outcome_contract(outcome: str, repo: str) -> str:
    contract: dict[str, object] = {"kind": PAL_OUTCOME[outcome]}
    if outcome == DEFAULT_OUTCOME:
        contract["repo"] = repo
    if outcome == "verified":
        contract.update({"name": VERIFIED_NAME, "required_fields": ["receipt"]})
    return json.dumps(contract, sort_keys=True, separators=(",", ":"))


def completion_contract(repo: str) -> str:
    return f"fleet-ci:{repo}"


def one_line_form(stage: str) -> str:
    if stage == "built":
        return '--evidence built="<what was built> <its sha256, 64 lowercase hex>"'
    if stage == "installed":
        return '--evidence installed="app_id=<app-id> host=<host> artifact_sha256=<64 hex> readback_sha256=<64 hex read back from the installed artifact>"'
    return f'--evidence {stage}="<what was {stage}, in one line of plain text>"'


def json_form(stage: str) -> str:
    record = {f: "<64hex>" if f in HASH_FIELDS else "..." for f in STAGE_FIELDS[stage]}
    return f"--evidence '{stage}={json.dumps(record, separators=(',', ':'))}'"


def stage_hint(stage: str) -> str:
    if stage == "verified":
        return f"write it as {one_line_form(stage)}; the command builds the {STAGE_KIND[stage]} record itself"
    note = "; the command never fills in readback_sha256, it must come from reading the installed artifact" if stage == "installed" else ""
    return f"write it as {one_line_form(stage)} or as {json_form(stage)}{note}"


def one_line_payload(text: str, head: str | None) -> dict[str, object]:
    facts: dict[str, object] = {"text": text}
    if head:
        facts["head_sha"] = head
    if found := SHA256.search(text):
        facts["sha256"] = found.group(0)
    if found := VERSION.search(text):
        facts["version"] = found.group(1)
    if found := DEVICE.search(text):
        facts["device"] = found.group(1) or found.group(2)
    return facts


def line_fields(stage: str, line: str) -> dict[str, object]:
    words = line.split()
    if stage == "built":
        hashes = {w for w in words if HEX64.fullmatch(w)}
        name = " ".join(w for w in words if w not in hashes)
        missing = [f for f, absent in (("name", not name), ("sha256", not hashes)) if absent]
        if missing or len(hashes) > 1:
            problem = f"has no {' or '.join(missing)}" if missing else "names more than one sha256"
            raise LoopError(f"the built evidence line {problem}; {stage_hint(stage)}")
        return {"name": name, "sha256": next(iter(hashes))}
    given: dict[str, str] = {}
    for word in words:
        key, sep, value = word.partition("=")
        if sep and key in STAGE_FIELDS[stage] and value and given.setdefault(key, value) != value:
            raise LoopError(f"the {stage} evidence line gives {key} twice with different values; {stage_hint(stage)}")
    if missing := [f for f in STAGE_FIELDS[stage] if f not in given]:
        raise LoopError(f"the {stage} evidence line has no {', '.join(missing)}, and the command does not guess them; {stage_hint(stage)}")
    return dict(given)


def stage_fields(stage: str, loaded: dict[str, object]) -> dict[str, object]:
    fields = STAGE_FIELDS[stage]
    texts = {f: v for f, v in loaded.items() if isinstance(v, str) and v.strip()}
    if sorted(loaded) != list(fields) or sorted(texts) != list(fields):
        raise LoopError(f"the {stage} evidence needs exactly these text fields: {', '.join(fields)}; {stage_hint(stage)}")
    for f in fields:
        if f in HASH_FIELDS and not HEX64.fullmatch(texts[f]):
            raise LoopError(f"the {stage} evidence field {f} must be 64 lowercase hex characters; {stage_hint(stage)}")
    if stage == "built" and len(texts["name"]) > MAX_BUILT_NAME:
        raise LoopError(f"the built evidence field name is at most {MAX_BUILT_NAME} characters")
    return {f: texts[f] for f in fields}


def stage_payload(stage: str, ref: str, head: str | None = None) -> dict[str, object]:
    if not ref.lstrip().startswith("{"):
        if stage == "verified":
            return {"name": VERIFIED_NAME, "receipt": one_line_payload(ref, head)}
        return stage_fields(stage, line_fields(stage, ref))
    hint = stage_hint(stage)
    try:
        loaded = json.loads(ref)
    except ValueError:
        raise LoopError(f"the {stage} evidence is not valid JSON; {hint}") from None
    if not isinstance(loaded, dict):
        raise LoopError(hint)
    if stage == "verified":
        receipt = loaded.get("receipt")
        if set(loaded) - {"name", "receipt"} or loaded.get("name", VERIFIED_NAME) != VERIFIED_NAME or not isinstance(receipt, dict) or not receipt:
            raise LoopError(f"the verified evidence JSON is {{\"receipt\": {{...}}}}; or {hint}")
        return {"name": VERIFIED_NAME, "receipt": receipt}
    return stage_fields(stage, loaded)


def parse_card_evidence(items: list[str], head: str | None = None) -> dict[str, dict[str, object]]:
    return {stage: stage_payload(stage, ref, head) for stage, ref in parse_evidence(items, MAX_CARD_REF).items()}


def hold(kanban: Kanban, card: Card, session: str) -> dict:
    run = kanban.live_run(card.id)
    if run is not None:
        kanban.heartbeat(card.id, int(str(run["id"])), f"faker-kit: {session} still open")
        return {"card": card.id, "claim": "heartbeat", "run_id": run["id"]}
    run_id = kanban.claim(card.id, CLAIM_TTL, session)
    return {"card": card.id, "claim": "claimed", "run_id": run_id}


def unit_view(unit: Card) -> tuple[str, str, str]:
    fields = unit.header.fields if unit.header else {}
    title = unit.title[len(unit.ref) + 1:] if unit.ref and unit.title.startswith(f"{unit.ref} ") else unit.title
    bucket = "done" if unit.status == "done" or fields.get("State") == "merged" else {"blocked": "blocked", "running": "running"}.get(unit.status, "waiting")
    return one_line(title), bucket, one_line(fields.get("Waits-on", ""))


def work_line(kanban: Kanban, part: Card, cards: dict[str, Card]) -> str:
    return work_sentence([unit_view(cards[p]) for p in kanban.parents(part.id) if p in cards])


def refresh_work(kanban: Kanban, part: Card, cards: dict[str, Card], repo: str | None, apply: bool) -> dict | None:
    if part.header is None:
        return None
    line = work_line(kanban, part, cards)
    if part.header.fields.get("Work", "") == line:
        return None
    if apply:
        kanban.edit_body_if_changed(part.id, refresh(part.header.with_fields({"Work": line or None}), part.title, repo), part.header)
    return {"part": part.key, "card": part.id, "work": line}


def let_go(kanban: Kanban, card: Card, reason: str) -> dict:
    if kanban.live_run(card.id) is None:
        return {}
    kanban.release(card.id, reason)
    return {"card": card.id, "claim": "released"}


def stage_ref(payload: dict[str, object]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def number(value: str | None, card: Card, name: str) -> float:
    try:
        return float(value) if value is not None else 0.0
    except ValueError:
        raise KanbanError(f"card {card.id} is not in the expected shape ({name}); nothing was changed") from None


def part_entry(card: Card) -> dict:
    header = card.header
    shape = KanbanError(f"card {card.id} is not in the expected shape; nothing was changed")
    if header is None or header.fields.get("Kind") != "part":
        raise shape
    fields = header.fields
    try:
        ident = int(header.key.rsplit(":", 1)[1])
        prs = [int(p) for p in fields.get("PRs", "").split(",") if p]
    except ValueError:
        raise shape from None
    outcome, state = fields.get("Outcome", ""), fields.get("State", "")
    if outcome not in OUTCOMES or state not in STATES or "Project" not in fields or "Bot" not in fields:
        raise shape
    stages: dict[str, str] = {}
    for line in header.lines("Stage"):
        stage, _, ref = line.partition("=")
        if stage not in STAGES:
            raise shape
        stages[stage] = ref
    packet = packet_of(header)
    return {"id": ident, "project": fields["Project"], "bot": fields["Bot"], "part": summary_of(header, card.title), "decisions": fields.get("Decisions", ""),
            **({"packet": packet} if packet else {}), **({"origin": fields["Origin"]} if fields.get("Origin") else {}), "outcome": outcome, "stages": stages, "state": state, "prs": prs,
            "waits_on": fields.get("Waits-on"),
            "added": number(fields.get("Added"), card, "Added"), "updated": number(fields.get("Updated"), card, "Updated"), "reported": fields.get("Reported")}


def entry_header(entry: dict, base: Header | None = None, history: tuple[tuple[str, str], ...] = ()) -> Header:
    changes: dict[str, str | None] = {
        "Key": part_key(entry["id"]), "Kind": "part", "Project": entry["project"], "Bot": entry["bot"], "Outcome": entry["outcome"], "State": entry["state"],
        "Waits-on": entry.get("waits_on"), "PRs": ",".join(str(p) for p in entry["prs"]) or None, "Reported": entry.get("reported"),
        "Added": str(float(entry["added"])), "Updated": str(float(entry["updated"])), "Decisions": entry.get("decisions") or None, "Origin": entry.get("origin") or None}
    stages = tuple(("Stage", f"{stage}={ref}") for stage, ref in sorted((entry.get("stages") or {}).items()))
    if base is None:
        return Header({k: v for k, v in changes.items() if v is not None}, (*stages, *history))
    kept = tuple((name, value) for name, value in base.repeated if name != "Stage")
    return base.with_fields({k: v for k, v in changes.items() if k != "Decisions" or v}, (*stages, *kept))


def part_cards(kanban: Kanban) -> list[Card]:
    return [c for c in kanban.cards(True) if c.header is not None and c.header.fields.get("Kind") == "part" and c.key is not None and c.key.startswith(f"faker-kit:{CHIEF_KEY}:")]


def ledger_max(home: Path, chief: str) -> int:
    parts = Loop(home, chief).read()["parts"]
    return max((int(p["id"]) for p in parts), default=0)


def read_digest_at(home: Path) -> float | None:
    try:
        value = json.loads((home / DIGEST_FILE).read_text()).get("at")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError):
        raise LoopError(f"{DIGEST_FILE} cannot be read; nothing was changed") from None
    return float(value) if isinstance(value, (int, float)) else None


def write_digest_at(home: Path, at: float) -> None:
    path = home / DIGEST_FILE
    tmp = path.with_name(f".{DIGEST_FILE}.{os.getpid()}")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps({"at": at}))
    tmp.replace(path)


class CardLoop:
    def __init__(self, kanban: Kanban, home: Path, bot: str, repos: dict[str, str] | None = None) -> None:
        self.kanban, self.home, self.bot, self.repos = kanban, home, bot, repos or {}

    def locked(self) -> contextlib.AbstractContextManager[None]:
        return numbered(self.home, self.bot)

    def entries(self) -> list[dict]:
        return sorted((part_entry(c) for c in part_cards(self.kanban)), key=lambda e: e["id"])

    def add(self, project: str, owner_bot: str, repo: str, text: str, decisions: str, now: float, outcome: str = DEFAULT_OUTCOME, title: str | None = None,
            packet: dict | None = None, origin: str | None = None) -> dict:
        part, owner_decisions = check_new(text, decisions, outcome, packet)
        try:
            origin = check_origin(origin) if origin is not None else None
        except ValueError as err:
            raise LoopError(str(err)) from None
        with self.locked():
            self.kanban.require_external()
            held_part(self.entries(), project, part)
            _, registered = ensure_prefix(self.home, project, repo)
            ref = next_ref(self.kanban.cards(True), project, self.home)
            card_title = with_ref(ref, clean_phrase(title, ref))
            next_id = max(max((e["id"] for e in self.entries()), default=0), ledger_max(self.home, self.bot)) + 1
            for _ in range(5):
                entry = {**new_entry(next_id, project, owner_bot, part, owner_decisions, outcome, now, packet), **({"origin": origin} if origin else {})}
                base = entry_header(entry).with_fields({"Ref": ref})
                header = refresh(with_packet(base, packet) if packet else base, part, repo)
                made = self.kanban.create(NewCard(part_key(next_id), card_title, header, self.bot, self.bot, outcome_contract(outcome, repo), completion_contract(repo)))
                if made.title == card_title and made.ref == ref and made.header is not None and made.header.fields.get("Project") == project:
                    return {**part_row(entry), "card": made.id, "ref": ref, "title": card_title, **prefix_note(project, ref, registered)}
                next_id += 1
        raise LoopError("could not reserve a part id; run the handoff again")

    def store_packet(self, part_id: int, packet: dict, now: float) -> dict:
        with self.locked():
            self.kanban.require_external()
            card = self.kanban.find_card(part_key(part_id), archived=True)
            if card is None or card.header is None:
                raise LoopError(f"no part {part_id}; faker-kit loop lists them")
            entry = part_entry(card)
            fresh = refresh(with_packet(card.header.with_fields({"Updated": str(float(now))}), packet), card.title, self.repos.get(entry["project"]))
            self.kanban.edit_body_if_changed(card.id, fresh, card.header)
        return {**entry, "packet": packet}

    def update(self, part_id: int, state: str | None, prs: list[int], waits_on: str | None, reported: bool, now: float, evidence: list[str] | None = None,
               head: Callable[[str, list[int]], str | None] | None = None, extra: dict[str, str | None] | None = None,
               history: str | None = None) -> dict:
        check_update(state, prs, waits_on)
        parse_card_evidence(evidence or [])
        with self.locked():
            self.kanban.require_external()
            card = self.kanban.find_card(part_key(part_id), archived=True)
            if card is None or card.header is None:
                raise LoopError(f"no part {part_id}; faker-kit loop lists them")
            entry = part_entry(card)
            payloads = parse_card_evidence(evidence or [], head(entry["project"], sorted({*entry["prs"], *prs})) if head and evidence else None)
            changed = apply_update(entry, part_id, state, prs, waits_on, reported, now, {s: stage_ref(p) for s, p in payloads.items()})
            deferred = bool(payloads) and not self.record(card, payloads)
            work = work_line(self.kanban, card, {c.id: c for c in self.kanban.cards(False)})
            header = entry_header(changed, card.header).with_fields({"Work": work or None, **(extra or {})})
            if history and ("History", history) not in header.repeated:
                header = header.with_fields({}, (*header.repeated, ("History", history)))
            fresh = refresh(header, card.title, self.repos.get(entry["project"]))
            self.kanban.edit_body_if_changed(card.id, fresh, card.header)
            if changed["state"] != entry["state"] and changed["state"] in ("abandoned", "taken-back"):
                let_go(self.kanban, card, f"faker-kit: part {part_id} is {changed['state']}")
                self.kanban.archive(card.id)
                return part_row(changed)
        row = part_row(changed)
        return {**row, "evidence_note": DEFERRED_EVIDENCE} if deferred else row

    def update_unit(self, role: str, project: str | None, target: int | str, evidence: list[str], now: float, head: Callable[[str, list[int]], str | None] | None = None,
                    quiet_deferral: bool = False) -> dict:
        if not evidence:
            raise LoopError("a unit card takes only evidence: faker-kit loop set <unit ref | card id> --evidence STAGE=REF")
        parse_card_evidence(evidence)
        with self.locked():
            self.kanban.require_external()
            card = close_target(self.kanban, self.home, role, project, target)
            header = card.header
            fields = header.fields if header else {}
            if header is None or fields.get("Kind") != "unit" or (role != "chief" and fields.get("Project") != project):
                raise LoopError(f"card {card.id} is not a unit card of {project or 'a project'}; nothing was changed")
            if card.archived or card.status == "done":
                raise LoopError(f"card {card.id} is already closed; nothing was changed")
            outcome = fields.get("Outcome", DEFAULT_OUTCOME)
            if outcome == DEFAULT_OUTCOME:
                raise LoopError(f"card {card.id} is done by a merged pull request, not by stage evidence; nothing was changed")
            prs = [int(p) for p in fields.get("PRs", "").split(",") if p.isdigit()]
            payloads = parse_card_evidence(evidence, head(fields["Project"], prs) if head else None)
            deferred = False if quiet_deferral else not self.record(card, payloads)
            held = {**dict(line.partition("=")[::2] for line in header.lines("Stage")), **{s: stage_ref(p) for s, p in payloads.items()}}
            repeated = (*(row for row in header.repeated if row[0] != "Stage"), *(("Stage", f"{s}={ref}") for s, ref in sorted(held.items())))
            fresh = refresh(header.with_fields({"Updated": str(float(now))}, repeated), card.title, self.repos.get(fields["Project"]))
            self.kanban.edit_body_if_changed(card.id, fresh, header)
        row = {"unit": card.slug, "card": card.id, "ref": card.ref, "outcome": outcome, "evidence": {s: STAGE_KIND[s] for s in payloads}}
        return {**row, "evidence_note": DEFERRED_EVIDENCE} if deferred else row

    def record(self, card: Card, payloads: dict[str, dict[str, object]]) -> bool:
        try:
            run_id = self.kanban.open_run(card.id)
            if run_id is None and card.status == "todo":
                return False
            borrowed = run_id is None
            if run_id is None:
                rows = self.kanban.evidence_list(card.id)
                payloads = {stage: p for stage, p in payloads.items() if not any(r.kind == STAGE_KIND[stage] and r.payload == p for r in rows)}
                if not payloads:
                    return True
                if card.status == "scheduled":
                    self.kanban.unblock(card.id)
                run_id = self.kanban.claim(card.id)
            try:
                for stage, payload in payloads.items():
                    self.kanban.evidence_add(card.id, run_id, STAGE_KIND[stage], payload)
            finally:
                if borrowed and completion_pending(card):
                    self.kanban.schedule(card.id, f"Status: {WAITING_FOR_ACCEPTANCE}stage evidence recorded, completion adds it on its own run{WAITING_NOTE}")
                elif borrowed:
                    self.kanban.release(card.id, "faker-kit: stage evidence recorded, claim released; completion adds it again on its own run")
        except KanbanError as err:
            raise LoopError(f"Kanban did not accept the evidence ({err}); the part was not changed") from None
        return True

    def show(self, everything: bool) -> dict:
        return show_view(self.entries(), everything)

    def digest(self, now: float) -> dict:
        with self.locked():
            out = digest_view(self.entries(), read_digest_at(self.home))
            write_digest_at(self.home, now)
        return out


def unit_header(project: str, bot: str, unit_id: str, outcome: str, part: int | None, prs: list[int], now: float, origin: str = "") -> Header:
    fields = {"Key": unit_key(project, unit_id), "Kind": "unit", "Project": project, "Bot": bot, "Outcome": outcome, "State": "in-progress",
              "PRs": ",".join(str(p) for p in prs) or None, "Part": str(part) if part is not None else None, "Origin": origin or None, "Added": str(float(now)), "Updated": str(float(now))}
    return Header({k: v for k, v in fields.items() if v is not None})


def unit_source(home: Path, bot: str, project: str, unit_id: str) -> tuple[str, str | None]:
    rows = read_units(home / "briefs" / bot / "orchestrate" / project / "units.tsv")
    found, twice = unit_index(rows)
    return brief_source(home, bot, unit_id, None if unit_id in twice else found.get(unit_id))


def replaced_part(kanban: Kanban, project: str, unit_id: str) -> int | None:
    units = {c.slug: c.header.fields.get("Part", "") for c in kanban.cards(True) if c.header is not None and c.header.fields.get("Kind") == "unit" and c.header.fields.get("Project") == project}
    return next((int(units[name]) for name in predecessors(unit_id, units) if units[name].isdigit()), None)


def create_unit(kanban: Kanban, bot: str, project: str, repo: str, unit_id: str, part: int | None, prs: list[int], now: float, home: Path, title: str | None = None,
                origin: str | None = None, review: bool = False) -> dict:
    if not UNIT_ID.match(unit_id):
        raise LoopError("a unit id is lowercase letters, digits, and hyphens, at most 64 characters")
    reserved = reserved_refusal(unit_id)
    if reserved:
        raise LoopError(reserved)
    if any(not 0 < pr < 10**9 for pr in prs):
        raise LoopError("a pull request number must be a positive integer")
    try:
        origin = check_origin(origin) if origin is not None else None
    except ValueError as err:
        raise LoopError(str(err)) from None
    kanban.require_external()
    with numbered(home, bot):
        outcome, parent, inherited = DEFAULT_OUTCOME, None, None
        key = unit_key(project, unit_id)
        existing = kanban.find_card(key)
        part = part if part is not None or existing is not None else replaced_part(kanban, project, unit_id)
        if part is not None:
            parent = kanban.find_card(part_key(part), archived=True)
            if parent is None or parent.header is None or parent.header.fields.get("Project") != project:
                raise LoopError(f"no part {part} for {project}; ask the chief which part this unit serves")
            outcome = part_entry(parent)["outcome"]
            inherited = parent.header.fields.get("Origin")
        outcome = "verified" if review else outcome
        chosen = origin or inherited
        held_origin: str | None = None
        registered = False
        recorded = sorted(set(prs))
        if existing is not None:
            have = existing.header
            if have is None:
                raise LoopError(f"card {existing.id} is not in the expected shape; nothing was changed")
            bound = recorded = sorted({*(int(p) for p in have.fields.get("PRs", "").split(",") if p.isdigit()), *prs})
            changes: dict[str, str | None] = {}
            if ",".join(str(p) for p in bound) != have.fields.get("PRs", ""):
                changes = {"PRs": ",".join(str(p) for p in bound) or None, "Updated": str(float(now))}
            if part is not None and not have.fields.get("Part"):
                changes = {**changes, "Part": str(part), "Updated": str(float(now))}
            held_origin = have.fields.get("Origin")
            if origin and held_origin and origin != held_origin:
                raise LoopError(f"unit {unit_id} already records the origin {held_origin}, so the origin {origin} was not applied and nothing was changed")
            if chosen and not held_origin:
                changes = {**changes, "Origin": chosen, "Updated": str(float(now))}
            summary = None if have.text else unit_source(home, bot, project, unit_id)[0]
            kanban.edit_body_if_changed(existing.id, refresh(have.with_fields(changes), existing.title, repo, summary), have)
            card = existing
        else:
            _, registered = ensure_prefix(home, project, repo)
            ref = next_ref(kanban.cards(True), project, home)
            phrase = clean_phrase(title, ref, unit_id)
            summary, decisions = unit_source(home, bot, project, unit_id)
            header = unit_header(project, bot, unit_id, outcome, part, sorted(set(prs)), now, chosen or "").with_fields({"Ref": ref})
            header = header.with_fields({"Decisions": decisions}) if decisions else header
            goal = summary if summary != unit_id else phrase
            card = kanban.create(NewCard(key, with_ref(ref, phrase), refresh(header, phrase, repo, goal), bot, bot, outcome_contract(outcome, repo), completion_contract(repo)))
        linked = False
        if parent is not None and card.id not in kanban.parents(parent.id):
            kanban.link(card.id, parent.id)
            linked = True
    made = {"unit": unit_id, "card": card.id, "key": key, "ref": card.ref, "title": card.title, "part": part, "outcome": outcome, "created": existing is None, "linked": linked, "prs": recorded,
            "origin": held_origin or chosen}
    if not linked:
        made["linked_note"] = ("linked says only whether this call linked the unit card under a part card, and " +
                               ("no --part was given" if part is None else f"it was already linked to part {part}") + "; the pull requests in prs are recorded on the card either way")
    return {**made, **prefix_note(project, str(card.ref), registered)}


def prefix_note(project: str, ref: str, registered: bool) -> dict[str, str]:
    note = f"{ref.split('-')[0]} was recorded for {project} now, because it had no card prefix; faker-kit add-project records one from now on"
    return {"prefix_registered": note} if registered else {}


def added_at(fields: dict[str, str]) -> float | None:
    try:
        return float(fields["Added"])
    except (KeyError, ValueError):
        return None


def unit_rows(kanban: Kanban, project: str) -> dict:
    rows = []
    for card in kanban.cards(True):
        fields = card.header.fields if card.header else {}
        if fields.get("Kind") == "unit" and fields.get("Project") == project:
            rows.append({"unit": card.slug, "ref": card.ref, "title": card.title, "card": card.id, "state": fields.get("State"),
                         "prs": [int(p) for p in fields.get("PRs", "").split(",") if p.isdigit()],
                         "part": int(fields["Part"]) if fields.get("Part", "").isdigit() else None, "outcome": fields.get("Outcome"), "closed": card.archived or fields.get("State") in CLOSED,
                         "added": added_at(fields),
                         "sessions": card.header.lines("Session") if card.header else [], "steered": card.header is not None and steered(card.header)})
    return {"units": sorted(rows, key=lambda r: r["unit"])}


def bound_pr_url(rows: list[EvidenceRow]) -> str | None:
    urls = sorted({str(row.payload["pr_url"]) for row in rows if row.kind in PR_EVIDENCE and isinstance(row.payload.get("pr_url"), str)})
    return urls[0] if urls else None


def open_unit(card: Card, project: str) -> bool:
    fields = card.header.fields if card.header else {}
    return fields.get("Kind") == "unit" and fields.get("Project") == project and not card.archived and card.status != "done" and fields.get("State") not in CLOSED


def owning_card(cards: Iterable[Card], project: str, pull: dict) -> Card | None:
    unit = unit_of(pull)
    units = [c for c in cards if c.header is not None and c.header.fields.get("Kind") == "unit" and c.header.fields.get("Project") == project]
    named = next((c for c in units if c.slug == unit), None) if unit else None
    if named is not None and open_unit(named, project):
        return named
    recording = [c for c in units if c.header is not None and open_unit(c, project) and pull.get("number") in pull_numbers(c.header)]
    return max(recording, key=lambda c: added_at(c.header.fields if c.header else {}) or 0.0) if recording else named


class PullOwners:
    def __init__(self, kanban: Kanban, project: str) -> None:
        self.kanban, self.project = kanban, project
        self.loaded: list[Card] | None = None

    def of(self, pull: dict) -> tuple[str | None, str | None]:
        unit = unit_of(pull)
        if self.loaded is None:
            self.loaded = self.kanban.cards(True)
        if unit is not None:
            owner = owning_card(self.loaded, self.project, pull)
            return owner.slug if owner is not None else unit, None
        number, url = pull.get("number"), str(pull.get("html_url") or "")
        owners: list[str] = []
        for card in self.loaded:
            fields = card.header.fields if card.header else {}
            if card.header is None or fields.get("Kind") != "unit" or fields.get("Project") != self.project:
                continue
            open_card = not card.archived and card.status != "done" and fields.get("State") not in CLOSED
            if number in pull_numbers(card.header) or (open_card and bool(url) and bound_pr_url(self.kanban.evidence_list(card.id)) == url):
                owners.append(card.slug)
        if len(owners) > 1:
            return None, f"unit cards {', '.join(sorted(owners))} all record it"
        return (owners[0] if owners else None), None


@dataclass(frozen=True)
class Merged:
    pr: int
    url: str
    head: str
    merge_commit: str


RepoIds = Callable[[str], int | None]
PULL_REPO = re.compile(r"\Ahttps://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/pull/[1-9][0-9]{0,8}\Z", re.I)


def same_repository(first: str, second: str, repo_ids: RepoIds | None) -> bool:
    if first.lower() == second.lower():
        return True
    if repo_ids is None:
        return False
    one, two = repo_ids(first), repo_ids(second)
    return one is not None and one == two


def contract_of(kanban: Kanban, card_id: str) -> tuple[str | None, str | None]:
    task = kanban.shown(card_id).get("task")
    raw = task.get("outcome_contract") if isinstance(task, dict) else None
    try:
        contract = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None, None
    if not isinstance(contract, dict):
        return None, None
    kind, repo = contract.get("kind"), contract.get("repo")
    return (kind if isinstance(kind, str) else None), (repo if isinstance(repo, str) else None)


def in_contract_repo(kanban: Kanban, card: Card, merged: Merged, repo_ids: RepoIds | None) -> tuple[Merged, str | None]:
    _, wanted = contract_of(kanban, card.id)
    pull = PULL_REPO.match(merged.url)
    if not wanted or not pull or pull.group(1).lower() == wanted.lower() or repo_ids is None:
        return merged, None
    if same_repository(pull.group(1), wanted, repo_ids):
        return replace(merged, url=f"https://github.com/{wanted}/pull/{merged.pr}"), None
    one, two = repo_ids(pull.group(1)), repo_ids(wanted)
    if one is None or two is None:
        return merged, None
    return merged, f"pull request #{merged.pr} is in {pull.group(1)}, which is not the repository {wanted} that the card's contract names (different GitHub repository ids)"


def completion_evidence(card: Card, outcome: str, merged: Merged | None, stages: dict[str, str] | None = None, contract: str | None = None) -> list[tuple[str, dict[str, object]]]:
    wanted: list[tuple[str, dict[str, object]]] = []
    if merged is not None and ((contract == "merged_pr") if contract else outcome == DEFAULT_OUTCOME):
        wanted = [("pr_published", {"pr_url": merged.url, "head_sha": merged.head}),
                  ("pr_merged", {"pr_url": merged.url, "head_sha": merged.head, "merge_commit": merged.merge_commit})]
    held = stages if stages is not None else dict(line.partition("=")[::2] for line in (card.header.lines("Stage") if card.header else []))
    for stage, ref in held.items():
        if stage in STAGE_KIND:
            with contextlib.suppress(LoopError):
                wanted.append((STAGE_KIND[stage], stage_payload(stage, ref)))
    return wanted


def release_claim(kanban: Kanban, card_id: str) -> dict:
    try:
        kanban.release(card_id, "faker-kit: completion refused, claim released so the next pass starts clean")
    except KanbanError as err:
        return {"claim_left_open": scrub(str(err))[:120]}
    return {}


def park_card(kanban: Kanban, card_id: str, reason: str, live_run: bool) -> dict:
    try:
        kanban.schedule(card_id, f"Status: {WAITING_FOR_ACCEPTANCE}{reason}{WAITING_NOTE}")
    except KanbanError as err:
        notice = f"Kanban would not schedule the card ({scrub(str(err))[:100]}); the old behaviour applies: the claim is released and the card returns to Ready"
        return {"schedule_unavailable": notice, **(release_claim(kanban, card_id) if live_run else {})}
    return {"scheduled": True}


def waiting_reason(result: dict) -> str:
    said = " ".join(f"{result.get('classification') or 'unknown'}: {result.get('detail') or ''}".split()).rstrip(": ")
    return scrub(said)[:MAX_WAITING]


def complete_card(kanban: Kanban, card: Card, outcome: str, merged: Merged | None, stages: dict[str, str] | None = None, repo_ids: RepoIds | None = None) -> dict:
    run_id: int | None = None
    try:
        if merged is not None:
            merged, other_repo = in_contract_repo(kanban, card, merged, repo_ids)
            if other_repo:
                return {"id": card.id, "completion": "refused", "classification": "mismatch", "detail": other_repo}
        contract = contract_of(kanban, card.id)[0]
        run_id = kanban.open_run(card.id)
        if run_id is None:
            if card.status == "scheduled":
                kanban.unblock(card.id)
            run_id = kanban.claim(card.id)
        for kind, payload in completion_evidence(card, outcome, merged, stages, contract):
            kanban.evidence_add(card.id, run_id, kind, payload)
        kanban.complete(card.id, run_id, merged.url if merged else "", f"Merged pull request #{merged.pr}" if merged else f"The {outcome} evidence is recorded on the card")
    except AlreadyDone:
        return {"id": card.id, "completion": "done"}
    except KanbanError as err:
        refused = {"id": card.id, "completion": "refused", **refusal_detail(kanban, card.id, run_id, str(err))}
        return {**refused, **park_card(kanban, card.id, waiting_reason(refused), True)} if run_id is not None else refused
    return {"id": card.id, "completion": "done"}


def check_line(check: FailedCheck) -> str:
    where = f" ({check.workflow})" if check.workflow else ""
    link = f": {check.url}" if check.url else ""
    return scrub(f"CI {check.classification} on {check.name}{where}{link}")


def receipt_line(receipt: Receipt) -> str:
    shown = "; ".join(check_line(c) for c in receipt.checks[:MAX_LINE_CHECKS])
    more = f"; +{len(receipt.checks) - MAX_LINE_CHECKS} more" if len(receipt.checks) > MAX_LINE_CHECKS else ""
    pr = f", pull request #{receipt.pr}" if receipt.pr is not None else ""
    head = f"head {receipt.head}{pr}: " if receipt.head else (f"pull request #{receipt.pr}: " if receipt.pr is not None else "")
    return f"{head}{shown}{more}"


def refusal_detail(kanban: Kanban, card_id: str, run_id: int | None, text: str) -> dict:
    receipt = None
    if run_id is not None:
        try:
            receipt = kanban.receipt(card_id, run_id)
        except KanbanError:
            receipt = None
    if receipt is None:
        named = REFUSAL_CLASS.search(text)
        return {"classification": named.group(1) if named else "unknown", "detail": f"{scrub(text)} ({NO_RECEIPT})"}
    if receipt.checks:
        fields = [{"name": c.name, "workflow": c.workflow, "classification": c.classification, "url": c.url} for c in receipt.checks]
        return {"classification": receipt.classification, "checks": fields, "detail": receipt_line(receipt)[:MAX_DETAIL]}
    return {"classification": receipt.classification, "detail": scrub(receipt.detail or text)[:MAX_DETAIL]}


def clean_reason(text: str | None) -> str:
    raw = (text or "").strip()
    if not raw or not raw.isprintable() or any(ch in LINE_BREAKS for ch in raw) or len(raw) > MAX_REASON:
        raise LoopError(f"say why in plain text on one line of at most {MAX_REASON} characters: --reason <why>")
    if SECRET_SHAPES.search(raw):
        raise LoopError("the reason looks like it holds a token or key; say why in plain words")
    return raw


def close_target(kanban: Kanban, home: Path, role: str, project: str | None, target: int | str) -> Card:
    text = str(target)
    cards = kanban.cards(True)
    if known_ref(text, home):
        by_ref = find_ref(cards, text, home)
        if role == "project" and foreign(by_ref, project):
            raise belongs_elsewhere(by_ref, str(by_ref.ref))
        return by_ref
    if text.startswith("faker-kit:") or text.startswith("t_"):
        found = [c for c in cards if (c.key == text if text.startswith("faker-kit:") else c.id == text)]
    elif role == "chief":
        found = [c for c in cards if c.key == part_key(int(text))] if text.isdecimal() else []
    else:
        found = [c for c in cards if c.key == unit_key(str(project), text)]
    live = [c for c in found if not c.archived]
    if len(live) > 1:
        raise LoopError(f"two cards hold {text}; nothing was changed")
    card = live[0] if live else (found[0] if found else None)
    if card is None:
        raise LoopError(f"no card for {text}; nothing was changed")
    return card


def close_card(kanban: Kanban, home: Path, role: str, bot: str, project: str | None, repos: dict[str, str], target: int | str, reason: str | None, kind: str, now: float, dry_run: bool,
               merged: Callable[[Card], MergedCheck] | None = None) -> dict:
    why = clean_reason(reason)
    if kind not in CLOSE_KINDS:
        raise LoopError(f"--as must be one of {', '.join(CLOSE_KINDS)}")
    with Loop(home, bot).locked():
        if not dry_run:
            kanban.require_external()
        card = close_target(kanban, home, role, project, target)
        header = card.header
        fields = header.fields if header else {}
        named = isinstance(target, str) and (target.startswith("faker-kit:") or target.startswith("t_") or known_ref(target, home) is not None)
        if role == "chief":
            allowed = (fields.get("Kind") == "part" and (card.key or "").startswith(f"faker-kit:{CHIEF_KEY}:")) or (named and fields.get("Kind") in ("part", "unit"))
        else:
            allowed = fields.get("Kind") == "unit" and fields.get("Project") == project
        if header is None or not allowed:
            raise LoopError(f"card {card.id} is not one {bot} may close; nothing was changed")
        if any(SECRET_SHAPES.search(v) for v in (*fields.values(), *(v for _, v in header.repeated))):
            raise LoopError(f"card {card.id} holds text that looks like a token or key; nothing was changed")
        if card.archived or card.status == "done":
            raise LoopError(f"card {card.id} is already closed; nothing was changed")
        found = merged(card) if merged is not None and fields.get("Kind") == "unit" else MergedCheck()
        if found.answer is not None:
            return found.answer
        if (fields.get("PRs") or header.lines("PR")) and kind not in ("superseded", "folded"):
            raise LoopError(f"card {card.id} records a pull request; close it with --as superseded or --as folded, or let loop reconcile settle it; nothing was changed")
        changed = header.with_fields({"State": "abandoned", "Waits-on": None, "Updated": str(float(now))}, (*header.repeated, ("History", f"closed {kind}: {why}")))
        repo = repos.get(fields.get("Project", ""))
        fresh = refresh(changed, card.title, repo)
        out = {"card": card.id, "key": card.key, "kind": kind, "reason": why, **({"notice": found.notice} if found.notice else {})}
        if dry_run:
            return {**out, "closed": False, "dry_run": True, "would_record": {"state": "abandoned", "text": fresh.text.split("\n", 1)[0], "closed": f"Closed ({kind}): {why}"}}
        fresh.render()
        kanban.edit_body_if_changed(card.id, fresh, header)
        let_go(kanban, card, f"faker-kit: closed {kind}")
        kanban.archive(card.id)
        return {**out, "closed": True, "archived": True}


def verified_report(items: list[str] | None) -> str:
    given = items or []
    if len(given) != 1 or not given[0].strip():
        raise LoopError("loop close --as verified reads the report from stdin: printf '%s' \"<what changed, what was verified and how>\" | faker-kit loop close <unit> --as verified --evidence -; "
                        "it was empty, so nothing was changed")
    return given[0].strip()


def verified_unit(kanban: Kanban, home: Path, role: str, project: str | None, target: int | str) -> Card:
    card = close_target(kanban, home, role, project, target)
    fields = card.header.fields if card.header else {}
    if card.header is None or fields.get("Kind") != "unit" or (role != "chief" and fields.get("Project") != project):
        raise LoopError(f"card {card.id} is not a unit card of {project or 'a project'}; nothing was changed")
    if card.archived or card.status == "done" or fields.get("State") in CLOSED:
        raise LoopError(f"card {card.id} is already closed; nothing was changed")
    if fields.get("Outcome", DEFAULT_OUTCOME) != "verified":
        raise LoopError(f"card {card.id} is done by {fields.get('Outcome', DEFAULT_OUTCOME)}, not by a verified report: "
                        "only an ops, mockup or review unit with the verified outcome closes this way; nothing was changed")
    if not fields.get(OPS_FIELD):
        raise LoopError(f"card {card.id} was not launched from an owner-approved CHANGES: none brief, so it is not an ops unit and only a merged pull request completes it; nothing was changed")
    if fields.get("Thread-state") != "completed" and not fields.get("Finished"):
        raise LoopError(f"the session of card {card.id} has not finished: record the completed thread with faker-kit loop thread <unit> --state completed (or wait until the kit records it finished), "
                        "then close it with the report; nothing was changed")
    if fields.get("PRs") or card.header.lines("PR"):
        raise LoopError(f"card {card.id} records a pull request, so it is not an ops unit; loop reconcile settles it; nothing was changed")
    return card


def retitle_card(kanban: Kanban, home: Path, role: str, bot: str, project: str | None, target: int | str, text: str | None) -> dict:
    with numbered(home, bot):
        kanban.require_external()
        card = close_target(kanban, home, role, project, target)
        header = card.header
        fields = header.fields if header else {}
        own = fields.get("Kind") == "part" and (card.key or "").startswith(f"faker-kit:{CHIEF_KEY}:") if role == "chief" else fields.get("Kind") == "unit" and fields.get("Project") == project
        if header is None or not own:
            raise LoopError(f"card {card.id} is not one {bot} may retitle; nothing was changed")
        if header.ref is None:
            raise LoopError(f"card {card.id} has no reference yet; run faker-kit loop backfill first, nothing was changed")
        title = with_ref(header.ref, clean_phrase(text, header.ref, card.slug, "--text"))
        changed = title != card.title
        if changed:
            kanban.edit_title(card.id, title)
        return {"card": card.id, "ref": header.ref, "was": card.title, "title": title, "changed": changed}


def named_card(cards: list[Card], home: Path, project: str | None, text: str) -> Card:
    if known_ref(text, home) is not None:
        return find_ref(cards, text, home)
    kind, name = ("part", text.strip()) if text.strip().isdecimal() else ("unit", text.strip())
    found = [c for c in cards if c.header is not None and c.header.fields.get("Kind") == kind and c.slug == name and (kind == "part" or project is None or c.header.fields.get("Project") == project)]
    live = [c for c in found if not c.archived] or found
    if len(live) != 1:
        raise KanbanError(f"{len(live)} {kind} cards are named {name[:80]!r}; faker-kit loop show lists the cards and their references")
    return live[0]


def ref_view(kanban: Kanban, home: Path, role: str, project: str | None, text: str) -> dict:
    cards = kanban.cards(True)
    card = named_card(cards, home, project, text)
    header = card.header
    fields = header.fields if header else {}
    kind = fields.get("Kind")
    sessions = header.lines("Session") if header else []
    served = card.slug if kind == "part" else fields.get("Part", "")
    view: dict[str, object] = {"ref": card.ref, "title": card.title, "project": fields.get("Project"), "bot": fields.get("Bot"), "kind": kind,
                               "unit": card.slug if kind == "unit" else None, "part": int(served) if served.isdigit() else None,
                               "state": fields.get("State"), "prs": [int(p) for p in fields.get("PRs", "").split(",") if p.isdigit()],
                               "session": sessions[-1] if sessions else None, "card": card.id, "archived": card.archived}
    if kind == "part":
        view["units"] = [{"unit": c.slug, "ref": c.ref, "state": c.header.fields.get("State"), "prs": pull_numbers(c.header)} for c in cards
                         if c.header is not None and c.header.fields.get("Kind") == "unit" and c.header.fields.get("Part") == card.slug and c.header.fields.get("Project") == fields.get("Project")]
    if (role == "project" and foreign(card, project)) or (role == "chief" and kind == "unit"):
        view["owner"] = view["route_to"] = owner_of(card)
    return view
