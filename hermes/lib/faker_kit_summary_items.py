from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from faker_kit_items import (
    FOLLOW_UP_WORK,
    NOTE,
    OWNER_QUESTION,
    SOURCE_SUMMARY,
    VERIFICATION_MISSING,
    Item,
    quoted,
)

KIT_OWNED = True

MARKER = "Closing summary:"
MIN_COVER_CHARS = 15
MAX_LINES = 400
SECTION_CLASSES = {"skipped": FOLLOW_UP_WORK, "open questions": OWNER_QUESTION, "blockers": FOLLOW_UP_WORK, "notes": NOTE}
HEADINGS = {"done": "done", "skipped": "skipped", "skip": "skipped", "open questions": "open questions", "open question": "open questions", "questions": "open questions",
            "blockers": "blockers", "blocker": "blockers", "blocked": "blockers", "notes": "notes", "note": "notes", "follow-ups": "follow-ups", "follow ups": "follow-ups",
            "followups": "follow-ups", "follow-up": "follow-ups", "follow up": "follow-ups", "followup": "follow-ups"}
HEADING_LINE = re.compile(r"\A\s*(#{1,6}\s*)?(\*\*|__)?([A-Za-z][A-Za-z -]{1,20})\s*(\*\*|__)?\s*(:)?\s*(\*\*|__)?\s*(.*?)\s*\Z")
OTHER_HEADING = re.compile(r"\A\s*#{1,6}\s*\S")
BULLET = re.compile(r"\A(\s*)(?:[-*+]|\d{1,3}[.)])\s+(.*)\Z")
BOX = re.compile(r"\A\[( |x|X)\]\s*(.*)\Z")
NOTHING = re.compile(r"\A(?:none|n/a|na|nothing|nil|no|-|\u2014|\u2013)[.!]?\Z", re.I)
NO_ITEMS = re.compile(r"\Ano (?:open |further |remaining )?(?:questions|blockers|items|skips|skipped|follow-?ups?|notes)(?: left| remain)?[.!]?\Z", re.I)
TODO = re.compile(r"\A(?:TODO|FIXME|follow-?ups?|follow ups?|owner step|owner action|the owner (?:must|needs to|has to|should)|needs the owner|owner to)\b[\s:,-]*(.*)\Z", re.I)
UNVERIFIED = re.compile(r"\b(?:not verified|unverified|could not verify|couldn't verify|did not verify|didn't verify|not tested|untested|not run|could not run|couldn't run)\b", re.I)
NEGATED = re.compile(r"\b(?:nothing|no|none|without any|all)\b[^.;]{0,24}\b(?:unverified|untested|not verified)\b", re.I)
FAILED_CHECK = re.compile(r"\A(?:failed checks?|failing checks?|checks? (?:still )?(?:failing|failed|red)|ci (?:is )?(?:still )?(?:failing|red))\b", re.I)
NOTE_LINE = re.compile(r"\A(?:note|notes|fyi)\s*:\s*(.+)\Z", re.I)
CHECKBOX_DONE = "x"


@dataclass(frozen=True)
class Raw:
    cls: str
    where: str
    line: str


def normalize(text: str) -> str:
    plain = re.sub(r"[`*_>#]|\[[ xX]\]", " ", text.lower())
    plain = re.sub(r"\A\s*(?:[-+]|\d{1,3}[.)])\s+", "", plain)
    return re.sub(r"\s+", " ", plain).strip(" \t.:;,!-\u2014\u2013")


def ident_of(unit: str, text: str) -> str:
    return hashlib.sha256(f"{unit}\0{normalize(text)}".encode()).hexdigest()[:12]


def heading_of(line: str) -> tuple[str, str] | None:
    found = HEADING_LINE.match(line)
    if not found:
        return None
    hashes, wrap, name, wrap_end, colon, wrap_after, rest = found.groups()
    kind = HEADINGS.get(re.sub(r"\s+", " ", name.strip().lower()))
    if kind is None:
        return None
    marked = bool(hashes or wrap or wrap_end or colon or wrap_after)
    if rest and not (colon or wrap_end or wrap_after):
        return None
    return (kind, rest) if marked or not rest else None


