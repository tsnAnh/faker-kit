from __future__ import annotations

import json
import re
from pathlib import Path

CARD_TOOL = "clarify"
SCHEDULED_TURN = "scheduled, webhook or delegated turn"
OWNER_MESSAGE_DIR = "owner-messages"
QUESTION_KEYS = ("question", "text", "prompt")
BATCH_KEYS = ("questions", "items")
MAX_QUESTIONS = 20
REFERENCE = re.compile(
    r"#\d+|\b(?:pr|pull request|part|phần|unit)\b\W{0,3}\d+|/pull/\d+|\bunit\b\W{0,3}[a-z0-9][a-z0-9-]{2,}"
    r"|\b(?!(?:yes/no|and/or|(?:src|lib|bin|etc|usr|var|tmp|dev|home|opt|docs?|tests?)/)\b)[a-z0-9_.-]{2,}/[a-z0-9_.-]{2,}\b",
    re.I,
)
FILLER = frozenset((
    "a", "an", "and", "are", "do", "for", "go", "ahead", "alright", "approve", "change", "changes", "confirm", "continue", "fine", "good", "i", "is",
    "it", "no", "of", "ok", "okay", "or", "plan", "please", "proceed", "right", "shall", "should", "sounds", "sure", "that", "the", "these", "thing",
    "this", "those", "to", "update", "updates", "we", "with", "work", "yes", "you",
))


def questions(args: dict) -> list[str]:
    found: list[str] = []
    for key in QUESTION_KEYS:
        if isinstance(args.get(key), str):
            found.append(args[key])
    for key in BATCH_KEYS:
        batch = args.get(key)
        for item in batch[:MAX_QUESTIONS] if isinstance(batch, list) else ():
            found.extend(questions(item) if isinstance(item, dict) else [item] if isinstance(item, str) else [])
    return found


def question_problem(text: str) -> str | None:
    if not REFERENCE.search(text):
        return "it names no pull request, part, unit or repository"
    rest = re.findall(r"[^\W\d_]+", REFERENCE.sub(" ", text).lower())
    if not any(word not in FILLER for word in rest):
        return "it names its subject but asks nothing the owner could answer from the card"
    return None


def scheduled(home: Path, bot: str, turn_kind: str | None) -> bool:
    if turn_kind is not None:
        return turn_kind == SCHEDULED_TURN
    try:
        note = json.loads((home / OWNER_MESSAGE_DIR / f"{bot}.json").read_text())
    except (OSError, ValueError):
        return False
    return isinstance(note, dict) and note.get("kind") == SCHEDULED_TURN


def card_problem(home: Path, bot: str, tool_name: str, args: dict, turn_kind: str | None = None) -> str | None:
    if tool_name != CARD_TOOL or not scheduled(home, bot, turn_kind):
        return None
    for text in questions(args):
        problem = question_problem(text)
        if problem:
            return (f"this card's question {' '.join(text.split())[:80]!r} is not self-explanatory: {problem}. The owner reads a scheduled job's card with no other context: "
                    "write what you ask in words, and name the pull request, part, unit or repository it is about (for example `Merge PR #12 of acme/shop into main?`)")
    return None
