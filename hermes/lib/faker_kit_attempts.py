from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from faker_kit_gh import scrub
from faker_kit_guard.t3code import SECRET_SHAPES
from faker_kit_kanban import Header
from faker_kit_merge import from_fork, label_state, unit_of
from faker_kit_session_card import STORED

REPLACEMENT = re.compile(r"\A(.+)-(\d+)\Z")
FOLLOW_UP = re.compile(r"(?m)^FOLLOW-UP-TO:[ \t]*#?(\d+)[ \t]*$")
NAMED_UNIT = re.compile(r"\bUnit(?::| id:?)[ \t]+`?([a-z0-9][a-z0-9-]{0,63})")
BLOCKERS = re.compile(r"(?i)blockers?\W*")
CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
SESSION_MARK = re.compile(r"\b(?:session|cse)_[A-Za-z0-9]{6,}")
MAX_UNITS = 3
REPORT_CHARS = 400
BLOCKER_CHARS = 300
PARAGRAPH_CHARS = 2400
FOLLOW_UP_LINE = "FOLLOW-UP-TO: #N"


@dataclass(frozen=True)
class Pull:
    number: int
    unit: str
    merged: bool
    title: str
    branch: str
    draft: bool


@dataclass(frozen=True)
class Earlier:
    unit: str
    merged: tuple[Pull, ...]
    open: tuple[Pull, ...]
    branch: str | None
    report: str | None
    blockers: str | None

    def left_work(self) -> bool:
        return bool(self.open or self.branch or self.report)

    def row(self) -> dict[str, object]:
        row: dict[str, object] = {"unit": self.unit}
        if self.merged:
            row["merged"] = [{"pr": p.number, "title": p.title} for p in self.merged]
        if self.open:
            row["open"] = [{"pr": p.number, "branch": p.branch, "draft": p.draft} for p in self.open]
        for name, value in (("branch", self.branch), ("report", self.report), ("blockers", self.blockers)):
            if value:
                row[name] = value
        return row


@dataclass(frozen=True)
class Verdict:
    refusal: str | None
    paragraph: str | None
    previous: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class MergedCheck:
    answer: dict[str, object] | None = None
    notice: str | None = None


def clean_text(text: str, limit: int) -> str:
    flat = " ".join(CONTROL.sub(" ", scrub(text)).split())
    return flat if len(flat) <= limit else flat[:limit - 3].rstrip() + "..."


def work_owners(headers: Iterable[tuple[str, Header]]) -> dict[str, str]:
    owners: dict[str, set[str]] = {}
    for unit, header in headers:
        for mark in [*SESSION_MARK.findall(" ".join(header.lines("Session"))), (pushed_branch(header) or "").rpartition("@")[0]]:
            if mark:
                owners.setdefault(mark, set()).add(unit)
    return {mark: next(iter(units)) for mark, units in owners.items() if len(units) == 1}


def owner_of(pull: dict, owners: Mapping[str, str]) -> str | None:
    named = unit_of(pull)
    if named:
        return named
    head = pull.get("head")
    marks = [*SESSION_MARK.findall(str(pull.get("body") or "")), str((head or {}).get("ref") or "") if isinstance(head, dict) else ""]
    units = {owners[mark] for mark in marks if mark in owners}
    return units.pop() if len(units) == 1 else None


def unit_pulls_of(pulls: Iterable[dict], owners: Mapping[str, str]) -> list[Pull]:
    found: list[Pull] = []
    for pull in pulls:
        unit, number = owner_of(pull, owners), pull.get("number")
        merged = bool(pull.get("merged_at"))
        if not unit or not isinstance(number, int) or from_fork(pull) or not (merged or pull.get("state") == "open"):
            continue
        if merged and label_state(pull) != "labeled":
            continue
        branch = str((pull.get("head") or {}).get("ref") or "") if isinstance(pull.get("head"), dict) else ""
        found.append(Pull(number, unit, merged, clean_text(str(pull.get("title") or ""), 120), clean_text(branch, 100), bool(pull.get("draft"))))
    return found


def replacement_of(unit: str) -> tuple[str, int] | None:
    found = REPLACEMENT.match(unit)
    return (found[1], int(found[2])) if found and int(found[2]) >= 2 else None


def predecessors(unit: str, known: Iterable[str]) -> list[str]:
    split = replacement_of(unit)
    if split is None:
        return []
    base, number = split
    ranked: list[tuple[int, str]] = []
    for name in set(known):
        if name == base:
            ranked.append((1, name))
            continue
        step = REPLACEMENT.match(name)
        if step and step[1] == base and 2 <= int(step[2]) < number:
            ranked.append((int(step[2]), name))
    return [name for _, name in sorted(ranked, reverse=True)][:MAX_UNITS]