def strip_item(line: str) -> tuple[str, bool]:
    found = BULLET.match(line)
    body = found.group(2) if found else line.strip()
    box = BOX.match(body)
    if box:
        return box.group(2).strip(), box.group(1) in (CHECKBOX_DONE, CHECKBOX_DONE.upper())
    return body.strip(), False


def classify(line: str, section: str | None) -> tuple[str, str] | None:
    text, ticked = strip_item(line)
    plain = text.strip("*_` ").strip()
    if not plain or ticked or NOTHING.match(plain) or NO_ITEMS.match(plain) or NOTHING.match(normalize(plain)):
        return None
    note = NOTE_LINE.match(plain)
    if note:
        return NOTE, note.group(1)
    if section == "notes":
        return NOTE, plain
    todo = TODO.match(plain)
    if todo and (todo.group(1) or plain.lower().startswith(("the owner", "needs the owner"))):
        owner = plain.lower().startswith(("owner", "the owner", "needs the owner"))
        return (OWNER_QUESTION if owner else FOLLOW_UP_WORK), plain
    if FAILED_CHECK.match(plain):
        return VERIFICATION_MISSING, plain
    if UNVERIFIED.search(plain) and not NEGATED.search(plain):
        return VERIFICATION_MISSING, plain
    if section in ("skipped", "open questions", "blockers", "follow-ups"):
        if UNVERIFIED.search(plain):
            return VERIFICATION_MISSING, plain
        return (OWNER_QUESTION if section == "open questions" else FOLLOW_UP_WORK), plain
    return None


def scan_text(text: str, origin: str) -> list[Raw]:
    found: list[Raw] = []
    section: str | None = None
    fenced = False
    last: int | None = None
    inline = False
    for line in text.splitlines()[:MAX_LINES]:
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced or not line.strip() or line.strip() == MARKER:
            continue
        head = heading_of(line) if not BULLET.match(line) or line.lstrip().startswith(("**", "__")) else None
        if head is not None:
            section, rest = head[0], head[1]
            last, inline = None, bool(rest)
            if rest:
                got = classify(rest, section)
                if got:
                    found.append(Raw(got[0], f"{section} ({origin})", rest))
                    last = len(found) - 1
            continue
        if OTHER_HEADING.match(line):
            section, last, inline = None, None, False
            continue
        if inline and not BULLET.match(line) and line[:1] not in (" ", "\t"):
            section, last, inline = None, None, False
        if last is not None and line[:1] in (" ", "\t") and not BULLET.match(line):
            held = found[last]
            found[last] = Raw(held.cls, held.where, f"{held.line}\n{line.strip()}")
            continue
        got = classify(line, section)
        if got:
            found.append(Raw(got[0], f"{section or 'body'} ({origin})", line.strip()))
            last = len(found) - 1
        else:
            last = None
    return found


def resolutions(body: str) -> list[str]:
    covered = []
    for line in body.splitlines():
        found = re.match(r"\A\s*(?:[-*+]\s+)?(?:\*\*)?(?:resolved|resolves|resolution|answered|answer|decision|addressed)(?:\*\*)?\s*:\s*(.+)\Z", line, re.I)
        if found:
            covered.append(normalize(found.group(1)))
    return covered


def covered_by(text: str, resolved: list[str], titles: list[str]) -> bool:
    mine = normalize(text)
    if len(mine) < MIN_COVER_CHARS:
        return False
    return any(len(other) >= MIN_COVER_CHARS and (mine in other or other in mine) for other in [*resolved, *(normalize(t) for t in titles)])


def extract(unit: str, pr: int, url: str, summary: str, body: str, titles: list[str], now: float) -> tuple[list[Item], list[dict]]:
    resolved = resolutions(body)
    items: dict[str, Item] = {}
    skipped: list[dict] = []
    for origin, text in (("closing summary", summary), ("pull request body", body)):
        for raw in scan_text(text, origin):
            ident = ident_of(unit, raw.line)
            if ident in items:
                continue
            if raw.cls != NOTE and covered_by(raw.line, resolved, titles):
                skipped.append({"ident": ident, "class": raw.cls, "reason": "the pull request body's resolution line or a later commit title already answers it", "quote": raw.line[:120]})
                continue
            items[ident] = Item(SOURCE_SUMMARY, raw.cls, ident, pr, "", False, raw.where, quoted(raw.line), url, now)
    return list(items.values()), skipped
