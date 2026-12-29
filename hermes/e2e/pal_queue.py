from __future__ import annotations

import json
import sys
import types
from dataclasses import asdict, dataclass, replace
from itertools import count
from pathlib import Path

_ids = count(1)


@dataclass(frozen=True)
class Question:
    prompt_id: str
    question: str
    choices: tuple[str, ...]
    context: str | None = None
    message: str | None = None
    card_answer: dict | None = None


def _root(home: Path) -> Path:
    return home / "runtime" / "clarify_queue"


def _read(path: Path) -> Question | None:
    try:
        raw = json.loads(path.read_text())
        return Question(**{**raw, "choices": tuple(raw["choices"])})
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _write(root: Path, record: Question) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{record.prompt_id}.json").write_text(json.dumps(asdict(record)))


def _card(record: Question, name: str, *_: object) -> dict:
    return {"prompt_id": record.prompt_id, "question": f"{name}: {record.question}", "choices": list(record.choices)}


def enqueue(home: Path, _origin: str, questions: list[dict], details: str = "") -> dict:
    ids = []
    for entry in questions:
        record = Question(f"cq-{next(_ids):016x}", entry["question"], tuple(entry["choices"]), details or None)
        queue._write(_root(home), record)
        ids.append(record.prompt_id)
        queue._card(record, "bot", 0, 0.0)
    return {"outcome": "queued", "ids": ids}


def message_of(prompt_id: str, question: str, picked: list[str]) -> str:
    answer = json.dumps(picked, ensure_ascii=False) if len(picked) > 1 else picked[0]
    return (f"[Answer from the owner to your question]\nQuestion id: {prompt_id}\nAsked during: a scheduled job\nQuestion: {question}\nAnswer: {answer}\n"
            "Continue the work that was waiting on this. It is not an approval to send or publish anything.")


def _resolve(home: Path, prompt_id: str, answer: str | None) -> tuple[Question, bool] | None:
    record = _read(_root(home) / f"{prompt_id}.json")
    if record is None or record.message is not None:
        return None
    picked = [] if answer is None else json.loads(answer) if answer.startswith("[") else [answer]
    card = {"question_id": prompt_id, "question": record.question, "choices": picked} if picked else None
    record = replace(record, message=message_of(prompt_id, record.question, picked or ["none"]), card_answer=card)
    queue._write(_root(home), record)
    return record, answer is None


def delivered(home: Path) -> list[tuple[str, dict | None]]:
    out = []
    for path in sorted(_root(home).glob("cq-*.json")):
        record = _read(path)
        if record is not None and record.message is not None:
            out.append((record.message, record.card_answer))
            path.unlink()
    return out


queue = types.ModuleType("gateway.clarify_queue")
for _name, _value in (("Question", Question), ("_root", _root), ("_read", _read), ("_write", _write), ("_card", _card), ("enqueue", enqueue), ("_resolve", _resolve)):
    setattr(queue, _name, _value)
gateway = types.ModuleType("gateway")
gateway.clarify_queue = queue
sys.modules.setdefault("gateway", gateway)
sys.modules.setdefault("gateway.clarify_queue", queue)
