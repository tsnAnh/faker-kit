from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import unicodedata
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
RECORD_WAIT_STEPS = 20
RECORD_WAIT_SECONDS = 0.1
SOURCE_CHARS = 120
USED_CARD_DIR = "used-cards"
PR_NUMBERS = re.compile(r"(?:#|/pull/|\b(?:prs?|pull requests?)\b\s*#?)\s*\d+(?:(?:\s*(?:,|&|\+|/|\band\b|\bor\b|\bto\b|\bvà\b|\bhoặc\b|\bhay\b)\s*|[-\u2013])#?\d+)*")
SLUG_REF = re.compile(r"([\w.-]+/[\w.-]+)(?:#|/pull/)\d+")
RECOMMENDED = re.compile(r"\s*\((?:recommended|khuyến nghị|đề xuất)\)")
YES_WORDS = re.compile(r"\A(?:yes|ok|okay|có|đồng ý|ừ|được)\b\s*")
MERGE_WORDS = ("merge", "gộp")
CHOICE_FILLERS = frozenset(("it", "this", "pr", "pull", "request", "now", "of", "in", "for", "into", "main", "master", "nó", "đi", "luôn", "ngay", "nhé",
                            "giúp", "của", "trong", "vào", "please"))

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
    card: str = ""

    @property
    def source(self) -> str:
        return f"{self.surface}:{self.message_id}"


@dataclass(frozen=True)
class CardTarget:
    pr: int
    project: str
    repos: tuple[str, ...]
    other_names: tuple[str, ...]
    other_repos: tuple[str, ...]
    must_name_project: bool


def folded(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def names_any(text: str, names: Iterable[str], before: str) -> bool:
    return any(re.search(rf"(?<![{before}]){re.escape(folded(name))}(?![\w-])", text) for name in names if name)


def refuse_card(card: dict, target: CardTarget) -> None:
    choices = card.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], str) or not isinstance(card.get("question"), str):
        raise Refused("the owner's card answer does not pick exactly one choice, so it covers no merge")
    choice = RECOMMENDED.sub("", folded(choices[0])).strip(" .!")
    text = f"{folded(card['question'])}\n{choice}"
    own = {folded(name) for name in (target.project, *target.repos, *(repo.rpartition("/")[2] for repo in target.repos))}
    words = YES_WORDS.sub("", re.sub(r"[,:]|\.(?=\s|$)", " ", choice).strip()).split()
    if not words or words[0] not in MERGE_WORDS or not set(words[1:]) <= CHOICE_FILLERS | own | {str(target.pr), f"#{target.pr}"}:
        raise Refused(f"the choice the owner picked on the card does not plainly say to merge #{target.pr} (write it as `Merge #{target.pr}`), so it covers no merge")
    named = {int(number) for run in PR_NUMBERS.findall(text) for number in re.findall(r"\d+", run)}
    if named != {target.pr}:
        raise Refused(f"the card does not name #{target.pr} as its one pull request")
    other_names = [name for name in (*target.other_names, *(repo.rpartition("/")[2] for repo in target.other_repos)) if folded(name) not in own]
    if (names_any(text, target.other_repos, r"\w-") or names_any(text, other_names, r"\w/-")
            or any(slug not in own for slug in SLUG_REF.findall(text))):
        raise Refused(f"the card names another project or repository than {target.project}")
    if target.must_name_project and not (names_any(text, target.repos, r"\w-") or names_any(text, own, r"\w/-")):
        raise Refused(f"the card does not name the project {target.project}")


def card_claim(home: Path, card: str) -> Path:
    path = home / OWNER_MESSAGE_DIR / USED_CARD_DIR / hashlib.sha256(card.encode()).hexdigest()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError as err:
        raise Refused("this card answer already covered a merge; the owner asks again") from err
    return path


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


