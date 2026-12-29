from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from faker_kit_gh import Refused, scrub
from faker_kit_guard import holds
from faker_kit_kanban import Header

REQUEST_EXPIRY_SECONDS = 7 * 24 * 3600
STUCK_NOTICE_SECONDS = 24 * 3600
OWNER_MESSAGE_FRESH_SECONDS = 30 * 60
OWNER_MESSAGE_DIR = "owner-messages"
OWNER_MESSAGE_KEY = "owner-message-key"
WORDS_CHARS = 300
SOURCE_CHARS = 120

PENDING, NEEDS_OWNER, MERGED, EXPIRED, CANCELLED, CLOSED = "pending", "needs_owner", "merged", "expired", "cancelled", "closed"
OPEN_STATES = (PENDING, NEEDS_OWNER)
MERGED_BY_GITHUB = "owner on GitHub"
GATE_MERGER = "kit gate"


@dataclass(frozen=True)
class OwnerMessage:
    surface: str
    message_id: str
    words: str
    at: float

    @property
    def source(self) -> str:
        return f"{self.surface}:{self.message_id}"


@dataclass(frozen=True)
class Request:
    state: str
    pr: int
    head: str
    at: float
    source: str
    words: str
    patch: str
    note: str
    proof: str = ""

    @property
    def expires(self) -> float:
        return self.at + REQUEST_EXPIRY_SECONDS


def message_key(home: Path) -> bytes:
    try:
        key = bytes.fromhex((home / OWNER_MESSAGE_KEY).read_text().strip())
    except (OSError, ValueError):
        key = b""
    if len(key) < 32:
        raise Refused(f"the guard's key for the owner's messages ({OWNER_MESSAGE_KEY}) is missing or unreadable, so no owner message can be told from a forged one")
    return key


def sign(key: bytes, *parts: object) -> str:
    return hmac.new(key, "\x1f".join(str(part) for part in parts).encode(), hashlib.sha256).hexdigest()


def request_proof(key: bytes, project: str, request: Request) -> str:
    return sign(key, "merge-request", project, request.pr, request.head, request.at, request.source, request.words, request.patch)


def refuse_running(recorded: Iterable[dict], now: float) -> None:
    live = [hold for hold in recorded if hold["until"] > now]
    table = holds.process_table() if live else None
    found = [(holds.state(hold, table), hold) for hold in live]
    refusing = [(state, hold) for state, hold in found if state is not holds.State.ENDED]
    if not refusing:
        return
    state, hold = max(refusing, key=lambda row: (row[0] is holds.State.RUNNING, row[1]["until"]))
    turn = f"a turn that is not the owner's own message ({str(hold['kind'])[:60]})"
    if state is holds.State.RUNNING:
        raise Refused(f"{turn} is running --owner-approved, and this call may be its own; the owner asks again after it ends")
    until = datetime.fromtimestamp(hold["until"], tz=UTC).strftime("%H:%M UTC on %Y-%m-%d")
    raise Refused(f"{turn} may still be running --owner-approved: the guard cannot tell whether its command ended, so the owner asks again after {until}")


def refuse_outsider(gateway: object, since: object) -> None:
    if gateway is None:
        return
    table = holds.process_table()
    if table is None or not isinstance(gateway, int) or not isinstance(since, float) or not holds.descends(table, os.getpid(), gateway, since):
        raise Refused("this call does not come from the gateway that carried the owner's message, so it cannot be told from a command another turn left running; the owner asks again")


def read_owner_message(home: Path, bot: str, now: float) -> OwnerMessage:
    try:
        data = json.loads((home / OWNER_MESSAGE_DIR / f"{bot}.json").read_text())
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise Refused("no record of the owner's message reached this bot (the guard writes one for each turn it sees), so the kit cannot tell the owner's own message from a relayed or woken turn")
    unsigned = {k: v for k, v in data.items() if k != "sig"}
    if not hmac.compare_digest(str(data.get("sig") or ""), sign(message_key(home), "owner-message", bot, json.dumps(unsigned, sort_keys=True))):
        raise Refused("the record of the owner's message does not carry the guard's signature, so it is not taken as the owner's message")
    refuse_running(data.get("held", {}).values(), now)
    if data.get("owner") is not True:
        shape = f" on {str(data.get('surface') or 'no surface')[:20]}, {str(data['shape'])[:80]}" if isinstance(data.get("shape"), str) else ""
        raise Refused(f"this turn is not the owner's own message ({str(data.get('kind') or 'unknown')[:40]}{shape}): a relay from another bot, a scheduled job, "
                      "a webhook wake or a notice never creates a pending merge request")
    refuse_outsider(data.get("gateway"), data.get("gateway_since"))
    surface, message_id, words, at = data.get("surface"), data.get("message_id"), data.get("words"), data.get("at")
    if not (isinstance(surface, str) and surface and isinstance(message_id, str) and message_id and isinstance(words, str) and isinstance(at, (int, float))):
        raise Refused("the record of the owner's message is incomplete (no chat surface or message id), so no pending merge request is kept")
    if not 0 <= now - float(at) <= OWNER_MESSAGE_FRESH_SECONDS:
        raise Refused("the latest owner message in this chat is older than the request it would back; the owner repeats it")
    return OwnerMessage(surface[:40], message_id[:SOURCE_CHARS], scrub(" ".join(words.split()))[:WORDS_CHARS], float(at))


def request_of(header: Header | None) -> Request | None:
    fields = header.fields if header is not None else {}
    state = fields.get("Merge-request")
    try:
        return Request(state, int(fields["Merge-pr"]), fields["Merge-head"], float(fields["Merge-at"]), fields["Merge-source"], fields.get("Merge-words", ""),
                       fields.get("Merge-patch", ""), fields.get("Merge-note", ""), fields.get("Merge-proof", "")) if state else None
    except (KeyError, ValueError):
        return None


def request_changes(request: Request) -> dict[str, str | None]:
    return {"Merge-request": request.state, "Merge-pr": str(request.pr), "Merge-head": request.head, "Merge-at": str(request.at), "Merge-source": request.source,
            "Merge-words": request.words or None, "Merge-patch": request.patch or None, "Merge-proof": request.proof or None, "Merge-note": request.note or None}


def patch_digest(rows: list[dict]) -> str | None:
    parts: list[str] = []
    for row in sorted(rows, key=lambda r: (str(r.get("filename")), str(r.get("previous_filename") or ""))):
        patch = row.get("patch")
        if patch is None and row.get("changes") == 0:
            patch = ""
        if not isinstance(patch, str) or not row.get("filename"):
            return None
        changed = [line.rstrip("\r") for line in patch.split("\n") if line[:1] in ("+", "-")]
        parts.append("\0".join([str(row["filename"]), str(row.get("previous_filename") or ""), str(row.get("status") or ""), "\n".join(changed)]))
    return hashlib.sha256("\x01".join(parts).encode()).hexdigest() if parts else None


def merger_text(source: str | None, approved_head: str, landed_head: str) -> str:
    if source is None:
        return "owner-approved command"
    tail = f" approved head {approved_head[:12]}" + (f" merged head {landed_head[:12]}" if landed_head != approved_head else "")
    return f"owner-request {source}{tail}"
