from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

from .cards import OWNER_MESSAGE_DIR

logger = logging.getLogger(__name__)

WITNESS_DIR = "asked-cards"
MARKER = "faker_kit_witness"


def _path(home: Path, prompt_id: str) -> Path:
    return home / OWNER_MESSAGE_DIR / WITNESS_DIR / f"{hashlib.sha256(prompt_id.encode()).hexdigest()}.json"


def _signature(key: bytes, body: dict) -> str:
    return hmac.new(key, f"asked-card\x1f{json.dumps(body, sort_keys=True)}".encode(), hashlib.sha256).hexdigest()


def _shown(record: object) -> list:
    return [record.question, list(record.choices), record.context]  # type: ignore[attr-defined]


def _write(home: Path, key: bytes, body: dict) -> None:
    path = _path(home, body["prompt_id"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        out.write(json.dumps({**body, "sig": _signature(key, body)}, sort_keys=True))
    temp.replace(path)


def _read(home: Path, key: bytes, prompt_id: str) -> dict | None:
    try:
        data = json.loads(_path(home, prompt_id).read_text())
        body = {k: v for k, v in data.items() if k != "sig"}
    except (OSError, ValueError, AttributeError):
        return None
    return body if body.get("prompt_id") == prompt_id and hmac.compare_digest(str(data.get("sig") or ""), _signature(key, body)) else None


def _asked(home: Path, key: bytes, record: object) -> None:
    _write(home, key, {"prompt_id": record.prompt_id, "shown": _shown(record)})  # type: ignore[attr-defined]


def _seen(home: Path, key: bytes, record: object) -> None:
    stored = _read(home, key, record.prompt_id)  # type: ignore[attr-defined]
    if stored is not None and stored.get("shown") != json.loads(json.dumps(_shown(record))):
        _path(home, stored["prompt_id"]).unlink(missing_ok=True)


def _answered(home: Path, key: bytes, record: object) -> None:
    stored = _read(home, key, record.prompt_id)  # type: ignore[attr-defined]
    if stored is None:
        return
    card = record.card_answer  # type: ignore[attr-defined]
    if card is None or stored.get("shown") != json.loads(json.dumps(_shown(record))):
        _path(home, stored["prompt_id"]).unlink(missing_ok=True)
        return
    _write(home, key, {**stored, "answer": card})


def take(home: Path, key: bytes, card: dict) -> bool:
    stored = _read(home, key, card["question_id"])
    if stored is None or stored.get("answer") != card:
        return False
    try:
        _path(home, card["question_id"]).unlink()
    except FileNotFoundError:
        return False
    return True


# Pal's records are unsigned files any agent may rewrite; only calls made inside its gateway prove the owner was asked and answered.
def watch(load_home: Callable[[], Path], key_of: Callable[[Path], bytes]) -> None:
    try:
        queue = importlib.import_module("gateway.clarify_queue")
    except ImportError:
        return
    except Exception:
        logger.exception("faker-kit guard could not load Pal's question queue; card answers will not merge")
        return
    wrapped = ("enqueue", "_write", "_card", "_resolve")
    if getattr(queue, MARKER, False) or not all(callable(getattr(queue, name, None)) for name in wrapped):
        return
    asking = threading.local()
    enqueue, write, card, resolve = (getattr(queue, name) for name in wrapped)

    def note(act: Callable[[Path, bytes, object], None], record: Callable[[], object]) -> None:
        try:
            home = load_home()
            act(home, key_of(home), record())
        except Exception:
            logger.exception("faker-kit guard could not witness a queued question; its card answer will not merge")

    def enqueue_seen(*args: object, **kwargs: object) -> object:
        asking.on = True
        try:
            return enqueue(*args, **kwargs)
        finally:
            asking.on = False

    def write_seen(root: object, record: object) -> None:
        write(root, record)
        if getattr(asking, "on", False):
            note(_asked, lambda: record)

    def card_seen(record: object, *args: object, **kwargs: object) -> object:
        note(_seen, lambda: record)
        return card(record, *args, **kwargs)

    def resolve_seen(*args: object, **kwargs: object) -> object:
        settled = resolve(*args, **kwargs)
        if settled is not None:
            note(_answered, lambda: settled[0])
        return settled

    for name, seen in zip(wrapped, (enqueue_seen, write_seen, card_seen, resolve_seen), strict=True):
        setattr(queue, name, seen)
    setattr(queue, MARKER, True)