def report_of(header: Header | None) -> tuple[str | None, str | None]:
    held = STORED.search(header.text) if header else None
    if not held:
        return None, None
    text = held.group(3)
    marks = list(BLOCKERS.finditer(text))
    blockers = clean_text(text[marks[-1].end():], BLOCKER_CHARS) if marks else ""
    return clean_text(text, REPORT_CHARS), blockers or None


def pushed_branch(header: Header | None) -> str | None:
    value = header.fields.get("Branch", "") if header else ""
    return clean_text(value, 120) if re.fullmatch(r"[^\s@]+@[0-9a-f]{7,40}", value) else None


def earlier_attempts(unit: str, pulls: list[Pull], headers: Mapping[str, Header]) -> list[Earlier]:
    found: list[Earlier] = []
    for name in predecessors(unit, [*headers, *(p.unit for p in pulls)]):
        header = headers.get(name)
        report, blockers = report_of(header)
        found.append(Earlier(name, tuple(p for p in pulls if p.unit == name and p.merged), tuple(p for p in pulls if p.unit == name and not p.merged),
                             pushed_branch(header), report, blockers))
    return found


def refusal_of(brief: str, earlier: list[Earlier]) -> str | None:
    named = {int(number) for number in FOLLOW_UP.findall(brief)}
    unnamed = [(e.unit, p) for e in earlier for p in e.merged if p.number not in named]
    if not unnamed:
        return None
    shown = "; ".join(f"{name} is already merged as #{p.number} ({p.title or 'no title'})" for name, p in unnamed[:MAX_UNITS])
    return (f"{shown}; nothing to redo. If something is still missing, write a new brief under a new id that names only the missing part. "
            f"A brief that continues the merged pull request on purpose says so with one line `{FOLLOW_UP_LINE}` naming it, and then this launch goes ahead")


def paragraph_of(unit: str, earlier: list[Earlier]) -> str | None:
    lines: list[str] = []
    for item in earlier:
        if not item.left_work():
            continue
        left = [f"open pull request #{p.number} ({'draft' if p.draft else 'ready'}) on branch `{p.branch or 'unknown'}`" for p in item.open]
        left += [f"pushed branch `{item.branch}`"] if item.branch else []
        said = [f"its closing summary: {item.report}"] if item.report else []
        said += [f"its blockers: {item.blockers}"] if item.blockers else []
        lines.append(f"- {item.unit} left " + (", ".join(left) or "no pull request") + ("; " + "; ".join(said) if said else ""))
    if not lines:
        return None
    text = "\n".join(lines)[:PARAGRAPH_CHARS]
    branches = sorted({name for item in earlier for name in ([item.branch.rpartition("@")[0]] if item.branch else []) + [p.branch for p in item.open if p.branch]})
    fence = (f" The earlier session may still be running and pushing: before every push run `git fetch origin {branches[0]}` and `git log origin/{branches[0]}`, "
             "and if a commit there is not yours, stop and say so in your closing summary.") if branches else ""
    paragraph = (f"\nPrevious attempt (earlier sessions of this unit, quoted from their own reports; read it first):\n{text}\n"
                 "Continue on that branch or pull request instead of starting over; if you continue a pull request, put `Unit: " + unit + "` as the first line of its body. "
                 "If it reported a blocker that still holds, stop and report that blocker instead of redoing the work." + fence + "\n")
    return None if SECRET_SHAPES.search(paragraph) else paragraph


def judge(unit: str, brief: str, earlier: list[Earlier]) -> Verdict:
    return Verdict(refusal_of(brief, earlier), paragraph_of(unit, earlier), tuple(item.row() for item in earlier))


def named_elsewhere(brief: str, unit: str) -> str | None:
    other = next((name for name in NAMED_UNIT.findall(brief) if name != unit), None)
    if other is None:
        return None
    return f"the brief names unit id {other}, but this session's unit id is {unit}; the prompt makes the pull request body begin `Unit: {unit}`, whatever the brief says"


def merged_of(pulls: list[Pull], unit: str) -> list[Pull]:
    return sorted((p for p in pulls if p.unit == unit and p.merged), key=lambda p: p.number)


def merged_answer(unit: str, merged: list[Pull]) -> str:
    numbers = ", ".join(f"#{p.number}" for p in merged)
    return f"{unit} is already merged as {numbers}; the card is settled, do not relaunch it"
