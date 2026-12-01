from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable

from faker_kit_gh import Refused
from faker_kit_kanban import Card
from faker_kit_pickup import fields_of, running_units

KIT_OWNED = True

TOUCHES_LINE = re.compile(r"^TOUCHES:[ \t]*(.*?)[ \t]*$", re.M)
TOUCHES_FIELD = "Touches"
MAX_TOUCHES = 10
MAX_PATH_CHARS = 60
GLOB_CHARS = re.compile(r"[*?\[]")
TOUCHES_FORMAT = (
    "an optional line `TOUCHES: <path or glob>, <path or glob>` lists the repository paths the unit changes (a folder or a glob such as src/api/ or docs/*.md, no leading slash, "
    f"at most {MAX_TOUCHES}); a unit that declares paths waits while a running unit declares an overlapping path, and a unit with no line never waits"
)


def parse_touches(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    lines = TOUCHES_LINE.findall(text)
    if not lines:
        return (), ()
    notes = (f"the brief has {len(lines)} TOUCHES: lines; their paths are joined",) if len(lines) > 1 else ()
    found = tuple(dict.fromkeys(re.sub(r"^(?:\./)+|/+$", "", part.strip()) for line in lines for part in line.split(",")))
    if not found or len(found) > MAX_TOUCHES or any(not p or p.startswith("/") or ".." in p.split("/") or not p.isprintable() or len(p) > MAX_PATH_CHARS for p in found):
        raise Refused(f"the TOUCHES: line is empty, names more than {MAX_TOUCHES} paths, or holds a path that is empty, absolute, contains .. or is too long; {TOUCHES_FORMAT}; "
                      "write it as `TOUCHES: src/api/, docs/*.md` with your own paths, or leave the line out when the unit declares none")
    return found, notes


def literal_prefix(pattern: str) -> str:
    return pattern[:found.start()] if (found := GLOB_CHARS.search(pattern)) else pattern


def within(path: str, folder: str) -> bool:
    return not folder or path == folder or path.startswith(folder.rstrip("/") + "/")


def meets(first: str, second: str) -> bool:
    globs = [bool(GLOB_CHARS.search(p)) for p in (first, second)]
    if not any(globs):
        return within(first, second) or within(second, first)
    if all(globs):
        one, two = literal_prefix(first), literal_prefix(second)
        return one.startswith(two) or two.startswith(one)
    literal, pattern = (second, first) if globs[0] else (first, second)
    return fnmatch.fnmatchcase(literal, pattern) or within(literal_prefix(pattern), literal)


def overlapping(mine: Iterable[str], theirs: Iterable[str]) -> tuple[str, str] | None:
    others = tuple(theirs)
    return next(((a, b) for a in mine for b in others if meets(a, b)), None)


def declared(card: Card) -> tuple[str, ...]:
    return tuple(part.strip() for part in fields_of(card).get(TOUCHES_FIELD, "").split(",") if part.strip())


def overlap_refusal(unit: str, project: str, mine: tuple[str, ...], cards: list[Card]) -> str | None:
    for card in running_units(cards, project) + running_units(cards, project, True):
        pair = overlapping(mine, declared(card))
        if pair is not None:
            return (f"launching {unit} would overlap the running unit {card.slug} (card {card.id}): its TOUCHES {pair[1]} meets {pair[0]}, so nothing was launched; "
                    f"wait for its PR or change the paths: drop {pair[0]} from the line (`TOUCHES: <your paths without {pair[0]}>`) or launch {unit} after {card.slug} merges")
    return None