def read_record(home: Path, bot: str) -> dict:
    try:
        data = json.loads((home / OWNER_MESSAGE_DIR / f"{bot}.json").read_text())
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise Refused("no record of the owner's message reached this bot (the guard writes one for each turn it sees), so the kit cannot tell the owner's own message from a relayed or woken turn")
    unsigned = {k: v for k, v in data.items() if k != "sig"}
    if not hmac.compare_digest(str(data.get("sig") or ""), sign(message_key(home), "owner-message", bot, json.dumps(unsigned, sort_keys=True))):
        raise Refused("the record of the owner's message does not carry the guard's signature, so it is not taken as the owner's message")
    return data


def recorded_ancestor(calls: dict, table: dict[int, holds.Process]) -> dict | None:
    pid, seen = os.getpid(), set()
    while pid in table and pid not in seen:
        call = calls.get(str(pid))
        if call is not None and holds.alive(table, pid, call["at"]):
            return call
        seen.add(pid)
        pid = table[pid].parent
    return None


def calling_turn(home: Path, bot: str) -> dict:
    call = None
    for _ in range(RECORD_WAIT_STEPS):
        table = holds.process_table()
        call = recorded_ancestor(read_record(home, bot).get("calls", {}), table) if table else None
        if call is not None:
            break
        # The guard records a command's process just after starting it, so the command can get here first.
        time.sleep(RECORD_WAIT_SECONDS)
    if call is None:
        raise Refused("the guard cannot tell which turn this command belongs to (it was not started by a turn's own terminal call: code run by execute_code, "
                      "a pty, or a process left running), so nothing merges; the owner asks again and the bot runs faker-kit merge as its own terminal command")
    if not isinstance(call.get("note"), dict):
        raise Refused("the guard did not record the message that started this command's turn, so it cannot tell whether the owner asked; the owner asks again")
    return call["note"]


def read_owner_message(home: Path, bot: str, now: float, target: CardTarget | None = None) -> OwnerMessage:
    data = read_record(home, bot)
    attributed = bool(data.get("attributed"))
    if attributed:
        refuse_outsider(data.get("gateway"), data.get("gateway_since"))
        data = calling_turn(home, bot)
    if target is not None and data.get("unwitnessed"):
        raise Refused("the guard did not see the owner answer this card inside the gateway (a changed or forged record, or the same answer delivered twice), "
                      "so it merges nothing; the owner types the merge")
    card = data.get("card") if target is not None and isinstance(data.get("card"), dict) else None
    # A card turn is not the owner's, so its own commands, this merge among them, are held; those holds must not refuse its own card.
    if not attributed:
        refuse_running((hold for hold in data.get("held", {}).values() if card is None or hold.get("card") != data.get("message_id")), now)
    if data.get("owner") is not True and card is None:
        shape = f" on {str(data.get('surface') or 'no surface')[:20]}, {str(data['shape'])[:80]}" if isinstance(data.get("shape"), str) else ""
        advice = ""
        if target is not None:
            seen = str(data["unread"])[:200] if isinstance(data.get("unread"), str) else "the guard saw no answer of the owner's to a card in this turn"
            advice = f"; {seen}, so the owner types the merge of #{target.pr} of {target.project} in this chat"
        raise Refused(f"this turn is not the owner's own message ({str(data.get('kind') or 'unknown')[:40]}{shape}): a relay from another bot, a scheduled job, "
                      f"a webhook wake or a notice never creates a pending merge request{advice}")
    refuse_outsider(data.get("gateway"), data.get("gateway_since"))
    surface, message_id, words, at = data.get("surface"), data.get("message_id"), data.get("words"), data.get("at")
    if not (isinstance(surface, str) and surface and isinstance(message_id, str) and message_id and isinstance(words, str) and isinstance(at, (int, float))):
        raise Refused("the record of the owner's message is incomplete (no chat surface or message id), so no pending merge request is kept")
    if not 0 <= now - float(at) <= OWNER_MESSAGE_FRESH_SECONDS:
        raise Refused("the latest owner message in this chat is older than the request it would back; the owner repeats it")
    if card is not None and target is not None:
        refuse_card(card, target)
    return OwnerMessage(surface[:40], message_id[:SOURCE_CHARS], scrub(" ".join(words.split()))[:WORDS_CHARS], float(at), "" if card is None else str(card.get("question_id")))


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
