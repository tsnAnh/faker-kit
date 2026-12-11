from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from faker_kit_gh import Refused, scrub
from faker_kit_merge_request import REQUEST_EXPIRY_SECONDS
from faker_kit_metrics_dump import expand_calls, is_owner_message, readonly

ENVELOPE = "[Answer from the owner to your question]"
QUESTION_ID = re.compile(r"\bcq-[0-9a-f]{8,32}\b")
ID_LINE = re.compile(r"Question id:\s*(cq-[0-9a-f]{8,32})\b")
MERGE_ANSWER = re.compile(r"(?:g[ộo]p|merge)\s+(?:pr\s+)?#(\d{1,9})\b", re.IGNORECASE)
PR_MENTION = re.compile(r"#(\d{1,9})\b")
CLARIFY_TOOL = "clarify"
LEDGER = "clarify-used.jsonl"


@dataclass(frozen=True)
class Proof:
    question_id: str
    project: str
    pr: int
    answer: str
    asked_by: str
    at: float


def names(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.IGNORECASE) is not None


def stored_rows(db: Path) -> tuple[dict[str, str], list[tuple]]:
    try:
        with contextlib.closing(readonly(db)) as con:
            sources = {str(row[0]): str(row[1] or "") for row in con.execute("select id, source from sessions")}
            if any(row[1] == "tool_call_id" for row in con.execute("pragma table_info(messages)")):
                rows = con.execute("select session_id, role, content, tool_calls, timestamp, display_kind, tool_call_id from messages order by timestamp, id").fetchall()
            else:
                rows = con.execute("select session_id, role, content, tool_calls, timestamp, display_kind, null from messages order by timestamp, id").fetchall()
    except (sqlite3.Error, OSError) as err:
        raise Refused(f"the chief of staff's stored chat cannot be read ({scrub(str(err))[:120]}), so no clarify answer can be proved") from err
    return sources, rows


def asked_questions(rows: list[tuple], question_id: str) -> list[tuple[float, str]]:
    asks: list[tuple[float, str]] = []
    clarify_calls: dict[str, tuple[float, str]] = {}
    for _, role, _, tool_calls, at, _, _ in rows:
        if role != "assistant" or not tool_calls:
            continue
        try:
            calls = expand_calls(tool_calls)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        for ident, name, arguments in calls:
            if name != CLARIFY_TOOL:
                continue
            text = str(arguments.get("question") or "")
            if question_id in json.dumps(arguments, ensure_ascii=False):
                asks.append((float(at), text))
            elif ident:
                clarify_calls[ident] = (float(at), text)
    for _, role, content, _, _, _, call_id in rows:
        if role == "tool" and call_id in clarify_calls and question_id in str(content or ""):
            asks.append(clarify_calls[call_id])
    return asks


def owner_answers(sources: dict[str, str], rows: list[tuple], question_id: str) -> list[tuple[float, str]]:
    found: list[tuple[float, str]] = []
    for session, role, content, _, at, kind, _ in rows:
        text = str(content or "").lstrip()
        if role != "user" or not text.startswith(ENVELOPE) or not is_owner_message(sources.get(str(session), ""), kind, text):
            continue
        ids = ID_LINE.findall(text)
        if ids == [question_id]:
            found.append((float(at), " ".join(ID_LINE.sub("", text[len(ENVELOPE):]).split())))
    return found


def prove(root: Path, chiefs: list[str], projects: list[str], project: str, pr: int, question_id: str, now: float) -> Proof:
    if not QUESTION_ID.fullmatch(question_id):
        raise Refused(f"--clarify-id takes the question id of the owner's answer, like cq-0123456789abcdef, not {scrub(question_id)[:40]!r}")
    if not chiefs:
        raise Refused("no chief of staff bot is configured, so no clarify card can be proved to have been asked by it")
    for chief in chiefs:
        db = root / "profiles" / chief / "state.db"
        if not db.is_file():
            continue
        sources, rows = stored_rows(db)
        asks, answers = asked_questions(rows, question_id), owner_answers(sources, rows, question_id)
        for asked_at, question in asks:
            for answered_at, answer in answers:
                if answered_at < asked_at or not 0 <= now - answered_at <= REQUEST_EXPIRY_SECONDS:
                    continue
                refusal = binding_problem(question, answer, project, pr, projects)
                if refusal:
                    raise Refused(f"the owner's answer to {question_id} does not approve this merge: {refusal}")
                return Proof(question_id, project, pr, answer[:200], chief, answered_at)
    raise Refused(f"{question_id} is not an owner answer to a clarify card the chief of staff asked (no such card, no answer from the owner's own chat, or the answer is older than "
                  f"{REQUEST_EXPIRY_SECONDS // 86400} days); a relay, a job's own text or another bot's card never counts")


def binding_problem(question: str, answer: str, project: str, pr: int, projects: list[str]) -> str:
    first = MERGE_ANSWER.match(answer)
    if first is None or int(first.group(1)) != pr:
        return f"the answer does not start by merging #{pr}"
    if {int(number) for number in PR_MENTION.findall(answer)} != {pr}:
        return f"the answer names a pull request other than #{pr}"
    if not names(question, project) or str(pr) not in set(PR_MENTION.findall(question)):
        return f"the card does not name {project} #{pr}"
    others = [other for other in projects if other != project and (names(question, other) or names(answer, other))]
    if others:
        return f"the card or answer also names {', '.join(others)}"
    return ""


class Ledger:
    def __init__(self, home: Path) -> None:
        self.path = home / "merge" / LEDGER

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def used(self, question_id: str) -> bool:
        try:
            lines = self.path.read_text().splitlines()
        except FileNotFoundError:
            return False
        except OSError as err:
            raise Refused(f"the clarify ledger merge/{LEDGER} cannot be read ({scrub(str(err))[:120]}), so no answer can be told from a used one") from err
        return any(question_id == (json.loads(line).get("question_id") if line.startswith("{") else None) for line in lines)

    def consume(self, proof: Proof, head: str, at: float) -> None:
        row = {"question_id": proof.question_id, "project": proof.project, "pr": proof.pr, "head": head, "asked_by": proof.asked_by, "at": at}
        try:
            with os.fdopen(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as out:
                out.write(json.dumps(row, sort_keys=True) + "\n")
                out.flush()
                os.fsync(out.fileno())
        except OSError as err:
            raise Refused(f"#{proof.pr} merged, but the clarify ledger merge/{LEDGER} cannot be written ({scrub(str(err))[:120]}); the merged pull request cannot be merged again") from err
