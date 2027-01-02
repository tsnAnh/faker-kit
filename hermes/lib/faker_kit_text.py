from __future__ import annotations

import re

from faker_kit_guard.t3code import SECRET_SHAPES
from faker_kit_kanban import Header
from faker_kit_packet import decision_bullets, packet_of, with_packet
from faker_kit_session_card import carry_sections

MAX_SUMMARY = 300
MAX_TEXT = 1800
WITHHELD = "[withheld: looks like a secret]"
NONE_RECORDED = "none recorded"
NONE = "none"
GOAL_PREFIX = "**Goal:** "
DONE_PREFIX = "**Done means:** "
STATUS_PREFIX = "**Current status:** "
WAITING_FOR_ACCEPTANCE = "merged, waiting for Kanban acceptance: "
WAITING_NOTE = "; nothing to do, the kit retries on every babysit tick"
DECISIONS_PREFIX = "**Owner decisions:** "
OLD_DECISIONS_PREFIX = "Owner decisions: "
DECISIONS_HEAD = "**Owner decisions:**"
CARD_ID_TEXT = re.compile(r"\bt_[0-9a-f]{6,}\b")
MAX_WORK = 400
DONE_MEANS = {
    "merged-pr": "One pull request is merged after every CI check passes on its head.",
    "built": "A built artifact is recorded as evidence on this card.",
    "installed": "The build is installed on a device and this card records what was read back.",
    "verified": "The result is verified and this card records the receipt.",
}


def one_line(value: str) -> str:
    text = " ".join(str(value).split())
    return WITHHELD if SECRET_SHAPES.search(text) else CARD_ID_TEXT.sub("a card", text)


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def summary_of(header: Header, default: str) -> str:
    for line in header.text.split("\n"):
        if line.startswith(GOAL_PREFIX):
            return line[len(GOAL_PREFIX):] or default
    first = header.text.split("\n", 1)[0] if header.text else ""
    return first or default


def work_sentence(units: list[tuple[str, str, str]]) -> str:
    if not units:
        return ""
    titles = [title for title, _, _ in units]
    running = [title for title, bucket, _ in units if bucket == "running"]
    blocked = [f"{title} waits for {cause}" if cause else f"{title} is blocked" for title, bucket, cause in units if bucket == "blocked"]
    if all(bucket == "done" for _, bucket, _ in units):
        sentence = "Done: " + ", ".join(titles)
    elif blocked:
        sentence = "Blocked: " + ", ".join(blocked) + "".join(f"; {title} running" for title in running)
    elif running:
        sentence = "In progress: " + ", ".join(running)
    else:
        sentence = "Not started: " + ", ".join(title for title, bucket, _ in units if bucket == "waiting")
    return cut(sentence, MAX_WORK)


SUMMARY_HEAD = re.compile(r"\A\s*(?:#{1,6}\s*)?(?:\*\*|__)?Closing summary\b[^\n:]{0,160}:(?:\*\*|__)?", re.I)


def pull_numbers(header: Header) -> list[int]:
    found = {int(p) for p in header.fields.get("PRs", "").split(",") if p.isdigit()}
    found |= {int(p) for p in header.lines("PR") if p.isdigit()}
    return sorted(found)


def kept_decisions(header: Header) -> str | None:
    for line in header.text.split("\n"):
        for prefix in (DECISIONS_PREFIX, OLD_DECISIONS_PREFIX):
            if line.startswith(prefix):
                value = line[len(prefix):]
                return None if value in (NONE_RECORDED, NONE) else value
    return None


def closed_line(header: Header) -> str | None:
    for value in header.lines("History"):
        if value.startswith("closed ") and ": " in value:
            kind, _, reason = value[len("closed "):].partition(": ")
            return f"Closed ({one_line(kind)}): {one_line(reason)}"
    return None


def decisions_paragraph(header: Header, owner: str) -> str:
    packet = packet_of(header)
    if packet is None:
        return f"{DECISIONS_PREFIX}{owner}"
    return "\n".join([DECISIONS_HEAD, *(one_line(line) for line in decision_bullets(packet))])


def card_text(header: Header, goal: str, repo: str | None, decisions: str | None = None) -> str:
    fields = header.fields
    part = fields.get("Kind") == "part"
    owner = one_line(fields.get("Decisions") or decisions or "") or NONE
    pulls = ", ".join(f"https://github.com/{repo}/pull/{n}" if repo else f"#{n}" for n in pull_numbers(header))
    waits = fields.get("Waits-on")
    work = one_line(fields.get("Work", "")) if part else ""
    status = [work or one_line(fields.get("State", "unknown")).replace("-", " ").capitalize()]
    if waits:
        status.append(f"waits on {one_line(waits)}")
    if pulls:
        status.append(f"pull request: {pulls}")
    if fields.get("Backend") == "acp":
        session = fields.get("Session-state", "").partition(" ")[0]
        note = one_line(fields.get("Session-note", ""))
        status.append(f"local agent {one_line(fields.get('Agent', ''))}: {'running' if session in ('', 'working') else one_line(session)}{f' ({note})' if note else ''}")
    closed = closed_line(header)
    if closed:
        status.append(closed)
    waiting = one_line(fields.get("Acceptance", ""))
    paragraphs = [*([f"Ref: {header.ref}"] if header.ref else []), f"{GOAL_PREFIX}{cut(one_line(goal), MAX_SUMMARY)}",
                  f"{DONE_PREFIX}{DONE_MEANS.get(fields.get('Outcome', ''), DONE_MEANS['merged-pr'])}", f"{STATUS_PREFIX}{'; '.join(status)}",
                  *([f"Status: {WAITING_FOR_ACCEPTANCE}{waiting}{WAITING_NOTE}"] if waiting else []), decisions_paragraph(header, owner)]
    return cut("\n\n".join(paragraphs), MAX_TEXT)


def refresh(header: Header, fallback: str, repo: str | None, summary: str | None = None, decisions: str | None = None) -> Header:
    goal = summary if summary is not None else summary_of(header, fallback)
    text = carry_sections(header.text, card_text(header, goal, repo, decisions or kept_decisions(header)))
    packet = packet_of(header)
    fresh = Header(header.fields, header.repeated, text, False, header.packet)
    return with_packet(fresh, packet) if packet else fresh
